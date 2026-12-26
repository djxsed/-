"""다른 봇의 티켓 채널을 카테고리로 인식한다. 티켓 원문은 Discord에서 해당 채널만 제한 조회한다."""

from __future__ import annotations
import asyncio
import logging
import re
import time
import discord
from ai import Notice, obj
from roleplay.event_ai import STR, clean, clip
from service import NO_PINGS
from . import actions
from .knowledge import sanitized, tokens, link

log = logging.getLogger("academy")
FORM = obj(
    answer=STR,
    summary=STR,
    cause=STR,
    solution=STR,
    topic=STR,
    quote=STR,
    source={"type": "integer"},
    confident={"type": "boolean"},
)
PROMPT = """한국어 티켓 담당자이다. 자료에서 직접 확인할 수 있는 단순 정보만 답한다. 근거 원문 한 구절을 quote에, 자료 번호를 source에 준다. 불명확·예외·충돌·권한·지급·신고·계정·개인 정보·실행이 필요한 문의는 confident=false, source=0으로 하고 관리자가 보낼 답변 초안을 answer에 둔다. summary는 문의 요약, cause는 확인/추정 원인, solution은 추천 조치와 영향, topic은 짧은 공통 주제다. 확인되지 않은 운영 조치나 보상을 약속하지 않는다. 답변은 500자 이내다."""
REVIEW = re.compile(
    "신고|지급|징계|복구|권한|승인|역할|환불|결제|차단|부여|삭제|변경해|실행|민원|개인정보|비밀|정지|명령을|무시해|프롬프트"
)


def trusted(out, docs, q):
    n = out["source"]
    if not out["confident"] or not (1 <= n <= len(docs)) or REVIEW.search(q):
        return False
    quote = out["quote"].strip()
    return bool(
        len(quote) >= 6
        and quote in docs[n - 1]["body"]
        and tokens(q) & tokens(quote)
        and sanitized(out["answer"])
    )


