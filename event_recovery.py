"""진행 중인 회차의 시계·입력 구간 및 진행 글 복구. 신청 공고 ID를 재발급하지 않는다."""

from __future__ import annotations

from dataclasses import replace

import discord

from ai import Notice
from service import NO_PINGS, plain

from .event_discord import link
from .event_routes import auto_forum_name, key, scene_place

PAUSED = 253402300799


def stopped(e):
    active = [r for r in e.rooms if r.linked and not r.done]
    return bool(
        e.suspended_at
        or e.retry == PAUSED
        or (active and all(r.retry == PAUSED for r in active))
    )


def resume_clock(e, t, minutes=None):
    """마감된 입력은 원래 시각으로 재수집한다. 수동 정지 시에만 열려 있던 구간을 늘린다."""
    if e.state not in ("live", "scheduled", "missed") or e.closing:
        raise Notice(
            "예약·일정 경과 또는 진행 중인 회차만 재개해요. 마감한 회차는 현황에서 다음 회차를 선택해 주세요."
        )
    if e.state != "live":
        if e.state == "missed" or t >= e.end:
            length = max(60, e.end - e.start)
            e.start, e.end = t, t + length
        if minutes:
            e.end = max(e.start, t) + minutes * 60
        e.state = "scheduled"
        return
    manual = e.suspended_at
    frozen = manual
    if not frozen and stopped(e):
        # 구버전에는 실패 시각이 없다. 마지막 접수 마감이 남아 있으면 그 시점부터 보전한다.
        frozen = max(
            (
                r.failed_at or r.deadline
                for r in e.rooms
                if r.linked and not r.done and r.failures
            ),
            default=0,
        )
    elapsed = max(0, t - frozen) if frozen else 0
    until = t + minutes * 60 if minutes else e.end + elapsed
    if until <= t:
        raise Notice(
            "기존 종료 시각이 지났어요. /이벤트 재개에서 남은분을 지정해 주세요."
        )
    if manual:
        for r in e.rooms:
            if not r.done and r.deadline > manual and not r.failures and not r.pending:
                r.deadline = min(until, r.deadline + elapsed)
    e.paused_seconds += elapsed
    e.end = until
    e.suspended_at = 0
    e.announce = "재개"
    e.sent = 0


async def release_deleted_source(api, e):
    """이동 후 원본 글의 마지막 구간을 못 읽을 때, 삭제 확인과 Discord의 404가 모두 필요하다."""
    room = e.rooms[0]
    if room.pending or not room.source or room.done:
        raise Notice("기존 전송을 먼저 마쳐 주세요.")
    await api.thread(e, room)
    try:
        await api.bot.fetch_channel(room.source["thread"])
    except discord.NotFound:
        room.source = {}
        room.after = room.deadline = room.cursor = 0
        room.preview = {}
        room.cue = {}
        return
    except discord.HTTPException:
        raise Notice(
            "이전 글의 삭제를 확인할 수 없어요. 권한과 연결을 확인하세요."
        ) from None
    raise Notice("이전 글이 남아 있어요. 삭제확인을 끄고 현재 글에서 재개하세요.")


def queue_relocation(e, forum, place="", missing=False):
    """재개 요청만 먼저 저장하고 시계 작업에서 글·링크 양쪽을 순서대로 확인한다."""
    if e.relocation:
        task = e.relocation
        if missing:
            task["missing"] = True
        if (place and place != task["place"]) or forum != task["forum"]:
            # 아직 쓰기 전인 AI 선택 실패나 권한 문제는 관리자가 지정해 복구할 수 있다.
            if e.openings or any(not x.linked for x in e.rooms):
                raise Notice(
                    "생성 결과가 남아 있어요. 현황에서 글을 확인한 뒤 재시도하거나 장소지정을 사용하세요."
                )
            task["place"] = scene_place(place) if place else task["place"]
            task["forum"] = forum
        return
    if place:
        place = scene_place(place)
    if not e.rooms:
        if place:
            e.place = place
        e.forum = forum
        e.auto_scene = True
        return
    old = e.rooms[0]
    if (
        old.done
        or old.source
        or old.pending.get("index", 0)
        or old.pending.get("sending")
    ):
        raise Notice(
            "마감했거나 이전 지문 처리 중인 장소예요. 먼저 기존 장소에서 전송을 마쳐 주세요."
        )
    if any(key(r.place) == key(place) for r in e.rooms[1:]):
        raise Notice("이미 열린 목적지로 가려면 /이벤트 이동을 이용해 주세요.")
    if not missing and key(place) == key(old.place) and forum == old.forum:
        return
    e.relocation = {
        "old": old.thread,
        "place": place,
        "forum": forum,
        "missing": missing,
    }
    e.auto_scene = True


