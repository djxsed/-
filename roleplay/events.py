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
    check_posting,
    location_forum,
    photo_embed,
    schedule,
    search_photos,
)
from .event_engine import PAUSED, Engine, new_event, problem, restart, shuffle_time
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
    if e.retry or any(r.failures for r in e.rooms):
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
        dest = next((r for r in e.rooms if not r.done), e.rooms[0])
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
                "서버 관리자 · 관리 역할, 알림 역할, 카테고리, 포럼, 공지 채널 설정",
                self.setup,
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
            role = i.guild.get_role(cfg["manager"])
            if not (configure and role is None) and (
                not role or role not in i.user.roles
            ):
                raise Notice("이벤트 관리 역할이 있어야 조작할 수 있어요.")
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
                    f"<#{r.thread}> · {status} · {clip(', '.join(r.leads), 82)}"
                )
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
        text = clip("\n".join(parts), 1740)
        text += "\n-# 상세·최신 버튼은 /이벤트 현황 번호 · 설정은 /이벤트 수정 · 주연 사진은 /이벤트 프로필"
        await channel.send(text, view=controls(e), allowed_mentions=NO_PINGS)

    @ac.describe(
        관리역할="본인이 가진 전용 역할. 기존 지정 역할이 있는 관리자가 재설정할 수 있어요",
        알림역할="모집 때 한 번 멘션. @everyone 불가",
        포럼="카테고리 안의 기본 포럼. 캐신 포럼은 제외",
        자동미니="기본 켜짐 · 거절·승인 전에는 관리실에서만 표시",
        최소일="기본 3일",
        최대일="기본 7일",
        모델="기본 무료. 유료는 운영자 부담",
        세계관="기본 npc.txt에 추가할 서버 설정 · - 입력 시 추가 내용 삭제",
    )
    async def setup(
        self,
        i: discord.Interaction,
        관리역할: discord.Role,
        알림역할: discord.Role,
        카테고리: discord.CategoryChannel,
        포럼: discord.ForumChannel,
        공지: discord.TextChannel,
        자동미니: bool = True,
        최소일: ac.Range[int, 1, 365] = 3,
        최대일: ac.Range[int, 1, 365] = 7,
        모델: Model | None = None,
        세계관: ac.Range[str, 1, 2200] | None = None,
    ):
        cfg, rev = await self.guard(i, configure=True)
        if (
            관리역할.is_default()
            or 관리역할 not in i.user.roles
            or 관리역할 == 알림역할
        ):
            raise Notice(
                "본인에게도 부여된 이벤트 관리 전용 역할을 선택해 주세요. 알림 역할과 구분해 주세요."
            )
        if (
            최소일 > 최대일
            or 포럼.id == self.api.cfg.forum
            or 공지.id == self.api.cfg.staff
        ):
            raise Notice(
                "주기 범위, 캐신과 다른 포럼, 관리실과 다른 공지 채널을 확인해 주세요."
            )
        location_forum(i.guild, 포럼.id, 카테고리.id)
        perms = check_posting(i.guild, 포럼, 공지, 알림역할)
        check_posting(i.guild, 포럼, 공지, 알림역할, True)
        await i.response.defer(thinking=True, ephemeral=False)
        cfg.update(
            manager=관리역할.id,
            notify=알림역할.id,
            category=카테고리.id,
            forum=포럼.id,
            news=공지.id,
            low=최소일,
            high=최대일,
            model=choose(self.rp, 모델 or cfg.get("model")),
            world=cfg.get("world", "")
            if 세계관 is None
            else ("" if 세계관 == "-" else 세계관),
        )
        cfg["next"] = shuffle_time(cfg) if 자동미니 else 0
        await self.db.configure(cfg, rev)
        await self.ok(
            i,
            "## 이벤트 설정 저장\n"
            + self.describe(cfg)
            + "\n기본값은 새 이벤트부터 적용돼요. 관리 역할 변경은 즉시 적용돼요."
            + (
                ""
                if perms.manage_webhooks
                else "\n⚠️ 포럼에 웹훅 관리 권한이 없어 주연은 봇 이름으로 표시돼요."
            ),
        )

    def describe(self, cfg):
        timer = (
            f"{cfg['low']}~{cfg['high']}일 · 다음 <t:{cfg['next']}:F>"
            if cfg["next"]
            else "꺼짐"
        )
        return (
            f"관리 <@&{cfg['manager']}> · 모집 <@&{cfg['notify']}>\n"
            f"카테고리 <#{cfg['category']}> · 포럼 <#{cfg['forum']}> · 공지 <#{cfg['news']}>\n"
            f"미니 자동 기획 {timer}\n기본 {price(cfg['model'])} · 승인 사진 {len(cfg.get('photos', {}))}개\n"
            f"기본 세계관 + {clean(cfg['world'], 170) or '추가 설정 없음'}"
        )

    @ac.describe(
        시작="한국 시간 YYYY-MM-DD HH:MM",
        종료="한국 시간 YYYY-MM-DD HH:MM · 다음 날도 가능",
        등장인물="쉼표로 이름 나열 또는 이름|설명|프로필URL 형식을 세미콜론으로 구분. 주연 최대 12명",
        스토리="운영진만 보는 큰 흐름과 결말 조건",
        소개="스포일러 없는 모집 안내",
        접수시간="휴식, 일반, 대형 순 · 예시 3-7,5-9,10-15 또는 5,8,12",
        포럼="지정 카테고리 안에서 선택 · 생략 시 기본 포럼",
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
        if 포럼 and 포럼.id == self.api.cfg.forum:
            raise Notice("캐릭터 검사 포럼은 사용할 수 없어요.")
        e = new_event(
            cfg,
            STANDARD,
            title=제목,
            brief=소개,
            plot=스토리,
            cast=cast_of(등장인물),
            place=장소,
            model=choose(self.rp, 모델 or cfg["model"]),
            forum=포럼.id if 포럼 else None,
            extra=기타,
            freedom=유동성,
            timers=접수시간,
            start=start,
            end=end,
            cap=장소수,
            picture=backdrop(장소, 사진),
        )
        self.api.targets(e)
        await i.response.defer(thinking=True, ephemeral=False)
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
            if e.kind == STANDARD and (timing or "포럼" in opts):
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
            if "포럼" in opts:
                if e.rooms or opts["포럼"].id == self.api.cfg.forum:
                    raise Notice("발행 전의 이벤트만 일반 포럼으로 바꿀 수 있어요.")
                e.forum = opts["포럼"].id
                self.api.targets(e)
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
            if "장소" in opts:
                e.place = field_text(opts["장소"], 60).replace("\n", " ")
                if e.rooms:
                    if any(r.place == e.place for r in e.rooms[1:]):
                        raise Notice("이미 사용한 장소 이름이에요.")
                    e.rooms[0].place = e.place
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
                        if r.place == 배치 and (not r.done or e.state == "waiting")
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
        for r in e.rooms:
            r.retry = r.failures = 0
        e.change()

    async def retry(self, i: discord.Interaction, 번호: Number):
        await self.guard(i)
        await i.response.defer(thinking=True, ephemeral=False)
        async with self.db.claim(번호) as (e, save):
            if not (e.retry or any(r.failures for r in e.rooms)):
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