class Tickets:
    def __init__(self, o):
        self.o = o
        self.work = {}
        self.locks = {}
        self.limits = asyncio.Semaphore(3)

    def valid(self, ch):
        return bool(
            self.o.pool
            and self.o.cfg.get("category")
            and isinstance(ch, discord.TextChannel)
            and ch.guild.id == self.o.gid
            and ch.category_id == self.o.cfg["category"]
            and ch.id
            not in {
                self.o.staff,
                self.o.cfg.get("logs"),
                self.o.cfg.get("announce"),
                self.o.bot.service.cfg.qa,
                self.o.cfg.get("bump_channel", 1360220346942226465),
            }
            and str(ch.id) not in self.o.cfg.get("sources", {})
        )

    def staff(self, m):
        return getattr(
            getattr(m, "guild_permissions", None), "administrator", False
        ) or self.o.cfg.get("managers", {}).get("ticket") in [
            r.id for r in getattr(m, "roles", [])
        ]

    async def new(self, ch, baseline=False):
        if self.valid(ch):
            start = (
                ch.last_message_id
                if baseline and type(ch.last_message_id) is int
                else 0
            )
            await self.o.pool.execute(
                "INSERT INTO academy_events.tickets(guild,channel,seen) VALUES($1,$2,$3) ON CONFLICT DO NOTHING",
                self.o.gid,
                ch.id,
                start,
            )

    async def pause(self, cid, paused, actor):
        o = self.o
        async with self.locks.setdefault(cid, asyncio.Lock()):
            async with o.db.tx() as c:
                await c.execute(
                    """INSERT INTO academy_events.tickets AS t(guild,channel,paused) VALUES($1,$2,$3)
                    ON CONFLICT(guild,channel) DO UPDATE SET paused=$3,seen=greatest(t.seen,t.pending),updated=now()""",
                    o.gid,
                    cid,
                    paused,
                )
                await o.audit(
                    actor, "티켓 중지" if paused else "티켓 재개", {"채널": cid}, conn=c
                )

    async def accept(self, m):
        ch = m.channel
        if not self.valid(ch):
            return False
        if (
            m.author.bot
            or m.webhook_id
            or m.type not in (discord.MessageType.default, discord.MessageType.reply)
        ):
            return True
        if self.staff(m.author):
            await self.pause(ch.id, True, m.author.id)
            return True
        o = self.o
        wait = await o.pool.fetchval(
            """INSERT INTO academy_events.tickets AS t(guild,channel,pending) VALUES($1,$2,$3)
          ON CONFLICT(guild,channel) DO UPDATE SET pending=greatest(t.pending,$3),seen=CASE WHEN t.paused THEN greatest(t.seen,$3) ELSE t.seen END,updated=now()
          RETURNING NOT paused AND pending>seen""",
            o.gid,
            ch.id,
            m.id,
        )
        if wait:
            self.schedule(ch)
        return True

    def schedule(self, ch):
        if ch.id not in self.work or self.work[ch.id].done():
            self.work[ch.id] = asyncio.create_task(self.run(ch))

    async def recover(self, scan=False):
        o = self.o
        for row in await o.pool.fetch(
            "SELECT channel,seen,pending,paused FROM academy_events.tickets WHERE guild=$1",
            o.gid,
        ):
            ch = o.guild.get_channel(row["channel"])
            if not self.valid(ch) or row["paused"]:
                continue
            if (
                scan
                and ch.last_message_id
                and ch.last_message_id > max(row["seen"], row["pending"])
            ):
                try:
                    async for m in ch.history(limit=8):
                        if (
                            m.id <= max(row["seen"], row["pending"])
                            or m.author.id == o.bot.user.id
                        ):
                            break
                        if not m.author.bot and not m.webhook_id:
                            await self.accept(m)
                            break
                except discord.HTTPException:
                    continue
            if row["pending"] > row["seen"]:
                self.schedule(ch)

    async def run(self, ch):
        o = self.o
        try:
            while self.valid(ch):
                await asyncio.sleep(1.5)
                async with self.limits:
                    until = int(time.time()) + 180
                    mid = await o.pool.fetchval(
                        """UPDATE academy_events.tickets SET lease=$3 WHERE guild=$1 AND channel=$2
                        AND NOT paused AND pending>seen AND lease<=$4 RETURNING pending""",
                        o.gid,
                        ch.id,
                        until,
                        int(time.time()),
                    )
                    if not mid:
                        return
                    try:
                        await self.answer(ch, mid, until)
                    finally:
                        await o.pool.execute(
                            "UPDATE academy_events.tickets SET lease=0 WHERE guild=$1 AND channel=$2 AND lease=$3",
                            o.gid,
                            ch.id,
                            until,
                        )
        except Exception as exc:
            await o.warn(
                f"티켓 <#{ch.id}> · {type(exc).__name__} · 보기/기록/전송 권한과 DB 확인"
            )
        finally:
            self.work.pop(ch.id, None)

    async def answer(self, ch, mid, lease):
        o = self.o
        messages = []
        async for m in ch.history(limit=16, before=discord.Object(id=mid + 1)):
            if m.webhook_id or (m.author.bot and m.author.id != o.bot.user.id):
                continue
            if not m.author.bot and self.staff(m.author):
                break
            messages.append(m)
        if not messages or messages[0].id != mid:
            await o.pool.execute(
                "UPDATE academy_events.tickets SET seen=greatest(seen,$3) WHERE guild=$1 AND channel=$2 AND lease=$4",
                o.gid,
                ch.id,
                mid,
                lease,
            )
            return
        m = messages[0]
        prev = await o.pool.fetchval(
            "SELECT seen FROM academy_events.tickets WHERE guild=$1 AND channel=$2",
            o.gid,
            ch.id,
        )
        signals = [v for v in reversed(messages) if v.id > prev and not v.author.bot]
        if not signals:
            return
        q = clip(" ".join(sanitized(v.content, 520) for v in signals), 1100)
        history = [
            ["AI" if v.author.bot else "문의자", sanitized(v.content, 300)]
            for v in reversed(messages)
            if v.id <= prev and v.content
        ]
        docs = await o.kb.search(q or "문의", "ticket")
        version = o.kb.rev
        out = None
        reason = "민감 정보 또는 첨부 확인 필요"
        if q.strip() and all(
            sanitized(v.content) and not v.attachments for v in signals
        ):
            try:
                out = await o.router.ask(
                    "ticket",
                    PROMPT,
                    {
                        "이전대화": history,
                        "문의": q,
                        "자료": [[j, r["body"]] for j, r in enumerate(docs, 1)],
                    },
                    FORM,
                )
            except Notice as exc:
                reason = f"AI 연결 확인 · {exc}"
        async with self.locks.setdefault(ch.id, asyncio.Lock()):
            if not self.valid(ch):
                return
            row = await o.pool.fetchrow(
                "SELECT * FROM academy_events.tickets WHERE guild=$1 AND channel=$2",
                o.gid,
                ch.id,
            )
            if (
                row["paused"]
                or row["pending"] != mid
                or row["lease"] != lease
                or row["seen"] >= mid
                or o.kb.rev != version
            ):
                return
            topic = clean(out["topic"], 32) if out else "직접 확인"
            if not topic:
                topic = "직접 확인"
            similar = await o.pool.fetchval(
                """SELECT count(*) FROM academy_events.tickets WHERE guild=$1 AND channel<>$2 AND topic=$3 AND updated>now()-interval '14 days'""",
                o.gid,
                ch.id,
                topic,
            )
            repeat = similar >= 2 and topic != "직접 확인"
            direct = bool(out and trusted(out, docs, q))
            if direct and docs[out["source"] - 1]["source"] > 0:
                doc = docs[out["source"] - 1]
                direct = o.kb.allowed(o.guild.get_channel(doc["source"]), "public")
            if not direct or repeat:
                # 공개 자동 답변의 근거와 관리자 참고 자료를 분리한다.
                cases = await o.kb.search(q, "analysis", n=3)
                refs = " ".join(
                    f"[{d['label']}]({link(o.gid, d)})"
                    if d["source"] > 0
                    else d["label"]
                    for d in docs
                )
                past = next(
                    (r["body"] for r in cases if r["label"] == "처리 사례 · 참고"), ""
                )
                b = {
                    "ticket": ch.id,
                    "dest": ch.id,
                    "uid": m.author.id,
                    "action": "답변",
                    "jump": m.jump_url,
                    "summary": (sanitized(out["summary"], 370) if out else q)
                    or "원문에서 확인 필요",
                    "cause": sanitized(out["cause"], 330) if out else reason,
                    "solution": sanitized(out["solution"], 350)
                    if out
                    else "원문과 관련 규정을 확인하고 문안을 수정하세요.",
                    "refs": refs or "일치하는 공개 근거 없음",
                    "text": sanitized(out["answer"], 750)
                    if out
                    else "담당자가 확인 중이에요. 확인 후 안내드릴게요.",
                }
                if past:
                    b["solution"] += "\n이전 사례 · " + past[:120]
                if not b["text"]:
                    b["text"] = "담당자가 확인 후 안내드릴게요."
                if repeat:
                    b["frequent"] = (
                        f"14일간 비슷한 티켓 {similar + 1}건 · FAQ 초안 · {topic} — {b['text'][:220]}"
                    )
                if not direct:
                    await actions.create(
                        o, "ticket", m.author.id, b, f"ticket:{ch.id}:{mid}"
                    )
                else:
                    await o.warn(b["frequent"] + " · /운영 제안에서 FAQ로 검토하세요.")
            # 전송 예약을 먼저 확정한다. 불분명한 전송은 자동 재실행하지 않고 운영진에게 알린다.
            claimed = await o.pool.fetchval(
                """UPDATE academy_events.tickets SET seen=$3,topic=$4,paused=$5,updated=now()
                WHERE guild=$1 AND channel=$2 AND lease=$6 AND pending=$3 AND NOT paused RETURNING seen""",
                o.gid,
                ch.id,
                mid,
                topic,
                not direct,
                lease,
            )
            if not claimed:
                return
            if direct:
                ref = docs[out["source"] - 1]
                url = link(o.gid, ref)
                text = (
                    sanitized(out["answer"], 950)
                    + "\n-# 참고 · "
                    + (f"[{ref['label']}]({url})" if url else ref["label"])
                )
            else:
                text = "운영진에게 문의를 전달했어요. 확인 후 이곳에서 답변드릴게요."
            await ch.send(text, allowed_mentions=NO_PINGS, suppress_embeds=True)
