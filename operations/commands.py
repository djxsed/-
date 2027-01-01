"""기능별 설정과 상태를 서버별 /운영 메뉴 하나로 제공한다."""

from __future__ import annotations
import re
import unicodedata
from typing import Literal, get_args
import discord
from discord import app_commands as ac
from ai import Notice
from roleplay.providers import FREE_MODEL, FREE_MODELS, READERS
from roleplay.rates import MODELS, UNIT
from roleplay.event_ai import clean, clip, pages
from roleplay import recruitment
from service import NO_PINGS
from . import actions, records, knowledge, ui, community, interval
from .models import FEATURES
from .access import MANAGEMENT_CATEGORY

F = [ac.Choice(name=v, value=k) for k, v in FEATURES.items()]
M = (
    [ac.Choice(name="무료 자동 순환", value=FREE_MODEL)]
    + [ac.Choice(name=f"{label} · {mid}", value=mid) for mid, label in MODELS.items()]
    + [ac.Choice(name=mid, value=mid) for mid in FREE_MODELS]
)
SourceKind = Literal[
    "규정",
    "FAQ",
    "공지",
    "세계관",
    "심사",
    "사례",
    "유저사례",
    "유저소통",
    "기타",
    "회의",
    "이벤트",
    "유저이벤트",
    "캐릭터",
    "집단",
    "종족",
    "서버정보",
    "역극",
    "신청서",
    "제외",
]
ID = ac.Range[int, 1, 9007199254740991]
Action = Literal[
    "실행계획",
    "공지",
    "개발",
    "역할지급",
    "역할회수",
    "채널주제",
    "저속모드",
    "자동미니",
    "규정",
    "FAQ",
]


async def reply(i, text):
    await i.edit_original_response(content=clip(text, 1930), allowed_mentions=NO_PINGS)


async def listing(i, lines):
    await ui.paginate(
        i,
        [
            page
            for k in range(0, len(lines), 8)
            for page in pages("\n".join(lines[k : k + 8]))
        ],
    )


