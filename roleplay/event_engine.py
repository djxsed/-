"""회차와 장소별 마감 시계. 한 회차의 여러 포스트에서 동시에 받으며 요약 후에는 관리실의 결정을 기다린다."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import secrets
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import UTC, datetime
from types import SimpleNamespace

import discord

from ai import Notice, digest
from discord_traffic import retry_seconds
from service import NO_PINGS, plain

from .artwork import Pictures
from .bulletin import Bulletins
from .event_acting import accent_pages, actor_script
from .event_ai import (
    SCENE_REV,
    Director,
    cast_of,
    clean,
    clip,
    current_model,
    field_text,
    minutes,
    pages,
    ranges,
    weekends,
    world,
)
from .event_discord import (
    DELIVERY_ERRORS,
    MINI,
    STANDARD,
    Forum,
    check_record_channel,
    collect,
    link,
    report_text,
)
from .event_memory import remember_turn
from .event_performance import battle_page, remember_battle
from .event_recovery import PAUSED, ensure_location, queue_relocation
from .event_routes import auto_forum_name, key
from .event_scene import major_beat, performance_profiles, staged
from .event_store import Archive, Event, now
from .event_style import format_parts, has_sound, take_order
from .event_timing import (
    PREPARE_SECONDS,
    RESCAN,
    configure_window,
    reactive,
    room_alarm,
    seconds,
    threshold,
    window_text,
)
from .play import send_scene
from .rates import MODELS

log = logging.getLogger("academy")


def permanent_issue(exc):
    return isinstance(exc, Notice) and any(
        word in str(exc)
        for word in (
            "하루 무료 요청 한도",
            "OPENROUTER_API_KEY",
            "OPENAI_API_KEY",
            "무료 요청을 허용하지",
            "NPC_MODELS",
            "OpenAI HTTP 401",
            "OpenAI HTTP 403",
        )
    )


def problem(exc):
    if isinstance(exc, Notice):
        return clip(str(exc), 340)
    if isinstance(exc, discord.Forbidden):
        return "채널·스레드 전송, 기록 보기, 반응 권한을 확인해 주세요."
    if isinstance(exc, discord.NotFound):
        return "포스트나 첫 글이 사라졌어요. 해당 장소를 확인해 주세요."
    return f"처리 오류({type(exc).__name__}) · 서버 연결과 설정을 확인해 주세요."


def notification_role(cfg, kind):
    """기존 단일 역할은 미니와 분리 설정 전 스탠다드가 함께 사용한다."""
    if kind == STANDARD:
        return cfg.get("standard_notify", cfg["notify"])
    return cfg["notify"]


def new_event(
    cfg,
    kind,
    *,
    title,
    brief,
    plot,
    cast,
    place,
    extra="",
    model=None,
    forum=None,
    composing=False,
    **kwargs,
):
    world(cfg["world"])

    def draft_field(text):
        return "" if composing and not text else field_text(text)

    return Event(
        kind=kind,
        title=field_text(title).replace("\n", " "),
        brief=draft_field(brief),
        plot=draft_field(plot),
        composing=composing,
        panel=not composing,
        cast=deepcopy(cast),
        place=draft_field(place).replace("\n", " "),
        forum=forum or cfg["forum"],
        category=cfg.get("category") or 0,
        notify=notification_role(cfg, kind),
        news=cfg["news"],
        model=model or cfg["model"],
        world=cfg["world"],
        extra=extra.strip(),
        **kwargs,
    )


def shuffle_time(cfg):
    return now() + random.randint(cfg["low"] * 86400, cfg["high"] * 86400)


def restart(e):
    """다음 회차도 같은 포스트와 배치, 누적 기억을 이어 간다."""
    e.episode += 1
    e.suspended_at = e.paused_seconds = 0
    e.closing = False
    e.closing_reason = e.proposal = ""
    e.cut = 0
    e.performed.clear()
    e.guests.clear()
    e.public_text = ""
    for r in e.rooms:
        r.last_twist = -10
        r.after = r.turns = r.retry = r.failures = r.idle = r.slow = r.deadline = 0
        # 전원 이동이 끝난 이전 장소에 다음 화를 다시 열지 않는다.
        r.done = bool(not r.leads and any(x.leads for x in e.rooms if x.linked))
        r.pending = {}
        r.cue = {}
        r.source = {}
        r.public_log = ""
        r.entry = ""
        r.failed_at = r.cursor = r.span = r.check_at = 0
        r.instant = False
        r.preview = {}
        r.pace = "일반"
    e.window_update = False
    e.change("scheduled")
    e.announce = "일정 확정"


def event_dialogue(e, r, out, final):
    """지문과 전송 진행 상태를 묶어 먼저 저장한다. 웹훅 이름은 운영진의 명단에서만 고른다."""
    messages = []
    from .recruitment import public_place

    if not r.after:
        place = (
            e.place_label if e.rooms and r is e.rooms[0] and e.place_label else r.place
        )
        messages.append(["", f"## {plain(public_place(place), 65)} · {e.episode}화"])
    slow = 0 if out["progress"] else r.slow + 1
    clue = clean(take_order(out["clue"])[1], 260)
    hint = (
        clue
        if not staged(e)
        and not final
        and not out["finished"]
        and (slow >= 2 or (r.turns + 1) % 5 == 0)
        else ""
    )
    roles = actor_script(e, r, out, hint)
    sound = not any(has_sound(p["action"] + "\n" + p["speech"]) for p in roles)
    profiles = performance_profiles(
        e.cast, {p["name"] for p in roles if p["name"] in e.cast}
    )
    previous = r.recent
    for part in roles:
        name = part["name"]
        if name not in r.leads or name not in e.cast:
            continue
        move = clean(part["action"])
        speech = clean(part["speech"])
        for body in format_parts(
            e,
            move,
            speech,
            previous=previous,
            sound=sound,
            impact_sound=out.get("impact_sound", "")
            if name == out.get("combat_actor")
            else "",
        ):
            if has_sound(body):
                sound = False
            for page in pages(body, 1660):
                rendered = battle_page(
                    page,
                    profiles.get(name, ""),
                    part.get("kind", ""),
                    out.get("combat_actor") == name,
                    e.indent,
                )
                messages.append([name, rendered])
            previous = body
    accent_pages(e, r, out, messages, profiles)
    note = out["note"]
    if not out["roles"] and roles:
        # 해설에서 버린 문장·다른 인물의 행동이 다음 턴의 확정 사실로 살아나지 않게 한다.
        note = " ".join(take_order(p["action"])[1] for p in roles).strip() or r.note
    interval = minutes(e.timers, out["pace"], out["minutes"])
    if out.get("short_window"):
        interval = min(interval, random.randint(3, 5))
    return {
        "messages": [
            [name, page]
            for name, body in messages
            for page in pages(body)
            if page.strip()
        ],
        "index": 0,
        "focus": next((name for name, _ in messages if name), ""),
        "combat_visual": bool(out.get("combat_actor") and roles),
        "clue": clue,
        "note": clean(note, 650),
        "changes": out.get("changes", []),
        "discard_note": out.get("discard_note", False),
        "pace": out["pace"],
        "minutes": interval,
        "slow": slow,
        "done": final or (out["finished"] and bool(r.after or out["branches"])),
        "picture": out["picture"],
        "branches": out["branches"]
        if (e.kind == STANDARD or e.cap != 1) and not final
        else [],
    }


def recent_dialogue(messages):
    """긴 배경 묘사나 첫 화자가 뒤의 대화를 전부 밀어내지 않게 한다."""
    limit = 1600
    full = "\n".join(f"{name} {text}" for name, text in messages)
    if len(full.encode("utf-16-le")) <= limit * 2:
        return full

    # 페이지로 나뉜 발화는 합친 뒤, 각 발화의 첫 행동과 마지막 대사를 함께 남긴다.
    groups = []
    for name, text in messages:
        if not groups or groups[-1][0] != name:
            groups.append((name, []))
        groups[-1][1].append(text)
    rows = []
    remaining = limit
    for name, parts in reversed(groups):
        raw = " ".join(parts).encode("utf-16-le")
        budget = max(60, limit // len(groups) - len(name) - 2)
        if len(raw) > 2 * budget:
            half = ((budget - 1) // 2) * 2
            body = (
                raw[:half].decode("utf-16-le", "ignore")
                + "…"
                + raw[-half:].decode("utf-16-le", "ignore")
            )
        else:
            body = raw.decode("utf-16-le")
        row = f"{name} {body}"
        remaining -= len(row.encode("utf-16-le")) // 2 + 1
        if remaining < 0:
            break
        rows.append(row)
    return "\n".join(reversed(rows))


def due_room(e, r, t):
    if not r.linked or r.done or r.retry > t:
        return False
    return room_alarm(e, r) <= t


class Engine:
    def __init__(self, bot):
        self.bot = bot
        self.rp = bot.rp
        self.api = Forum(bot)
        self.ai = Director(self.rp)
        self.db = None
        self.loop_task = None
        self.jobs = {}
        self.generating = {}
        self.wakes = {}
        self.signals = {}
        self.idle_reads = {}
        self.cast_hooks = {}
        self.scan_at = 0
        self.next_check = 0
        self.run_mini = asyncio.Lock()
        self.rp.event_threads = set()
        self.held = {}
        self.recruit_ids = {}
        self.dirty = set()
        self.pictures = Pictures(self)
        self.bulletins = Bulletins(self)

    def signal(self, message):
        """게이트웨이에서는 깨우기만 한다. 삭제·수정·대리 지문은 실제 기록으로 재검사한다."""
        tid = message.channel.id
        if tid not in self.rp.event_threads:
            return
        proxy = getattr(message, "webhook_id", None)
        if proxy and proxy == self.cast_hooks.get(tid):
            return
        if not proxy and message.author.bot:
            return
        if (
            (getattr(message, "content", "") or "")
            .lstrip()
            .lower()
            .startswith(("/", "((", "tul!", "tul;"))
        ):
            return
        t = now()
        # Tupperbox의 원문 제거와 짧은 연속 댓글을 한 묶음으로 기다린다.
        self.idle_reads.pop(tid, None)
        self.signals.setdefault(tid, t + 3)

    def track(self, e):
        ids = {r.thread for r in e.rooms}
        self.wakes.pop(e.eid, None)
        if e.state == "scheduled" and not e.retry:
            # 예약 시각은 다음 DB 일괄 조회를 기다리지 않고 기존 시계에서 감지한다.
            self.wakes[e.eid] = (e.start, set())
        elif e.state == "live" and not e.suspended_at and not e.retry:
            self.wakes[e.eid] = (
                e.alarm(),
                {
                    r.thread
                    for r in e.rooms
                    if r.linked
                    and not r.done
                    and not r.retry
                    and r.after
                    and (reactive(e, r) or r.preview.get("empty"))
                },
            )
        if not e.holds_threads():
            ids = set()
        if e.recruitment:
            if e.holds_threads():
                self.recruit_ids[e.news, e.recruitment] = e.eid
            else:
                self.recruit_ids.pop((e.news, e.recruitment), None)
        previous = self.held.pop(e.eid, set())
        for tid in previous - ids:
            self.cast_hooks.pop(tid, None)
            self.idle_reads.pop(tid, None)
            self.signals.pop(tid, None)
        self.cast_hooks.update(
            {r.thread: r.hook for r in e.rooms if r.thread in ids and r.hook}
        )
        self.rp.event_threads.difference_update(previous - ids)
        if ids:
            self.held[e.eid] = ids
            self.rp.event_threads.update(ids)

    async def open(self):
        if not self.rp.db:
            return
        try:
            db = Archive(self.rp.db)
            await db.install()
            self.held.clear()
            self.wakes.clear()
            self.idle_reads.clear()
            self.signals.clear()
            self.cast_hooks.clear()
            self.recruit_ids.clear()
            self.rp.event_threads.clear()
            for e in await db.active():
                self.track(e)
            cfg, _ = await db.config()
            self.api.photos = cfg.get("photos", {})
            auto = await db.automation()
            self.pictures.load(auto)
            self.bulletins.load(auto)
            pending = await db.pending_reviews()
            self.bot.service.review_archive = db
            self.bot.service.manual.update(pending)
            self.bot.service.persisted = set(pending)
            self.bot.service.role_ids = (await db.preferences())["review_roles"]
            self.bot.service.manager_roles = cfg.get("managers", [cfg.get("manager")])
            self.db = db
            self.rp.engine.pictures = self.pictures
            self.rp.event_archive = db
            self.api.policies = cfg.get("policies", {})
        except Exception as exc:  # noqa: BLE001 - 백그라운드 작업 단위로 장애를 분리한다.
            log.error(
                "이벤트 DB 연결 실패 (%s) · 기존 기능은 유지합니다.", type(exc).__name__
            )

    def ready(self):
        if self.db and (self.loop_task is None or self.loop_task.done()):
            self.loop_task = asyncio.create_task(self.poll())

    async def close(self):
        tasks = [x for x in [self.loop_task, *self.jobs.values()] if x]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.loop_task = None

    async def poll(self):
        while not self.bot.is_closed():
            if self.bot.is_ready() and self.bot.connected:
                try:
                    self.jobs = {k: v for k, v in self.jobs.items() if not v.done()}
                    t = now()
                    due = set()
                    if self.scan_at <= t:
                        due.update(await self.db.due())
                        self.scan_at = t + (8 if self.wakes else 30)
                    for eid, (alarm, tids) in self.wakes.items():
                        if alarm <= t or any(
                            self.signals.get(tid, t + 1) <= t for tid in tids
                        ):
                            due.add(eid)
                    self.signals = {
                        k: v for k, v in self.signals.items() if v > t - RESCAN
                    }
                    for eid in due:
                        if eid not in self.jobs:
                            work = self.post_reports() if eid == -1 else self.run(eid)
                            self.jobs[eid] = asyncio.create_task(work)
                    if (
                        self.bulletins.due
                        and self.bulletins.due <= now()
                        and -2 not in self.jobs
                    ):
                        self.jobs[-2] = asyncio.create_task(self.bulletins.tick())
                    if self.next_check <= now() and 0 not in self.jobs:
                        self.next_check = now() + 45
                        self.jobs[0] = asyncio.create_task(self.automatic_mini())
                except Exception as exc:  # noqa: BLE001 - 백그라운드 작업 단위로 장애를 분리한다.
                    log.warning("이벤트 시계 확인 실패 (%s)", type(exc).__name__)
            await asyncio.sleep(1)

    async def post_reports(self):
        """게시 실패가 다음 회차와 지갑 처리를 막지 않도록 독립 실행한다."""
        try:
            for _ in range(5):
                row = await self.db.next_post()
                if not row:
                    return
                rec = SimpleNamespace(
                    eid=row["eid"], receipts=json.loads(row["receipts"])
                )

                async def save(record=row, posted=rec):
                    await self.db.post_progress(record, posted.receipts)

                try:
                    ch = self.api.guild.get_channel(row["channel"])
                    check_record_channel(self.api.guild, ch)
                    pref = await self.db.preferences()
                    field = "npc_channel" if row["kind"] == "NPC" else "event_channel"
                    if pref[field] != ch.id:
                        raise Notice(
                            "기록 채널이 변경되어 기존 기록을 다른 채널에 게시하지 않았어요."
                        )
                    first = 0
                    for index, part in enumerate(pages(report_text(row))):
                        if not part.strip():
                            continue
                        mid = await self.api.once(
                            rec,
                            ch,
                            f"report-{row['episode']}-{index}",
                            part,
                            save,
                            allowed_mentions=NO_PINGS,
                        )
                        first = first or mid
                    await self.db.post_progress(row, rec.receipts, message=first)
                except DELIVERY_ERRORS as exc:
                    await self.db.post_progress(row, rec.receipts, failed=True)
                    if row["failures"] in (0, 2):
                        how = (
                            "1분 뒤 재시도해요."
                            if row["failures"] == 0
                            else "권한과 기존 채널을 확인한 뒤 /기록재시도를 사용해 주세요."
                        )
                        await self.api.warn(
                            f"역극 #{rec.eid} · {row['episode']}화 요약 게시 보류 · {problem(exc)} {how}"
                        )
        except Exception as exc:  # noqa: BLE001 - 기록 장애와 이벤트 진행 분리
            log.warning("역극 기록 전송 확인 실패 (%s)", type(exc).__name__)

    async def automatic_mini(self):
        try:
            cfg, rev = await self.db.config()
            if cfg.get("next") and cfg["next"] <= now():
                cfg["next"] = shuffle_time(cfg)
                # 다음 알람을 먼저 저장한다. 재시작·중복 인스턴스가 같은 자동 기획을 하지 않는다.
                await self.db.configure(cfg, rev)
                from operations.budget import scope, reserve
                with scope(getattr(self, "ops", None)):
                    await reserve("actions")
                    await self.mini(cfg, automatic=True)
        except Exception as exc:  # noqa: BLE001 - 백그라운드 작업 단위로 장애를 분리한다.
            log.warning("자동 미니 기획 실패 (%s)", type(exc).__name__)
            await self.api.warn(
                "미니 자동 기획을 건너뛰었어요. "
                + problem(exc)
                + " `/이벤트 미니`로 다시 요청할 수 있어요."
            )

    async def mini(self, cfg, automatic=False):
        if self.run_mini.locked():
            raise Notice("이미 미니 이벤트를 기획하고 있어요.")
        async with self.run_mini:
            active = await self.db.active()
            if automatic and any(e.kind == MINI and e.state == "draft" for e in active):
                return
            self.api.policies = cfg.get("policies", {})
            catalog = self.api.catalog(cfg["notify"], main=True)
            if not catalog:
                raise Notice(
                    "미니를 기획할 수 있는 포럼이 없어요. 소식 역할의 열람 범위와 봇 권한을 확인해 주세요."
                )
            out = await self.ai.mini(cfg, catalog, await self.db.recent_titles())
            fid = self.api.infer(
                out["place"], 0, cfg["notify"], main=True, hint=out["target_forum"]
            )
            cast = cast_of(
                "\n".join(
                    clean(a["name"], 30).replace("|", "")
                    + "|"
                    + plain(a["info"], 370).replace("|", "").replace(";", "")
                    for a in out["cast"]
                )
            )
            e = new_event(
                cfg,
                MINI,
                forum=fid,
                title=clean(out["title"], 68),
                brief=clean(out["brief"], 330),
                plot=clean(out["plot"], 1500),
                cast=cast,
                place=clean(out["place"], 55),
                extra=clean(out["extra"], 1000),
                duration=min(120, max(20, out["duration"])),
                picture=out["picture"],
                freedom=out["freedom"],
                cap=1,
            )
            return await self.db.create(e)

    def rate_retry(self, exc):
        if not (
            isinstance(exc, discord.RateLimited)
            or isinstance(exc, discord.HTTPException)
            and exc.status == 429
        ):
            return 0
        # 실제 전송이 제한된 대상만 Discord가 지정한 시각에 재개한다.
        # 힌트가 없으면 기존 오류 처리 경로를 사용한다.
        delay = retry_seconds(exc)
        if not delay:
            return 0
        log.warning("이벤트 Discord 429 · 해당 전송만 %d초 뒤 재개", delay)
        return now() + delay

    @asynccontextmanager
    async def edit_claim(self, eid):
        """작성 중에는 기존 DB 처리권 안에서 편집한다. 생성기는 별도 복사본만 읽는다."""
        slot = self.generating.get(eid)
        if slot:
            current, persist, lock, tasks = slot
            async with lock:
                if self.generating.get(eid) is slot:
                    edited = deepcopy(current)

                    async def commit():
                        before = vars(current).copy()
                        vars(current).update(vars(edited))
                        try:
                            await persist()
                        except BaseException:
                            vars(current).update(before)
                            raise
                        # 저장이 성공한 뒤에만 작성을 중단한다. 전송 작업은 포함하지 않는다.
                        for task in tasks:
                            task.cancel()
                        self.track(current)

                    yield edited, commit
                    return
        async with self.db.claim(eid) as claim:
            yield claim

    async def run(self, eid):
        try:
            async with self.db.claim(eid) as (e, save):
                if e.state == "live" and not e.suspended_at:
                    for r in e.rooms:
                        if self.signals.get(r.thread, now() + 1) <= now():
                            self.signals.pop(r.thread, None)
                            if r.preview.get("empty"):
                                r.preview = {}
                            if reactive(e, r):
                                r.check_at = now()
                if e.alarm() is None or e.alarm() > now():
                    self.track(e)
                    return
                try:
                    cfg, _ = await self.db.config()
                    self.api.policies = cfg.get("policies", {})
                    self.api.photos = cfg.get("photos", {})
                    self.auto_photos = cfg.get("auto_photos", False)
                    await self.advance(e, save)
                except Exception as exc:  # noqa: BLE001 - 백그라운드 작업 단위로 장애를 분리한다.
                    if until := self.rate_retry(exc):
                        e.retry = until
                        await save()
                        return
                    e.failures += 1
                    billable = self.paid_event(e) and (
                        e.relocation or (e.auto_scene and not e.rooms)
                    )
                    e.retry = (
                        now() + 60
                        if e.failures < 3 and not billable and not permanent_issue(exc)
                        else PAUSED
                    )
                    await save()
                    wait = (
                        "1분 뒤 재시도해요."
                        if e.retry != PAUSED
                        else "수정 후 `/이벤트 재시도`를 눌러 주세요."
                    )
                    if e.failures == 1 or e.retry == PAUSED:
                        await self.api.warn(f"**이벤트 {eid}** · {problem(exc)} {wait}")
                finally:
                    self.track(e)
        except Notice:
            return
        except Exception as exc:  # noqa: BLE001 - 백그라운드 작업 단위로 장애를 분리한다.
            log.warning("이벤트 %s 저장 실패 (%s)", eid, type(exc).__name__)

    def paid_event(self, e):
        if e.model_locked or not getattr(self.rp, "ops", None):
            return e.model in MODELS
        router = self.rp.ops.router
        return any(
            m in MODELS
            for m in (
                router.default("event", e.model),
                router.config("event").get("backup"),
            )
        )

    async def advance(self, e, save):
        if e.suspended_at and e.state == "live":
            return
        e.retry = 0
        if e.state == "posting":
            if e.end <= now() and not e.rooms and not e.recruitment:
                e.change("draft")
                await self.api.warn(
                    f"이벤트 #{e.eid} · 예정된 종료가 지나 모집하지 않았어요. 일정을 다시 정해 주세요."
                )
            else:
                await self.api.publish(e, save)
        if e.state == "scheduled" and now() >= e.start:
            if now() >= e.end:
                e.change("missed")
                e.announce = "일정 재조정"
            else:
                current_model(self.rp, e)
                if (
                    e.rooms
                    and auto_forum_name(e.place) is not None
                    and not e.relocation
                ):
                    queue_relocation(e, e.forum)
                    await save()
                await ensure_location(self, e, save, now())
                e.change("live")
                e.announce = "시작"
            await save()
        if e.state == "live" and e.relocation:
            await ensure_location(self, e, save, now())
        if e.announce:
            try:
                await self.api.announce(e, save)
            except DELIVERY_ERRORS as exc:
                if e.state not in ("closed", "rejected"):
                    raise
                e.announce = ""
                await save()
                await self.api.warn(
                    f"이벤트 #{e.eid} 종료 안내 일부를 보내지 못했어요. {problem(exc)}"
                )
        if e.state == "live":
            if not any(r.linked for r in e.rooms):
                raise Notice(
                    "연결된 진행 포스트가 없어요. 재개에서 포럼과 장소를 확인해 주세요."
                )
            if e.window_update:
                await self.api.refresh_windows(e, save)
            if e.retry_routes:
                await self.retry_moves(e, save)
            if await self.rounds(e, save) is False:
                return
            if all(r.done for r in e.rooms if r.linked):
                e.deferred.clear()
                e.retry_routes = False
                e.closing_reason = e.closing_reason or (
                    "예정 시각 마감" if now() >= e.end else "전 장소의 사건 해결 제안"
                )
                e.change("finishing")
                await save()
        if e.announce == "장소 이동":
            await self.api.announce(e, save)
        if e.state == "finishing":
            await self.finish(e, save)
        if e.panel:
            await self.show(e, self.api.staff())
            e.panel = False
        e.failures = 0
        self.track(e)
        await save()

    async def finish(self, e, save):
        times = weekends(now())
        try:
            info = await self.ai.summarize(e, times)
            if not clean(info["summary"], 1100):
                raise Notice("요약 응답이 비어 있어요.")
            e.last = clean(info["summary"])
            e.public_text = re.sub(r"(?:배역|참여자)[a-f0-9]{10}", "참여자", e.last)
            slot = info["weekend"] if 0 <= info["weekend"] < len(times) else 2
            e.proposal = (
                ("완결 권장" if info["complete"] else "다음 회차 권장")
                + " · "
                + clean(info["reason"], 220)
            )
        except Exception as exc:  # noqa: BLE001 - 백그라운드 작업 단위로 장애를 분리한다.
            # 최종 호출이 실패해도 각 장소의 검증된 누적 요약은 보존한다.
            e.last = "\n".join(
                f"{r.place} — {r.recent or '기록 없음'}" for r in e.rooms if r.linked
            )
            # 운영진용 기억에 남은 비공개 설정이 게시되지 않게 이미 발행한 지문만 발췌한다.
            e.public_text = "마지막 공개 장면\n" + (
                "\n".join(
                    f"{r.place} — {r.recent}"
                    for r in e.rooms
                    if r.linked and r.turns and r.recent
                )
                or "이번 회차에 기록된 장면이 없어요."
            )
            slot = 2
            e.proposal = "장소별 요약과 기본 토요일 20시를 사용했어요. " + problem(exc)
        duration = max(60, e.end - e.start - e.paused_seconds)
        e.start = times[slot]
        e.end = e.start + duration
        e.closing = False
        e.suspended_at = 0
        e.change("waiting")
        await save(summary=True)
        if e.recruitment:
            from .recruitment import refresh

            try:
                await refresh(self.api, e, save)
            except DELIVERY_ERRORS:
                await self.api.warn(
                    f"#{e.eid} 모집 마감 표시 갱신 실패 · /운영 공고수정"
                )

    def preview_key(self, e, r, lines, closing, catalog):
        # 원문 대신 해시와 검증된 결과만 저장한다. 수정·삭제·이동·설정 변경도 감지한다.
        return digest(
            json.dumps(
                [
                    SCENE_REV,
                    e.episode,
                    e.version,
                    e.cast,
                    e.plot,
                    e.extra,
                    e.world,
                    e.writing,
                    e.battle,
                    r.recent,
                    r.public_log,
                    r.story,
                    r.last_twist,
                    r.entry,
                    e.model,
                    e.model_locked,
                    e.freedom,
                    e.timers,
                    e.speech_lines,
                    e.action_lines,
                    e.output_tokens,
                    e.scene_art,
                    e.style_mode,
                    e.indent,
                    e.end,
                    r.after,
                    r.cursor,
                    r.thread,
                    r.turns,
                    r.leads,
                    r.deadline,
                    closing,
                    lines,
                    [(code, f.id) for code, f in catalog.items()],
                    [
                        (room.thread, room.leads, room.note, room.done)
                        for room in e.rooms
                    ],
                    self.ai.background,
                    self.rp.ops.router.config("event")
                    if getattr(self.rp, "ops", None) and not e.model_locked
                    else {},
                ],
                sort_keys=True,
                ensure_ascii=False,
            )
        )

    async def prepare(self, e, r):
        ch = await self.api.thread(e, r)
        t = now()
        end = min(r.deadline, e.end)
        early = bool(r.after and t < end and not e.closing and not r.source)
        trigger = early and reactive(e, r)
        if (e.closing or t >= e.end) and not r.after:
            return {"skip": True}
        reader = r
        if r.source:
            from dataclasses import replace

            reader = replace(r, **r.source)
            ch = await self.api.thread(e, reader)
        cutoff = min(end, t) if early else end
        # 직전 빈 중간 점검만 재사용한다. 확정 마감·이동·수정은 반드시 다시 읽는다.
        tail = getattr(ch, "last_message_id", None)
        checkpoint = (r.after, r.cursor, r.deadline, tail)
        previous = self.idle_reads.get(r.thread)
        if (
            early
            and type(tail) is int
            and previous
            and previous[0] == checkpoint
            and 0 <= t - previous[1] < 180
        ):
            lines = []
        else:
            lines = await collect(ch, e, reader, cutoff, self.bot.user.id)
            if (
                early
                and not lines
                and type(tail) is int
                and getattr(ch, "last_message_id", None) == tail
                and tail
                <= discord.utils.time_snowflake(
                    datetime.fromtimestamp(cutoff, UTC), high=True
                )
            ):
                self.idle_reads[r.thread] = (checkpoint, t)
            else:
                self.idle_reads.pop(r.thread, None)
        # 다음 접수 공지가 늦어져도 마감 후 작성한 지문은 유실하지 않는다.
        cursor = (
            discord.utils.time_snowflake(datetime.fromtimestamp(cutoff, UTC), high=True)
            if r.after and not r.source
            else 0
        )
        if early:
            r.check_at = t + RESCAN
            if trigger and len(lines) >= threshold(e, r):
                early = False
            elif (
                not e.prewrite
                or e.turn_mode == "지문"
                or r.instant
                or end - t > PREPARE_SECONDS
                or r.preview
            ):
                return
        closing = bool(
            e.closing
            or t >= e.end
            or (r.after and end == e.end and (early or t >= end))
        )
        if not lines and r.after and not closing:
            if early:
                r.preview = {"empty": True}
                return
            return {"idle": True, "cursor": cursor}
        catalog = (
            self.api.catalog(e.notify)
            if (e.kind == STANDARD or e.cap != 1) and not closing
            else {}
        )
        signature = self.preview_key(e, r, lines, closing, catalog)
        if not early and r.preview.get("key") == signature:
            pending = r.preview["result"]
            if cursor:
                pending["cursor"] = cursor
            r.preview = {}
            return pending
        r.preview = {}
        if early and not lines:
            r.preview = {"empty": True}
            return
        if early:
            # 타이핑 표시는 접수 마감과 독립적이다. 표시 권한이 없어도 작성한다.
            try:
                async with asyncio.timeout(2):
                    await ch.typing()
            except (AttributeError, TypeError, *DELIVERY_ERRORS):
                pass
        out = await self.ai.turn(e, r, lines, closing, max(0, e.end - t), catalog)
        pending = event_dialogue(e, r, out, closing)
        pending["checks"] = len(lines)
        pending["guests"] = list(
            dict.fromkeys(
                m[1]
                for line in lines
                if (m := re.fullmatch(r"배역[a-f0-9]{10}\((.+)\)", line["화자"]))
            )
        )
        if cursor:
            pending["cursor"] = cursor
        if early:
            r.preview = {"key": signature, "result": pending}
            return
        return pending

    async def fail_room(self, e, r, exc, save):
        if until := self.rate_retry(exc):
            # 이미 작성된 지문은 pending에 남기고 다음 미발송 부분만 재시도한다.
            # 접수 안내가 거절된 동안 참가자에게 주어진 시간이 지나지 않게 한다.
            p = r.pending
            receipt = p.get("receipts", {}).get(f"{r.thread}:next-turn")
            if receipt and not receipt.get("id"):
                p.pop("opened", None)
                p.pop("deadline", None)
            r.retry = until
            await save()
            return
        r.failed_at = r.failed_at or now()
        r.failures += 1
        # 유료 요청은 자동 재청구하지 않는다. 다른 장소는 계속 진행한다.
        recoverable = isinstance(exc, Notice) and any(
            word in str(exc)
            for word in (
                "무료 응답 검증 실패",
                "장소의 지문이나 기억이 비어",
                "무료 모델 응답이 완성되지",
            )
        )
        pause = (
            (r.failures >= 3 and not recoverable)
            or self.paid_event(e)
            or isinstance(exc, discord.NotFound)
            or permanent_issue(exc)
        )
        # 형식 문제만으로 자동 정지하지 않는다. 회차 종료 뒤에는 무한 재요청하지 않는다.
        if recoverable and (e.closing or now() >= e.end) and r.failures >= 3:
            pause = True
        delay = min(300, 60 * r.failures) if recoverable else 60
        r.retry = PAUSED if pause else now() + delay
        await save()
        if r.failures > 1 and not pause:
            return
        alert = (
            f"접수 기록 보존 · `/이벤트 재개 번호:{e.eid}`에서 모델·시간을 조정하세요."
            if pause
            else "1분 후 다시 시도해요."
        )
        await self.api.warn(
            f"**이벤트 {e.eid} · {plain(r.place, 60)}** {problem(exc)} {alert}"
        )

    async def rounds(self, e, save):
        due = [r for r in e.rooms if due_room(e, r, now())]
        todo = [r for r in due if not r.pending]
        # 같은 시점의 기억으로 각 장소를 독립 생성. 전송 순서와 주연 이동은 한 번만 확정한다.
        if todo:
            snapshot = deepcopy(e)
            rooms = {room.thread: room for room in snapshot.rooms}
            lock = asyncio.Lock()
            tasks = [
                asyncio.create_task(self.prepare(snapshot, rooms[r.thread]))
                for r in todo
            ]
            self.generating[e.eid] = e, save, lock, tasks
            try:
                results = await asyncio.gather(*tasks, return_exceptions=True)
            finally:
                async with lock:
                    self.generating.pop(e.eid, None)
            if snapshot.version != e.version:
                # 같은 마감·접수 경계로 즉시 다시 검사한다. 취소를 무시한 늦은 응답도 버린다.
                return False
            for r, out in zip(todo, results):
                prepared = rooms[r.thread]
                r.preview, r.cue, r.check_at = (
                    prepared.preview,
                    prepared.cue,
                    prepared.check_at,
                )
                if out is None:
                    r.retry = 0
                    continue
                if isinstance(out, BaseException):
                    if not isinstance(out, Exception):
                        raise out
                    if until := self.rate_retry(out):
                        r.retry = until
                        continue
                    if (
                        not self.paid_event(e)
                        and not permanent_issue(out)
                        and r.after
                        and not e.closing
                        and now() < min(r.deadline, e.end)
                    ):
                        # 무료 선작성 오류만 마감에 다시 시도한다.
                        r.preview = {"failed": True}
                        r.check_at = now() + RESCAN
                        r.retry = 0
                        continue
                    await self.fail_room(e, r, out, save)
                else:
                    r.pending = out
                    r.retry = 0
            await save()
        for r in due:
            if not r.pending or r.retry > now():
                continue
            try:
                await self.deliver(e, r, save)
                r.pending = {}
                r.retry = r.failures = r.failed_at = 0
                r.source = {}
                r.preview = {}
                r.cue = {}
                await save()
            except Exception as exc:  # noqa: BLE001 - 백그라운드 작업 단위로 장애를 분리한다.
                await self.fail_room(e, r, exc, save)

    async def branch(self, e, r, move, ch, save):
        name = " ".join(clean(move["place"]).split())
        # 같은 제목이라도 다른 포럼의 목적지라면 구별 가능한 포럼 이름을 붙인다.
        # 관리실이 직접 지정한 경로가 모델의 추측보다 우선한다.
        hint = move.get("target_forum", 0)
        same = next((s for s in e.rooms if key(s.place) == key(name)), None)
        if (
            same
            and not same.alternative
            and hint
            and hint != same.forum
            and key(name) not in e.routes
        ):
            fid = self.api.infer(name, r.forum, e.notify, hint=hint)
            if fid != same.forum:
                prefix = clean(self.api.forum(fid).name, 60)
                if not key(prefix):
                    raise Notice(
                        "다른 포럼의 같은 장소 이름이에요. 짧고 구별되는 이름으로 장소를 지정해 주세요."
                    )
                name = prefix + " " + name
                move["place"] = name
        if not key(name) or key(name) == key(r.place):
            raise Notice("출발지와 목적지를 서로 다른 이름으로 정해 주세요.")
        dest = next((s for s in e.rooms if key(s.place) == key(name)), None)
        if (
            (not dest or dest.done)
            and e.cap
            and sum(not x.done for x in e.rooms) >= e.cap
        ):
            raise Notice("장소 수 상한에 도달했어요.")
        if not dest or not dest.anchor:
            dest = await self.api.create(
                e,
                name,
                [],
                move["picture"],
                save,
                intro=move["intro"],
                parent=r,
                hint=move.get("target_forum", 0),
            )
        # 새 글을 DB에 배정한 직후 재시작한 경우, 완료된 생성 표식을 함께 정리한다.
        if not dest.reused and dest.anchor:
            e.openings.pop(key(dest.place), None)
        if dest.pending and dest.pending.get("done"):
            raise Notice(
                "도착지의 마감 지문을 전송 중이에요. 처리 후 다시 이동해 주세요."
            )
        if dest is r or dest.thread == r.thread:
            raise Notice("출발지와 도착지가 같은 글이에요.")
        dst = await self.api.thread(e, dest)
        leads = [n for n in r.leads if n in move["leads"]]
        if move["leads"] and not leads:
            raise Notice("이동할 주연이 더 이상 출발지에 없어요.")
        # 양쪽 안내가 성공하기 전에는 배역을 옮기거나 새 장소에서 접수하지 않는다.
        marker = move.setdefault("transfer", secrets.token_hex(6))
        origin = link(self.api.cfg.guild, r.thread, r.anchor)
        target = link(self.api.cfg.guild, dest.thread, dest.anchor)
        await self.api.once(
            e,
            dst,
            "in-" + marker,
            f"[출발지 · {plain(r.place, 60)}]({origin})",
            save,
            allowed_mentions=NO_PINGS,
        )
        await self.api.once(
            e,
            ch,
            "out-" + marker,
            f"### ↗ [장소 이동 · {plain(dest.place, 60)}]({target})\n{clean(move['intro'], 350)}",
            save,
            allowed_mentions=NO_PINGS,
        )
        await self.api.long_intro(e, ch, "move-" + marker, move["intro"], save, 350)
        dest.leads.extend(n for n in leads if n not in dest.leads)
        r.leads = [n for n in r.leads if n not in leads]
        if staged(e) and (not dest.linked or dest.done):
            # 새 방에서 첫 도입을 반복하지 않도록 공개된 움직임만 넘긴다.
            previous = recent_dialogue(r.pending.get("messages", [])) or r.recent
            dest.entry = f"{r.place} → {dest.place} · {clean(move['intro'], 160)}"
            dest.recent = previous[-1100:]
            focus = r.pending.get("focus") or r.focus
            dest.focus = focus if focus in leads else ""
        dest.linked = True
        e.active_thread = dest.thread
        if e.recruitment and not e.announce:
            e.announce = "장소 이동"
        if dest.done:
            dest.done = False
            dest.after = dest.deadline = dest.cursor = dest.check_at = 0
            dest.preview = {}
        intro = clean(move["intro"], 270)
        if intro and not dest.note.endswith(intro):
            dest.note = clip((dest.note + "\n" + intro).strip(), 850)

    async def move_or_wait(self, e, r, move, save):
        if any(n not in r.leads for n in move["leads"]):
            move["leads"] = [n for n in move["leads"] if n in r.leads]
            if not move["leads"]:
                return False
        try:
            await self.branch(e, r, move, await self.api.thread(e, r), save)
            return True
        except DELIVERY_ERRORS as exc:
            if isinstance(exc, discord.HTTPException) and exc.status == 429:
                raise
            # 이동 실패로 원래 장소의 마감이나 같은 차례의 다른 이동을 중지하지 않는다.
            place = clean(move["place"])
            previous = next(
                (
                    x
                    for x in e.deferred
                    if x["origin"] == r.thread and key(x["move"]["place"]) == key(place)
                ),
                None,
            )
            if previous:
                previous["error"] = problem(exc)
            elif key(place) and key(place) != key(r.place):
                e.deferred.append(
                    {"origin": r.thread, "move": move, "error": problem(exc)}
                )
            e.panel = True
            await self.api.warn(
                f"이벤트 #{e.eid} · {plain(r.place, 60)} → {plain(place, 60)} 이동 보류. {problem(exc)} "
                "주연은 출발지에 남아요. /이벤트 장소지정 또는 /이벤트 재시도를 사용하세요."
            )
            return False

    async def retry_moves(self, e, save):
        remaining = list(e.deferred)
        for task in remaining:
            if e.closing or now() >= e.end:
                break
            r = next((r for r in e.rooms if r.thread == task["origin"]), None)
            if r and not r.done:
                if task["move"]["leads"] and not set(
                    task["move"]["leads"]
                ).intersection(r.leads):
                    e.deferred.remove(task)
                    await self.api.warn(
                        f"이벤트 #{e.eid} · 주연이 이미 다른 장소로 이동해 대기 중인 이동을 취소했어요."
                    )
                    continue
                if await self.move_or_wait(e, r, task["move"], save):
                    e.deferred.remove(task)
                    await save()
        e.retry_routes = False
        await save()

    async def deliver(self, e, r, save):
        p = r.pending
        if p.get("skip"):
            r.done = True
            return
        ch = await self.api.thread(e, r)
        if p.get("idle"):
            # 수신 확인을 잃어도 같은 공지 ID와 마감 시각으로 이어 간다.
            notice = SimpleNamespace(eid=e.eid, receipts=p.setdefault("receipts", {}))
            r.idle = p.setdefault("idle_number", 1 if r.source else r.idle + 1)
            if now() >= e.end or e.closing:
                await self.api.once(
                    notice,
                    ch,
                    "idle-end",
                    "-# 이번 회차 접수 마감",
                    save,
                    allowed_mentions=NO_PINGS,
                )
                r.done = True
                return
            # 참여자가 없으면 반복 생성·과금하지 않고 접수 구간만 연장한다.
            period = ranges(e.timers)[0][1]
            length = seconds(period)
            if e.turn_mode == "지문":
                length = 0
            deadline = p.setdefault(
                "deadline", min(now() + length, e.end) if length else e.end
            )
            # 첫 연장에만 한 줄 남긴다. 연속 무응답이면 시계만 갱신한다.
            if r.idle == 1:
                cadence = (
                    "지문이 오면 진행"
                    if not length
                    else (
                        f"{e.batch_size}개 또는 최대 {period}분 간격"
                        if e.turn_mode == "혼합"
                        else f"최대 {period}분 간격"
                    )
                )
                r.after = await self.api.once(
                    notice,
                    ch,
                    "idle-next",
                    f"-# 지문 접수 중 · {cadence} · <t:{e.end}:T>까지",
                    save,
                    allowed_mentions=NO_PINGS,
                )
            r.deadline = deadline
            r.pace, r.span, r.instant = "휴식", length, not length
            r.cursor = p.get("cursor", 0)
            r.check_at = now() + RESCAN
            return
        while p["index"] < len(p["messages"]):
            name, body = p["messages"][p["index"]]
            if p.get("sending"):
                # Discord가 받았지만 HTTP 응답 전에 재시작된 경우. 작성자와 본문을 함께 확인한다.
                found = False
                async for m in ch.history(
                    after=discord.Object(id=p["sending"]),
                    oldest_first=False,
                    limit=None,
                ):
                    if m.id <= p["sending"]:
                        continue
                    if (
                        self.api.mine(m)
                        and m.content.strip()
                        == (
                            f"### {plain(name, 100)}\n" + body if name else body
                        ).strip()
                    ) or (
                        name
                        and r.hook
                        and getattr(m, "webhook_id", None) == r.hook
                        and m.author.name == name
                        and m.content.strip() == body.strip()
                    ):
                        found = True
                        break
                if found:
                    if name:
                        self.api.remember_post(r, m)
                    # 웹훅은 성공했으나 응답 직전에 재시작된 경우에도 실제 첨부만 사용 처리한다.
                    if (image_id := p.pop("sending_image", None)) and (
                        m.attachments or m.embeds
                    ):
                        e.image_history = (e.image_history + [image_id])[-256:]
                    p["index"] += 1
                    p.pop("sending", None)
                    await save()
                    continue
            art = {}
            if "art_index" not in p:
                p["art_index"] = self.pictures.message_index(e, r, p)
            if p["index"] == p["art_index"]:
                history = list(e.image_history)
                p.pop("sending_image", None)
                art = await self.pictures.event(ch, e, r, p)
                if art and e.image_history != history:
                    p["sending_image"] = e.image_history[-1]
                    e.image_history = history
            if name and name in e.cast:
                attached = await self.api.actor(e, r, ch, name, body, art, save=save)
            else:
                p.setdefault(
                    "sending", discord.utils.time_snowflake(discord.utils.utcnow())
                )
                await save()
                sent = await send_scene(ch, body, art)
                attached = not art or bool(sent.attachments or sent.embeds)
            if art and attached is False:
                self.pictures.last_failure = self.pictures.last = (
                    "Discord에서 사진 첨부가 거절돼 본문만 게시했어요. 파일·링크 권한과 사진 크기를 확인하세요."
                )
                self.pictures.shown_places.pop(r.thread, None)
                p.pop("sending_image", None)
            elif image_id := p.pop("sending_image", None):
                e.image_history = (e.image_history + [image_id])[-256:]
            p["index"] += 1
            p.pop("sending", None)
            await save()
        while p["branches"] and now() < e.end and not e.closing:
            move = p["branches"][0]
            if not await self.move_or_wait(e, r, move, save):
                p["done"] = False
            else:
                e.deferred = [
                    x
                    for x in e.deferred
                    if not (
                        x["origin"] == r.thread
                        and key(x["move"]["place"]) == key(move["place"])
                    )
                ]
            p["branches"].pop(0)
            await save()
        e.guests = list(dict.fromkeys([*e.guests, *p.get("guests", [])]))
        if major_beat(e, r, p["messages"]):
            r.last_twist = r.turns + 1
        e.performed = list(
            dict.fromkeys([*e.performed, *(n for n, _ in p["messages"] if n)])
        )
        notice = SimpleNamespace(eid=e.eid, receipts=p.setdefault("receipts", {}))
        finished = p["done"] or now() >= e.end or e.closing
        if finished:
            await self.api.once(
                notice,
                ch,
                "end-turn",
                "-# 이 장소의 접수 마감",
                save,
                allowed_mentions=NO_PINGS,
            )
            r.done = True
        else:
            opened = p.setdefault("opened", now())
            configure_window(e, r, opened, seconds(p["minutes"]), pace=p["pace"])
            r.deadline = p.setdefault("deadline", r.deadline)
            if not (
                (e.turn_mode == "지문" or r.instant) and p.get("cursor") and r.after
            ):
                r.after = await self.api.once(
                    notice,
                    ch,
                    "next-turn",
                    window_text(e, r),
                    save,
                    allowed_mentions=NO_PINGS,
                )
            r.cursor = p.get("cursor", 0)
            if r.cursor and reactive(e, r):
                r.check_at = now() + 3
        remember_turn(e, r, p)
        remember_battle(e, p["messages"])
        r.note = p["note"]
        if p["messages"]:
            r.recent = recent_dialogue(p["messages"])
            r.public_log = (r.public_log + "\n" + r.recent).strip()[-5500:]
        r.focus = p.get("focus") or r.focus
        r.entry = ""
        r.slow, r.clue = p["slow"], p["clue"]
        e.checks += p.get("checks", 0)
        r.turns += 1
        r.idle = 0
