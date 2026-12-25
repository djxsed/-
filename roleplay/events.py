"""관리실 전용 /이벤트와 재시작 후에도 동작하는 공개 제어판."""

from __future__ import annotations

import json
import os
from typing import Literal

import discord
from discord import app_commands as ac

from ai import Notice
from service import NO_PINGS, plain

from .event_ai import (
    DEFAULT_TIMERS,
    PHOTOS,
    PLACES,
    cast_of,
    choose,
    clean,
    clip,
    clock,
    dates,
    field_text,
    image_url,
    ranges,
    valid_name,
)
from .event_discord import (
    MINI,
    STANDARD,
    can_ping,
    check_news,
    photo_embed,
    schedule,
    search_photos,
)
from .event_engine import PAUSED, Engine, new_event, problem, restart, shuffle_time
from .event_routes import (
    AUTO,
    CREATE,
    OFF,
    REUSE,
    location_forum,
    thread_id,
)
from .event_routes import key as place_key
from .event_store import now
from .providers import FREE_MODEL
from .rates import MODELS

Model = Literal["무료", "하위", "중위", "상위", "최상위"]
Freedom = Literal["하", "중", "상", "최상"]
Number = ac.Range[int, 1, 2147483647]
PLACES_MENU = [ac.Choice(name=x, value=x) for x in ["자동", "없음", *PLACES]]


def backdrop(place, tag):
    if tag != "자동":
        return tag
    for keyword, target in (
        ("교실", "교실"),
        ("옥상", "옥상"),
        ("실험실", "연구소"),
        ("하람고", "학교"),
        ("복도", "학교"),
        ("운동장", "학교"),
        ("정문", "학교"),
        ("도심", "도시"),
        ("거리", "도시"),
        ("바닷가", "해변"),
        ("설원", "눈"),
    ):
        if keyword in place:
            return target
    return next((k for k in PLACES if k in place), "없음")


NAMES = {
    "draft": "검토 중",
    "posting": "모집 발행 중",
    "scheduled": "시작 예약",
    "missed": "예약 경과 · 일정 수정 필요",
    "live": "진행 중",
    "finishing": "회차 요약 중",
    "waiting": "다음 회차 / 완결 결정",
    "closed": "완결",
    "rejected": "취소·반려",
}


def price(mid):
    return (
        "무료 모델"
        if mid == FREE_MODEL
        else MODELS.get(mid, "미등록") + " · 운영자 API 비용 발생"
    )


def actions(e):
    items = []
    if e.state == "draft":
        items.extend(
            [
                ("accept", "모집 승인" if e.kind == STANDARD else "미니 승인"),
                ("reject", "거절"),
            ]
        )
    elif e.state == "waiting":
        items.extend([("next", f"{e.episode + 1}화 일정 확정"), ("close", "완결 확정")])
    elif e.state in ("scheduled", "posting", "missed"):
        items.append(("reject", "모집 취소"))
    elif e.state == "live" and not e.closing:
        items.append(("finish", "지금 회차 마감"))
    if e.state in ("draft", "scheduled", "missed", "live", "waiting") and not e.closing:
        items.append(("edit", "내용 수정"))
    if e.state in ("missed", "draft", "waiting", "scheduled"):
        items.append(("dates", "일정 수정"))
    if e.retry or e.deferred or any(r.failures for r in e.rooms):
        items.append(("retry", "재시도"))
    return items


class Control(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"academy-event:(?P<eid>[0-9]+):(?P<rev>[0-9]+):(?P<act>[a-z]+)",
):
    def __init__(self, button, eid, rev, action):
        super().__init__(button)
        self.eid, self.rev, self.action = eid, rev, action

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(item, int(match["eid"]), int(match["rev"]), match["act"])

    async def callback(self, i):
        try:
            await i.client.events.click(i, self.eid, self.rev, self.action)
        except Exception as exc:  # noqa: BLE001 - 버튼의 최상위 오류 처리
            await fail(i, exc)


async def fail(i, exc):
    if i.response.is_done():
        await i.edit_original_response(content=problem(exc), allowed_mentions=NO_PINGS)
    else:
        await i.response.send_message(
            problem(exc), ephemeral=True, allowed_mentions=NO_PINGS
        )


def controls(e):
    view = discord.ui.View(timeout=None)
    for action, label in actions(e):
        style = discord.ButtonStyle.secondary
        if action in ("next", "accept"):
            style = discord.ButtonStyle.success
        if action in ("close", "reject", "finish"):
            style = discord.ButtonStyle.danger
        btn = discord.ui.Button(
            label=label,
            style=style,
            custom_id=f"academy-event:{e.eid}:{e.version}:{action}",
        )
        view.add_item(Control(btn, e.eid, e.version, action))
    return view if view.children else None


class Editor(discord.ui.Modal):
    def __init__(self, e, dater):
        super().__init__(
            title=f"이벤트 {e.eid} · " + ("한국 시간" if dater else "내용 수정"),
            timeout=600,
        )
        self.eid, self.rev, self.dater = e.eid, e.version, dater
        if dater:
            from datetime import datetime

            from .event_ai import KST

            for label, t in [("시작", e.start), ("종료", e.end)]:
                value = (
                    datetime.fromtimestamp(t, KST).strftime("%Y-%m-%d %H:%M")
                    if t
                    else None
                )
                self.add_item(
                    discord.ui.TextInput(
                        label=label + " · YYYY-MM-DD HH:MM",
                        default=value,
                        max_length=16,
                    )
                )
        else:
            # URL은 노출하지 않고 기존 이름의 프로필을 그대로 이어 간다.
            actors = "\n".join(name + "|" + v["info"] for name, v in e.cast.items())
            if len(actors) > 4000:
                raise Notice(
                    "명단이 길어요. `/이벤트 수정` 또는 `/이벤트 프로필`을 사용해 주세요."
                )
            for label, value, maximum in [
                ("제목", e.title, 70),
                ("모집용 소개", e.brief, 350),
                ("주연 한 줄에 한 명 · 이름|설명", actors, 4000),
                ("큰 스토리", e.plot, 3000),
                ("기타 설정", e.extra, 1800),
            ]:
                self.add_item(
                    discord.ui.TextInput(
                        label=label,
                        default=value,
                        max_length=maximum,
                        required=label != "기타 설정",
                        style=discord.TextStyle.paragraph
                        if maximum > 80
                        else discord.TextStyle.short,
                    )
                )

    async def on_submit(self, i):
        engine = i.client.events
        await engine.guard(i)
        await i.response.defer(thinking=True, ephemeral=False)
        keys = (
            ["시작", "종료"]
            if self.dater
            else ["제목", "소개", "등장인물", "스토리", "기타"]
        )
        await engine.edit(
            i, self.eid, self.rev, dict(zip(keys, [x.value for x in self.children]))
        )

    async def on_error(self, i, error):
        await fail(i, error)


