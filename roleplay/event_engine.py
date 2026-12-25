"""회차와 장소별 마감 시계. 한 회차의 여러 포스트에서 동시에 받으며 요약 후에는 관리실의 결정을 기다린다."""

from __future__ import annotations

import asyncio
import logging
import random
from datetime import UTC, datetime

import discord

from ai import Notice
from service import NO_PINGS, plain

from .event_ai import (
    Director,
    cast_of,
    choose,
    clean,
    clip,
    field_text,
    minutes,
    ranges,
    weekends,
    world,
)
from .event_discord import MINI, STANDARD, Forum, collect, link, location_forum
from .event_store import Archive, Event, now
from .providers import FREE_MODEL

log = logging.getLogger("academy")
PAUSED = 253402300799


def problem(exc):
    if isinstance(exc, Notice):
        return clip(str(exc), 340)
    if isinstance(exc, discord.Forbidden):
        return "채널·스레드 전송, 기록 보기, 반응 권한을 확인해 주세요."
    if isinstance(exc, discord.NotFound):
        return "포스트나 첫 글이 사라졌어요. 해당 장소를 확인해 주세요."
    return f"처리 오류({type(exc).__name__}) · 서버 연결과 설정을 확인해 주세요."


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
    **kwargs,
):
    world(cfg["world"])
    return Event(
        kind=kind,
        title=field_text(title, 70).replace("\n", " "),
        brief=field_text(brief, 350),
        plot=field_text(plot, 3000),
        cast=cast,
        place=field_text(place, 60).replace("\n", " "),
        forum=forum or cfg["forum"],
        category=cfg["category"],
        notify=cfg["notify"],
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
    e.closing = False
    e.closing_reason = e.proposal = ""
    e.cut = 0
    for r in e.rooms:
        r.after = r.turns = r.retry = r.failures = r.idle = r.slow = r.deadline = 0
        r.done = False
        r.pending = {}
    e.change("scheduled")
    e.announce = "일정 확정"


def event_dialogue(e, r, out, final):
    """지문과 전송 진행 상태를 묶어 먼저 저장한다. 웹훅 이름은 운영진의 명단에서만 고른다."""
    messages = []
    intro = clean(out["narration"], 1150)
    header = f"## {plain(r.place, 65)} · {e.episode}화" if not r.after else ""
    if intro or header:
        messages.append(["", (header + "\n" + intro).strip()])
    for part in out["roles"]:
        name = part["name"]
        if name not in r.leads or name not in e.cast:
            continue
        move = clean(part["action"], 720)
        speech = clean(part["speech"], 750).strip(' "“”')
        if move or speech:
            messages.append(
                [
                    name,
                    "\n\n".join(
                        filter(
                            None,
                            (
                                f"> {move}" if move else "",
                                f"“{speech}”" if speech else "",
                            ),
                        )
                    ),
                ]
            )
    extras = []
    for item in out["extras"]:
        name = plain(item["name"], 32)
        body = clean(item["body"], 180)
        if name and name not in e.cast and body:
            extras.append(f"**[{name}]** {body}")
    if extras:
        messages.append(["", clip("\n".join(extras), 1850)])
    slow = 0 if out["progress"] else r.slow + 1
    clue = clean(out["clue"], 260)
    if not final and not out["finished"] and (slow >= 2 or (r.turns + 1) % 5 == 0):
        clue = (
            clue
            or r.clue
            or "눈앞의 단서를 다시 살펴보거나, 동료와 목적지를 정해 보세요."
        )
        messages.append(["", f"### 💡 단서\n{clue}"])
        slow = 0
    return {
        "messages": messages,
        "index": 0,
        "clue": clue,
        "note": clean(out["note"], 650),
        "pace": out["pace"],
        "minutes": minutes(e.timers, out["pace"], out["minutes"]),
        "slow": slow,
        "done": final or (out["finished"] and bool(r.after)),
        "picture": out["picture"]
        if r.turns % 3 == 2 or (r.turns and random.random() < 0.2)
        else "없음",
        "branches": out["branches"] if e.kind == STANDARD and not final else [],
    }


def due_room(e, r, t):
    if r.done or r.retry > t:
        return False
    return bool(r.pending) or not r.after or min(r.deadline, e.end) + 3 <= t


class Engine:
    def __init__(self, bot):
        self.bot = bot
        self.rp = bot.rp
        self.api = Forum(bot)
        self.ai = Director(self.rp)
        self.db = None
        self.loop_task = None
        self.jobs = {}
        self.next_check = 0
        self.run_mini = asyncio.Lock()
        self.rp.event_threads = set()

    def track(self, e):
        ids = {r.thread for r in e.rooms}
        if e.state in ("closed", "rejected"):
            self.rp.event_threads.difference_update(ids)
        else:
            self.rp.event_threads.update(ids)

    async def open(self):
        if not self.rp.db:
            return
        try:
            db = Archive(self.rp.db)
            await db.install()
            for e in await db.active():
                self.track(e)
            cfg, _ = await db.config()
            self.api.photos = cfg.get("photos", {})
            self.db = db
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
                    for eid in await self.db.due():
                        if eid not in self.jobs or self.jobs[eid].done():
                            self.jobs[eid] = asyncio.create_task(self.run(eid))
                    self.jobs = {k: v for k, v in self.jobs.items() if not v.done()}
                    if self.next_check <= now() and 0 not in self.jobs:
                        self.next_check = now() + 45
                        self.jobs[0] = asyncio.create_task(self.automatic_mini())
                except Exception as exc:  # noqa: BLE001 - 백그라운드 작업 단위로 장애를 분리한다.
                    log.warning("이벤트 시계 확인 실패 (%s)", type(exc).__name__)
            await asyncio.sleep(5)

    async def automatic_mini(self):
        try:
            cfg, rev = await self.db.config()
            if cfg.get("next") and cfg["next"] <= now():
                cfg["next"] = shuffle_time(cfg)
                # 다음 알람을 먼저 저장한다. 재시작·중복 인스턴스가 같은 자동 기획을 하지 않는다.
                await self.db.configure(cfg, rev)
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
            forum = location_forum(self.api.guild, cfg["forum"], cfg["category"])
            out = await self.ai.mini(cfg, forum.name, await self.db.recent_titles())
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

    async def run(self, eid):
        try:
            async with self.db.claim(eid) as (e, save):
                if e.alarm() is None or e.alarm() > now():
                    return
                try:
                    await self.advance(e, save)
                except Exception as exc:  # noqa: BLE001 - 백그라운드 작업 단위로 장애를 분리한다.
                    e.failures += 1
                    e.retry = now() + 60 if e.failures < 3 else PAUSED
                    await save()
                    wait = (
                        "1분 뒤 재시도해요."
                        if e.retry != PAUSED
                        else "수정 후 `/이벤트 재시도`를 눌러 주세요."
                    )
                    await self.api.warn(f"**이벤트 {eid}** · {problem(exc)} {wait}")
        except Notice:
            return
        except Exception as exc:  # noqa: BLE001 - 백그라운드 작업 단위로 장애를 분리한다.
            log.warning("이벤트 %s 저장 실패 (%s)", eid, type(exc).__name__)

    async def advance(self, e, save):
        e.retry = 0
        if e.state == "posting":
            if e.end <= now() and not e.rooms:
                e.change("draft")
                await self.api.warn(
                    f"이벤트 #{e.eid} · 예정된 종료가 지나 모집하지 않았어요. 일정을 다시 정해 주세요."
                )
            else:
                await self.api.publish(e, save)
        if e.state == "scheduled" and now() >= e.start:
            if now() >= e.end:
                e.change("missed")
                e.announce = ""
            else:
                choose(self.rp, e.model)
                e.change("live")
                e.announce = "시작"
            await save()
        if e.announce:
            await self.api.announce(e, save)
        if e.state == "live":
            await self.rounds(e, save)
            if all(r.done for r in e.rooms):
                e.closing_reason = e.closing_reason or (
                    "예정 시각 마감" if now() >= e.end else "전 장소의 사건 해결 제안"
                )
                e.change("finishing")
                await save()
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
            e.last = clean(info["summary"], 1100)
            slot = info["weekend"] if 0 <= info["weekend"] < len(times) else 2
            e.proposal = (
                ("완결 권장" if info["complete"] else "다음 회차 권장")
                + " · "
                + clean(info["reason"], 220)
            )
        except Exception as exc:  # noqa: BLE001 - 백그라운드 작업 단위로 장애를 분리한다.
            # 최종 호출이 실패해도 각 장소의 검증된 누적 요약은 보존한다.
            e.last = "\n".join(f"{r.place} — {r.note or '기록 없음'}" for r in e.rooms)
            slot = 2
            e.proposal = "장소별 요약과 기본 토요일 20시를 사용했어요. " + problem(exc)
        duration = max(60, e.end - e.start)
        e.start = times[slot]
        e.end = e.start + duration
        e.closing = False
        e.change("waiting")
        await save(summary=True)

    async def prepare(self, e, r):
        ch = await self.api.thread(e, r)
        t = now()
        closing = e.closing or t >= e.end or (r.after and r.deadline >= e.end)
        if closing and not r.after:
            return {"skip": True}
        lines = await collect(ch, e, r, min(r.deadline, e.end), self.bot.user.id)
        if not lines and r.after and not closing:
            return {"idle": True}
        out = await self.ai.turn(e, r, lines, bool(closing), max(0, e.end - t))
        return event_dialogue(e, r, out, closing)

    async def fail_room(self, e, r, exc, save):
        r.failures += 1
        # 유료 요청은 자동 재청구하지 않는다. 다른 장소는 계속 진행한다.
        pause = r.failures >= 3 or e.model != FREE_MODEL
        r.retry = PAUSED if pause else now() + 60
        await save()
        alert = (
            "수정 후 `/이벤트 재시도`가 필요해요." if pause else "1분 후 다시 시도해요."
        )
        await self.api.warn(
            f"**이벤트 {e.eid} · {plain(r.place, 60)}** {problem(exc)} {alert}"
        )

    async def rounds(self, e, save):
        due = [r for r in e.rooms if due_room(e, r, now())]
        todo = [r for r in due if not r.pending]
        # 같은 시점의 기억으로 각 장소를 독립 생성. 전송 순서와 주연 이동은 한 번만 확정한다.
        if todo:
            results = await asyncio.gather(
                *(self.prepare(e, r) for r in todo), return_exceptions=True
            )
            for r, out in zip(todo, results):
                if isinstance(out, BaseException):
                    if not isinstance(out, Exception):
                        raise out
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
                r.retry = r.failures = 0
                await save()
            except Exception as exc:  # noqa: BLE001 - 백그라운드 작업 단위로 장애를 분리한다.
                await self.fail_room(e, r, exc, save)

    async def branch(self, e, r, move, ch, save):
        name = " ".join(clean(move["place"], 58).split())
        if not name or name == r.place:
            return
        dest = next((s for s in e.rooms if s.place.casefold() == name.casefold()), None)
        if dest is r:
            return
        if not dest:
            if len(e.rooms) >= e.cap:
                return
            dest = await self.api.create(
                e, name, [], move["picture"], move["intro"], parent=r
            )
            await save()
        leads = [n for n in r.leads if n in move["leads"]]
        dest.leads.extend(n for n in leads if n not in dest.leads)
        r.leads = [n for n in r.leads if n not in leads]
        if dest.done:
            dest.done = False
            dest.after = dest.deadline = 0
        intro = clean(move["intro"], 270)
        if intro and not dest.note.endswith(intro):
            dest.note = clip((dest.note + "\n" + intro).strip(), 850)
        move["leads"] = [n for n in dest.leads if n in move["leads"]]
        await save()
        origin = link(self.api.cfg.guild, r.thread)
        target = link(self.api.cfg.guild, dest.thread)
        dst = await self.api.thread(e, dest)
        await ch.send(
            f"### ↗ [장소 이동 · {plain(dest.place, 60)}]({target})\n{clean(move['intro'], 350)}",
            allowed_mentions=NO_PINGS,
        )
        await dst.send(
            f"[출발지 · {plain(r.place, 60)}]({origin}) · 이동한 주연 **{plain(', '.join(move['leads']) or '없음', 250)}**",
            allowed_mentions=NO_PINGS,
        )
        if r is not e.rooms[0] and dest is not e.rooms[0]:
            main = await self.api.thread(e, e.rooms[0])
            await main.send(
                f"**새 경로** · [{plain(r.place, 60)}]({origin}) → [{plain(name, 60)}]({target})",
                allowed_mentions=NO_PINGS,
            )

    async def deliver(self, e, r, save):
        p = r.pending
        if p.get("skip"):
            r.done = True
            return
        ch = await self.api.thread(e, r)
        if p.get("idle"):
            r.idle += 1
            if now() >= e.end:
                r.done = True
                await ch.send(
                    "**이번 회차 접수를 마쳤어요.** 다음 일정은 관리실에서 결정해요.",
                    allowed_mentions=NO_PINGS,
                )
                return
            # 참여자가 없으면 반복 생성·과금하지 않고 접수 구간만 연장한다.
            previous_deadline = r.deadline
            period = ranges(e.timers)[0][1]
            if r.idle <= 2:
                r.deadline = min(now() + period * 60, e.end)
                hint = (
                    r.clue
                    if r.idle == 1 and r.clue
                    else "주변을 살피거나 동료와 다음 행동을 정해 보세요."
                )
                m = await ch.send(
                    f"**💡 단서** · {hint}\n⏳ 접수 연장 · <t:{r.deadline}:T>까지",
                    allowed_mentions=NO_PINGS,
                )
                r.after = m.id
            else:
                r.deadline = min(now() + period * 60, e.end)
                if r.idle == 3:
                    m = await ch.send(
                        f"**자유 참여** · <t:{e.end}:T>까지 지문이 들어오면 최대 {period}분 간격으로 확인해요.",
                        allowed_mentions=NO_PINGS,
                    )
                    r.after = m.id
                else:
                    r.after = discord.utils.time_snowflake(
                        datetime.fromtimestamp(previous_deadline, UTC), high=True
                    )
            return
        while p["index"] < len(p["messages"]):
            name, body = p["messages"][p["index"]]
            if name and name in e.cast:
                await self.api.actor(e, ch, name, body)
            else:
                art = self.api.art(ch, p["picture"]) if p["index"] == 0 else {}
                await ch.send(body, allowed_mentions=NO_PINGS, **art)
            p["index"] += 1
            await save()
        while p["branches"] and now() < e.end - 60 and not e.closing:
            move = p["branches"][0]
            await self.branch(e, r, move, ch, save)
            p["branches"].pop(0)
            await save()
        r.note = p["note"]
        r.recent = clip(
            "\n".join(f"{name} {text}" for name, text in p["messages"]), 1000
        )
        r.slow, r.clue = p["slow"], p["clue"]
        finished = p["done"] or now() >= e.end or e.closing
        if finished:
            await ch.send(
                "**이 장소의 접수를 마쳤어요.** 회차 종료와 다음 일정은 관리실에서 결정해요.",
                allowed_mentions=NO_PINGS,
            )
            r.done = True
        else:
            deadline = min(now() + p["minutes"] * 60, e.end)
            label = "마지막 접수" if deadline == e.end else "지문 접수"
            m = await ch.send(
                f"⏳ **{label} · {p['pace']}**  <t:{deadline}:T>까지 (<t:{deadline}:R>)\n"
                "-# 이 공지 아래부터 받습니다. 다른 장소에 있는 캐릭터는 해당 포스트에서 행동해 주세요.",
                allowed_mentions=NO_PINGS,
            )
            r.after = m.id
            r.deadline = deadline
        r.turns += 1
        r.idle = 0
