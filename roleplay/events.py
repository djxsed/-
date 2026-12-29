"""관리실 전용 /이벤트와 재시작 후에도 동작하는 공개 제어판."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import secrets
from typing import Literal

import discord
from discord import app_commands as ac

from ai import Notice, digest
from operations.access import in_management
from operations.visibility import sensitive_options
from operations.audience import Audience, readable
from service import NO_PINGS, plain, review_roles

from . import event_acting, event_ai, event_continuity, event_format, event_scene
from .artwork import picture_option
from .event_ai import (
    DEFAULT_TIMERS,
    FREEDOM,
    PHOTOS,
    PLACES,
    cast_of,
    choose,
    clean,
    clip,
    clock,
    current_model,
    dates,
    field_text,
    fixed_model,
    image_url,
    pages,
    ranges,
    valid_name,
)
from .event_discord import (
    MINI,
    STANDARD,
    can_ping,
    check_news,
    check_record_channel,
    link,
    photo_embed,
    roster_text,
    schedule,
)
from .event_editor import open_text
from .event_engine import (
    PAUSED,
    Engine,
    new_event,
    notification_role,
    problem,
    restart,
    shuffle_time,
)
from .event_post_edit import EditButton, fetch_target, parse_link
from .event_recovery import (
    queue_relocation,
    release_deleted_source,
    resume_clock,
    stopped,
)
from .event_routes import (
    AUTO,
    CREATE,
    OFF,
    PREFER,
    REUSE,
    auto_forum_name,
    location_forum,
    thread_id,
)
from .event_routes import key as place_key
from .event_store import now
from .event_timing import line_limit, mode_name, retime
from .event_writing import (
    FIELDS,
    Part,
    file_cast,
    file_forum,
    file_number,
    file_place,
    manuscript,
    missing,
    read_text,
    show_writer,
    size,
    text_parts,
    writable,
)
from .providers import FREE_MODEL, FREE_MODELS
from .rates import MODELS

SCENE_REV = "RP-R13"
log = logging.getLogger("academy")

Model = Literal["무료", "하위", "중위", "상위", "최상위"]
TurnMode = Literal["시간", "지문", "혼합"]
Freedom = Literal["하", "중", "상", "최상"]
Number = ac.Range[int, 1, 2147483647]
EVENT_MODELS = [
    ac.Choice(name="무료 · 자동 전환", value="무료"),
    *(ac.Choice(name=mid, value=mid) for mid in FREE_MODELS),
    *(
        ac.Choice(name=label + " · 운영자 비용 발생", value=mid)
        for mid, label in MODELS.items()
    ),
    ac.Choice(name="서버 기본 설정으로 복귀", value="서버 기본"),
]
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
    if mid in FREE_MODELS:
        return f"무료 고정 · {mid}"
    return (
        "무료 모델"
        if mid == FREE_MODEL
        else MODELS.get(mid, "미등록") + " · 운영자 API 비용 발생"
    )


def actions(e):
    items = []
    if e.suspended_at:
        return [
            ("edit", "내용 수정"),
            ("fields", "항목 편집"),
            *((k, val[0]) for k, val in SETTINGS.items()),
            ("dates", "종료 시각"),
            ("detail", "상세 보기"),
        ]
    if e.state == "draft":
        if not e.composing and not missing(e):
            items.append(("accept", "모집 승인" if e.kind == STANDARD else "미니 승인"))
        if e.kind == STANDARD:
            items.append(("write", "항목별 작성"))
        items.append(("reject", "거절"))
    elif e.state == "waiting":
        items.extend([("next", f"{e.episode + 1}화 일정 확정"), ("close", "완결 확정")])
    elif e.state in ("scheduled", "posting", "missed"):
        items.append(("reject", "모집 취소"))
    elif e.state == "live" and not e.closing:
        items.append(("finish", "지금 회차 마감"))
    if e.state in ("draft", "scheduled", "missed", "live", "waiting") and not e.closing:
        items.extend([("edit", "내용 수정"), ("fields", "항목 편집")])
        items.extend((k, title) for k, (title, _) in SETTINGS.items())
    if e.state in ("missed", "draft", "waiting", "scheduled"):
        items.append(("dates", "일정 수정"))
    if e.retry or e.deferred or any(r.failures for r in e.rooms):
        items.append(("retry", "재시도"))
    if e.state == "live":
        if not e.closing:
            items.append(("dates", "종료 시각"))
        items.append(("detail", "상세 보기"))
    return items


class UpdatedPanel(Notice):
    """이미 실행한 상태 전환은 반복하지 않고 현시점의 버튼을 바로 건넨다."""

    def __init__(
        self, e, message="이벤트 상태가 바뀌었어요. 아래에서 다시 선택해 주세요."
    ):
        super().__init__(message)
        self.event = e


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
    if isinstance(exc, discord.HTTPException) and exc.code in (40060, 10062):
        return
    try:
        if isinstance(exc, UpdatedPanel):
            e = exc.event
            body = (
                f"**#{e.eid} · {plain(e.title, 65)} · {e.episode}화**\n{problem(exc)}"
            )
            options = {
                "content": body,
                "view": controls(e),
                "allowed_mentions": NO_PINGS,
            }
            if i.response.is_done():
                await i.edit_original_response(**options)
            else:
                await i.response.send_message(ephemeral=True, **options)
            return
        if i.response.is_done():
            await i.edit_original_response(
                content=problem(exc), allowed_mentions=NO_PINGS
            )
        else:
            await i.response.send_message(
                problem(exc), ephemeral=True, allowed_mentions=NO_PINGS
            )
    except discord.InteractionResponded:
        return
    except discord.HTTPException as err:
        if err.code not in (40060, 10062):
            raise


def controls(e):
    view = discord.ui.View(timeout=None)
    for action, label in actions(e):
        style = discord.ButtonStyle.secondary
        if action in ("next", "accept"):
            style = discord.ButtonStyle.success
        if action in ("close", "reject", "finish"):
            style = discord.ButtonStyle.danger
        if action in ("timing", "style"):
            style = discord.ButtonStyle.primary
        btn = discord.ui.Button(
            row=(
                3
                if action in ("venue", "delivery")
                else 0
                if action in ("edit", "fields", "timing", "style", "layout")
                else 1
                if action in ("dates", "entry", "detail", "retry", "write")
                else 2
            ),
            label=label,
            style=style,
            custom_id=f"academy-event:{e.eid}:{e.version}:{action}",
        )
        view.add_item(Control(btn, e.eid, e.version, action))
    return view if view.children else None


SETTINGS = {
    "venue": (
        "장소·모델",
        [
            ("장소", "place", "장소명 · 포럼 동시 변경 시 이동"),
            ("포럼", "forum", "대표 포럼 ID 또는 채널 멘션"),
            ("사진", "picture", "모집 배경 · 자동 / 없음 / 장소 종류"),
            ("모델", "model", "서버 기본 / 무료 / 모델 ID 또는 등급"),
        ],
    ),
    "delivery": (
        "모집·알림",
        [
            ("모집채널", "news", "모집 채널 ID · 게시 전에만 변경"),
            ("알림역할", "notify", "알림 역할 ID · 기존 공지에 재멘션 안 함"),
            ("진행분", "duration", "일정 미지정 시 승인 후 진행 시간(분)"),
        ],
    ),
    "timing": (
        "진행 설정",
        [
            ("유동성", "freedom", "유동성 · 하 / 중 / 상 / 최상"),
            ("접수시간", "timers", "접수 · 예시 30초 또는 3-7,5-9,10-15분"),
            ("장소수", "cap", "최대 장소 수 · 0은 무제한"),
            ("턴방식", "turn_mode", "턴방식 · 시간 / 지문 / 혼합"),
            ("묶음수", "batch_size", "혼합 · 이 수만큼 댓글이 모이면 먼저 진행"),
        ],
    ),
    "style": (
        "지문 설정",
        [
            ("대사줄", "speech_lines", "메시지당 대사 줄 · 0은 자동"),
            ("행동줄", "action_lines", "메시지당 행동 줄 · 0은 자동"),
            ("지문분량", "writing", "문체와 분량 · 비우면 유지, -로 초기화"),
            (
                "지문사진",
                "scene_art",
                "지문 사진 · 자동 / Pillow / 혼합 / 허가 / 없음 / 번호",
            ),
            ("선작성", "prewrite", "30초 전 선작성 · 켜기 / 끄기 (재작성 비용 주의)"),
        ],
    ),
    "layout": (
        "표현 양식",
        [
            (
                "지문양식",
                "style_mode",
                "지문양식 · 기본 / 자동 / 직접 (지문 설정에 작성)",
            ),
            ("들여쓰기", "indent", "들여쓰기 · 0 끄기, 1 기본, 최대 8"),
            (
                "출력토큰",
                "output_tokens",
                "출력 토큰 · 0 기본 / 최대 / 숫자 (관리자·비용 주의)",
            ),
        ],
    ),
    "entry": (
        "참가 설정",
        [
            ("모집인원", "capacity", "모집 정원 · 0은 무제한"),
            ("참가조건", "conditions", "참가 조건"),
            ("진행방식", "method", "진행 방식 안내"),
            ("보상", "reward", "보상 안내"),
        ],
    ),
}


def layout_mode(value):
    if value not in ("기본", "자동", "직접"):
        raise Notice("지문양식은 기본, 자동, 직접 중에서 선택하세요.")
    return value


def indent_size(value):
    n = line_limit(value)
    if n > 8:
        raise Notice("들여쓰기는 0~8칸으로 지정해 주세요.")
    return n


def switch(value):
    if isinstance(value, bool):
        return value
    if value in ("켜기", "예", "1", "ON"):
        return True
    if value in ("끄기", "아니오", "0", "OFF"):
        return False
    raise Notice("선작성은 켜기 또는 끄기로 입력해 주세요.")


def edit_snapshot(e):
    # 다른 설정이 바뀌어도 입력한 항목의 원래 값이 같으면 반영한다.
    columns = {
        "제목": "title",
        "소개": "brief",
        "등장인물": "cast",
        "인물설정": "cast",
        "세계관": "world",
        "스토리": "plot",
        "기타": "extra",
        "시작": "start",
        "종료": "end",
    }
    columns.update(
        {key: attr for _, fields in SETTINGS.values() for key, attr, _ in fields}
    )
    return {
        key: digest(json.dumps(getattr(e, attr), ensure_ascii=False, sort_keys=True))
        for key, attr in columns.items()
    }


def live_panel(e, model):
    state = (
        "일시정지"
        if e.suspended_at
        else "마감 중"
        if e.closing
        else "재개 대기"
        if stopped(e)
        else "진행 중"
    )
    batch = f" {e.batch_size}개" if e.turn_mode == "혼합" else ""
    rooms = [r for r in e.rooms if not r.done]
    rows = [
        f"## #{e.eid} · {plain(e.title, 72)} · {e.episode}화",
        f"**{state}** · <t:{e.end}:T> 종료 · {model}",
        f"**진행**  {e.turn_mode}제{batch} · {clip(e.timers, 85)} (기본 분) · 유동성 {e.freedom}",
        f"**지문**  대사 {e.speech_lines or '자동'} / 행동 {e.action_lines or '자동'} 줄 · {e.style_mode} 양식 · 사진 {e.scene_art}"
        + (" · 30초 전 선작성" if e.prewrite and e.turn_mode != "지문" else ""),
        f"**장소**  {len(rooms)} / {e.cap or '제한 없음'} · 신청 {len(e.participants)}명",
    ]
    for r in sorted(rooms, key=lambda x: not x.failures)[:5]:
        if r.failures:
            when = "재개 필요" if r.retry == PAUSED else "재시도 대기"
        elif not r.linked:
            when = "연결 중"
        elif r.pending:
            when = "전송 중"
        elif e.suspended_at:
            when = "접수 유지"
        elif not r.after:
            when = "첫 장면 준비"
        elif e.turn_mode == "지문" or r.instant:
            when = "댓글 대기"
        else:
            when = f"<t:{r.deadline}:T> 마감"
        rows.append(f"• <#{r.thread}> · {plain(r.place, 48)} · {when}")
    if len(rooms) > 5:
        rows.append(f"외 {len(rooms) - 5}곳 · 상세 보기에서 확인")
    if e.deferred or e.openings or e.relocation:
        rows.append("**장소 이동 확인** · 상세 보기에서 대기 사유를 확인하세요.")
    if stopped(e):
        rows.append(f"이어가기 · `/이벤트 재개 번호:{e.eid}`")
    rows.append(f"-# 이벤트 패치 {SCENE_REV}")
    return "\n".join(rows)


class SettingsEditor(discord.ui.Modal):
    def __init__(self, e, action):
        title, self.fields = SETTINGS[action]
        super().__init__(title=f"#{e.eid} · {title}", timeout=900)
        self.eid, self.rev = e.eid, e.version
        self.baseline = edit_snapshot(e)
        self.keep = set()
        for key, attr, label in self.fields:
            value = getattr(e, attr)
            if key == "모델" and not e.model_locked:
                value = "서버 기본"
            if key == "출력토큰" and value == -1:
                value = "최대"
            if isinstance(value, bool):
                value = "켜기" if value else "끄기"
            value = str(value)
            if len(value.encode("utf-16-le")) > 8000:
                self.keep.add(key)
                value = None
            self.add_item(
                discord.ui.TextInput(
                    label=label,
                    default=value,
                    max_length=4000,
                    style=discord.TextStyle.paragraph
                    if key in ("지문분량", "진행방식", "참가조건", "보상")
                    else discord.TextStyle.short,
                    required=key not in self.keep
                    and key not in ("지문분량", "진행방식", "참가조건", "보상"),
                    placeholder="기존 설정 유지 · 항목 편집에서 원문 수정"
                    if key in self.keep
                    else None,
                )
            )

    async def on_submit(self, i):
        engine = i.client.events
        await i.response.defer(thinking=True, ephemeral=sensitive_options(i))
        await engine.guard(i)
        changes = {}
        for (key, _, _), box in zip(self.fields, self.children):
            value = box.value.strip()
            if value == (box.default or "").strip() or (
                not value and (key in self.keep or key == "지문분량")
            ):
                continue
            if key in ("포럼", "모집채널", "알림역할"):
                val = value.strip("<#@&!>")
                if not val.isdecimal() or len(val) > 20:
                    raise Notice("채널 또는 역할 ID를 숫자로 넣어 주세요.")
                value = int(val)
                if key == "포럼":
                    value = i.guild.get_channel(value)
                    if not isinstance(value, discord.ForumChannel):
                        raise Notice("이 서버의 포럼을 지정해 주세요.")
            elif key == "진행분":
                value = line_limit(value)
                if not 1 <= value <= 10080:
                    raise Notice("진행 시간은 1분에서 7일 사이로 지정해 주세요.")
            elif key == "사진" and value not in ("자동", "없음", *PLACES):
                raise Notice(
                    "모집 배경은 자동, 없음 또는 "
                    + ", ".join(PLACES)
                    + " 중에서 선택해 주세요."
                )
            elif key == "출력토큰" and value in ("최대", "모델최대"):
                value = -1
            elif key in (
                "대사줄",
                "행동줄",
                "장소수",
                "모집인원",
                "묶음수",
                "들여쓰기",
                "출력토큰",
            ):
                value = line_limit(value)
            changes[key] = value
        if not changes:
            return await engine.ok(
                i, "기존 설정을 유지했어요.", panel=await engine.db.get(self.eid)
            )
        await engine.edit(i, self.eid, self.rev, changes, baseline=self.baseline)

    async def on_error(self, i, error):
        await fail(i, error)


class Editor(discord.ui.Modal):
    def __init__(self, e, dater):
        super().__init__(
            title=f"이벤트 {e.eid} · " + ("한국 시간" if dater else "내용 수정"),
            timeout=600,
        )
        self.eid, self.rev, self.dater = e.eid, e.version, dater
        self.baseline = edit_snapshot(e)
        self.keep = set()
        if dater:
            from datetime import datetime

            from .event_ai import KST

            self.date_keys = ["종료"] if e.state == "live" else ["시작", "종료"]
            for label in self.date_keys:
                t = e.start if label == "시작" else e.end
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
            for label, value in [
                ("제목", e.title),
                ("모집용 소개", e.brief),
                ("주연 한 줄에 한 명 · 이름|설명", actors),
                ("큰 스토리", e.plot),
                ("기타 설정", e.extra),
            ]:
                keep = len(value.encode("utf-16-le")) > 8000 or (
                    label.startswith("주연")
                    and any(
                        any(c in entry["info"] for c in "\n;；|")
                        for entry in e.cast.values()
                    )
                )
                if keep:
                    self.keep.add(len(self.children))
                self.add_item(
                    discord.ui.TextInput(
                        label=label + (" · 비우면 유지" if keep else ""),
                        default=None if keep else value,
                        placeholder=f"기존 {len(value):,}자 보존 · 항목 편집에서 원문 수정"
                        if keep
                        else None,
                        max_length=4000,
                        required=not keep and label != "기타 설정" and not e.composing,
                        style=discord.TextStyle.paragraph
                        if label != "제목"
                        else discord.TextStyle.short,
                    )
                )

    async def on_submit(self, i):
        engine = i.client.events
        await i.response.defer(thinking=True, ephemeral=sensitive_options(i))
        await engine.guard(i)
        keys = (
            self.date_keys
            if self.dater
            else ["제목", "소개", "등장인물", "스토리", "기타"]
        )
        changes = {
            key: control.value
            for idx, (key, control) in enumerate(zip(keys, self.children))
            if (idx not in self.keep or control.value.strip())
            and (self.dater or control.value != (control.default or ""))
        }
        if not changes:
            return await engine.ok(
                i,
                "변경할 내용이 없어 기존 원고를 유지했어요.",
                panel=await engine.db.get(self.eid),
            )
        await engine.edit(i, self.eid, self.rev, changes, baseline=self.baseline)

    async def on_error(self, i, error):
        await fail(i, error)


def refresh_drafts(e):
    """기존 접수 경계와 전송 기록은 건드리지 않고, 발송 전인 원고만 폐기한다."""
    drafts = pending = 0
    for room in e.rooms:
        drafts += bool(room.preview.get("result"))
        room.preview = {}
        room.cue = {}
        job = room.pending
        if job.get("messages"):
            if job.get("index") == 0 and not any(
                job.get(key) for key in ("sending", "receipts", "opened", "deadline")
            ):
                room.pending = {}
                drafts += 1
                if room.after and e.turn_mode != "시간":
                    room.check_at = 0
            else:
                pending += 1
    return drafts, pending


def apply_cast(e, new):
    if e.cast.keys() != new.keys() and any(r.pending for r in e.rooms):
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
        outdated = [
            m.__name__
            for m in (
                event_ai,
                event_scene,
                event_format,
                event_acting,
                event_continuity,
            )
            if getattr(m, "SCENE_REV", None) != SCENE_REV
        ]
        if outdated:
            log.warning(
                "이벤트 패치 파일 불일치 · %s · %s", SCENE_REV, ", ".join(outdated)
            )
        else:
            log.info("이벤트 지문 모듈 로드 완료 · 호환 버전 %s · %s", SCENE_REV, event_ai.__file__)
        self.candidates = {}
        self.art_check = {}
        self.auto_photos = False
        group = ac.Group(
            name="이벤트", description="관리실에서 미니·스탠다드 이벤트 운영"
        )
        for name, desc, callback in (
            (
                "도움말",
                "처음이라면 여기서 시작하세요 · 준비부터 모집, 마감, 기록 삭제까지",
                self.help,
            ),
            (
                "장문",
                "관리자 · 번호만 고르면 단계별 작성 재개 · 내용 또는 txt 파일로 이어쓰기와 교체",
                self.long_settings,
            ),
            ("찾기", "제목·주연·상태로 이벤트 번호 검색 · 완결과 취소 포함", self.find),
            (
                "삭제",
                "관리자 · 요약을 먼저 남기고 이벤트를 휴지통으로 이동",
                self.delete,
            ),
            (
                "설정",
                "서버 관리자 · 관리 역할, 미니와 스탠다드의 모집 알림 역할, 공지 채널, 기본 포럼 설정",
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
                "원고",
                "관리자 · 제목과 완성된 TXT 파일로 스탠다드 검토판을 바로 만들어요",
                self.file_event,
            ),
            (
                "스탠다드",
                "관리자 · 제목부터 저장하고 질문에 답하며 작성해요. 완성 TXT는 /이벤트 원고",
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
            (
                "수정",
                "번호만 선택하면 편집창 · 옵션을 지정하면 해당 설정만 바로 저장",
                self.revise,
            ),
            (
                "업데이트",
                "기존 이벤트에 현재 버전 적용 · 접수·기억·진행 상태를 유지하고 이전 선작성 갱신",
                self.update_event,
            ),
            (
                "지문수정",
                "관리자 · 메시지 링크로 주연 지문과 다음 턴의 기억을 함께 수정해요",
                self.edit_post,
            ),
            ("프로필", "주연의 프로필 사진·설정·배치 장소를 바꿔요", self.profile),
            ("요약", "종료된 회차의 전체·장소별 기록을 표시해요", self.history),
            (
                "일시정지",
                "관리자 · 진행 중인 회차의 지문과 남은 시간을 보존하고 일시정지해요",
                self.pause,
            ),
            (
                "재개",
                "관리자 · 기존 회차와 신청자를 유지하고 장소·모델·남은 시간을 조정해 재개해요",
                self.resume,
            ),
            (
                "모델변경",
                "관리자 · 이 이벤트의 모델만 변경해요. 일시정지나 미전송 상태는 유지돼요",
                self.change_model,
            ),
            ("재시도", "오류가 난 장소 또는 공지를 다시 처리해요", self.retry),
            (
                "장소마감",
                "삭제되거나 복구할 수 없는 장소를 운영진 판단으로 접수 종료해요",
                self.retire,
            ),
            (
                "사진검색",
                "인증된 Openverse 검색 또는 직접 등록 · 승인하면 먼저 사용해요",
                self.photos,
            ),
            (
                "사진관리",
                "후보 승인 또는 승인 취소 · /이미지 설정에서 공개 범위 선택",
                self.photo_manage,
            ),
        ):
            cmd = group.command(name=name, description=desc)(callback)
            if cmd.get_parameter("지문사진"):
                cmd.autocomplete("지문사진")(self.picture_numbers)
            if cmd.get_parameter("번호"):
                cmd.autocomplete("번호")(self.event_numbers)
        bot.tree.add_command(group, guild=bot.server)
        from .recruitment import Signup

        bot.add_dynamic_items(Control, Signup)
        for name, desc, handler in (
            (
                "역극조회",
                "역극 번호·캐릭터명으로 회차와 명단 찾기 · 생략하면 최근 기록",
                self.lookup,
            ),
            (
                "기록설정",
                "관리실 · 회차와 일반 역극이 끝나면 요약을 올릴 텍스트 채널 설정",
                self.records,
            ),
            (
                "기록재시도",
                "관리실 · 권한을 고친 뒤 미전송 요약만 다시 게시",
                self.retry_record,
            ),
            (
                "검사역할",
                "관리실 · 캐릭터 검사 통과 시 원글 작성자에게 부여할 역할 3개 확인·지정",
                self.review_roles,
            ),
        ):
            bot.tree.command(name=name, description=desc, guild=bot.server)(handler)

    async def picture_numbers(self, i: discord.Interaction, current: str):
        try:
            async with asyncio.timeout(2):
                await self.guard(i)
                options = [
                    (v, v) for v in ("자동", "Pillow", "혼합", "허가", "없음", *PHOTOS)
                ]
                options.extend(
                    (f"{p['tag']} · #{k}", k)
                    for k, p in reversed(list(self.api.photos.items()))
                )
                return [
                    ac.Choice(name=label, value=val)
                    for label, val in options
                    if current.casefold() in label.casefold()
                ][:25]
        except (Notice, TimeoutError, OSError):
            return []

    async def event_numbers(self, i: discord.Interaction, current):
        # 자동완성으로도 관리실 밖에 초안 제목을 노출하지 않는다.
        try:
            async with asyncio.timeout(2):
                deleting = i.command.name == "삭제"
                await self.guard(i, admin=deleting or i.command.name == "지문수정")
                rows = await self.db.choices(str(current or ""), deleting)
                return [
                    ac.Choice(
                        name=clip(
                            f"#{r['eid']} · {NAMES[r['state']]} · {plain(r['title'], 65)}",
                            98,
                        ),
                        value=r["eid"],
                    )
                    for r in rows
                ]
        except (Notice, TimeoutError, OSError):
            return []

    async def guard(self, i, *, configure=False, admin=False):
        if not in_management(i, self.api.cfg):
            raise Notice("관리실 또는 관리 카테고리에서 사용할 수 있어요.")
        if not self.db:
            raise Notice(
                "이벤트 DB가 연결되지 않았어요. DATABASE_URL과 기존 Supabase 연결을 확인해 주세요."
            )
        self.api.staff()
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
        self.api.photos = cfg.get("photos", {})
        self.auto_photos = cfg.get("auto_photos", False)
        return cfg, rev

    @ac.describe(
        메시지링크="주연 지문 우클릭 → 메시지 링크 복사",
        번호="생략하면 연결된 이벤트를 자동 선택해요",
    )
    async def edit_post(
        self, i: discord.Interaction, 메시지링크: str, 번호: Number | None = None
    ):
        await i.response.defer(thinking=True, ephemeral=sensitive_options(i))
        await self.guard(i, admin=True)
        thread, mid = parse_link(메시지링크, i.guild_id)
        owner = await self.db.owner(thread)
        if 번호 is not None and owner and owner != 번호:
            raise Notice("해당 장소를 사용 중인 이벤트와 번호가 달라요.")
        eid = 번호 or owner
        if not eid:
            raise Notice("장소 연결이 끝난 경우 이벤트 번호도 입력해 주세요.")
        e = await self.db.get(eid)
        target, *_ = await fetch_target(self, e, thread, mid)
        await i.edit_original_response(
            content=f"#{eid} · **{plain(target.name, 60)}** · 본문과 다음 턴의 기억을 함께 고쳐요. 첨부 사진은 그대로 유지해요.",
            view=EditButton(target, i.user.id, fail),
            allowed_mentions=NO_PINGS,
        )

    async def ok(self, i, text, panel=None):
        await i.edit_original_response(
            content=clip(text, 1900),
            allowed_mentions=NO_PINGS,
            **({"view": controls(panel)} if panel else {}),
        )

    def model_label(self, e):
        if e.model_locked or not getattr(self.rp, "ops", None):
            return price(e.model)
        router = self.rp.ops.router
        main = router.default("event", e.model)
        backup = router.config("event").get("backup")
        return price(main) + (
            " · 대체 " + price(backup) if backup and backup != main else ""
        )

    async def show(self, e, channel, *, detail=None):
        when = "일정 미입력" if e.kind == STANDARD and not e.start else schedule(e)
        forum_label = f"<#{e.forum}>" if e.forum else "포럼 미지정"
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
            f"**{'작성 중' if e.composing and e.state == 'draft' else NAMES[e.state]}** · {e.episode}화 · {self.model_label(e)}",
            when,
            f"{forum_label} · <#{e.news}> · 알림 <@&{e.notify}> · {plain(e.place, 64) or '장소 미입력'}",
            f"**주연** {clip(cast, 250)}\n**유동성** {e.freedom} · **접수** {clip(e.timers, 110)} (기본 분) · "
            + (f"최대 {e.cap}곳" if e.cap else "장소 수 제한 없음"),
            f"**{e.turn_mode}제**"
            + (f" · {e.batch_size}개 먼저" if e.turn_mode == "혼합" else "")
            + f" · 대사 {e.speech_lines or '자동'} / 행동 {e.action_lines or '자동'} 줄 · {e.style_mode} 양식 · 들여쓰기 {e.indent} · 지문 사진 {e.scene_art}"
            + (
                " · 마감 30초 전 선작성" if e.prewrite and e.turn_mode != "지문" else ""
            ),
            f"**모집 소개** {clean(e.brief, 220)}",
            f"**장소 사진** {e.picture}",
            f"**참가** {len(e.participants)}명 / {e.capacity or '제한 없음'} · {clean(e.conditions, 55) or '조건 없음'}",
            f"**방식** {clean(e.method, 60) or '댓글 역극'} · **보상** {clean(e.reward, 70) or '미정'}",
            (
                f"[모집 글](https://discord.com/channels/{self.api.cfg.guild}/{e.news}/{e.recruitment}) · "
                if e.recruitment
                else ""
            )
            + "/운영 공고수정",
        ]
        if e.state == "draft" and e.composing:
            parts.append(
                "**원고** · "
                + (
                    "남은 필수 항목 " + " → ".join(missing(e))
                    if missing(e)
                    else "필수 항목 입력 완료"
                )
                + f"\n`/이벤트 장문`에서 번호 {e.eid}로 이어 쓰고 **제작 완료**를 눌러 주세요."
            )
        if e.suspended_at:
            parts.append("**일시정지** · /이벤트 재개")
        elif e.state == "live" and stopped(e):
            parts.append(
                "**오류로 정지** · /이벤트 재개에서 모델·장소·남은분을 조정할 수 있어요."
            )
        if e.model_locked:
            parts.append("이벤트별 모델 고정 · /이벤트 모델변경")
        if e.relocation:
            parts.append(
                f"진행 글 복구 중 · <#{e.relocation['forum']}> · {plain(e.relocation['place'], 55) or '장소 선택 중'}"
            )
        elif e.auto_scene and not e.rooms:
            parts.append("첫 진행 장소는 시작할 때 확정하고 모집 글에 링크를 연결해요.")
        if e.writing or e.output_tokens:
            parts.append(
                f"**지문** {clean(e.writing, 150) or '장면에 맞게'} · 출력 토큰 {'모델 최대' if e.output_tokens == -1 else e.output_tokens or '기본'}"
            )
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
                if r.preview.get("result"):
                    status += " · 초안 준비됨"
                if r.failures:
                    status = "오류 · " + (
                        "재개 필요" if r.retry == PAUSED else "재시도 대기 중"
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
            and not e.composing
            and e.picture in PLACES
            and self.auto_photos
            and not any(x["tag"] == e.picture for x in self.api.photos.values())
            and now() >= self.art_check.get(e.picture, 0)
        ):
            self.art_check[e.picture] = now() + 3600
            try:
                rows = await self.find_art(e.picture, automatic=True)
                await channel.send(
                    f"**#{e.eid} · {e.picture} 사진 후보** · 인물이 없는 사진만 /이벤트 사진관리에서 먼저 승인해 주세요. 승인 없이 모집하면 사진을 생략해요.",
                    embeds=[photo_embed(x) for x in rows],
                    allowed_mentions=NO_PINGS,
                )
            except Notice as exc:
                parts.append(f"사진 후보 생략 · {exc}")
            except (discord.HTTPException, OSError):
                parts.append(
                    "사진 후보를 게시하지 못했어요. 링크 첨부 권한을 확인하세요."
                )
        if detail is not None:
            chunks = list(pages("\n".join(parts)))
            await detail.edit_original_response(
                content=chunks[0], view=controls(e), allowed_mentions=NO_PINGS
            )
            for chunk in chunks[1:]:
                await detail.followup.send(
                    chunk, ephemeral=sensitive_options(detail), allowed_mentions=NO_PINGS
                )
            return
        if e.state == "live":
            parts = [live_panel(e, self.model_label(e))]
        text = ""
        for block in parts:
            if len((text + block).encode("utf-16-le")) > 3460:
                await channel.send(text, allowed_mentions=NO_PINGS)
                text = ""
            text += block + "\n"
        if e.state != "live":
            text += "\n-# 설정은 /이벤트 수정 · 주연 사진은 /이벤트 프로필"
        if e.panel_id and channel.id == self.api.cfg.staff:
            try:
                previous = await channel.fetch_message(e.panel_id)
                if self.api.mine(previous):
                    await previous.edit(
                        content=text, view=controls(e), allowed_mentions=NO_PINGS
                    )
                    return
            except (discord.NotFound, discord.Forbidden):
                pass
        panel = await channel.send(text, view=controls(e), allowed_mentions=NO_PINGS)
        if channel.id == self.api.cfg.staff:
            e.panel_id = panel.id

    @ac.describe(
        관리역할="기존 이벤트 관리 역할 선택. 추가 역할은 지정한 것만 허용",
        관리역할2="선택할 기존 역할 2",
        관리역할3="선택할 기존 역할 3",
        관리역할4="선택할 기존 역할 4",
        알림역할="두 종류의 공통 모집 역할을 지정하거나 재설정 · 개별 지정이 우선",
        미니알림="미니 모집에 멘션할 역할 · 예시 유저 이벤트",
        스탠다드알림="스탠다드 모집에 멘션할 역할 · 예시 업데이트 알림",
        공지="기존 공지사항 또는 발표 채널",
        포럼="자동으로 장소를 결정하기 어려울 때 사용할 기본 포럼. 카테고리 제한 없음",
        자동미니="자동 기획 후 관리실 승인 대기",
        최소일="미니 제안 간격 · 1일 이상, 첫 설정 기본 1일",
        최대일="최소일 이상, 상한 없음 · 첫 설정 기본 7일, 최소일과 같으면 고정 간격",
        자동사진="새 초안에 승인 사진이 없으면 Openverse 후보 자동 검색 · 기본 꺼짐",
        포럼해제="기존 기본 포럼을 해제할 때만 켜세요. 생략한 설정은 유지돼요.",
        모델="기본 무료. 유료는 운영자 부담",
        세계관="기본 npc.txt에 추가할 서버 설정 · - 입력 시 삭제",
        세계관파일="서버 기본 세계관용 UTF-8 txt 파일 · 세계관 칸과 하나만 사용",
        세계관추가="기존 기본 세계관 끝에 덧붙여요. 생략하면 교체",
    )
    async def setup(
        self,
        i: discord.Interaction,
        관리역할: discord.Role | None = None,
        알림역할: discord.Role | None = None,
        공지: discord.TextChannel | None = None,
        포럼: discord.ForumChannel | None = None,
        관리역할2: discord.Role | None = None,
        관리역할3: discord.Role | None = None,
        관리역할4: discord.Role | None = None,
        자동미니: bool | None = None,
        최소일: ac.Range[int, 1, None] | None = None,
        최대일: ac.Range[int, 1, None] | None = None,
        모델: Model | None = None,
        세계관: str | None = None,
        자동사진: bool | None = None,
        포럼해제: bool = False,
        세계관파일: discord.Attachment | None = None,
        세계관추가: bool = False,
        미니알림: discord.Role | None = None,
        스탠다드알림: discord.Role | None = None,
    ):
        cfg, rev = await self.guard(i, configure=True)
        if not cfg and not (
            관리역할 and 공지 and (알림역할 or (미니알림 and 스탠다드알림))
        ):
            raise Notice(
                "처음에는 관리역할과 공지를 고르고, 미니알림·스탠다드알림을 각각 지정해 주세요. 공통으로 쓰면 알림역할 한 칸이면 돼요."
            )
        미니알림 = (
            미니알림 or 알림역할 or i.guild.get_role(notification_role(cfg, MINI))
        )
        스탠다드알림 = (
            스탠다드알림
            or 알림역할
            or i.guild.get_role(notification_role(cfg, STANDARD))
        )
        공지 = 공지 or i.guild.get_channel(cfg["news"])
        if not 공지:
            raise Notice("기존 공지 채널이 없어졌어요. 공지 채널을 다시 지정해 주세요.")
        alerts = {MINI: 미니알림, STANDARD: 스탠다드알림}
        for kind, role in alerts.items():
            if not role or not i.guild.get_role(role.id):
                raise Notice(f"{kind}알림에 이 서버의 기존 역할을 다시 지정해 주세요.")
            check_news(i.guild, 공지, role)
        selected = [
            r for r in (관리역할, 관리역할2, 관리역할3, 관리역할4) if r is not None
        ]
        if not selected:
            selected = [
                r
                for rid in cfg.get("managers", [cfg["manager"]])
                if (r := i.guild.get_role(rid))
            ]
        if any(
            r.guild.id != i.guild_id
            or i.guild.get_role(r.id) is None
            or r.is_default()
            or r.managed
            or r.id in (미니알림.id, 스탠다드알림.id)
            for r in selected
        ):
            raise Notice(
                "기존 서버의 일반 관리 역할을 골라 주세요. @everyone, 연동 역할, 알림 역할은 지정할 수 없어요."
            )
        ids = list(dict.fromkeys(r.id for r in selected))
        if set(ids).intersection(self.bot.service.role_ids) or (
            not self.bot.service.role_ids
            and any(r.name in ("캐릭터 보유자", "학생", "요괴") for r in selected)
        ):
            raise Notice(
                "검사 통과 시 부여하는 역할을 이벤트 관리 역할로 사용할 수 없어요."
            )
        if not any(r.id in ids for r in i.user.roles):
            raise Notice(
                "관리실 설정이 잠기지 않도록 본인이 이미 가진 관리 역할을 하나 이상 포함해 주세요."
            )
        low = 최소일 if 최소일 is not None else cfg.get("low", 1)
        high = 최대일 if 최대일 is not None else max(low, cfg.get("high", 7))
        if low < 1 or low > high:
            raise Notice(
                "최소일은 1일 이상, 최대일은 최소일 이상으로 정해 주세요. 매일 제안하려면 둘 다 1을 입력해요."
            )
        if 공지.id == self.api.cfg.staff:
            raise Notice("관리실과 다른 모집 공지 채널을 지정해 주세요.")
        if 포럼 and 포럼해제:
            raise Notice("기본 포럼 변경과 포럼해제 중 하나만 선택해 주세요.")
        if 포럼:
            self.api.forum(포럼.id, main=True)
        await i.response.defer(thinking=True, ephemeral=False)
        if 세계관파일:
            if 세계관 is not None:
                raise Notice("세계관과 세계관파일 중 하나를 선택하세요.")
            세계관 = await read_text(세계관파일, i.guild)
        if 세계관추가:
            if not 세계관 or 세계관.strip() == "-":
                raise Notice("추가할 세계관 또는 세계관파일을 선택하세요.")
            세계관 = "\n".join(filter(None, [cfg.get("world", ""), field_text(세계관)]))
        cfg.update(
            manager=ids[0],
            managers=ids,
            notify=미니알림.id,
            standard_notify=스탠다드알림.id,
            forum=포럼.id if 포럼 else (0 if 포럼해제 else cfg.get("forum", 0)),
            auto_photos=자동사진
            if 자동사진 is not None
            else cfg.get("auto_photos", False),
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
        self.bot.service.manager_roles = ids
        msg = (
            "## 이벤트 설정 저장\n"
            + self.describe(cfg)
            + "\n관리 역할은 즉시 적용돼요. 다른 기본값은 새 이벤트부터 적용돼요."
            + "\n다음 단계 · /기록설정으로 요약 채널을 고르고 /이벤트 도움말에서 진행 순서를 확인하세요."
        )
        for kind, role in alerts.items():
            if not can_ping(공지, i.guild, role):
                msg += f"\n⚠️ {kind}알림은 공지 채널에서 멘션할 수 없어요. 멘션이 불가능하면 일반 공지만 올려요."
        await self.ok(i, msg)

    def describe(self, cfg):
        next_at = (
            f"<t:{cfg['next']}:F>" if cfg["next"] < PAUSED else "달력 표시 범위 밖"
        )
        timer = (
            f"{cfg['low']}~{cfg['high']}일 · 다음 {next_at}" if cfg["next"] else "꺼짐"
        )
        staff = " ".join(f"<@&{n}>" for n in cfg.get("managers", [cfg["manager"]]))
        fallback = f"<#{cfg['forum']}>" if cfg.get("forum") else "지정 없음"
        return (
            f"관리 {staff}\n미니 모집 <@&{notification_role(cfg, MINI)}> · 스탠다드 모집 <@&{notification_role(cfg, STANDARD)}>\n"
            f"서버 전체 포럼 · 기본 {fallback} · 공지 <#{cfg['news']}>\n"
            f"미니 자동 기획 {timer}\n기본 {price(cfg['model'])} · 사진 {len(cfg.get('photos', {}))}개 · 자동 검색 {'켜짐' if cfg.get('auto_photos') else '꺼짐'}\n"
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
        candidates = {
            kind: {
                f.id for f in self.api.catalog(notification_role(cfg, kind)).values()
            }
            for kind in (MINI, STANDARD)
        }
        rows = ["## 포럼 사용 방식 · 기존 권한 기준"]
        for f in listing:
            perm = f.permissions_for(i.guild.me)
            eligible = [kind for kind, ids in candidates.items() if f.id in ids]
            status = "자동 후보 " + "/".join(eligible) if eligible else "자동 제외"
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
        방식="자동이면 포럼정책 적용 · 기존 글을 지정할 때는 신규 전용 사용 불가",
        생성실패확인="생성 결과를 모를 때 해당 표식의 글이 실제로 없는지 확인한 뒤에만 사용",
    )
    async def bind(
        self,
        i: discord.Interaction,
        번호: Number,
        장소: str,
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
        목적지: str,
        주연: str = "",
        안내: str = "이동할 수 있는 길이 열렸습니다.",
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
                (e.kind != STANDARD and e.cap == 1)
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
            if any(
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
        제목="공개할 제목 · 파일의 [제목]보다 우선해요",
        파일="UTF-8 TXT · [소개] [시작] [종료] [장소] [등장인물] [스토리]와 선택 설정을 담아 주세요",
    )
    async def file_event(
        self, i: discord.Interaction, 제목: str, 파일: discord.Attachment
    ):
        await self.standard(i, 제목, 원고=파일)

    @ac.describe(
        시작="한국 시간 YYYY-MM-DD HH:MM · 나중에 정하려면 시작과 종료 모두 생략",
        종료="한국 시간 YYYY-MM-DD HH:MM · 다음 날도 가능",
        원고="완성 TXT는 제목 외에 원고 설정을 써요. 모델을 무료로 직접 고르면 무료로 고정해요",
        나눠쓰기="필수 항목을 모두 넣어도 단계별 작성을 계속할 때 켜세요",
        세계관="이 이벤트에만 쓸 세계관 · 생략하면 서버 기본값",
        턴방식="시간은 마감마다, 지문은 댓글 도착 후, 혼합은 묶음수 또는 시간 중 먼저 충족할 때 진행",
        묶음수="혼합 방식에서 마감 전 진행할 유효 댓글 수 · 기본 3개",
        대사줄="메시지 하나의 대사 줄 수 · 0은 자동, 초과분은 이어서 전송",
        행동줄="메시지 하나의 행동 줄 수 · 0은 자동, 초과분은 이어서 전송",
        지문사진="자동, Pillow, 혼합, 허가, 없음, 종류 또는 승인 사진 번호·주소 · 이미지 설정 간격 적용",
        선작성="시간·혼합에서 마감 30초 전 초안 작성 · 새 지문이 오면 재작성 비용이 추가될 수 있어요",
        지문분량="장면별 분량이나 서술 방식 · 예시 행동은 자세히, 대사는 짧게",
        출력토큰="모델에 요청할 한 턴의 최대 토큰 수 · 생략하면 기본값, 유료 모델은 비용 주의",
        제목="모집 공지와 기록에 표시할 사건 이름",
        장소="대표 장소 · 예시 하람고 정문",
        유동성="하로 갈수록 설정한 줄거리 유지 · 상으로 갈수록 참여자 선택에 따라 변화",
        모델="생략하면 서버 기본 모델 · 유료 선택 시 운영자 부담",
        등장인물="예시 가람, 정호 또는 가람|교사;정호|학생 · 설명 뒤에 |사진주소 추가 가능",
        스토리="운영진만 보는 큰 흐름과 결말 조건",
        소개="스포일러 없는 모집 안내",
        접수시간="휴식, 일반, 대형 순 · 예시 3-7,5-9,10-15 또는 5,8,12",
        포럼="서버 포럼 선택 · 생략하면 장소명 접두어 또는 기본 포럼 사용",
        장소수="AI가 동시에 사용할 포스트 수의 상한",
        기타="엑스트라, 복선, 금지 사항 등",
        사진="기본 자동 · 장소명으로 사진 종류 선택. 관리실에서 승인한 사진만 사용",
    )
    @ac.choices(
        사진=PLACES_MENU,
    )
    async def standard(
        self,
        i: discord.Interaction,
        제목: str,
        소개: str | None = None,
        시작: str | None = None,
        종료: str | None = None,
        장소: str | None = None,
        등장인물: str | None = None,
        스토리: str | None = None,
        기타: str = "",
        유동성: Freedom = "중",
        모델: Model | None = None,
        포럼: discord.ForumChannel | None = None,
        접수시간: str = DEFAULT_TIMERS,
        장소수: ac.Range[int, 0, None] = 4,
        사진: str = "자동",
        지문분량: str = "",
        출력토큰: ac.Range[int, 1, None] | None = None,
        원고: discord.Attachment | None = None,
        나눠쓰기: bool = False,
        세계관: str | None = None,
        턴방식: TurnMode = "시간",
        묶음수: ac.Range[int, 1, None] = 3,
        대사줄: ac.Range[int, 0, None] = 0,
        행동줄: ac.Range[int, 0, None] = 0,
        지문사진: str = "자동",
        선작성: bool = True,
    ):
        cfg, _ = await self.guard(i, admin=True)
        await i.response.defer(thinking=True, ephemeral=sensitive_options(i))
        fields = {}
        from_file = 원고 is not None
        notes = []
        prefer = False
        if from_file:
            # 이전 /스탠다드 원고 옵션과 /원고는 동일하게 파일만 읽는다.
            fields = manuscript(await read_text(원고, i.guild))
            소개, 시작, 종료 = fields["소개"], fields["시작"], fields["종료"]
            스토리, 등장인물 = fields["스토리"], fields["등장인물"]
            장소 = file_place(fields["장소"])
            if 장소 != fields["장소"]:
                notes.append("[장소 및 이동 경로]\n" + fields["장소"])
                prefer = bool(
                    re.search(
                        r"기존\s*(?:우선|(?:포스트|글)\s*(?:우선|재사용))",
                        fields["장소"],
                    )
                )
            기타 = fields.get("기타", "")
            세계관 = fields.get("세계관")
            지문분량 = fields.get("지문분량", "")
            접수시간 = fields.get("접수시간", DEFAULT_TIMERS)
            유동성 = fields.get("유동성", "중")
            if 유동성 not in FREEDOM:
                raise Notice("[유동성]은 하, 중, 상, 최상 중 하나를 적어 주세요.")
            # 명령에서 직접 고른 무료 모델이 원고나 서버 유료 기본값에 밀리지 않도록 한다.
            모델 = "무료" if 모델 == "무료" else fields.get("모델")
            if 모델 in ("기본", "자동", "서버 기본"):
                모델 = None
            포럼 = file_forum(self.api, fields.get("포럼", ""))
            장소수 = line_limit(fields.get("장소수", 4))
            턴방식 = fields.get("턴방식", "시간")
            묶음수 = file_number(fields, "묶음수", 3)
            대사줄 = line_limit(fields.get("대사줄", 0))
            행동줄 = line_limit(fields.get("행동줄", 0))
            지문사진 = fields.get("지문사진", AUTO)
            선작성 = switch(fields.get("선작성", "켜기"))
            출력토큰 = (
                -1
                if fields.get("출력토큰") in ("최대", "모델최대")
                else file_number(fields, "출력토큰", 0)
            )
            사진 = fields.get("사진", AUTO)
            if 사진 == "0000":
                사진 = "없음"
            if 사진 not in (AUTO, "없음", *PLACES):
                raise Notice(
                    "[사진]은 자동, 없음 또는 다음 중 하나를 적어 주세요. "
                    + ", ".join(PLACES)
                )
            try:
                cast, cast_notes = file_cast(등장인물)
            except Notice as exc:
                raise Notice(f"[등장인물] {exc}") from None
            if cast_notes:
                notes.append("[등장 순서 및 공통 설정]\n" + cast_notes)
            기타 = "\n\n".join(filter(None, [기타, *notes]))
            composing = False
        else:
            cast = cast_of(등장인물) if 등장인물 else {}
            composing = 나눠쓰기 or not all((시작, 장소, 소개, 스토리, cast))
        if bool(시작) != bool(종료):
            raise Notice(
                "시작·종료를 함께 적거나 둘 다 생략하고 나중에 일정 버튼으로 정해 주세요."
            )
        start = end = 0
        if 시작:
            try:
                start, end = clock(시작), clock(종료)
                dates(start, end, now())
            except Notice as exc:
                raise Notice(f"[시작] [종료] {exc}") from None
        try:
            ranges(접수시간)
        except Notice as exc:
            raise Notice(f"[접수시간] {exc}") from None
        place = 장소 or ""
        if place and not place_key(place):
            raise Notice("장소 이름에 문자나 숫자를 포함해 주세요.")
        destination = auto_forum_name(place)
        if destination and not 포럼:
            포럼 = file_forum(self.api, destination)
        fid = 포럼.id if 포럼 else cfg.get("forum", 0)
        if destination is not None and not fid:
            raise Notice("자동 장소의 대상 [포럼]을 지정해 주세요.")
        if place and not 포럼 and destination is None:
            try:
                fid = await self.api.primary_forum(
                    place, fid, notification_role(cfg, STANDARD)
                )
            except Notice as exc:
                if from_file:
                    raise Notice(
                        f"[포럼]에 이 서버의 포럼 이름이나 ID를 지정해 주세요. {exc}"
                    ) from None
                raise
        if (
            fid
            and place
            and destination is None
            and place_key(self.api.forum(fid, main=True).name) == place_key(place)
        ):
            destination, place = "", "자동"
        try:
            selected_model = (
                fixed_model(self.rp, 모델) if 모델 else choose(self.rp, cfg["model"])
            )
            if (
                not 모델
                and hasattr(self.rp, "ops")
                and self.rp.ops.router.auto("event")
            ):
                active = self.rp.ops.router.default("event")
                selected_model = active if active in MODELS else FREE_MODEL
        except Notice as exc:
            raise Notice(f"[모델] {exc}") from None
        e = new_event(
            cfg,
            STANDARD,
            title=제목,
            brief=소개 or "",
            plot=스토리 or "",
            cast=cast,
            place=place,
            auto_scene=destination is not None,
            capacity=file_number(fields, "모집인원", 0) if from_file else 0,
            method=fields.get("진행방식", "") if from_file else "",
            conditions=fields.get("참가조건", "") if from_file else "",
            reward=fields.get("보상", "") if from_file else "",
            model=selected_model,
            model_locked=bool(모델),
            forum=fid,
            extra=기타,
            freedom=유동성,
            timers=접수시간,
            start=start,
            end=end,
            cap=장소수,
            turn_mode=mode_name(턴방식),
            batch_size=묶음수,
            speech_lines=line_limit(대사줄),
            action_lines=line_limit(행동줄),
            scene_art=picture_option(지문사진, self.api.photos, event=True),
            style_mode=layout_mode(fields.get("지문양식", "기본")),
            indent=indent_size(fields.get("들여쓰기", 1)),
            prewrite=선작성,
            writing=지문분량.strip(),
            output_tokens=출력토큰 or 0,
            picture=backdrop(place, 사진) if place else 사진,
            composing=composing,
        )
        if 세계관 is not None:
            e.world = 세계관
        if fid:
            self.api.targets(e)
        if from_file and missing(e):
            raise Notice("TXT에서 다음 항목을 확인해 주세요. " + ", ".join(missing(e)))
        if (
            prefer
            and fid != self.api.cfg.forum
            and self.api.policies.get(str(fid), AUTO) == AUTO
        ):
            e.routes[place_key(place)] = {
                "place": place,
                "forum": fid,
                "mode": PREFER,
                "thread": 0,
            }
        eid = await self.db.create(e)
        if composing:
            return await show_writer(i, e)
        if from_file:
            return await self.ok(
                i,
                f"**스탠다드 #{eid} · {plain(e.title, 80)}**\n명령어 제목과 TXT 설정으로 검토판을 만들었어요. "
                "관리실에서 **모집 승인**을 눌러야 공개돼요.\n"
                f"{schedule(e)} · <#{e.forum}> · {plain(e.place, 80)} · 주연 {len(e.cast)}명\n"
                f"유동성 {e.freedom} · {e.turn_mode}제 · 접수 {clip(e.timers, 90)} (기본 분) · "
                + (f"최대 {e.cap}곳" if e.cap else "장소 수 제한 없음")
                + f" · 사진 {e.picture}\n"
                f"{self.model_label(e)} · 출력 토큰 {'모델 최대' if e.output_tokens == -1 else e.output_tokens or '기본'} · 모집 <@&{e.notify}>",
            )
        await self.ok(
            i,
            f"스탠다드 **#{eid}** 초안을 저장했어요. 관리실 검토판에서 **모집 승인**을 눌러야 공개돼요.",
        )

    async def finish_writing(self, i, eid, rev):
        await self.guard(i, admin=True)
        async with self.db.claim(eid) as (e, save):
            if e.version != rev or e.state != "draft" or e.kind != STANDARD:
                raise Notice(
                    "이미 처리한 초안이에요. /이벤트 장문에서 최신 초안을 다시 여세요."
                )
            if todo := missing(e):
                raise Notice(
                    "아직 작성하지 않은 필수 항목이 있어요. " + " · ".join(todo)
                )
            dates(e.start, e.end, now())
            self.api.targets(e)
            current_model(self.rp, e)
            e.composing = False
            e.change()
            await save()
        await self.ok(
            i,
            f"**이벤트 #{eid} 제작 완료** · 관리실에 검토판을 올릴게요. **모집 승인**을 눌러야 공개돼요.",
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
        popup = action in ("edit", "fields", "dates", *SETTINGS)
        if not popup:
            await i.response.defer(thinking=True, ephemeral=sensitive_options(i))
            await self.guard(i)
            e = await self.db.get(eid)
        else:
            if not self.db or not in_management(i, self.api.cfg):
                await self.guard(i)

            # 모달은 지연 응답 후 직접 열 수 없으므로 느린 DB에서는 준비된 전용 버튼을 건넨다.
            async def load():
                await self.guard(i, admin=False)
                return await self.db.get(eid)

            request = asyncio.create_task(load())
            try:
                ready, _ = await asyncio.wait([request], timeout=1.65)
                if not ready:
                    await i.response.defer(thinking=True, ephemeral=sensitive_options(i))
                e = await request
            finally:
                if not request.done():
                    request.cancel()
            if not ready:
                if action not in dict(actions(e)):
                    raise UpdatedPanel(e)
                view = discord.ui.View(timeout=180)
                button = discord.ui.Button(
                    label=dict(actions(e))[action] + " 열기",
                    style=discord.ButtonStyle.primary,
                )

                async def launch(interaction):
                    if interaction.user.id != i.user.id:
                        return
                    if action == "fields":
                        await open_text(interaction, e)
                    else:
                        await interaction.response.send_modal(
                            SettingsEditor(e, action)
                            if action in SETTINGS
                            else Editor(e, action == "dates")
                        )

                button.callback = launch
                view.add_item(button)
                return await i.edit_original_response(
                    content="최신 설정을 불러왔어요. 여기서 열어 주세요.", view=view
                )
        if action == "write" and e.kind == STANDARD and e.state == "draft":
            await self.guard(i, admin=True)
            return await show_writer(i, e)
        # 조회와 편집은 언제나 방금 읽은 데이터로 연다. 실행 버튼만 버전을 검사한다.
        if action not in dict(actions(e)):
            raise UpdatedPanel(e)
        if action == "detail":
            return await self.show(e, i.channel, detail=i)
        if e.version != rev and action not in ("edit", "fields", "dates", *SETTINGS):
            raise UpdatedPanel(e)
        if (
            e.kind == STANDARD
            and action in ("accept", "next", "dates")
            and not i.user.guild_permissions.administrator
        ):
            raise Notice("스탠다드 일정은 관리자 권한이 필요해요.")
        if action == "fields":
            return await open_text(i, e)
        if action in SETTINGS:
            return await i.response.send_modal(SettingsEditor(e, action))
        if action in ("edit", "dates"):
            return await i.response.send_modal(Editor(e, action == "dates"))
        async with self.db.claim(eid) as (e, save):
            if e.version != rev or action not in dict(actions(e)):
                raise UpdatedPanel(e)
            if action in ("accept", "next"):
                if e.kind == STANDARD and (e.composing or missing(e)):
                    raise Notice("필수 항목을 채운 뒤 제작 완료를 눌러 주세요.")
                current_model(self.rp, e)
                if action == "accept":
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
                e.announce = "모집 취소" if e.rooms or e.recruitment else ""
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
        await self.ok(i, f"**이벤트 #{eid}** · {label} · <@{i.user.id}>", panel=e)

    @ac.describe(번호="생략하면 진행 목록 · 번호 입력 시 상세 정보와 최신 조작 버튼")
    async def status(self, i: discord.Interaction, 번호: Number | None = None):
        cfg, _ = await self.guard(i)
        await i.response.defer(thinking=True, ephemeral=False)
        if not 번호:
            active = await self.db.active()
            text = "## 이벤트 관리실\n" + self.describe(cfg)
            text += "\n\n" + (
                "\n".join(
                    f"**#{e.eid}** {e.kind} · {'작성 중' if e.composing and e.state == 'draft' else NAMES[e.state]} · {plain(e.title, 70)}"
                    for e in active
                )
                or "진행 중인 이벤트가 없어요."
            )
            text += "\n-# /이벤트 현황에 번호를 넣으면 최신 조작 버튼이 열려요. 완결 기록은 /이벤트 찾기에서 확인하세요."
            return await self.send_pages(i, text)
        e = await self.db.get(번호)
        await self.ok(
            i,
            f"**#{번호} 상세** · {SCENE_REV} · 관리실 공유 · 새 일정은 한국 시간 YYYY-MM-DD HH:MM",
        )
        cast = "\n".join(
            f"**{n}** {'[사진 설정됨]' if v['url'] else ''} {v['info']}"
            for n, v in e.cast.items()
        )
        for title, body in (
            ("소개", e.brief),
            ("큰 스토리", e.plot),
            ("지문 분량", e.writing),
            ("기타", e.extra),
            ("추가 세계관", e.world),
            ("주연", cast),
        ):
            if not body:
                continue
            # 대형 설정은 관리실을 수십 메시지로 채우지 않고 텍스트 파일로 표시한다.
            if len(body) > 5000 and i.channel.permissions_for(i.guild.me).attach_files:
                for pos, chunk in enumerate(
                    text_parts(body, i.guild.filesize_limit), 1
                ):
                    await i.channel.send(
                        f"**{title}** · 총 {len(body):,}자 · 파일 {pos}",
                        file=discord.File(
                            io.BytesIO(chunk),
                            filename=f"event_{번호}_{title.replace(' ', '_')}_{pos:03d}.txt",
                        ),
                        allowed_mentions=NO_PINGS,
                    )
            else:
                for part in pages(clean(body)):
                    await i.channel.send(
                        f"**{title}**\n" + part, allowed_mentions=NO_PINGS
                    )
        await self.show(e, i.channel)

    @ac.describe(
        번호="최신 설정을 적용할 기존 이벤트 번호",
        지문양식="생략하면 현재 설정 유지 · 예전 이벤트는 기본 극본체",
        들여쓰기="생략하면 현재 설정 유지 · 0은 끄기, 기본 1칸",
    )
    async def update_event(
        self,
        i: discord.Interaction,
        번호: Number,
        지문양식: Literal["기본", "자동", "직접"] | None = None,
        들여쓰기: ac.Range[int, 0, 8] | None = None,
    ):
        await i.response.defer(thinking=True, ephemeral=sensitive_options(i))
        await self.guard(i)
        # 재배포 직후 구버전 파일이 섞였을 때 적용 완료로 오인하지 않도록 한다.
        from . import event_engine, event_style

        if not hasattr(event_engine, "actor_script") or any(
            getattr(module, "SCENE_REV", None) != SCENE_REV
            for module in (
                event_ai,
                event_scene,
                event_format,
                event_acting,
                event_continuity,
            )
        ):
            raise Notice(
                "이벤트 파일 버전이 달라요. RP-R13 패치 파일을 같은 배포에 적용해 주세요."
            )

        async with self.edit_claim(번호) as (e, save):
            if e.state == "rejected":
                raise Notice("취소된 이벤트예요. 진행할 이벤트 번호를 확인해 주세요.")
            if e.composing:
                await self.guard(i, admin=True)
            # Event.load가 누락된 필드를 현재 기본값으로 채운다. 명시적으로 바꾼 설정만 덮어쓴다.
            e.style_mode = layout_mode(지문양식 or e.style_mode or "기본")
            e.indent = indent_size(
                들여쓰기
                if 들여쓰기 is not None
                else e.indent
                if e.indent is not None
                else 1
            )
            drafts, pending = refresh_drafts(e)
            # change()는 오류 대기와 재시도 횟수를 초기화하므로 버전만 올린다.
            e.version += 1
            await save()
            self.track(e)

        state = "일시정지" if e.suspended_at else NAMES[e.state]
        rows = [
            f"**이벤트 #{번호} · {SCENE_REV} 업데이트 완료** · {state} 유지",
            f"지문 양식 **{e.style_mode}** · 들여쓰기 {e.indent}칸 · 기존 접수와 기억 유지",
        ]
        if e.state == "closed":
            rows.append("완결 기록은 그대로 두고 설정만 갱신했어요.")
        else:
            rows.append(
                "다음에 새로 작성하는 지문부터 적용돼요. 이미 게시한 글은 그대로예요."
            )
            if drafts:
                rows.append(
                    f"이전 선작성 {drafts}건을 비웠어요. 다음 작성 시 모델 사용량이 발생할 수 있어요."
                )
            if pending:
                rows.append(
                    f"전송 대기 중인 {pending}곳은 기존 지문을 마친 뒤 적용해요."
                )
            if e.style_mode != "직접":
                example = event_style.format_parts(
                    e, "바닥에 푸른 불꽃이 번진다.", "## 이제 내 차례야!"
                )
                rows.append("**양식 예시**\n" + "\n".join(example))
        await self.ok(i, "\n".join(rows), panel=e if e.state != "closed" else None)

    @ac.describe(
        번호="현황 또는 찾기에서 확인한 역극 번호",
        턴방식="시간은 마감마다, 지문은 댓글 도착 후, 혼합은 묶음수 또는 시간 중 먼저 충족할 때 진행",
        묶음수="혼합 방식에서 마감 전 진행할 유효 댓글 수 · 기본 3개",
        대사줄="메시지 하나의 대사 줄 수 · 0은 자동, 초과분은 이어서 전송",
        행동줄="메시지 하나의 행동 줄 수 · 0은 자동, 초과분은 이어서 전송",
        지문사진="자동, Pillow, 혼합, 허가, 없음, 종류 또는 승인 사진 번호·주소 · 이미지 설정 간격 적용",
        선작성="시간·혼합에서 마감 30초 전 초안 작성 · 새 지문이 오면 재작성 비용이 추가될 수 있어요",
        지문분량="지문 분량이나 서술 방식 · - 입력 시 초기화",
        지문양식="기본 극본체, 장면에 맞춰 자동 또는 지문분량에 적은 직접 양식",
        출력토큰="서버 관리자 · 한 턴의 모델 출력 예산, 0 입력 시 기본값 · 유료 비용 주의",
        제목="모집 공지와 기록에 쓸 제목",
        소개="모집에 공개할 안내문",
        스토리="큰 흐름과 결말 조건",
        유동성="하·중·상·최상 순서로 원래 설정에서 더 자유롭게 진행",
        장소수="새 장소 개설 상한 · 0은 무제한. 기존 글은 보존",
        사진="대표 장소 배경 분류 · 지문은 지문사진에서 지정",
        시작="한국 시간 YYYY-MM-DD HH:MM · 진행 중에는 종료만 변경",
        종료="한국 시간 YYYY-MM-DD HH:MM",
        모델="현재 기억·접수 구간 유지. 유료는 운영자 부담",
        접수시간="현재 열린 접수부터 다시 계산 · 30초, 0.5 또는 3-7,5-9,10-15 · 0은 지문 즉시",
        기타="지우려면 - 입력",
        등장인물="주연 전체 명단 교체. 같은 이름의 사진 유지 · 이름|설명|URL 또는 쉼표로 구분",
        장소="대표 장소 이름",
        포럼="초안은 시작 포럼 변경 · 진행 중에는 기존 기록을 이어 새 대표 글로 이동",
        세계관="해당 이벤트의 추가 세계관 · - 입력 시 해제",
    )
    @ac.choices(
        사진=PLACES_MENU,
    )
    async def revise(
        self,
        i: discord.Interaction,
        번호: Number,
        제목: str | None = None,
        소개: str | None = None,
        시작: str | None = None,
        종료: str | None = None,
        등장인물: str | None = None,
        스토리: str | None = None,
        기타: str | None = None,
        유동성: Freedom | None = None,
        모델: Model | None = None,
        접수시간: str | None = None,
        장소: str | None = None,
        장소수: ac.Range[int, 0, None] | None = None,
        포럼: discord.ForumChannel | None = None,
        세계관: str | None = None,
        사진: str | None = None,
        지문분량: str | None = None,
        출력토큰: ac.Range[int, 0, None] | None = None,
        턴방식: TurnMode | None = None,
        묶음수: ac.Range[int, 1, None] | None = None,
        대사줄: ac.Range[int, 0, None] | None = None,
        행동줄: ac.Range[int, 0, None] | None = None,
        지문사진: str | None = None,
        선작성: bool | None = None,
        지문양식: Literal["기본", "자동", "직접"] | None = None,
    ):
        opts = {
            k: v
            for k, v in locals().items()
            if k not in ("self", "i", "번호") and v is not None
        }
        await i.response.defer(thinking=True, ephemeral=sensitive_options(i))
        await self.guard(i)
        if not opts:
            e = await self.db.get(번호)
            writable(e)
            summary = (
                live_panel(e, self.model_label(e))
                if e.state == "live"
                else f"**#{번호} · {plain(e.title, 70)}**"
            )
            return await self.ok(
                i,
                summary
                + "\n**항목 편집**은 긴 원문과 인물 설정, **장소·모델**은 포럼과 모델을 바꿔요. 게시한 대사는 /이벤트 지문수정에서 고칠 수 있어요.",
                panel=e,
            )
        await self.edit(i, 번호, None, opts)

    @ac.describe(
        번호="스탠다드 초안은 번호만 고르면 마지막 저장 지점에서 재개해요",
        항목="항목만 고르면 입력창을 열어요 · 인물설정은 주연 한 명의 상세 설명",
        파일="UTF-8 txt · 기본 교체, 뒤에 붙이려면 방식에서 이어쓰기 선택",
        내용="짧은 글을 바로 추가해요 · 기본 이어쓰기, 파일과 동시 사용 불가",
        방식="이어쓰기는 새 문단 추가 · 교체는 해당 항목 전체를 바꿔요",
        이름="인물설정에 파일 또는 내용을 넣을 때 등록한 주연 이름",
    )
    async def long_settings(
        self,
        i: discord.Interaction,
        번호: Number,
        항목: Literal[
            "소개", "스토리", "기타", "세계관", "등장인물", "지문분량", "인물설정"
        ]
        | None = None,
        파일: discord.Attachment | None = None,
        내용: str | None = None,
        방식: Literal["이어쓰기", "교체"] | None = None,
        이름: str | None = None,
    ):
        await self.guard(i, admin=True)
        if 파일 and 내용 is not None:
            raise Notice("파일과 내용 중 하나만 선택하세요.")
        if not 항목 and (파일 or 내용 is not None or 방식 or 이름):
            raise Notice("저장할 항목을 함께 선택해 주세요.")
        if 이름 and 항목 != "인물설정":
            raise Notice("이름은 인물설정 항목과 함께 사용해 주세요.")
        popup = 항목 and not 파일 and 내용 is None
        if not popup:
            await i.response.defer(thinking=True, ephemeral=sensitive_options(i))
        e = await self.db.get(번호)
        writable(e)
        if not 항목:
            if e.kind != STANDARD or e.state != "draft":
                return await self.ok(
                    i, f"**#{번호}** · 항목 편집에서 원문을 불러오세요.", panel=e
                )
            return await show_writer(i, e)
        append = 방식 == "이어쓰기" if 방식 else not 파일
        if popup:
            if 방식 != "이어쓰기":
                if 항목 == "등장인물":
                    return await i.response.send_modal(Editor(e, False))
                return await open_text(i, e, 항목, 이름 or "")
            return await i.response.send_modal(Part(e, 항목, append))
        value = await read_text(파일, i.guild) if 파일 else field_text(내용)
        if 항목 == "인물설정":
            if not 이름:
                raise Notice("인물설정을 추가할 주연 이름을 입력해 주세요.")
            value = (이름, value)
        await self.edit(
            i,
            번호,
            e.version,
            {항목: value},
            append=append,
            writing=항목 if e.composing else "",
            long_field=항목,
        )

    async def edit(
        self,
        i,
        eid,
        rev,
        opts,
        *,
        append=False,
        writing="",
        long_field="",
        baseline=None,
    ):
        if not opts:
            raise Notice("변경할 항목을 하나 이상 지정해 주세요.")
        async with self.edit_claim(eid) as (e, save):
            if baseline is not None:
                latest = edit_snapshot(e)
                conflicts = [
                    key for key in opts if baseline.get(key) != latest.get(key)
                ]
                if conflicts:
                    raise UpdatedPanel(
                        e,
                        f"같은 항목이 먼저 변경됐어요({', '.join(conflicts)}). 덮어쓰지 않고 최신 버튼을 가져왔어요.",
                    )
            elif rev is not None and rev != e.version:
                raise UpdatedPanel(e)
            writable(e)
            if e.composing:
                await self.guard(i, admin=True)
            if append:
                for label, attr in FIELDS.items():
                    if label in opts and (previous := getattr(e, attr)):
                        opts[label] = previous + "\n" + opts[label]
            timing = "시작" in opts or "종료" in opts
            if (
                (e.kind == STANDARD and timing)
                or "포럼" in opts
                or "출력토큰" in opts
                or ("장소" in opts and not e.rooms and e.kind == STANDARD)
            ):
                await self.guard(i, admin=True)
            if {"모집채널", "알림역할", "진행분"} & set(opts):
                await self.guard(i, admin=True)
                if "모집채널" in opts:
                    if e.recruitment or e.state not in ("draft", "scheduled", "missed"):
                        raise Notice(
                            "이미 게시한 모집 글은 기존 신청과 연결되어 있어요. 게시 전 채널만 바꿀 수 있어요."
                        )
                    e.news = opts["모집채널"]
                if "알림역할" in opts:
                    e.notify = opts["알림역할"]
                if "진행분" in opts:
                    if e.start or e.state != "draft":
                        raise Notice(
                            "예약 또는 진행 중인 회차는 일정 버튼에서 종료 시각을 바꿔 주세요."
                        )
                    e.duration = opts["진행분"]
                self.api.targets(e)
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
            if "포럼" in opts and e.rooms and e.state == "live":
                target = self.api.forum(opts["포럼"].id, main=True)
                label = field_text(opts.get("장소", e.place))
                if target.id != e.rooms[0].forum or place_key(label) != place_key(
                    e.place
                ):
                    queue_relocation(e, target.id, label)
                    e.announce = "장소 이동"
            elif "포럼" in opts or "장소" in opts:
                if e.openings or e.state == "posting":
                    raise Notice(
                        "발행 중인 장소 변경은 /이벤트 장소지정을 사용해 주세요."
                    )
                old = place_key(e.place)
                name = field_text(opts.get("장소", e.place)).replace("\n", " ")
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
                    if auto_forum_name(name):
                        e.forum = file_forum(self.api, auto_forum_name(name)).id
                    elif not old and not e.forum:
                        e.forum = await self.api.primary_forum(name, 0, e.notify)
                    else:
                        e.forum = self.api.infer(name, e.forum, e.notify, main=True)
                if e.rooms:
                    e.rooms[0].place = name
                    if old in e.routes:
                        e.routes[new] = dict(e.routes.pop(old), place=name)
                else:
                    e.auto_scene = auto_forum_name(name) is not None
                    self.api.targets(e)
                e.place = name
                if e.picture == "자동":
                    e.picture = backdrop(name, "자동")
            if "모델" in opts:
                await self.guard(i, admin=True)
                await self.pin(e, opts["모델"])
            if "접수시간" in opts:
                ranges(opts["접수시간"])
                e.timers = opts["접수시간"]
            if "장소수" in opts:
                e.cap = line_limit(opts["장소수"])
            if "턴방식" in opts:
                e.turn_mode = mode_name(opts["턴방식"])
            if "묶음수" in opts:
                if opts["묶음수"] < 1:
                    raise Notice("묶음수는 한 개 이상이어야 해요.")
                e.batch_size = opts["묶음수"]
            if "대사줄" in opts:
                e.speech_lines = line_limit(opts["대사줄"])
            if "행동줄" in opts:
                e.action_lines = line_limit(opts["행동줄"])
            if "지문양식" in opts:
                e.style_mode = layout_mode(opts["지문양식"])
            if "들여쓰기" in opts:
                e.indent = indent_size(opts["들여쓰기"])
            if "지문사진" in opts:
                e.scene_art = picture_option(
                    opts["지문사진"], self.api.photos, event=True
                )
            if "선작성" in opts:
                e.prewrite = switch(opts["선작성"])
            if "모집인원" in opts:
                e.capacity = line_limit(opts["모집인원"])
            for name, field in (
                ("보상", "reward"),
                ("진행방식", "method"),
                ("참가조건", "conditions"),
            ):
                if name in opts:
                    setattr(e, field, opts[name])
            if e.state == "live":
                refresh_drafts(e)
                if set(opts) & {"접수시간", "턴방식", "묶음수"}:
                    retime(e, e.suspended_at or now())
                    e.window_update = True
                elif timing:
                    for r in e.rooms:
                        if r.after and not r.done and not r.source and not r.pending:
                            r.deadline = (
                                e.end
                                if e.turn_mode == "지문" or r.instant
                                else min(r.deadline, e.end)
                            )
                    e.window_update = True
            if "등장인물" in opts:
                new = cast_of(opts["등장인물"], e.cast)
                if append:
                    if new.keys() & e.cast.keys():
                        raise Notice(
                            "이미 등록한 주연이 있어요. 설명을 덧붙이려면 인물설정을 선택해 주세요. 명단은 그대로 유지했어요."
                        )
                    new = {**e.cast, **new}
                apply_cast(e, new)
            if "인물설정" in opts:
                actor, value = opts["인물설정"]
                name = valid_name(actor)
                if name not in e.cast:
                    raise Notice(
                        "등장인물에 먼저 이름을 등록하세요. 기존 설정은 유지했어요."
                    )
                info = e.cast[name]["info"]
                e.cast[name]["info"] = info + "\n" + value if append and info else value
            for label, key in (
                ("제목", "title"),
                ("소개", "brief"),
                ("스토리", "plot"),
            ):
                if label in opts:
                    v = field_text(opts[label])
                    setattr(
                        e, key, v.replace("\n", " ") if key == "title" else opts[label]
                    )
            if "지문분량" in opts:
                e.writing = (
                    ""
                    if opts["지문분량"] == "-" and not (writing or long_field)
                    else opts["지문분량"]
                )
            if "출력토큰" in opts:
                e.output_tokens = opts["출력토큰"]
            if "기타" in opts:
                e.extra = (
                    ""
                    if opts["기타"] == "-" and not (writing or long_field)
                    else opts["기타"]
                )
            if "세계관" in opts:
                e.world = (
                    ""
                    if opts["세계관"] == "-" and not (writing or long_field)
                    else opts["세계관"]
                )
            if "사진" in opts:
                e.picture = backdrop(e.place, opts["사진"])
            if "유동성" in opts:
                if opts["유동성"] not in FREEDOM:
                    raise Notice("유동성은 하, 중, 상, 최상 중 하나예요.")
                e.freedom = opts["유동성"]
            if (
                e.state in ("scheduled", "live")
                and not e.announce
                and set(opts)
                & {"제목", "소개", "장소", "모집인원", "보상", "진행방식", "참가조건"}
            ):
                e.announce = "설정 변경"
            if writing and e.kind == STANDARD and e.state == "draft":
                e.composing = True
            # 제목·소개 등 단순 수정으로 실패한 유료 작업이 다시 실행되면 안 된다.
            if "모델" in opts and not stopped(e):
                self.unblock(e)
            else:
                e.version += 1
                if not stopped(e):
                    e.panel = True
            if e.composing and e.state == "draft":
                e.panel = False
            await save()
            self.track(e)
        if e.composing and e.state == "draft":
            return await show_writer(i, e, writing or next(iter(opts)))
        if long_field or writing:
            name = long_field or writing
            amount = size(e, name)
            if name == "인물설정":
                amount = f"{len(e.cast[valid_name(opts[name][0])]['info']):,}자"
            return await self.ok(
                i,
                f"**이벤트 #{eid} · {name}** {'이어서 저장' if append else '교체'} 완료 · 현재 {amount}",
                panel=e,
            )
        if e.composing:
            return await self.ok(
                i,
                f"**이벤트 #{eid}** 저장 완료 · `/이벤트 장문`에서 번호를 선택해 작성을 계속하세요.",
            )
        if e.state == "live":
            return await i.edit_original_response(
                content=f"**#{eid} 저장 완료** · {', '.join(opts)}\n기존 접수 유지 · {self.model_label(e)}",
                view=controls(e),
                allowed_mentions=NO_PINGS,
            )
        await self.ok(
            i,
            f"**이벤트 #{eid}** 설정을 저장했어요. {', '.join(opts)} · {self.model_label(e)}\n"
            "이전 지문 요약과 참여 알림 신청은 유지돼요. 승인 전 초안은 계속 관리실에만 보여요.",
            panel=e,
        )

    @ac.describe(
        번호="이벤트 찾기 또는 현황에 표시된 번호",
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
        설정: str | None = None,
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
        async with self.edit_claim(번호) as (e, save):
            if e.state in ("closed", "rejected", "finishing") or name not in e.cast:
                raise Notice("진행 전·진행 중인 이벤트의 주연 이름을 확인해 주세요.")
            refresh_drafts(e)
            if 설정:
                e.cast[name]["info"] = field_text(설정)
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
            e.version += 1
            if not stopped(e):
                e.panel = True
            e.warned_hook = False
            for r in e.rooms:
                r.warned_hook = False
            await save()
            self.track(e)
        await self.ok(
            i,
            f"**이벤트 #{번호}** · {plain(name, 40)}의 프로필과 배치를 저장했어요."
            + ("\n-# 관리실에 저장한 원본 사진을 유지해 주세요." if 사진파일 else ""),
        )

    @ac.describe(
        번호="종료된 이벤트의 역극 번호", 회차="생략하면 가장 최근에 마감된 회차"
    )
    async def history(
        self, i: discord.Interaction, 번호: Number, 회차: Number | None = None
    ):
        await self.guard(i)
        await i.response.defer(thinking=True, ephemeral=False)
        await self.db.get(번호)
        row = await self.db.summary(번호, 회차)
        if not row:
            raise Notice("저장된 회차가 없어요.")
        names = row["names"]
        legacy = names is None
        if legacy:
            names = list((await self.db.get(번호)).cast)
        body = (
            f"## 역극 #{번호} · {row['episode']}화\n"
            + roster_text(names, row["guests"])
            + ("\n-# 이전 버전 기록이라 현재 등록된 주연을 표시해요." if legacy else "")
            + "\n\n"
            + row["summary"]
        )
        for r in json.loads(row["notes"]):
            body += f"\n\n**{plain(r['장소'], 85)}** · {r['요약'] or '기록 없음'}"
        await self.send_pages(i, body)

    async def pin(self, e, choice):
        if choice == "서버 기본":
            cfg, _ = await self.db.config()
            e.model_locked = False
            e.model = choose(self.rp, cfg.get("model"))
            current_model(self.rp, e)
        else:
            e.model = fixed_model(self.rp, choice)
            e.model_locked = True
        refresh_drafts(e)

    @ac.describe(
        번호="기존 이벤트 번호",
        모델="무료는 자동 순환 · 단일 모델은 고정 · 유료는 운영자 부담",
    )
    @ac.choices(모델=EVENT_MODELS)
    async def change_model(self, i: discord.Interaction, 번호: Number, 모델: str):
        await i.response.defer(thinking=True, ephemeral=sensitive_options(i))
        await self.guard(i, admin=True)
        async with self.edit_claim(번호) as (e, save):
            writable(e)
            await self.pin(e, 모델)
            # 중단 상태와 기존 전송 인덱스를 보존한다. 새 모델로 임의 재호출하지 않는다.
            e.version += 1
            if not stopped(e):
                e.panel = not e.composing
            await save()
            self.track(e)
            hint = (
                "중단 상태 유지 · /이벤트 재개로 이어 가세요."
                if stopped(e)
                else "새로 생성하는 지문부터 적용돼요."
            )
        await self.ok(i, f"**#{번호}** · {self.model_label(e)} · {hint}", panel=e)

    @ac.describe(번호="회차·신청자·미처리 지문을 보존하고 시계를 정지할 번호")
    async def pause(self, i: discord.Interaction, 번호: Number):
        await i.response.defer(thinking=True, ephemeral=sensitive_options(i))
        await self.guard(i, admin=True)
        async with self.db.claim(번호) as (e, save):
            if e.state != "live" or e.closing or stopped(e):
                raise Notice("진행 중이고 마감하지 않은 회차만 정지할 수 있어요.")
            e.suspended_at = now()
            e.version += 1
            await save()
            self.track(e)
            from .event_discord import DELIVERY_ERRORS

            for room in e.rooms:
                if room.linked and not room.done:
                    try:
                        await self.api.once(
                            e,
                            await self.api.thread(e, room),
                            f"pause-{e.version}",
                            "⏸ **일시정지** · 이미 접수한 지문은 유지해요. 재개 안내를 기다려 주세요.",
                            save,
                            allowed_mentions=NO_PINGS,
                        )
                    except DELIVERY_ERRORS:
                        await self.api.warn(
                            f"#{e.eid} · 일시정지를 저장했지만 일부 진행 글에 안내하지 못했어요."
                        )
        await self.ok(
            i,
            f"**#{번호}** 일시정지 · 재개할 때까지 같은 회차와 포스트를 보존해요.",
            panel=e,
        )

    @ac.describe(
        번호="오류 또는 일시정지된 이벤트 번호. 이전 버전의 진행 기록도 유지해요",
        모델="생략하면 기존 모델 · 무료 자동 순환 또는 개별 고정 · 유료는 운영자 부담",
        남은분="지금부터 진행할 분량. 생략하면 중단 시간을 보정해요",
        장소="대표 진행 글을 옮길 실제 장소. 예시 · 하람고등학교 운동장. 그대로 입력 시 이동 안 함",
        포럼="새 진행 글의 대상 포럼. 생략하면 원래 대상 포럼",
        삭제확인="기존 글 삭제로 미접수 댓글 복구가 불가능할 때만 켜세요",
    )
    @ac.choices(모델=EVENT_MODELS)
    async def resume(
        self,
        i: discord.Interaction,
        번호: Number,
        모델: str | None = None,
        남은분: ac.Range[int, 1, 10080] | None = None,
        장소: str | None = None,
        포럼: discord.ForumChannel | None = None,
        삭제확인: bool = False,
    ):
        await i.response.defer(thinking=True, ephemeral=sensitive_options(i))
        await self.guard(i, admin=True)
        async with self.db.claim(번호) as (e, save):
            if e.state not in ("live", "scheduled", "missed") or e.closing:
                raise Notice(
                    "진행·예약·일정 경과 상태에만 쓸 수 있어요. 회차 마감 후에는 현황에서 다음 회차를 선택해 주세요."
                )
            if 모델:
                await self.pin(e, 모델)
            current_model(self.rp, e)
            label = (장소 or "").strip()
            auto = auto_forum_name(e.place)
            if 삭제확인 and e.rooms and e.rooms[0].source and not e.relocation:
                if label not in ("", "그대로", e.place) or 포럼:
                    raise Notice(
                        "이동은 끝났어요. 포럼과 장소를 비워 현재 글에서 재개하세요."
                    )
                await release_deleted_source(self.api, e)
            elif label == "그대로":
                if e.relocation or 포럼 or 삭제확인:
                    raise Notice(
                        "그대로는 복구 중인 글이나 포럼 변경과 함께 지정할 수 없어요."
                    )
            elif label or 포럼 or auto is not None or 삭제확인 or e.relocation:
                fid = e.relocation.get("forum", e.forum)
                if 포럼:
                    fid = self.api.forum(포럼.id, main=True).id
                elif auto and not e.relocation:
                    fid = file_forum(self.api, auto).id
                target = (
                    label
                    or e.relocation.get("place")
                    or ("" if auto is not None else e.place)
                )
                if target == "자동":
                    target = ""
                queue_relocation(e, fid, target, 삭제확인)
            if e.state == "live" and not (
                stopped(e)
                or e.relocation
                or e.retry
                or any(r.failures for r in e.rooms)
                or e.end <= now()
            ):
                raise Notice(
                    "이미 정상 진행 중이에요. 모델만 바꿀 때는 /이벤트 모델변경을 사용하세요."
                )
            resume_clock(e, now(), 남은분)
            self.unblock(e)
            await save()
            self.track(e)
            action = (
                "예약 유지"
                if e.state == "scheduled" and e.start > now()
                else "재개 요청"
            )
            where = e.relocation.get("place", e.place) or "AI가 현장 선택"
        await self.ok(
            i,
            f"**#{번호} · {e.episode}화 {action}** · {self.model_label(e)}\n"
            f"진행 장소 · {plain(where, 60)} · 종료 <t:{e.end}:F> · 기존 신청 {len(e.participants)}명\n"
            "아래 버튼에서 바로 수정할 수 있어요.",
            panel=e,
        )

    @staticmethod
    def unblock(e):
        if e.suspended_at:
            raise Notice("일시정지 중이에요. /이벤트 재개를 사용하세요.")
        if e.state == "live" and not e.closing and e.end <= now() and stopped(e):
            raise Notice(
                "기존 종료 시각이 지났어요. /이벤트 재개에서 남은분을 지정해 주세요."
            )
        e.retry_routes = bool(e.deferred) and e.state == "live"
        for r in e.rooms:
            r.retry = r.failures = r.failed_at = 0
        e.change()

    @ac.describe(번호="실패한 장소나 공지가 있는 역극 번호")
    async def retry(self, i: discord.Interaction, 번호: Number):
        await self.guard(i)
        await i.response.defer(thinking=True, ephemeral=False)
        async with self.db.claim(번호) as (e, save):
            if not (e.retry or e.deferred or any(r.failures for r in e.rooms)):
                raise Notice("재시도할 작업이 없어요.")
            self.unblock(e)
            await save()
            self.track(e)
        await self.ok(
            i,
            f"**이벤트 #{번호}** · 실패한 작업의 재처리를 예약했어요. · {SCENE_REV}",
            panel=e,
        )

    @ac.describe(
        번호="오류가 표시된 이벤트의 번호",
        장소="복구할 수 없는 장소 이름",
        확인="미처리 지문을 제외하고 마지막 기록으로 마감",
    )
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

    @ac.describe(
        종류="배경 또는 효과의 분류",
        검색어="선택 · Openverse에 보낼 구체적인 검색어, 영문 권장",
        파일="선택 · 검색 없이 직접 등록할 PNG, JPEG, WEBP 사진",
        주소="선택 · 직접 만든 사진의 HTTPS 이미지 주소. 기간 제한이 있는 링크는 파일로 등록",
    )
    @ac.choices(종류=[ac.Choice(name=x, value=x) for x in PHOTOS])
    async def photos(
        self,
        i: discord.Interaction,
        종류: str,
        검색어: str = "",
        파일: discord.Attachment | None = None,
        주소: str = "",
    ):
        cfg, _ = await self.guard(i)
        await i.response.defer(thinking=True, ephemeral=False)
        self.api.photos = cfg.get("photos", {})
        if 주소.strip():
            if 파일 or 검색어:
                raise Notice("주소, 파일, 검색어 중 하나만 선택해 주세요.")
            # URL은 Discord 이미지 프록시에서만 연다. 봇이 외부 주소를 내려받지 않는다.
            rows = [
                {
                    "id": secrets.randbelow(900000000) + 100000000,
                    "tag": 종류,
                    "url": image_url(주소.strip()),
                    "source": "주소 등록",
                    "artist": "운영진",
                }
            ]
            self.remember_art(rows)
        elif 파일:
            if (
                검색어
                or 파일.content_type not in ("image/png", "image/jpeg", "image/webp")
                or not 파일.width
                or 파일.size > i.guild.filesize_limit
            ):
                raise Notice(
                    "검색어는 비워 두고 서버의 첨부 한도 안에서 PNG·JPEG·WEBP 이미지 한 장을 올려 주세요."
                )
            post = await i.channel.send(
                f"**{종류} 사진 원본** · 사용 중에는 이 글을 삭제하지 마세요.",
                file=await 파일.to_file(),
                allowed_mentions=NO_PINGS,
            )
            rows = [
                {
                    "id": secrets.randbelow(900000000) + 100000000,
                    "tag": 종류,
                    "url": image_url(post.attachments[0].url),
                    "source": "직접 등록",
                    "channel": i.channel.id,
                    "message": getattr(post, "id", 0),
                    "artist": "운영진",
                }
            ]
            self.remember_art(rows)
        else:
            rows = await self.find_art(종류, 검색어)
        await i.edit_original_response(
            content="**사진 후보** · 출처와 이용 조건, 인물 유무를 확인하세요. /이벤트 사진관리에서 승인과 사진 번호를 선택해야 사용돼요.",
            embeds=[photo_embed(x) for x in rows],
            allowed_mentions=NO_PINGS,
        )

    def remember_art(self, rows):
        for row in rows:
            # 같은 번호가 다른 사진이나 분류를 덮어쓰는 일을 막는다.
            while True:
                key = str(row["id"])
                old = self.candidates.get(key) or self.api.photos.get(key)
                if not old or (old["url"], old["tag"]) == (row["url"], row["tag"]):
                    break
                row["id"] = secrets.randbelow(900000000) + 100000000
            self.candidates.pop(key, None)
            self.candidates[key] = row
        self.candidates = dict(list(self.candidates.items())[-100:])

    async def find_art(self, tag, query="", *, automatic=False):
        rows = await self.pictures.find(tag, query, automatic=automatic)
        self.remember_art(rows)
        return rows

    @ac.describe(
        처리="후보 승인·사용 취소 또는 현재 승인 목록 확인",
        사진번호="사진검색의 숫자. 목록을 고르면 생략 가능",
    )
    async def photo_manage(
        self,
        i: discord.Interaction,
        처리: Literal["인물 없는 사진 승인", "승인 취소", "목록", "정보"],
        사진번호: Number | None = None,
    ):
        cfg, rev = await self.guard(i)
        await i.response.defer(thinking=True, ephemeral=False)
        photos = cfg.setdefault("photos", {})
        key = str(사진번호)
        if 처리 == "목록":
            return await self.send_pages(
                i,
                "**승인 사진**\n"
                + ("\n".join(f"{x['tag']} · {k}" for k, x in photos.items()) or "없음"),
            )
        if 처리 == "정보":
            if key not in photos:
                raise Notice("목록에서 승인 번호를 확인해 주세요.")
            return await i.edit_original_response(
                content="승인 사진 정보",
                embed=photo_embed(photos[key]),
                allowed_mentions=NO_PINGS,
            )
        if 처리 == "승인 취소":
            if not photos.pop(key, None):
                raise Notice("등록되지 않은 사진이에요.")
        else:
            if key not in self.candidates:
                raise Notice(
                    "최근 검색한 사진 번호를 입력해 주세요. 재시작했다면 다시 검색해 주세요."
                )
            if key in photos and photos[key]["url"] != self.candidates[key]["url"]:
                raise Notice(
                    "이미 다른 사진이 쓰는 번호예요. 사진검색으로 다시 확인해 주세요."
                )
            photos[key] = self.candidates[key]
        await self.db.configure(cfg, rev)
        self.api.photos = photos
        await self.ok(i, f"**{처리}** · 사진 {key} · 승인된 사진 {len(photos)}개")

    async def send_pages(self, i, text, private=False):
        parts = [p for p in pages(text) if p.strip()]
        await self.ok(i, parts[0])
        for part in parts[1:]:
            if private or sensitive_options(i):
                await i.followup.send(part, ephemeral=True, allowed_mentions=NO_PINGS)
            else:
                await i.channel.send(part, allowed_mentions=NO_PINGS)

    def admin_room(self, i):
        if (
            not in_management(i, self.api.cfg)
            or not i.user.guild_permissions.administrator
        ):
            raise Notice(
                "서버 관리자가 관리실 또는 관리 카테고리에서 실행할 수 있어요."
            )
        if not self.db:
            raise Notice(
                "서버 설정을 저장할 수 없어요. 기존 DATABASE_URL과 Render 로그를 확인해 주세요."
            )

    async def help(self, i: discord.Interaction):
        if not in_management(i, self.api.cfg):
            raise Notice("관리실 또는 관리 카테고리에서 열어 주세요.")
        await i.response.send_message(
            "## 이벤트 운영 순서\n"
            "**1 · 처음 한 번**  `/이벤트 설정`에서 관리역할·공지와 미니알림·스탠다드알림을 선택해요. 같은 역할이면 알림역할로 한 번에 지정해요.\n"
            "**2 · 기획**  `/이벤트 미니`는 AI가 초안을 써요. 스탠다드는 두 방법 중 하나로 만들어요.\n"
            "• **완성 TXT**  `/이벤트 원고`에서 제목과 파일만 올리면 바로 검토판이 열려요. `/이벤트 스탠다드`의 원고 칸도 같아요. 제목 외 설정은 파일을 따라요.\n"
            "필수 [소개] [시작] [종료] [장소] [등장인물] [스토리]\n"
            "선택 [기타] [세계관] [유동성] [모델] [포럼] [접수시간] [장소수] [턴방식] [묶음수] [행동줄] [대사줄] [선작성] [지문사진] [사진] [지문양식] [들여쓰기] [지문분량] [출력토큰] [모집인원] [참가조건] [진행방식] [보상]\n"
            "• **즉석 작성**  `/이벤트 스탠다드`에 제목만 넣고 순서대로 답하세요. `/이벤트 장문`에서 이어 쓴 뒤 **제작 완료**를 눌러요.\n"
            "일정은 한국 기준 `2027-01-02 19:30`, 주연은 `가람|교사|0000`처럼 한 줄에 한 명씩 적어요. 소개는 공개돼요.\n"
            "**3 · 모집**  `/이벤트 사진검색` → `사진관리`로 인물 없는 사진을 승인해요. "
            "`/이벤트 현황`에 번호를 넣으면 검토·승인할 수 있어요. 수정은 /이벤트 수정에서 번호만 고르면 돼요. "
            "관리 역할이 필요하고 스탠다드 승인·일정 확정은 서버 관리자만 가능해요.\n"
            "[포럼] 대상 포럼명과 [장소] 자동을 함께 쓰면 시작 시 첫 장소를 정하고 공고에 링크를 붙여요.\n"
            "**4 · 진행**  `/이벤트 일시정지` · `/이벤트 재개`로 같은 회차를 이어 가요. `/이벤트 모델변경`은 이 이벤트에만 적용돼요. 이동은 AI가 결정하며 `/이벤트 이동`으로 직접 경로를 열 수도 있어요. 문제가 생기면 `포럼정책`과 `장소지정`을 확인하고 `재시도`하세요.\n"
            "기존 이벤트는 /이벤트 업데이트에서 번호를 선택해요. 진행·정지 중에는 **항목 편집**에서 긴 원문과 인물 설정을 고쳐요. **표현 양식**에서 기본·자동·직접, 들여쓰기와 출력 토큰을 바꿔요. 직접 양식은 지문 설정의 문체와 분량 칸에 적어요. 시간·지문·혼합 중 선택. 0초는 지문 도착 시 진행, 줄 수 0은 자동이에요. 마감 전 댓글이 바뀌면 선작성 비용이 추가될 수 있어요.\n"
            "게시된 주연 지문은 관리자가 메시지 링크를 복사해 /이벤트 지문수정 → 원문 편집으로 고쳐요.\n"
            "**5 · 마감**  정시 또는 `지금 회차 마감` 후 자동 요약돼요. 다음 화를 열거나 `완결 확정`을 눌러요.\n"
            "**자동화**  `/이미지 설정`에서 장면 사진 범위와 간격을 정해요. 지문사진에 자동·Pillow·혼합·허가·없음·종류·승인 번호·등록 주소를 쓸 수 있어요. Pillow는 검색 없이 매 지정 턴에 효과나 분위기 컷만 그려요. `/서버정보 설정`에서 회의 요약과 제안 수를 지정하세요.\n"
            "**기록 찾기**  `/이벤트 찾기`로 번호를 찾고 `/이벤트 요약`으로 장소별 내용을 읽어요. "
            "참여자는 `/역극조회`로 게시된 기록을 검색해요. `/이벤트 삭제`는 종료 건을 휴지통에 넣어요. /운영 공고수정으로 기존 공고를 갱신해요.",
            ephemeral=False,
            allowed_mentions=NO_PINGS,
        )

    @ac.describe(
        검색어="번호(#12)·제목·주연 일부 · 비우면 전체",
        상태="선택한 상태만 표시",
        페이지="8개씩 표시 · 기본 1",
    )
    @ac.choices(상태=[ac.Choice(name=label, value=key) for key, label in NAMES.items()])
    async def find(
        self,
        i: discord.Interaction,
        검색어: str = "",
        상태: str | None = None,
        페이지: Number = 1,
    ):
        await self.guard(i)
        await i.response.defer(thinking=True, ephemeral=sensitive_options(i))
        rows = await self.db.search_runs(검색어.strip(), 상태, (페이지 - 1) * 8)
        lines = [f"## 이벤트 찾기 · {페이지}쪽"]
        for row in rows[:8]:
            names = plain(", ".join(row["names"]), 92)
            lines.append(
                f"**#{row['eid']} · {plain(row['title'], 55)}**  {row['episode']}화 · {NAMES[row['state']]}\n{names}"
            )
        if len(rows) > 8:
            lines.append(f"다음 목록은 페이지에 {페이지 + 1}을 입력하세요.")
        if not rows:
            lines.append("맞는 이벤트가 없어요. 검색어·상태·쪽수를 확인해 주세요.")
        view = discord.ui.View(timeout=None)
        for row in rows[:8]:
            if row["state"] != "waiting":
                continue
            eid = row["eid"]
            # 일정 모달은 클릭 시 최신 원고와 권한을 다시 조회한다.
            button = discord.ui.Button(
                label=f"#{eid} · {int(row['episode']) + 1}화 일정 수정",
                style=discord.ButtonStyle.primary,
                custom_id=f"academy-event:{eid}:0:dates",
            )
            view.add_item(Control(button, eid, 0, "dates"))
        lines.append("-# /이벤트 현황에 번호를 넣으면 관리 버튼이 열려요.")
        await i.edit_original_response(
            content=clip("\n".join(lines), 1900),
            allowed_mentions=NO_PINGS,
            **({"view": view} if view.children else {}),
        )

    @ac.describe(
        번호="완결·취소한 역극 번호 · 먼저 번호만 입력해 대상을 확인하세요",
        확인="첫 실행은 비워 두세요. 삭제할 때 안내된 문구를 직접 입력하세요",
    )
    async def delete(self, i: discord.Interaction, 번호: Number, 확인: str = ""):
        await self.guard(i, admin=True)
        await i.response.defer(thinking=True, ephemeral=sensitive_options(i))
        from operations.records import remove

        await remove(self.bot.ops, i, 번호, "이벤트 기록 정리", 확인, event_only=True)

    @ac.describe(
        채널="게시할 텍스트 채널 선택 · 비우면 현재 설정 확인",
        대상="선택한 범위만 변경 · 기본은 두 종류 모두",
        끄기="선택한 범위의 자동 게시 중단",
    )
    async def records(
        self,
        i: discord.Interaction,
        채널: discord.TextChannel | None = None,
        대상: Literal["전체", "이벤트", "일반 역극"] = "전체",
        끄기: bool = False,
    ):
        self.admin_room(i)
        await i.response.defer(thinking=True, ephemeral=False)
        pref = await self.db.preferences()
        if 채널 and 끄기:
            raise Notice("기록 채널 지정과 끄기 중 한 가지만 선택해 주세요.")
        if 채널:
            check_record_channel(i.guild, 채널)
        if 채널 or 끄기:
            target = 0 if 끄기 else 채널.id
            if 대상 != "일반 역극":
                pref["event_channel"] = target
            if 대상 != "이벤트":
                pref["npc_channel"] = target
            await self.db.set_channels(pref["event_channel"], pref["npc_channel"])

        def display(cid):
            return f"<#{cid}>" if cid else "꺼짐"

        await self.ok(
            i,
            "## 종료 요약 채널\n"
            f"**이벤트**  {display(pref['event_channel'])} · 회차 마감 시\n"
            f"**일반 역극**  {display(pref['npc_channel'])} · 새로 시작한 장면부터\n"
            "채널을 읽을 수 있는 사람에게 줄거리와 캐릭터 이름이 공개돼요. "
            "기존 글은 이동하지 않아요. `/역극조회`에서 이름이나 번호로 찾을 수 있어요.",
        )

    @ac.describe(
        번호="게시 실패가 안내된 역극 번호", 회차="이벤트의 해당 회차 · 일반 역극은 1"
    )
    async def retry_record(
        self, i: discord.Interaction, 번호: Number, 회차: Number = 1
    ):
        self.admin_room(i)
        await i.response.defer(thinking=True, ephemeral=sensitive_options(i))
        await self.db.retry_post(번호, 회차)
        await self.ok(
            i, f"역극 #{번호} · {회차}화 중 보내지 못한 부분의 게시를 다시 예약했어요."
        )

    @ac.describe(
        번호="역극의 # 뒤 숫자 · 일반 역극과 이벤트 모두 검색",
        캐릭터="이름 일부로 출연한 역극 찾기",
        회차="이벤트의 특정 회차 · 일반 역극은 1",
        페이지="한 번에 8개 · 기본 1",
    )
    async def lookup(
        self,
        i: discord.Interaction,
        번호: Number | None = None,
        캐릭터: str = "",
        회차: Number | None = None,
        페이지: Number = 1,
    ):
        if i.guild_id != self.api.cfg.guild:
            raise Notice("이 서버에서만 기록을 확인할 수 있어요.")
        private = sensitive_options(i)
        await i.response.defer(thinking=True, ephemeral=private)
        lines = []
        query = 캐릭터.strip()
        scene = self.rp.engine.scenes.get(i.channel_id)
        if scene and not 회차 and 페이지 == 1 and (번호 is None or 번호 == scene.rid):
            names = [a.name for a in scene.cast]
            if not query or any(query.casefold() in n.casefold() for n in names):
                lines.append(
                    f"**이 글에서 진행 중 · #{scene.rid or scene.start}**\n{roster_text(names, scene.guests)}"
                )
        if not self.db:
            return await self.ok(i, "\n".join(lines) or "기록 DB가 연결되지 않았어요.")
        if i.channel_id in self.rp.event_threads and 페이지 == 1:
            active_id = await self.db.owner(i.channel_id)
            if active_id and (번호 is None or 번호 == active_id):
                e = await self.db.get(active_id)
                if e.state in ("live", "scheduled") and (
                    회차 is None or 회차 == e.episode
                ):
                    names = [
                        n
                        for r in e.rooms
                        if r.thread == i.channel_id and r.linked
                        for n in r.leads
                    ]
                    if not query or any(
                        query.casefold() in n.casefold() for n in names
                    ):
                        lines.append(
                            f"**이 글의 역극 #{e.eid} · {e.episode}화 · {NAMES[e.state]}**\n{roster_text(names, [])}"
                        )
        staff = False
        if in_management(i, self.api.cfg):
            cfg, _ = await self.db.config()
            staff = i.user.guild_permissions.administrator or any(
                r.id in cfg.get("managers", [cfg.get("manager")]) for r in i.user.roles
            )
        allowed = None
        if not staff:
            allowed = []
            audience = Audience(i.user, i.channel, personal=private)
            for ch in i.guild.text_channels:
                p = ch.permissions_for(i.user)
                if p.view_channel and p.read_message_history and readable(ch, audience):
                    allowed.append(ch.id)
        rows = await self.db.lookup(번호, 회차, query, allowed, (페이지 - 1) * 8)
        detail = len(rows) == 1 and (번호 or 회차)
        for row in rows[:8]:
            tag = f"#{row['eid']}" + (
                f" · {row['episode']}화" if row["kind"] != "NPC" else ""
            )
            heading = f"**{tag}  {plain(row['title'], 55)}** · {row['kind']}"
            if row["message"]:
                heading += (
                    f"  [요약 열기]({link(i.guild_id, row['channel'], row['message'])})"
                )
            elif row["channel"]:
                heading += " · 게시 대기"
            else:
                heading += " · 내부 기록"
            cast = roster_text(row["names"], row["guests"])
            if row["legacy"]:
                heading += " · 구버전 현재 명단"
            lines.append(heading + "\n" + (cast if detail else clip(cast, 125)))
            if detail and row["public_text"]:
                lines.append(row["public_text"])
        if len(rows) > 8:
            lines.append(f"다음 목록은 페이지에 {페이지 + 1}을 입력해 주세요.")
        elif not lines:
            lines.append(
                "열람 가능한 기록이 없어요. 이름이나 번호를 확인해 주세요. 진행 중인 이벤트는 관리실의 `/이벤트 찾기`에 나와요."
            )
        elif not detail:
            lines.append(
                "-# 번호와 회차를 함께 입력하면 당시 명단 전체와 요약을 볼 수 있어요."
            )
        await self.send_pages(
            i, f"## 역극 기록 · {페이지}쪽\n" + "\n\n".join(lines), private=private
        )

    @ac.describe(
        보유자="캐릭터 보유자 역할 · 이미 가진 회원에게는 자동 지급 생략",
        학생="함께 줄 학생 역할",
        요괴="함께 줄 요괴 역할",
    )
    async def review_roles(
        self,
        i: discord.Interaction,
        보유자: discord.Role | None = None,
        학생: discord.Role | None = None,
        요괴: discord.Role | None = None,
    ):
        if (
            not in_management(i, self.api.cfg)
            or not i.user.guild_permissions.administrator
        ):
            raise Notice(
                "관리실 또는 관리 카테고리에서 서버 관리자만 실행할 수 있어요."
            )
        await i.response.defer(thinking=True, ephemeral=False)
        selected = (보유자, 학생, 요괴)
        ids = self.bot.service.role_ids
        if any(selected):
            self.admin_room(i)
            if not all(selected):
                raise Notice(
                    "변경하려면 보유자·학생·요괴를 모두 골라 주세요. 현재 상태 확인은 세 칸을 비워 두세요."
                )
            ids = [r.id for r in selected]
        roles = review_roles(i.guild, ids)
        if self.db:
            cfg, _ = await self.db.config()
            if set(cfg.get("managers", [cfg.get("manager")])).intersection(
                r.id for r in roles
            ):
                raise Notice("이벤트를 관리하는 역할은 자동 지급 역할로 쓸 수 없어요.")
        if any(selected):
            await self.db.set_roles(ids)
            self.bot.service.role_ids = ids
        await self.ok(
            i,
            f"## 검사 통과 역할 · {'지정 완료' if any(selected) else '현재 설정'}\n"
            f"보유자 <@&{roles[0].id}> · 학생 <@&{roles[1].id}> · 요괴 <@&{roles[2].id}>\n"
            "신청서 작성자에게 보유자 역할이 없을 때만 세 역할 중 빠진 것을 부여해요.",
        )