def apply_cast(e, new):
    if any(r.pending for r in e.rooms):
        raise Notice("전송 중인 배역이 있어요. 재시도 후 명단을 수정해 주세요.")
    if e.rooms:
        assigned = set()
        for r in e.rooms:
            r.leads = [name for name in r.leads if name in new]
            assigned.update(r.leads)
        dest = next((r for r in e.rooms if r.linked and not r.done), e.rooms[0])
        dest.leads.extend(name for name in new if name not in assigned)
    e.cast = new


class Events(Engine):
    def __init__(self, bot):
        super().__init__(bot)
        self.candidates = {}
        self.art_check = {}
        group = ac.Group(
            name="이벤트", description="관리실에서 미니·스탠다드 이벤트 운영"
        )
        for name, desc, callback in (
            (
                "설정",
                "서버 관리자 · 기존 관리 역할과 알림 역할, 공지 채널, 기본 포럼 설정",
                self.setup,
            ),
            (
                "포럼정책",
                "서버 포럼별 기존 글 재사용·신규 작성 방식과 봇 권한 확인",
                self.policy,
            ),
            (
                "장소지정",
                "장소별로 포럼과 기존 글 또는 작성 방식을 지정해요",
                self.bind,
            ),
            (
                "이동",
                "진행 중인 스탠다드에서 이동 경로를 열고 주연을 옮겨요",
                self.move,
            ),
            (
                "스탠다드",
                "관리자 · 모집 소개와 시작·종료 일정을 지정하고 검토판을 올려요",
                self.standard,
            ),
            (
                "미니",
                "지금 AI 미니 기획안을 받아요. 승인 전엔 공개하지 않아요",
                self.request_mini,
            ),
            (
                "현황",
                "설정·진행 목록 또는 한 이벤트의 상세 정보와 관리 버튼을 다시 표시해요",
                self.status,
            ),
            ("수정", "기억을 유지하고 모델·설정·접수시간·일정을 수정해요", self.revise),
            ("프로필", "주연의 프로필 사진·설정·배치 장소를 바꿔요", self.profile),
            ("요약", "종료된 회차의 전체·장소별 기록을 표시해요", self.history),
            ("재시도", "오류가 난 장소 또는 공지를 다시 처리해요", self.retry),
            (
                "장소마감",
                "삭제되거나 복구할 수 없는 장소를 운영진 판단으로 접수 종료해요",
                self.retire,
            ),
            (
                "사진검색",
                "선택 기능 · Pexels에서 장소와 효과 사진 후보를 검토해요",
                self.photos,
            ),
            (
                "사진관리",
                "후보 승인 또는 승인 취소 · 확인한 사진만 이벤트에 사용해요",
                self.photo_manage,
            ),
        ):
            group.command(name=name, description=desc)(callback)
        bot.tree.add_command(group, guild=bot.server)
        bot.add_dynamic_items(Control)

    async def guard(self, i, *, configure=False, admin=False):
        if i.guild_id != self.api.cfg.guild or i.channel_id != self.api.cfg.staff:
            raise Notice("지정된 서버의 관리실에서만 사용할 수 있어요.")
        if not self.db:
            raise Notice(
                "이벤트 DB가 연결되지 않았어요. DATABASE_URL과 기존 Supabase 연결을 확인해 주세요."
            )
        cfg, rev = await self.db.config()
        if (configure or admin) and not i.user.guild_permissions.administrator:
            raise Notice("Discord 관리자 권한과 이벤트 관리 역할이 필요해요.")
        if not cfg and not configure:
            raise Notice("관리자가 먼저 `/이벤트 설정`을 완료해 주세요.")
        if cfg:
            roles = [i.guild.get_role(n) for n in cfg.get("managers", [cfg["manager"]])]
            if not (configure and not any(roles)) and not any(
                role and role in i.user.roles for role in roles
            ):
                raise Notice("지정한 이벤트 관리 역할이 있어야 조작할 수 있어요.")
        self.api.policies = cfg.get("policies", {})
        return cfg, rev

    async def ok(self, i, text):
        await i.edit_original_response(
            content=clip(text, 1900), allowed_mentions=NO_PINGS
        )

    async def show(self, e, channel):
        when = schedule(e)
        if e.state == "waiting":
            when = (
                f"**{e.episode + 1}화 제안** · " + when + "\n" + clean(e.proposal, 220)
            )
        elif e.state in ("closed", "rejected"):
            when = "진행이 종료됐어요."
        elif e.closing:
            when = "남은 지문을 처리하고 있어요."
        cast = " · ".join(n + (" 📷" if v["url"] else "") for n, v in e.cast.items())
        parts = [
            f"## {e.kind} #{e.eid} · {plain(e.title, 74)}",
            f"**{NAMES[e.state]}** · {e.episode}화 · {price(e.model)}",
            when,
            f"<#{e.forum}> · <#{e.news}> · 알림 <@&{e.notify}> · {plain(e.place, 64)}",
            f"**주연** {clip(cast, 250)}\n**유동성** {e.freedom} · **접수(분)** {e.timers} · 최대 {e.cap}곳",
            f"**모집 소개** {clean(e.brief, 220)}",
            f"**장소 사진** {e.picture}",
        ]
        if e.state == "waiting":
            parts.append(f"**저장한 요약** {clean(e.last, 470)}")
        elif e.state == "draft":
            parts.extend(
                [
                    f"**줄거리** {clean(e.plot, 360)}",
                    f"**기타** {clean(e.extra, 160) or '없음'}",
                ]
            )
            parts.append(
                "**배역** "
                + clip(" · ".join(f"{n} — {v['info']}" for n, v in e.cast.items()), 290)
            )
        else:
            for r in e.rooms:
                status = (
                    "마감"
                    if r.done
                    else f"<t:{r.deadline}:T>"
                    if r.deadline
                    else "대기"
                )
                if r.failures:
                    status = "오류 · " + (
                        "재시도 필요" if r.retry == PAUSED else "재시도 대기 중"
                    )
                parts.append(
                    f"{plain(r.place, 45)} · <#{r.forum}> → <#{r.thread}> · {'기존' if r.reused else '신규'} · {status if r.linked else '연결 대기'} · {clip(', '.join(r.leads), 82)}"
                )
        for spec in e.routes.values():
            if not any(
                place_key(r.place) == place_key(spec["place"]) and r.anchor
                for r in e.rooms
            ):
                target = f"<#{spec['thread']}>" if spec["thread"] else spec["mode"]
                parts.append(
                    f"예약 경로 · {plain(spec['place'], 55)} → <#{spec['forum']}> · {target}"
                )
        for task in e.deferred:
            parts.append(
                f"대기 · <#{task['origin']}> → {plain(task['move']['place'], 50)} · {task['error'] or '이동 요청'}"
            )
        for ticket in e.openings.values():
            parts.append(f"생성 확인 · <#{ticket['forum']}> · {ticket['prefix']}")
        if e.no_ping:
            parts.append("모집 공지 · 역할 멘션 생략")
        if e.retry:
            parts.append("**공지 또는 진행 오류** · `/이벤트 재시도`")
        if (
            e.state == "draft"
            and e.picture in PLACES
            and os.getenv("PEXELS_API_KEY")
            and not any(x["tag"] == e.picture for x in self.api.photos.values())
            and now() >= self.art_check.get(e.picture, 0)
        ):
            self.art_check[e.picture] = now() + 3600
            try:
                rows = await self.find_art(e.picture)
                await channel.send(
                    f"**#{e.eid} · {e.picture} 사진 후보** · 인물이 없는 사진만 /이벤트 사진관리에서 먼저 승인해 주세요. 승인 없이 모집하면 사진을 생략해요.",
                    embeds=[photo_embed(x) for x in rows],
                    allowed_mentions=NO_PINGS,
                )
            except (Notice, discord.HTTPException, OSError):
                parts.append(
                    "사진 후보를 불러오지 못했어요. 사진 없이도 승인할 수 있어요."
                )
        text = ""
        for block in parts:
            if len((text + block).encode("utf-16-le")) > 3460:
                await channel.send(text, allowed_mentions=NO_PINGS)
                text = ""
            text += block + "\n"
        text += "\n-# 상세·최신 버튼은 /이벤트 현황 번호 · 설정은 /이벤트 수정 · 주연 사진은 /이벤트 프로필"
        await channel.send(text, view=controls(e), allowed_mentions=NO_PINGS)

    @ac.describe(
        관리역할="기존 이벤트 관리 역할 선택. 추가 역할은 지정한 것만 허용",
        관리역할2="선택할 기존 역할 2",
        관리역할3="선택할 기존 역할 3",
        관리역할4="선택할 기존 역할 4",
        알림역할="멘션이 불가능하면 일반 공지로 대체",
        공지="기존 공지사항 또는 발표 채널",
        포럼="자동으로 장소를 결정하기 어려울 때 사용할 기본 포럼. 카테고리 제한 없음",
        자동미니="자동 기획 후 관리실 승인 대기",
        최소일="기본 3일",
        최대일="기본 7일",
        모델="기본 무료. 유료는 운영자 부담",
        세계관="기본 npc.txt에 추가할 서버 설정 · - 입력 시 삭제",
    )
    async def setup(
        self,
        i: discord.Interaction,
        관리역할: discord.Role,
        알림역할: discord.Role,
        공지: discord.TextChannel,
        포럼: discord.ForumChannel | None = None,
        관리역할2: discord.Role | None = None,
        관리역할3: discord.Role | None = None,
        관리역할4: discord.Role | None = None,
        자동미니: bool | None = None,
        최소일: ac.Range[int, 1, 365] | None = None,
        최대일: ac.Range[int, 1, 365] | None = None,
        모델: Model | None = None,
        세계관: ac.Range[str, 1, 2200] | None = None,
    ):
        cfg, rev = await self.guard(i, configure=True)
        selected = [
            r for r in (관리역할, 관리역할2, 관리역할3, 관리역할4) if r is not None
        ]
        if any(
            r.guild.id != i.guild_id
            or i.guild.get_role(r.id) is None
            or r.is_default()
            or r.managed
            or r.id == 알림역할.id
            for r in selected
        ):
            raise Notice(
                "기존 서버의 일반 관리 역할을 골라 주세요. @everyone, 연동 역할, 알림 역할은 지정할 수 없어요."
            )
        ids = list(dict.fromkeys(r.id for r in selected))
        if not any(r.id in ids for r in i.user.roles):
            raise Notice(
                "관리실 설정이 잠기지 않도록 본인이 이미 가진 관리 역할을 하나 이상 포함해 주세요."
            )
        low = 최소일 or cfg.get("low", 3)
        high = 최대일 or cfg.get("high", 7)
        if low > high or 공지.id == self.api.cfg.staff:
            raise Notice(
                "미니 주기와 공지 채널을 확인해 주세요. 관리실에는 모집 공지를 보낼 수 없어요."
            )
        check_news(i.guild, 공지, 알림역할)
        if 포럼:
            self.api.forum(포럼.id, main=True)
        await i.response.defer(thinking=True, ephemeral=False)
        cfg.update(
            manager=ids[0],
            managers=ids,
            notify=알림역할.id,
            forum=포럼.id if 포럼 else 0,
            news=공지.id,
            low=low,
            high=high,
            model=choose(self.rp, 모델 or cfg.get("model")),
            world=cfg.get("world", "")
            if 세계관 is None
            else ("" if 세계관 == "-" else 세계관),
        )
        if 자동미니 is not None or "next" not in cfg or 최소일 or 최대일:
            enabled = 자동미니 if 자동미니 is not None else bool(cfg.get("next", 1))
            cfg["next"] = shuffle_time(cfg) if enabled else 0
        await self.db.configure(cfg, rev)
        msg = (
            "## 이벤트 설정 저장\n"
            + self.describe(cfg)
            + "\n선택된 관리 역할은 즉시 적용돼요. 다른 기본값은 새 이벤트부터 적용돼요."
        )
        if not can_ping(공지, i.guild, 알림역할):
            msg += "\n⚠️ 공지 채널의 역할 멘션 불가 · 일반 공지로 게시해요. 권한은 변경하지 않아요."
        await self.ok(i, msg)

    def describe(self, cfg):
        timer = (
            f"{cfg['low']}~{cfg['high']}일 · 다음 <t:{cfg['next']}:F>"
            if cfg["next"]
            else "꺼짐"
        )
        staff = " ".join(f"<@&{n}>" for n in cfg.get("managers", [cfg["manager"]]))
        fallback = f"<#{cfg['forum']}>" if cfg.get("forum") else "지정 없음"
        return (
            f"관리 {staff} · 모집 <@&{cfg['notify']}>\n"
            f"서버 전체 포럼 · 기본 {fallback} · 공지 <#{cfg['news']}>\n"
            f"미니 자동 기획 {timer}\n기본 {price(cfg['model'])} · 승인 사진 {len(cfg.get('photos', {}))}개\n"
            f"기본 세계관 + {clean(cfg['world'], 170) or '추가 설정 없음'}"
        )

    @ac.describe(
        포럼="생략하면 서버 포럼의 사용 방식과 권한을 표시",
        방식="학교·협회는 기본 기존 우선, 나머지는 신규 전용",
    )
    async def policy(
        self,
        i: discord.Interaction,
        포럼: discord.ForumChannel | None = None,
        방식: Literal["자동", "기존 우선", "기존 전용", "신규 전용", "제외"]
        | None = None,
    ):
        cfg, rev = await self.guard(i, admin=방식 is not None)
        if 방식 and not 포럼:
            raise Notice("방식을 지정할 포럼을 선택해 주세요.")
        await i.response.defer(thinking=True, ephemeral=False)
        if 포럼:
            location_forum(i.guild, 포럼.id)
        if 방식:
            if 포럼.id == self.api.cfg.forum and 방식 not in (AUTO, OFF, CREATE):
                raise Notice(
                    "캐릭터 검사 포럼은 기본 제외예요. 필요하면 신규 전용으로만 지정할 수 있어요."
                )
            policies = dict(cfg.get("policies", {}))
            if 방식 == AUTO:
                policies.pop(str(포럼.id), None)
            else:
                policies[str(포럼.id)] = 방식
            cfg["policies"] = policies
            await self.db.configure(cfg, rev)
            self.api.policies = policies
        listing = [포럼] if 포럼 else self.api.forums()
        candidates = {f.id for f in self.api.catalog(cfg["notify"]).values()}
        rows = ["## 포럼 사용 방식 · 기존 권한 기준"]
        for f in listing:
            perm = f.permissions_for(i.guild.me)
            status = "자동 후보" if f.id in candidates else "자동 제외"
            missing = [
                name
                for name, value in (
                    ("보기", perm.view_channel),
                    ("기록", perm.read_message_history),
                    ("댓글", perm.send_messages_in_threads),
                    ("신규", perm.send_messages),
                    ("반응", perm.add_reactions),
                    ("웹훅", perm.manage_webhooks),
                )
                if not value
            ]
            rows.append(
                f"<#{f.id}> · {self.api.policy(f)} · {status}"
                + (" · 불가 " + "/".join(missing) if missing else "")
            )
        await self.ok(i, "\n".join(rows[:14]))
        for start in range(14, len(rows), 14):
            await i.channel.send(
                "\n".join(rows[start : start + 14]), allowed_mentions=NO_PINGS
            )

    @ac.describe(
        번호="이벤트 번호",
        장소="대표 장소 또는 이동할 장소 이름. 같은 이벤트 안에서 고유하게 입력",
        포럼="어느 카테고리든 같은 서버의 포럼",
        기존글="사용할 기존 포럼 글 링크 또는 글 ID",
        생성실패확인="생성 결과를 모를 때 해당 표식의 글이 실제로 없는지 확인한 뒤에만 사용",
    )
    async def bind(
        self,
        i: discord.Interaction,
        번호: Number,
        장소: ac.Range[str, 1, 60],
        포럼: discord.ForumChannel,
        기존글: str | None = None,
        방식: Literal["자동", "기존 우선", "기존 전용", "신규 전용"] = "자동",
        생성실패확인: bool = False,
    ):
        await self.guard(i, admin=True)
        await i.response.defer(thinking=True, ephemeral=False)
        k = place_key(장소)
        if not k or (기존글 and 방식 == CREATE):
            raise Notice(
                "장소와 사용 방식을 확인해 주세요. 신규 전용에는 기존 글을 넣을 수 없어요."
            )
        async with self.db.claim(번호) as (e, save):
            if e.state in ("closed", "rejected", "finishing") or e.closing:
                raise Notice("종료 단계에서는 장소를 바꿀 수 없어요.")
            primary = place_key(e.place) == k
            room = next((r for r in e.rooms if place_key(r.place) == k), None)
            if room and room.linked and room.anchor:
                raise Notice(
                    "이미 연결된 장소예요. 기존 대화를 보호하기 위해 다른 장소 이름을 사용해 주세요."
                )
            if k in e.openings and not 생성실패확인:
                raise Notice(
                    f"생성 결과 확인이 필요해요. {e.openings[k]['prefix']} 글이 있으면 재시도, 없으면 생성실패확인을 켜 주세요."
                )
            if k in e.openings:
                ticket = e.openings[k]
                check = self.api.forum(ticket["forum"])
                if await self.api.candidates(
                    check, lambda t: t.name.startswith(ticket["prefix"])
                ):
                    raise Notice(
                        "같은 표식의 글이 이미 있어요. /이벤트 재시도로 복구하세요."
                    )
                del e.openings[k]
            f = self.api.forum(포럼.id, main=primary)
            tid = thread_id(기존글, i.guild_id) if 기존글 else 0
            if f.id == self.api.cfg.forum and (tid or 방식 not in (AUTO, CREATE)):
                raise Notice("캐릭터 검사 포럼의 기존 글에는 연결할 수 없어요.")
            if room and tid == room.thread and room.forum != f.id:
                raise Notice("글이 속한 포럼과 지정한 포럼이 달라요.")
            if tid and any(
                k != other and spec.get("thread") == tid
                for other, spec in e.routes.items()
            ):
                raise Notice("이 글은 이미 다른 장소에 지정됐어요.")
            if tid and (not room or tid != room.thread):
                await self.api.find(e, f, 장소, REUSE, tid)
                owner = await self.db.owner(tid)
                if owner:
                    raise Notice(f"이 글은 이미 이벤트 #{owner}에서 사용 중이에요.")
            if room and not (tid and tid == room.thread):
                e.rooms.remove(room)
                e.receipts.pop(f"{room.thread}:anchor", None)
            if primary:
                e.forum = f.id
            e.routes[k] = {
                "place": 장소,
                "forum": f.id,
                "thread": tid,
                "mode": REUSE if tid else 방식,
            }
            e.retry_routes = bool(e.deferred)
            e.change()
            await save()
            self.track(e)
        await self.ok(
            i,
            f"**#{번호} · {plain(장소, 60)}** → <#{f.id}> · "
            + (f"기존 글 <#{tid}>" if tid else 방식)
            + "\n이름이 일치하는 장소에 적용돼요. 보류 중인 이동은 다시 확인해요.",
        )

    @ac.describe(
        번호="진행 중인 스탠다드",
        출발지="현황에 표시된 장소명",
        목적지="장소지정에 등록한 이름 또는 새 장소",
        주연="이동할 주연 이름을 쉼표로 구분. 생략하면 이동 경로만 열어요",
        안내="목적지에 게시할 짧은 소개",
    )
    async def move(
        self,
        i: discord.Interaction,
        번호: Number,
        출발지: str,
        목적지: ac.Range[str, 1, 60],
        주연: str = "",
        안내: ac.Range[str, 1, 350] = "이동할 수 있는 길이 열렸습니다.",
    ):
        await self.guard(i, admin=True)
        await i.response.defer(thinking=True, ephemeral=False)
        async with self.db.claim(번호) as (e, save):
            origin = next(
                (
                    r
                    for r in e.rooms
                    if place_key(r.place) == place_key(출발지)
                    and r.linked
                    and not r.done
                ),
                None,
            )
            if (
                e.kind != STANDARD
                or e.state != "live"
                or e.closing
                or now() >= e.end
                or not origin
            ):
                raise Notice("진행 중인 스탠다드의 출발 장소를 확인해 주세요.")
            leads = list(dict.fromkeys(n.strip() for n in 주연.split(",") if n.strip()))
            if any(n not in origin.leads for n in leads) or origin.pending:
                raise Notice("출발 장소의 주연과 전송 대기 상태를 확인해 주세요.")
            if not place_key(목적지) or place_key(목적지) == place_key(출발지):
                raise Notice("출발지와 다른 목적지를 지정해 주세요.")
            if len(e.deferred) >= 20 or any(
                x["origin"] == origin.thread
                and place_key(x["move"]["place"]) == place_key(목적지)
                for x in e.deferred
            ):
                raise Notice("대기 중인 이동을 /이벤트 현황에서 확인해 주세요.")
            e.deferred.append(
                {
                    "origin": origin.thread,
                    "move": {
                        "place": 목적지,
                        "intro": 안내,
                        "leads": leads,
                        "picture": backdrop(목적지, AUTO),
                    },
                    "error": "",
                }
            )
            e.retry_routes = True
            e.change()
            await save()
        await self.ok(
            i,
            f"**#{번호}** · {plain(출발지, 60)} → {plain(목적지, 60)} 이동을 요청했어요. 연결 성공 후에 주연이 이동해요.",
        )

    @ac.describe(
        시작="한국 시간 YYYY-MM-DD HH:MM",
        종료="한국 시간 YYYY-MM-DD HH:MM · 다음 날도 가능",
        등장인물="쉼표로 이름 나열 또는 이름|설명|프로필URL 형식을 세미콜론으로 구분. 주연 최대 12명",
        스토리="운영진만 보는 큰 흐름과 결말 조건",
        소개="스포일러 없는 모집 안내",
        접수시간="휴식, 일반, 대형 순 · 예시 3-7,5-9,10-15 또는 5,8,12",
        포럼="서버 포럼 선택 · 생략하면 장소명 접두어 또는 기본 포럼 사용",
        장소수="AI가 동시에 사용할 포스트 수의 상한",
        기타="엑스트라, 복선, 금지 사항 등",
        사진="기본 자동 · 장소명으로 사진 종류 선택. 관리실에서 승인한 사진만 사용",
    )
    @ac.choices(사진=PLACES_MENU)
    async def standard(
        self,
        i: discord.Interaction,
        제목: ac.Range[str, 1, 70],
        소개: ac.Range[str, 1, 350],
        시작: str,
        종료: str,
        장소: ac.Range[str, 1, 60],
        등장인물: ac.Range[str, 1, 3800],
        스토리: ac.Range[str, 1, 3000],
        기타: ac.Range[str, 1, 1800] = "",
        유동성: Freedom = "중",
        모델: Model | None = None,
        포럼: discord.ForumChannel | None = None,
        접수시간: str = DEFAULT_TIMERS,
        장소수: ac.Range[int, 1, 6] = 4,
        사진: str = "자동",
    ):
        cfg, _ = await self.guard(i, admin=True)
        start, end = clock(시작), clock(종료)
        dates(start, end, now())
        ranges(접수시간)
        if not place_key(장소):
            raise Notice("장소 이름에 문자나 숫자를 포함해 주세요.")
        await i.response.defer(thinking=True, ephemeral=False)
        fid = (
            포럼.id
            if 포럼
            else await self.api.primary_forum(장소, cfg.get("forum", 0), cfg["notify"])
        )
        e = new_event(
            cfg,
            STANDARD,
            title=제목,
            brief=소개,
            plot=스토리,
            cast=cast_of(등장인물),
            place=장소,
            model=choose(self.rp, 모델 or cfg["model"]),
            forum=fid,
            extra=기타,
            freedom=유동성,
            timers=접수시간,
            start=start,
            end=end,
            cap=장소수,
            picture=backdrop(장소, 사진),
        )
        self.api.targets(e)
        eid = await self.db.create(e)
        await self.ok(
            i,
            f"스탠다드 **#{eid}** 초안을 저장했어요. 아래 검토판에서 **모집 승인**을 누르면 공개돼요.",
        )

    async def request_mini(self, i: discord.Interaction):
        cfg, _ = await self.guard(i)
        await i.response.defer(thinking=True, ephemeral=False)
        eid = await self.mini(cfg)
        await self.ok(
            i,
            f"미니 이벤트 **#{eid}** 기획을 마쳤어요. 아래에서 수정하거나 승인·거절해 주세요.",
        )

    async def click(self, i, eid, rev, action):
        await self.guard(i)
        e = await self.db.get(eid)
        if e.version != rev or action not in dict(actions(e)):
            raise Notice(
                "이미 처리되었거나 이전 버튼이에요. `/이벤트 현황`에서 최신 버튼을 열어 주세요."
            )
        if e.kind == STANDARD and action in ("accept", "next", "dates"):
            await self.guard(i, admin=True)
        if action in ("edit", "dates"):
            return await i.response.send_modal(Editor(e, action == "dates"))
        await i.response.defer(thinking=True, ephemeral=False)
        async with self.db.claim(eid) as (e, save):
            if e.version != rev or action not in dict(actions(e)):
                raise Notice("이미 처리된 이벤트 버튼이에요.")
            if action in ("accept", "next"):
                choose(self.rp, e.model)
                self.api.targets(e)
                if not e.start and e.kind == MINI:
                    e.start = now()
                    e.end = e.start + e.duration * 60
                elif e.end <= now() or (action == "next" and e.start < now() - 30):
                    raise Notice("지난 일정이에요. 일정 수정 후 승인해 주세요.")
                if action == "accept":
                    e.change("posting")
                else:
                    restart(e)
            elif action == "reject":
                e.change("rejected")
                e.announce = "모집 취소" if e.rooms else ""
            elif action == "finish":
                e.closing = True
                e.closing_reason = "관리실 조기 마감"
                e.cut = now()
                for room in e.rooms:
                    room.deadline = min(room.deadline, e.cut)
                e.change()
            elif action == "close":
                e.change("closed")
                e.announce = "종료"
            elif action == "retry":
                self.unblock(e)
            await save()
            self.track(e)
        label = {
            "accept": "모집 승인",
            "next": "다음 일정 확정",
            "reject": "거절 / 취소",
            "finish": "회차 마감 요청",
            "close": "완결 확정",
            "retry": "재시도 요청",
        }[action]
        await self.ok(i, f"**이벤트 #{eid}** · {label} · <@{i.user.id}>")

    async def status(self, i: discord.Interaction, 번호: Number | None = None):
        cfg, _ = await self.guard(i)
        await i.response.defer(thinking=True, ephemeral=False)
        if not 번호:
            active = await self.db.active()
            text = "## 이벤트 관리실\n" + self.describe(cfg)
            text += "\n\n" + (
                "\n".join(
                    f"**#{e.eid}** {e.kind} · {NAMES[e.state]} · {plain(e.title, 70)}"
                    for e in active[:18]
                )
                or "진행 중인 이벤트가 없어요."
            )
            text += "\n-# 번호를 지정해 /이벤트 현황을 열면 상세 내용과 최신 버튼이 표시돼요."
            await self.ok(i, text)
            for j in range(18, len(active), 15):
                await i.channel.send(
                    "\n".join(
                        f"**#{e.eid}** {NAMES[e.state]} · {plain(e.title, 70)}"
                        for e in active[j : j + 15]
                    ),
                    allowed_mentions=NO_PINGS,
                )
            return
        e = await self.db.get(번호)
        await self.ok(
            i, f"**#{번호} 상세** · 관리실 공유 · 새 일정은 한국 시간 YYYY-MM-DD HH:MM"
        )
        cast = "\n".join(
            f"**{n}** {'[사진 설정됨]' if v['url'] else ''} {v['info']}"
            for n, v in e.cast.items()
        )
        for title, body in (
            ("소개", e.brief),
            ("큰 스토리", e.plot),
            ("기타", e.extra),
            ("추가 세계관", e.world),
            ("주연", cast),
        ):
            while body:
                await i.channel.send(
                    f"**{title}**\n" + clean(body[:880], 1800),
                    allowed_mentions=NO_PINGS,
                )
                body = body[880:]
        await self.show(e, i.channel)

    @ac.describe(
        번호="현황에 나오는 숫자",
        시작="한국 시간 YYYY-MM-DD HH:MM · 진행 중에는 종료만 변경",
        종료="한국 시간 YYYY-MM-DD HH:MM",
        모델="현재 기억·접수 구간 유지. 유료는 운영자 부담",
        접수시간="다음 접수부터 적용 · 3-7,5-9,10-15 등",
        기타="지우려면 - 입력",
        등장인물="주연 전체 명단 교체. 같은 이름의 사진 유지 · 이름|설명|URL 또는 쉼표로 구분",
        장소="대표 장소 이름",
        포럼="아직 발행하지 않은 초안만 가능",
        세계관="해당 이벤트의 추가 세계관 · - 입력 시 해제",
    )
    @ac.choices(사진=PLACES_MENU)
    async def revise(
        self,
        i: discord.Interaction,
        번호: Number,
        제목: ac.Range[str, 1, 70] | None = None,
        소개: ac.Range[str, 1, 350] | None = None,
        시작: str | None = None,
        종료: str | None = None,
        등장인물: ac.Range[str, 1, 3800] | None = None,
        스토리: ac.Range[str, 1, 3000] | None = None,
        기타: ac.Range[str, 1, 1800] | None = None,
        유동성: Freedom | None = None,
        모델: Model | None = None,
        접수시간: str | None = None,
        장소: ac.Range[str, 1, 60] | None = None,
        장소수: ac.Range[int, 1, 6] | None = None,
        포럼: discord.ForumChannel | None = None,
        세계관: ac.Range[str, 1, 2200] | None = None,
        사진: str | None = None,
    ):
        opts = {
            k: v
            for k, v in locals().items()
            if k not in ("self", "i", "번호") and v is not None
        }
        await self.guard(i)
        await i.response.defer(thinking=True, ephemeral=False)
        await self.edit(i, 번호, None, opts)

    async def edit(self, i, eid, rev, opts):
        if not opts:
            raise Notice("변경할 항목을 하나 이상 지정해 주세요.")
        async with self.db.claim(eid) as (e, save):
            if rev is not None and rev != e.version:
                raise Notice(
                    "다른 운영진이 수정했어요. 최신 검토판을 다시 열어 주세요."
                )
            if e.state in ("closed", "rejected", "finishing"):
                raise Notice("종료 또는 요약 중인 이벤트예요.")
            timing = "시작" in opts or "종료" in opts
            if (
                (e.kind == STANDARD and timing)
                or "포럼" in opts
                or ("장소" in opts and not e.rooms and e.kind == STANDARD)
            ):
                await self.guard(i, admin=True)
            if timing:
                if e.closing and e.state == "live":
                    raise Notice("이미 회차 마감 요청이 접수됐어요.")
                if "시작" in opts:
                    if e.state == "live":
                        raise Notice("진행 중에는 종료 시간만 변경할 수 있어요.")
                    e.start = clock(opts["시작"])
                if "종료" in opts:
                    e.end = clock(opts["종료"])
                if not e.start or not e.end:
                    raise Notice("처음 일정을 정할 때 시작·종료를 모두 지정해 주세요.")
                if e.state == "live":
                    if e.end <= now():
                        raise Notice(
                            "새 종료 시각은 현재 이후여야 해요. 지금 끝내려면 회차 마감을 이용해 주세요."
                        )
                else:
                    dates(e.start, e.end, now())
                if e.state == "missed":
                    e.state = "scheduled"
                if e.state in ("scheduled", "live"):
                    e.announce = "일정 변경"
            if "포럼" in opts or "장소" in opts:
                if e.openings or e.state == "posting":
                    raise Notice(
                        "발행 중인 장소 변경은 /이벤트 장소지정을 사용해 주세요."
                    )
                old = place_key(e.place)
                name = field_text(opts.get("장소", e.place), 60).replace("\n", " ")
                new = place_key(name)
                if not new or (
                    new != old
                    and (
                        new in e.routes
                        or any(place_key(r.place) == new for r in e.rooms[1:])
                    )
                ):
                    raise Notice("문자나 숫자가 있는 고유한 장소 이름을 지정해 주세요.")
                if "포럼" in opts:
                    if e.rooms:
                        raise Notice("아직 발행하지 않은 포럼만 바꿀 수 있어요.")
                    e.forum = opts["포럼"].id
                    e.routes.pop(old, None)
                elif new != old and not e.rooms:
                    e.routes.pop(old, None)
                    e.forum = self.api.infer(name, e.forum, e.notify, main=True)
                if e.rooms:
                    e.rooms[0].place = name
                    if old in e.routes:
                        e.routes[new] = dict(e.routes.pop(old), place=name)
                else:
                    self.api.targets(e)
                e.place = name
            if "모델" in opts:
                e.model = choose(self.rp, opts["모델"])
            if "접수시간" in opts:
                ranges(opts["접수시간"])
                e.timers = opts["접수시간"]
            if "장소수" in opts:
                if opts["장소수"] < len(e.rooms) or e.kind == MINI:
                    raise Notice(
                        "현재 포스트 수 이상으로 설정해 주세요. 미니 이벤트는 한 장소에서 진행해요."
                    )
                e.cap = opts["장소수"]
            if "등장인물" in opts:
                apply_cast(e, cast_of(opts["등장인물"], e.cast))
            for label, key, n in (
                ("제목", "title", 70),
                ("소개", "brief", 350),
                ("스토리", "plot", 3000),
            ):
                if label in opts:
                    v = field_text(opts[label], n)
                    setattr(e, key, v.replace("\n", " ") if key == "title" else v)
            if "기타" in opts:
                e.extra = "" if opts["기타"] == "-" else opts["기타"]
            if "세계관" in opts:
                e.world = "" if opts["세계관"] == "-" else opts["세계관"]
            if "사진" in opts:
                if e.rooms:
                    raise Notice("장소 사진은 포스트 발행 전만 설정할 수 있어요.")
                e.picture = backdrop(e.place, opts["사진"])
            if "유동성" in opts:
                e.freedom = opts["유동성"]
            if (
                e.state in ("scheduled", "live")
                and not e.announce
                and set(opts) & {"제목", "소개", "장소"}
            ):
                e.announce = "설정 변경"
            self.unblock(e)
            await save()
        await self.ok(
            i,
            f"**이벤트 #{eid}** 설정을 저장했어요. {', '.join(opts)} · {price(e.model)}\n"
            "이전 지문 요약과 참여 알림 신청은 유지돼요. 승인 전 초안은 계속 관리실에만 보여요.",
        )

    @ac.describe(
        이름="주연 이름",
        사진주소="지속적으로 열리는 HTTPS 이미지 주소. - 입력 시 해제",
        사진파일="직접 올리기 · 공개 이미지 주소와 동시에 지정할 수 없어요",
        설정="이 주연의 말투·능력·목표 등",
        배치="활동 중인 포스트의 장소 이름과 정확히 같게 입력",
    )
    async def profile(
        self,
        i: discord.Interaction,
        번호: Number,
        이름: str,
        사진주소: str | None = None,
        사진파일: discord.Attachment | None = None,
        설정: ac.Range[str, 1, 450] | None = None,
        배치: str | None = None,
    ):
        await self.guard(i)
        name = valid_name(이름)
        if 사진파일:
            if 사진주소 or 사진파일.content_type not in (
                "image/png",
                "image/jpeg",
                "image/webp",
                "image/gif",
            ):
                raise Notice("이미지 파일 하나 또는 사진 주소 하나만 지정해 주세요.")
            사진주소 = 사진파일.url
        if not (사진주소 or 설정 or 배치):
            raise Notice("사진, 설명, 배치 중 하나를 입력해 주세요.")
        await i.response.defer(thinking=True, ephemeral=False)
        async with self.db.claim(번호) as (e, save):
            if e.state in ("closed", "rejected", "finishing") or name not in e.cast:
                raise Notice("진행 전·진행 중인 이벤트의 주연 이름을 확인해 주세요.")
            if 설정:
                e.cast[name]["info"] = (
                    설정.replace("|", " ").replace("\n", " ").replace(";", " ")
                )
            if 배치:
                dest = next(
                    (
                        r
                        for r in e.rooms
                        if r.linked
                        and r.place == 배치
                        and (not r.done or e.state == "waiting")
                    ),
                    None,
                )
                if not dest or any(r.pending for r in e.rooms):
                    raise Notice("전송 중인 지문이 있거나 이동할 수 없는 장소예요.")
                for r in e.rooms:
                    if name in r.leads:
                        r.leads.remove(name)
                dest.leads.append(name)
            if 사진파일:
                if 사진파일.size > i.guild.filesize_limit:
                    raise Notice("서버 첨부 한도보다 작은 사진을 올려 주세요.")
                # 슬래시 명령의 임시 첨부 대신 관리실에 보존된 첨부물을 사용한다.
                record = await i.channel.send(
                    f"**이벤트 #{번호} · {plain(name, 40)}** 프로필 원본 · 사용 중에는 삭제하지 마세요.",
                    file=await 사진파일.to_file(),
                    allowed_mentions=NO_PINGS,
                )
                사진주소 = record.attachments[0].url
            if 사진주소:
                e.cast[name]["url"] = "" if 사진주소 == "-" else image_url(사진주소)
            e.change()
            e.warned_hook = False
            for r in e.rooms:
                r.warned_hook = False
            await save()
        await self.ok(
            i,
            f"**이벤트 #{번호}** · {plain(name, 40)}의 프로필과 배치를 저장했어요."
            + ("\n-# 관리실에 저장한 원본 사진을 유지해 주세요." if 사진파일 else ""),
        )

    async def history(
        self, i: discord.Interaction, 번호: Number, 회차: Number | None = None
    ):
        await self.guard(i)
        await i.response.defer(thinking=True, ephemeral=False)
        row = await self.db.summary(번호, 회차)
        if not row:
            raise Notice("저장된 회차가 없어요.")
        await self.ok(i, f"## 이벤트 #{번호} · {row['episode']}화\n" + row["summary"])
        for r in json.loads(row["notes"]):
            await i.channel.send(
                clip(f"**{plain(r['장소'], 65)}** · {r['요약'] or '기록 없음'}", 1850),
                allowed_mentions=NO_PINGS,
            )

    @staticmethod
    def unblock(e):
        e.retry_routes = bool(e.deferred) and e.state == "live"
        for r in e.rooms:
            r.retry = r.failures = 0
        e.change()

    async def retry(self, i: discord.Interaction, 번호: Number):
        await self.guard(i)
        await i.response.defer(thinking=True, ephemeral=False)
        async with self.db.claim(번호) as (e, save):
            if not (e.retry or e.deferred or any(r.failures for r in e.rooms)):
                raise Notice("재시도할 작업이 없어요.")
            self.unblock(e)
            await save()
        await self.ok(i, f"**이벤트 #{번호}** · 실패한 작업의 재처리를 예약했어요.")

    async def retire(
        self,
        i: discord.Interaction,
        번호: Number,
        장소: str,
        확인: Literal["복구 불가로 마지막 저장 기록까지 마감"],
    ):
        await self.guard(i, admin=True)
        await i.response.defer(thinking=True, ephemeral=False)
        async with self.db.claim(번호) as (e, save):
            r = next((r for r in e.rooms if r.place == 장소 and r.failures), None)
            if e.state != "live" or not r:
                raise Notice("현재 오류가 난 장소만 정리할 수 있어요.")
            r.done = True
            r.pending = {}
            r.retry = r.failures = 0
            e.change()
            await save()
        await self.ok(
            i,
            f"**이벤트 #{번호}** · {plain(장소, 65)}의 미처리 지문을 제외하고 마지막 기록까지 마감했어요.",
        )

    @ac.choices(종류=[ac.Choice(name=x, value=x) for x in PHOTOS])
    async def photos(self, i: discord.Interaction, 종류: str):
        await self.guard(i)
        await i.response.defer(thinking=True, ephemeral=False)
        rows = await self.find_art(종류)
        await i.edit_original_response(
            content="**관리실 검토용** · 인물·캐릭터가 없는 배경이나 효과만 확인 후 /이벤트 사진관리로 승인해 주세요.",
            embeds=[photo_embed(x) for x in rows],
            allowed_mentions=NO_PINGS,
        )

    async def find_art(self, tag):
        rows = await search_photos(self.rp.service.ai.session, tag)
        if not rows:
            raise Notice("조건에 맞는 사진이 없어요. 다른 종류를 골라 주세요.")
        for row in rows:
            self.candidates[str(row["id"])] = row
        self.candidates = dict(list(self.candidates.items())[-100:])
        return rows

    @ac.describe(사진번호="사진검색의 숫자. 목록을 고르면 생략 가능")
    async def photo_manage(
        self,
        i: discord.Interaction,
        처리: Literal["인물 없는 사진 승인", "승인 취소", "목록"],
        사진번호: Number | None = None,
    ):
        cfg, rev = await self.guard(i)
        await i.response.defer(thinking=True, ephemeral=False)
        photos = cfg.setdefault("photos", {})
        key = str(사진번호)
        if 처리 == "목록":
            return await self.ok(
                i,
                "**승인 사진**\n"
                + ("\n".join(f"{x['tag']} · {k}" for k, x in photos.items()) or "없음"),
            )
        if 처리 == "승인 취소":
            if not photos.pop(key, None):
                raise Notice("등록되지 않은 사진이에요.")
        else:
            if key not in self.candidates:
                raise Notice(
                    "최근 검색한 사진 번호를 입력해 주세요. 재시작했다면 다시 검색해 주세요."
                )
            photos[key] = self.candidates[key]
        await self.db.configure(cfg, rev)
        self.api.photos = photos
        await self.ok(i, f"**{처리}** · 사진 {key} · 승인된 사진 {len(photos)}개")