class Commands:
    def install(self):
        g = ac.Group(
            name="운영",
            description="관리 카테고리에서 설정을 열거나 업무를 처리합니다",
        )
        for k, desc, func in [
            ("설정", "통합 설정 열기 · 지정한 값만 갱신", self.setup),
            ("권한", "열람 및 티켓 처리 담당 역할 지정 또는 해제", self.access),
            ("허용역할", "승인으로 지급·회수할 수 있는 일반 역할 관리", self.grants),
            ("모델", "기능별 모델과 대체 모델 · 유료는 운영자 API 부담", self.models),
            (
                "진단",
                "짧은 실제 요청으로 연결 확인 · 무료는 전환 가능 · 유료는 운영자 비용 발생",
                self.test,
            ),
            ("사용량", "최근 7일 모델별 요청·오류·지연·토큰·추정 원가", self.metrics),
            ("자료", "규정·유저사례·유저소통·기타 등 채팅과 포럼 자료를 지정하거나 제외해요", self.source),
            ("갱신", "주기를 입력하면 자동 갱신 설정, 생략하면 지금 자료 갱신", self.sync),
            ("분석", "서버 정보 질문과 운영 문제 분석", self.analysis),
            (
                "채팅요약",
                "채널·포스트의 지정 구간을 무료 모델로 요약 · 본인에게만 표시",
                self.chat_summary,
            ),
            ("티켓", "티켓 응답 상태와 채널 권한 점검 · 중지 또는 재개", self.ticket),
            (
                "제안",
                "회의 제안·티켓 조치 검토판 만들기 · 변경 전후와 문안 확인",
                self.propose,
            ),
            (
                "처리목록",
                "미처리·완료 작업 확인 · 번호로 관리 카드 다시 열기",
                self.jobs,
            ),
            ("이력", "승인과 실제 변경 이력 조회", self.history),
            (
                "공고수정",
                "기존 모집 글과 진행 포스트를 새 형식으로 변경 · 재멘션 없음",
                self.repair,
            ),
            ("기록", "이벤트·역극·초안·휴지통 목록", self.catalog),
            ("분류", "정사·세계관·연계·중요도 승인 · 지정한 값만 변경", self.mark),
            ("회고", "사건·보상·충돌·후속 가능성·밸런스 분석", self.review),
            (
                "기록삭제",
                "기록 요약을 남기고 휴지통으로 옮기기 · 먼저 번호와 사유만 입력",
                self.remove,
            ),
            ("복구", "보관한 번호의 원본과 회차를 DB에 복구", self.restore),
            ("영구삭제", "휴지통 보관 30일 후 별도 확인 · 되돌릴 수 없음", self.purge),
        ]:
            cmd = g.command(name=k, description=desc)(func)
            if k == "자료":
                cmd.autocomplete("검색어")(self.source_choices)
        self.bot.tree.add_command(g, guild=self.bot.server)
        self.bot.tree.command(
            name="자료등록",
            description="관리실 · 채널 ID나 링크로 운영 자료를 직접 등록해요",
            guild=self.bot.server,
        )(self.source_id)
        from .proposals import IdeaButton

        self.bot.add_dynamic_items(actions.ActionButton, IdeaButton)

    @ac.choices(
        정리모델=[
            ac.Choice(name="무료 자동 · 제공 중인 모델 순서대로", value="auto"),
            *[ac.Choice(name=x + " 우선", value=x) for x in READERS],
            *[
                ac.Choice(name=f"{label} · {mid} · 운영자 비용 발생", value=mid)
                for mid, label in MODELS.items()
            ],
            ac.Choice(name="끄기 · 바로 작성", value="off"),
        ]
    )
    @ac.describe(
        정리모델="자료 정리 전용 · 유료 선택 시 자동 작업에도 운영자 비용 발생 · 작성은 /운영 모델",
        티켓="티켓 봇이 채널을 만드는 전용 카테고리",
        로그="삭제 전 요약을 보관할 비공개 채널",
        공지="승인한 업데이트를 올릴 채널 · 이벤트 모집은 /이벤트 설정",
        직원자동중지="켜면 관리자가 티켓에 말할 때 AI 중지 · 기본은 관리자도 질문 가능",
        티켓끄기="전체 티켓 자동 응답을 끕니다",
        자동회고="회차 종료 후 충돌·보상·밸런스 분석 · 켜면 추가 AI 요청",
        범프알림="지정 채널에서 두 시간마다 수동 실행 알림",
        갱신분="자료 자동 갱신 간격(분) · 0은 수동 · 초·시간·일 단위는 /운영 갱신 주기",
    )
    async def setup(
        self,
        i: discord.Interaction,
        티켓: discord.CategoryChannel | None = None,
        로그: discord.TextChannel | None = None,
        공지: discord.TextChannel | None = None,
        갱신분: int | None = None,
        범프알림: bool | None = None,
        티켓끄기: bool = False,
        자동회고: bool | None = None,
        직원자동중지: bool | None = None,
        정리모델: str | None = None,
    ):
        await self.begin(i, shared=True)
        if 정리모델 in MODELS:
            self.router.client("reader", 정리모델)
        if 로그 and 로그.permissions_for(i.guild.default_role).view_channel:
            raise Notice("비공개 로그 채널을 선택하세요.")
        if 갱신분 is not None and 갱신분 < 0:
            raise Notice("0은 수동이고 양수는 자동 갱신 간격이에요.")
        p = {
            "category": 0 if 티켓끄기 else getattr(티켓, "id", None),
            "logs": getattr(로그, "id", None),
            "announce": getattr(공지, "id", None),
            "refresh": 갱신분,
            "refresh_seconds": None if 갱신분 is None else 갱신분 * 60,
            "bump": 범프알림,
            "review": 자동회고,
            "pause_staff": 직원자동중지,
            "reader": 정리모델,
        }
        await self.configure(i.user.id, {k: v for k, v in p.items() if v is not None})
        await i.edit_original_response(
            content=ui.settings(self),
            view=ui.Dashboard(self),
            allowed_mentions=NO_PINGS,
        )

    @ac.choices(
        기능=[
            ac.Choice(name=y, value=x)
            for x, y in [
                ("ticket", "티켓"),
                ("server", "서버 분석"),
                ("meeting", "회의 열람"),
                ("records", "기록 열람"),
                ("models", "사용량"),
            ]
        ]
    )
    async def access(
        self, i: discord.Interaction, 기능: str, 역할: discord.Role | None = None
    ):
        await self.begin(i, shared=True)
        if 역할 and (
            역할.is_default() or 역할.managed or 역할.id in self.cfg.get("grant", [])
        ):
            raise Notice("지급 가능한 역할과 관리 역할을 분리하세요.")
        d = dict(self.cfg.get("managers", {}))
        if 역할:
            d[기능] = 역할.id
        else:
            d.pop(기능, None)
        await self.configure(i.user.id, {"managers": d})
        await reply(i, ui.settings(self, "권한"))

    async def grants(self, i: discord.Interaction, 역할: discord.Role, 허용: bool):
        await self.begin(i, shared=True)
        d = set(self.cfg.get("grant", []))
        if 허용:
            if (
                역할.is_default()
                or 역할.managed
                or not 역할.is_assignable()
                or 역할.permissions.administrator
                or 역할.id in self.cfg.get("managers", {}).values()
            ):
                raise Notice("봇보다 아래의 일반 역할을 지정하세요.")
            d.add(역할.id)
        else:
            d.discard(역할.id)
        await self.configure(i.user.id, {"grant": sorted(d)})
        await reply(i, ui.settings(self, "권한"))

    @ac.choices(기능=F, 기본=M, 대체=M + [ac.Choice(name="사용 안 함", value="-")])
    async def models(
        self,
        i: discord.Interaction,
        기능: str,
        기본: str | None = None,
        대체: str | None = None,
        방식: Literal["자동", "직접"] | None = None,
    ):
        await self.begin(i, shared=True)
        if 방식 == "직접" and 기능 not in ("event", "npc"):
            raise Notice("직접 선택은 이벤트와 역극만 지원해요.")
        cfg = dict(self.router.config(기능))
        if 기본:
            cfg["main"] = 기본
        if 대체:
            cfg["backup"] = None if 대체 == "-" else 대체
        if 방식:
            cfg["auto"] = 방식 == "자동"
        if 기능 == "npc" and 기본 and not 방식:
            cfg["auto"] = True
        if 기능 == "event" and 기본 and not 방식:
            cfg["auto"] = True
        for k in ("main", "backup"):
            if cfg.get(k):
                self.router.client(기능, cfg[k])
        if cfg.get("backup") and cfg["backup"] == cfg.get("main", FREE_MODEL):
            raise Notice("대체 모델이 기본 모델과 같아요.")
        await self.configure(i.user.id, {"model_" + 기능: cfg})
        await reply(
            i,
            ui.model_text(self)
            + "\n자동 선택의 유료 모델은 운영자 API 비용이며 개인 잔액을 차감하지 않아요.",
        )

    @ac.choices(
        기능=F + [ac.Choice(name="자료 정리", value="reader")],
        모델=M + [ac.Choice(name="자료 정리 · " + mid, value=mid) for mid in READERS],
    )
    async def test(self, i: discord.Interaction, 기능: str, 모델: str | None = None):
        await self.begin(i)
        if 기능 == "reader":
            await self.router.read_brief(
                "연결 진단",
                {"참고": "테스트 회의에서 일정은 미정으로 결정했다."},
                model=모델,
            )
            return await reply(i, "자료 정리 응답 확인 · " + self.router.last[기능])
        if 모델 in READERS:
            raise Notice("자료 정리 전용 모델은 기능에서 자료 정리를 선택하세요.")
        mid = 모델 or self.router.default(기능)
        await self.router.ask(
            기능,
            "answer에 OK만 출력한다.",
            {"확인": "연결 테스트"},
            tokens=1200,
            exact=mid,
        )
        await reply(i, "응답 및 JSON 검증 성공 · " + self.router.last[기능])

    async def metrics(self, i: discord.Interaction):
        await self.begin(i, "models")
        rows = await self.pool.fetch(
            """SELECT model,feature,sum(calls) n,sum(in_tok) a,sum(out_tok) b,sum(failures) f,sum(cost) c,
            sum(millis) ms,(array_agg(last_error ORDER BY day DESC) FILTER(WHERE last_error<>''))[1] err FROM academy_events.metrics WHERE guild=$1 AND day>current_date-7 GROUP BY model,feature ORDER BY n DESC""",
            self.gid,
        )
        await listing(
            i,
            [
                f"**{'자료 정리' if r['feature'] == 'reader' else FEATURES.get(r['feature'], r['feature'])} · {r['model']}**\n{r['n']}회 · 오류 {r['f']} · 평균 {r['ms'] / r['n'] / 1000:.1f}초 · 입력 {r['a']} / 출력 {r['b']} · 약 {r['c'] / UNIT:,.3f}원\n{(r['err'] or '')[:100]}"
                for r in rows
            ],
        )

    @staticmethod
    def _source_key(text):
        # 장식 문자, 전각 문자, 하이픈·공백이 섞인 한글 채널명도 찾는다.
        normalized = unicodedata.normalize("NFKC", text.replace("ㆍ", "")).casefold()
        return "".join(c for c in normalized if c.isalnum())

    def _source_matches(self, user, query, *, direct=False):
        guild = self.guild
        if not guild or guild.id != self.gid:
            return []
        raw = query.strip().strip("<>").strip()
        link = re.fullmatch(
            r"https?://(?:(?:ptb|canary|www)\.)?discord(?:app)?\.com/channels/"
            r"([0-9]+)/([0-9]+)(?:/[0-9]+)?/?(?:[?#].*)?", raw, re.I
        )
        if link:
            if link[1] != str(self.gid):
                return []
            raw = link[2]
        elif "://" in raw:
            return []
        raw = raw.removeprefix("#").strip()
        if link or re.fullmatch(r"[0-9]{15,20}", raw) or query.strip().startswith("<#"):
            if not re.fullmatch(r"[0-9]{1,20}", raw):
                return []
            ch = guild.get_channel_or_thread(int(raw))
            if isinstance(ch, discord.Thread):
                if ch.is_private() or not isinstance(ch.parent, discord.ForumChannel):
                    return []
                ch = ch.parent
            if (
                isinstance(ch, (discord.TextChannel, discord.ForumChannel))
                and ch.permissions_for(user).view_channel
            ):
                return [ch]
            return []

        if direct:
            raise Notice("채널 ID는 15~20자리 숫자로 입력하거나 채널 링크를 붙여 넣어 주세요.")
        key = self._source_key(raw)
        ranked = []
        for ch in guild.channels:
            if not isinstance(ch, (discord.TextChannel, discord.ForumChannel)):
                continue
            forum = isinstance(ch, discord.ForumChannel)
            if key in ("포럼", "포스트") and not forum:
                continue
            name = self._source_key(ch.name)
            if not raw or ch.name.casefold() == raw.casefold():
                rank = 0
            elif not key:
                if raw not in ch.name:
                    continue
                rank = 2
            elif key == name:
                rank = 0
            elif name.startswith(key):
                rank = 1
            elif key in name:
                rank = 2
            elif (forum and key in ("포럼", "포스트")) or (
                ch.category and key in self._source_key(ch.category.name)
            ):
                rank = 3
            else:
                continue
            if ch.permissions_for(user).view_channel:
                ranked.append(((rank, not forum, ch.position, ch.id), ch))
        # 전체 서버에서 먼저 검색하고 자동완성 표시 수만 제한한다.
        return [ch for _, ch in sorted(ranked, key=lambda item: item[0])]

    async def source_choices(self, i: discord.Interaction, current: str):
        if not self.is_admin(i):
            return []
        choices = []
        for ch in self._source_matches(i.user, current)[:25]:
            kind = "포럼" if isinstance(ch, discord.ForumChannel) else "채팅"
            group = ch.category.name if ch.category else "카테고리 없음"
            label = f"[{kind}] {ch.name[:56]} · {group[:20]} · {str(ch.id)[-6:]}"
            choices.append(ac.Choice(name=label, value=str(ch.id)))
        return choices

    @ac.describe(
        검색어="포럼·채팅 이름 검색 또는 채널 ID·링크 입력 · 포럼만 보려면 ‘포럼’ 입력",
        범위="자동은 원본 채널의 열람 권한을 따라요. 기존 관리실 전용 설정은 유지해요",
        최신한건="켜면 최신 한 건만 읽어요. 포럼과 설정·이벤트 등 누적 자료에는 끄기를 추천해요",
    )
    async def source(
        self,
        i: discord.Interaction,
        검색어: str,
        유형: SourceKind,
        범위: Literal["자동", "공개", "관리실"] = "자동",
        최신한건: bool | None = None,
    ):
        await self.begin(i, shared=True)
        info = await self._save_source(i.user, 검색어, 유형, 범위, 최신한건)
        await reply(i, info + "\n" + ui.settings(self, "자료"))

    @ac.describe(
        채널id="상위 포럼이나 채팅 채널의 숫자 ID 또는 채널 링크를 붙여 넣으세요",
        범위="자동은 원본 채널의 열람 권한을 따라요. 기존 관리실 전용 설정은 유지해요",
        최신한건="켜면 최신 한 건만 읽어요. 포럼과 설정·이벤트 등 누적 자료에는 끄기를 추천해요",
    )
    async def source_id(
        self,
        i: discord.Interaction,
        채널id: str,
        유형: SourceKind,
        범위: Literal["자동", "공개", "관리실"] = "자동",
        최신한건: bool | None = None,
    ):
        await self.begin(i)
        await reply(i, await self._save_source(i.user, 채널id, 유형, 범위, 최신한건, direct=True))

    async def _save_source(self, user, 채널, 유형, 범위, 최신한건, *, direct=False):
        if 유형 not in get_args(SourceKind) or 범위 not in ("자동", "공개", "관리실"):
            raise Notice("자료 유형과 공개 범위를 확인해 주세요.")
        if isinstance(채널, str):
            matches = self._source_matches(user, 채널, direct=direct)
            if not matches or not 채널.strip().lstrip("#").strip():
                raise Notice(
                    "이 서버에서 채널을 찾지 못했어요. 상위 포럼이나 채팅 채널의 링크 또는 ID를 붙여 넣어 주세요."
                )
            key_name = self._source_key(채널)
            exact = [
                ch for ch in matches
                if self._source_key(ch.name) == key_name
            ]
            options = exact or matches
            if len(options) != 1:
                raise Notice(
                    "여러 채널이 일치해요. 목록에서 카테고리를 확인해 선택하거나 채널 ID를 입력해 주세요."
                )
            target = options[0]
            if not exact and "://" not in 채널 and not 채널.strip().strip("<>#").isdigit():
                raise Notice(
                    "목록에서 대상 채널을 선택하거나 정확한 이름 또는 ID를 입력해 주세요."
                )
            채널 = target
        d = dict(self.cfg.get("sources", {}))
        key = str(채널.id)
        if 최신한건 is None:
            최신한건 = (유형 not in community.KINDS | {"이벤트", "유저이벤트", "역극", "신청서","캐릭터","집단","종족","서버정보","세계관"}
                       and not isinstance(채널, discord.ForumChannel))
        if (
            유형 != "제외"
            and (isinstance(채널, discord.ForumChannel) or 유형 in community.KINDS)
            and (
                채널.nsfw is True
                or self.cfg.get("discovery_channels", {}).get(key) == "제외"
            )
        ):
            raise Notice(
                "수위 채널이나 검색 제외 채널은 수집하지 않아요. /자동화 검색의 제외 설정을 확인하세요."
            )
        if 범위 == "자동":
            private = (
                d.get(key, {}).get("scope") == "admin"
                or 유형 in ("사례", "회의")
                or 채널.category_id == MANAGEMENT_CATEGORY
            )
            범위 = "관리실" if private else "공개"
        scope = "public" if 범위 == "공개" else "admin"
        if 유형 == "제외":
            d.pop(key, None)
        else:
            from .membership import admit
            if scope=="public" and not admit(self,채널,register=True):
                raise Notice("등록할 수 없는 보호 구역이거나 인증 역할·봇의 기록 보기 권한이 없어요. /검색 설정에서 인증 역할을 확인해 주세요.")
            if not self.kb.allowed(채널, scope):
                if 채널.id in (self.staff, self.cfg.get("logs")) or 채널.category_id in (
                    1480156101122199754, 1366194804802715728, self.cfg.get("category") or -1
                ):
                    raise Notice("관리실·로그·티켓·삭제 대기 채널은 운영 자료로 등록할 수 없어요.")
                if 채널.category_id == MANAGEMENT_CATEGORY and scope != "admin":
                    raise Notice("관리 카테고리의 자료는 범위를 관리실로 지정해 주세요.")
                perms = 채널.permissions_for(채널.guild.me)
                missing = [name for name, ok in (
                    ("채널 보기", perms.view_channel), ("메시지 기록 보기", perms.read_message_history)
                ) if not ok]
                if missing:
                    raise Notice(f"<#{채널.id}>에서 봇에 {' · '.join(missing)} 권한이 필요해요.")
                raise Notice("현재 서버의 채팅 채널이나 포럼을 선택해 주세요.")
            if 유형 in ("사례", "회의") and scope == "public":
                raise Notice("사례와 회의는 관리실 전용이에요. 회원에게 공개된 기록은 유저사례를 선택해 주세요.")
            d[key] = {"scope": scope, "label": 유형, "latest": 최신한건}
        removed = set(self.cfg.get("source_removed", []))
        if 유형 == "제외":
            removed.add(채널.id)
        else:
            removed.discard(채널.id)
        await self.configure(
            user.id, {"sources": d, "source_removed": sorted(removed)}
        )
        self.kb.forums.drop(채널.id)
        self.kb.checked.pop(채널.id, None)
        self.pending_sources.discard(채널.id)
        if 유형 != "제외":
            count = await self.kb.refresh(채널.id)
        self.kb.invalidate()
        if 유형 != "제외" and key not in self.cfg.get("sources", {}):
            return "등록 중 채널이 삭제돼 자료 목록에서 정리했어요."
        info = (
            "검색에서 제외했어요."
            if 유형 == "제외"
            else f"이번에 등록한 자료 {count}건" + (" · 최신 한 건만" if 최신한건 else " · 여러 건 검색")
            + (" · 첫 글 색인, 질문 시 관련 댓글 검색" if isinstance(채널, discord.ForumChannel) and not 최신한건 else "")
        )
        if 유형 == "제외":
            return info
        display = "관리실 전용" if scope == "admin" else "원본 채널 열람자"
        return f"<#{채널.id}> · {유형} · {display} · {info}"

    @ac.describe(주기="예시 30초, 2시간 30분, 7일 · 숫자만 입력하면 분 · 0은 수동 · 비우면 즉시 갱신")
    async def sync(self, i: discord.Interaction, 주기: str | None = None):
        await self.begin(i, shared=True)
        if 주기 is not None:
            span = interval.parse(주기)
            await self.configure(i.user.id, {"refresh_seconds": span, "refresh": span // 60})
            return await reply(i, f"자료 갱신을 **{interval.display(self.cfg)}**으로 설정했어요. 지금 갱신하려면 주기를 비우고 `/운영 갱신`을 실행해 주세요.")
        n = await self.kb.refresh()
        self.interval_changed.set()
        await reply(
            i, f"활성 문서 {n}건 · 편집 전 문서와 제외한 채널은 검색에서 빠져요."
        )

    @ac.describe(
        채널="읽을 텍스트 채널 또는 포럼 포스트·스레드",
        시작="포함할 첫 메시지 링크·ID 또는 한국 시각 YYYY-MM-DD [HH:MM]",
        종료="포함할 마지막 메시지 링크·ID 또는 한국 시각 YYYY-MM-DD [HH:MM]",
        최근개수="지정한 구간에서 최신 N건 · 범위와 개수 모두 생략하면 최근 100건",
        초점="예시 · 사건 전개와 미회수 복선, 합의 내용과 후속 일정",
        봇포함="역극 웹훅과 봇 메시지 포함 여부 · 기본 포함",
    )
    async def chat_summary(
        self,
        i: discord.Interaction,
        채널: discord.TextChannel | discord.Thread,
        시작: str | None = None,
        종료: str | None = None,
        최근개수: ac.Range[int, 1, None] | None = None,
        초점: ac.Range[str, 1, 400] | None = None,
        봇포함: bool = True,
    ):
        from .chat_summary import summarize

        await self.begin(i, "server", shared=False)
        report = await summarize(self, i, 채널, 시작, 종료, 최근개수, 초점, 봇포함)
        await ui.paginate(i, list(pages(report)))

    async def analysis(
        self,
        i: discord.Interaction,
        질문: ac.Range[
            str, 1, 900
        ] = "현재 서버의 미처리 업무와 규정 충돌, 참여율·활동 변화, 오류를 분석해 줘",
    ):
        await self.begin(i, "server")
        await ui.paginate(i, list(pages(await knowledge.analyze(self, 질문))))

    @ac.describe(
        채널="비우면 카테고리 전체를 점검합니다",
        동작="기본은 상태 확인 · 중지와 재개는 해당 티켓만 적용",
    )
    async def ticket(
        self,
        i: discord.Interaction,
        채널: discord.TextChannel | None = None,
        동작: Literal["점검", "중지", "재개", "이전중지해제"] = "점검",
    ):
        await self.begin(i, "ticket", shared=동작 != "점검")
        if 동작 == "이전중지해제":
            if not self.is_admin(i) or 채널:
                raise Notice(
                    "관리자 전용 일괄 작업이에요. 채널을 비우거나 개별 재개를 사용하세요."
                )
            n = await self.tickets.release_legacy(i.user.id)
            return await reply(
                i,
                f"이전 버전 중지 티켓 {n}개를 재개했어요. 미결 건은 /운영 처리목록에서 확인하세요.",
            )
        if 동작 == "점검":
            return await listing(i, await self.tickets.inspect(채널))
        if not self.tickets.valid(채널):
            raise Notice("설정한 티켓 카테고리에서 골라 주세요.")
        await self.tickets.pause(채널.id, 동작 == "중지", i.user.id)
        await reply(i, f"<#{채널.id}> AI {동작} 완료")

    @ac.describe(
        배경설명="이번 회의 제안에만 참고할 주제 또는 보충 설명",
        안건="직접 쓴 안건 또는 규정·FAQ 문서의 고유 제목",
        제안번호="가장 최근 /서버정보 제안의 번호",
        변경값="주제·규정·FAQ 본문, 저속모드 초, 자동미니 켜기/끄기",
        티켓="신청자에게 역할 지급 등 실제 처리가 필요한 티켓",
        대상채널="실행계획의 대상 방 또는 주제·저속 모드를 바꿀 채널",
        공지채널="제안·업데이트 게시처. 생략하면 통합 설정 사용",
    )
    async def propose(
        self,
        i: discord.Interaction,
        작업: Action,
        안건: ac.Range[str, 1, 800] | None = None,
        제안번호: ac.Range[int, 1, 10] | None = None,
        변경값: ac.Range[str, 1, 450] = "",
        대상채널: discord.TextChannel | discord.ForumChannel | discord.CategoryChannel | discord.Thread | None = None,
        대상자: discord.Member | None = None,
        역할: discord.Role | None = None,
        공지채널: discord.TextChannel | None = None,
        티켓: discord.TextChannel | None = None,
        배경설명: ac.Range[str, 1, 900] | None = None,
    ):
        await self.begin(i)
        from roleplay.bulletin import context_once

        focus = context_once(배경설명)
        if 티켓 and focus:
            raise Notice("배경설명은 회의 제안에만 사용할 수 있어요.")
        if 제안번호:
            proposal_report=(await self.bot.events.db.automation())["report"]
            ideas = proposal_report.get("ideas", [])
            if len(ideas) < 제안번호:
                raise Notice("최근 제안 번호가 없어요.")
            안건 = ideas[제안번호 - 1]
        if not 안건:
            raise Notice("안건이나 기존 제안 번호가 필요해요.")
        if 티켓 and (not self.tickets.valid(티켓) or 작업 not in actions.REVERSIBLE):
            raise Notice("유효한 티켓과 변경 작업을 골라 주세요.")
        if 작업=="실행계획":
            from .executor import compile_request
            exact=await compile_request(self,안건,target=대상채널,role=역할,member=대상자)
            if not exact and (not self.cfg.get("autonomy") or not self.steward.ready):
                raise Notice("먼저 /자동화 자율운영에서 자동을 켜 주세요.")
            from .blueprint import make
            from . import budget
            origin=f"manual:{i.id}"
            if 제안번호 and (batch:=proposal_report.get("button_batch")):
                origin=f"idea:{batch}:{제안번호}"
                if await self.pool.fetchval("SELECT 1 FROM academy_events.initiatives WHERE guild=$1 AND origin=$2",self.gid,origin):
                    raise Notice("이미 등록한 작업이에요. /자동화 자율운영에서 진행 상태를 확인해 주세요.")
            with budget.scope(self):
                b=exact or await make(self,안건,target=대상채널,context=focus)
            jid=await actions.create(self,"meeting",i.user.id,b,origin)
            await reply(i,f"관리실 검토 #{jid}에서 단계를 확인하고 계획 실행을 눌러 주세요." if jid else "이미 검토판에 등록된 제안이에요.")
            return
        if 작업 in ("역할지급", "역할회수") and not (대상자 and 역할):
            raise Notice("대상자와 허용 역할을 선택하세요.")
        if 작업 in ("채널주제", "저속모드") and not 대상채널:
            raise Notice("변경할 채널을 선택하세요.")
        dest = getattr(공지채널, "id", self.cfg.get("announce"))
        if not 티켓 and not dest:
            raise Notice("공지 채널을 골라 주세요.")
        b = dict(
            summary=clean(안건, 460),
            combined=not bool(티켓),
            action=작업,
            value=변경값,
            target=getattr(대상채널, "id", None),
            uid=getattr(대상자, "id", None),
            role=getattr(역할, "id", None),
            dest=티켓.id if 티켓 else dest,
            ticket=getattr(티켓, "id", None),
            label=작업 + " · " + clean(안건, 86),
        )
        await actions.prepare(self, b)
        if 티켓:
            b["solution"] = (
                "표시된 변경만 실행합니다. 신청자에게 보낼 안내는 기존 티켓 검토판에서 승인하세요."
            )
        else:
            try:
                await actions.generate(self, 안건, b, background=focus)
            except Notice as exc:
                b.update(
                    cause=f"AI 초안 보류 · {exc}",
                    proposal=clean(안건, 700),
                    text=clean(안건, 700),
                    solution="직접 문안을 확인하고 수정하세요.",
                )
        jid = await actions.create(self, "ticket" if 티켓 else "meeting", i.user.id, b)
        await reply(
            i,
            f"[검토 #{jid} 열기](https://discord.com/channels/{self.gid}/{self.staff}/"
            + str(
                await self.pool.fetchval(
                    "SELECT message FROM academy_events.jobs WHERE guild=$1 AND id=$2",
                    self.gid,
                    jid,
                )
            )
            + ") · 변경 전후를 확인하세요. 승인만 선택하면 실행과 게시를 따로 진행할 수 있어요.",
        )

    async def jobs(
        self,
        i: discord.Interaction,
        번호: ID | None = None,
        대상: Literal["티켓", "회의"] = "티켓",
        전체: bool = False,
    ):
        kind = "ticket" if 대상 == "티켓" else "meeting"
        await self.begin(i, kind, shared=kind != "ticket")
        if 번호:
            j = actions.unpack(
                await self.pool.fetchrow(
                    "SELECT * FROM academy_events.jobs WHERE guild=$1 AND id=$2 AND kind=$3",
                    self.gid,
                    번호,
                    kind,
                )
            )
            await actions.display(self, j)
            return await reply(i, f"검토 #{번호} 갱신 완료")
        rows = await self.pool.fetch(
            """SELECT id,state,message,body->>'summary' title FROM academy_events.jobs
           WHERE guild=$1 AND kind=$2 AND ($3 OR state NOT IN ('done','reject','reverted')) ORDER BY updated DESC LIMIT 300""",
            self.gid,
            kind,
            전체,
        )
        await listing(
            i,
            [
                f"**#{r['id']} · {actions.OPS[r['state']]}** {clean(r['title'], 85)}"
                + (
                    f" [열기](https://discord.com/channels/{self.gid}/{self.staff}/{r['message']})"
                    if r["message"]
                    else ""
                )
                for r in rows
            ],
        )

    async def history(self, i: discord.Interaction, 번호: ID | None = None):
        await self.begin(i, shared=False)
        rows = await self.pool.fetch(
            "SELECT * FROM academy_events.audit WHERE guild=$1 AND ($2::bigint IS NULL OR job=$2) ORDER BY created DESC LIMIT 300",
            self.gid,
            번호,
        )
        await listing(
            i,
            [
                f"<t:{int(r['created'].timestamp())}:f> <@{r['actor']}> · #{r['job'] or '-'} {r['action']} · {clip(r['detail'], 130)}"
                for r in rows
            ],
        )

    @ac.describe(
        번호="이벤트 번호 · /이벤트 찾기로 확인",
        모집인원="0은 제한 없음",
        소개="공개할 소개만 입력하세요",
        장소표시="공개 장소 이름만 변경 · 포스트 이동 없음",
    )
    async def repair(
        self,
        i: discord.Interaction,
        번호: ID,
        제목: ac.Range[str, 1, 90] | None = None,
        소개: ac.Range[str, 1, 3000] | None = None,
        모집인원: ac.Range[int, 0, 9999] | None = None,
        참가조건: ac.Range[str, 1, 120] | None = None,
        보상: ac.Range[str, 1, 130] | None = None,
        진행방식: ac.Range[str, 1, 130] | None = None,
        장소표시: ac.Range[str, 1, 55] | None = None,
    ):
        await self.begin(i)
        en = self.bot.events
        async with en.db.claim(번호) as (e, save):
            if 모집인원:
                registered = set(e.participants)
                if e.rooms and not e.migrated:
                    registered.update(await recruitment.voters(await en.api.signup(e)))
                if 모집인원 < len(registered):
                    raise Notice("기존 신청자보다 작은 정원으로 변경할 수 없어요.")
            if not e.rooms and not e.recruitment and e.state != "draft":
                raise Notice("수정할 공고가 없어요.")
            for k, v in dict(
                title=제목,
                brief=소개,
                capacity=모집인원,
                conditions=참가조건,
                reward=보상,
                method=진행방식,
                place_label=장소표시,
            ).items():
                if v is not None:
                    setattr(e, k, v if isinstance(v, int) else clean(v))
            if e.state == "draft":
                e.change()
                await save()
                text = "모집 초안을 수정했어요."
            else:
                await recruitment.refresh(en.api, e, save, repair=True)
                text = f"[기존 모집 글](https://discord.com/channels/{self.gid}/{e.news}/{e.recruitment}) 갱신 · 신청 {len(e.participants)}명"
            await self.audit(i.user.id, "공고 수정", {"번호": 번호})
        await reply(i, text)

    async def catalog(
        self,
        i: discord.Interaction,
        대상: Literal[
            "전체", "미진행", "중복후보", "오류", "연계없음", "휴지통"
        ] = "전체",
    ):
        await self.begin(i, "records")
        await listing(i, await records.catalog(self, 대상))

    async def mark(
        self,
        i: discord.Interaction,
        번호: ID,
        정사: bool | None = None,
        세계관반영: bool | None = None,
        연계가능: bool | None = None,
        중요: bool | None = None,
    ):
        await self.begin(i)
        await records.flags(
            self,
            i.user.id,
            번호,
            dict(canon=정사, world=세계관반영, sequel=연계가능, important=중요),
        )
        await reply(
            i,
            "기록 분류를 저장했어요. 정사와 세계관 반영이 모두 승인된 공개 기록만 검색해요.",
        )

    async def review(self, i: discord.Interaction, 번호: ID):
        await self.begin(i, "records")
        text = await records.review(self, 번호)
        await ui.paginate(i, list(pages(text)))
        await self.audit(i.user.id, "회고 요청", {"번호": 번호})

    async def remove(
        self,
        i: discord.Interaction,
        번호: ID,
        사유: ac.Range[str, 1, 200],
        확인: str = "",
    ):
        await self.begin(i)
        await records.remove(self, i, 번호, 사유, 확인)

    async def restore(self, i: discord.Interaction, 번호: ID):
        await self.begin(i)
        await reply(i, await records.trash_action(self, i, 번호))

    async def purge(self, i: discord.Interaction, 번호: ID, 확인: str = ""):
        await self.begin(i)
        await reply(i, await records.trash_action(self, i, 번호, 확인))