async def ensure_location(engine, e, save, t):
    api, ai = engine.api, engine.ai
    if not e.relocation:
        if not e.rooms and auto_forum_name(e.place) is not None:
            e.auto_scene = True
            f = api.forum(e.forum, main=True)
            e.place = await ai.location(e, f.name)
            await save()
        if not e.rooms or not e.signup:
            await api.ensure_primary(e, save)
        return
    task = e.relocation
    old = e.rooms[0]
    if old.thread != task["old"]:
        raise Notice("진행 글이 이미 바뀌었어요. 기존 대화를 확인해 주세요.")
    f = api.forum(task["forum"], main=True)
    if not task["place"]:
        task["place"] = await ai.location(e, f.name, old.recent)
        await save()
    place = task["place"]
    if any(r.linked and key(r.place) == key(place) for r in e.rooms[1:]):
        raise Notice("이미 진행 중인 장소예요. 다른 장소명을 지정해 주세요.")
    origin = None
    try:
        origin = await api.thread(e, old)
    except discord.NotFound:
        if not task["missing"]:
            raise Notice(
                "기존 포스트가 사라졌어요. 미처리 댓글을 복원할 수 없는 경우에만 재개에서 삭제확인을 켜 주세요."
            ) from None
    if origin and not e.migrated and e.signup:
        from .recruitment import voters

        try:
            before = await api.signup(e)
            e.participants = list(dict.fromkeys(e.participants + await voters(before)))
        except discord.NotFound:
            if not task["missing"]:
                raise
    e.migrated = True
    # 새 장소는 아직 접수하지 않는다. 전송 중 중단돼도 같은 작업 표식으로 재연결한다.
    dest = await api.create(e, place, [], e.picture, save)
    if dest.thread == old.thread:
        raise Notice("복구할 목적지가 기존 진행 글과 같아요.")
    dst = await api.thread(e, dest)
    marker = f"resume-{e.eid}-{old.thread}-{dest.thread}"
    if origin:
        await api.once(
            e,
            dst,
            marker + "-in",
            f"[이전 장면]({link(api.cfg.guild, old.thread, old.after or old.anchor)}) · 새 접수 안내부터 이어서 작성해 주세요.",
            save,
            allowed_mentions=NO_PINGS,
        )
        await api.once(
            e,
            origin,
            marker + "-out",
            f"### ↗ [이어서 진행 · {plain(place, 60)}]({link(api.cfg.guild, dest.thread, dest.anchor)})\n이 글의 접수를 멈추고 이동합니다.",
            save,
            allowed_mentions=NO_PINGS,
        )
    # 기존 방의 기억, 발송 인덱스, 인물, 마지막 접수 경계를 한 트랜잭션에서 인계한다.
    new = replace(
        old,
        thread=dest.thread,
        forum=dest.forum,
        place=place,
        anchor=dest.anchor,
        reused=dest.reused,
        hook=0,
        warned_hook=False,
        retry=0,
        failures=0,
        failed_at=0,
        cue={},
        preview={},
        check_at=0,
    )
    if old.after and not old.pending and origin:
        new.source = {"thread": old.thread, "forum": old.forum, "hook": old.hook}
        new.deadline = min(old.deadline, t)
    elif not origin and not old.pending:
        new.after = new.deadline = new.cursor = 0
    e.rooms.remove(dest)
    e.rooms[0] = new
    for pending in e.deferred:
        if pending["origin"] == old.thread:
            pending["origin"] = new.thread
    e.place, e.forum, e.signup = place, new.forum, new.anchor
    e.active_thread = new.thread
    e.place_label = ""
    e.openings.pop(key(place), None)
    e.relocation = {}
    await save()
    engine.track(e)
