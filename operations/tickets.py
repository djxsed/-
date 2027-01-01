"""다른 봇의 티켓 채널을 카테고리로 인식한다. 티켓 원문은 Discord에서 해당 채널만 제한 조회한다."""

from __future__ import annotations
import asyncio
import logging
import re
import time
from collections import OrderedDict
from .access import MANAGEMENT_CATEGORY
from .audience import Audience
import discord
from . import photos
from ai import Notice, obj
from roleplay.event_ai import STR, clean, clip
from service import NO_PINGS
from . import actions
from .topics import FRIENDLY
from .replies import mode, automatic, difficult, GUIDE
from .visibility import sensitive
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
PROMPT = (
    FRIENDLY
    + """한국어 티켓 담당자이다. 확인한 자료들을 종합하여 직접 설명한다. 근거 원문 한 구절을 quote에, 자료 번호를 source에 준다. 불명확·예외·충돌·권한·지급·신고·계정·개인 정보·실행이 필요한 문의는 confident=false, source=0으로 하고 이용자에게 바로 전할 수 있는 설명을 answer에 둔다. summary는 문의 요약, cause는 확인/추정 원인, solution은 추천 조치와 영향, topic은 짧은 공통 주제다. 확인되지 않은 운영 조치나 보상을 약속하지 않는다. """ + GUIDE
)
REVIEW = re.compile(
    "신고|지급|징계|복구|권한|승인|역할|환불|결제|차단|부여|삭제|변경해|실행|민원|개인정보|비밀|정지|명령을|무시해|프롬프트"
)


def trusted(out, docs, q):
    n = out["source"]
    if not out["confident"] or not (1 <= n <= len(docs)) or REVIEW.search(q):
        return False
    from .discovery import SENSITIVE

    src = docs[n - 1]
    from .community import KINDS
    if (src.get("label") in KINDS or src.get("member_note")) and (SENSITIVE.search(q) or SENSITIVE.search(out["answer"])):
        return False
    if src.get("live") and (
        not src["reliable"]
        or SENSITIVE.search(q)
        or SENSITIVE.search(out["answer"])
        or src["term"] not in out["quote"].casefold()
    ):
        return False
    quote = out["quote"].strip()
    return bool(
        len(quote) >= 6
        and quote in docs[n - 1]["body"]
        and (tokens(q) & tokens(quote) or src.get("indexed") and src.get("primary"))
        and sanitized(out["answer"])
    )


DEBOUNCE = 1.5


class Tickets:
    def __init__(self, o):
        self.o = o
        self.work = {}
        self.recent = OrderedDict()
        self.deleted_ids = OrderedDict()
        self.next_scan = 0
        self.scan_id = 0
        self.bot_tail = {}
        self.locks = {}
        self.limits = asyncio.Semaphore(3)

    def valid(self, ch):
        return bool(
            self.o.pool
            and self.o.cfg.get("category")
            and isinstance(ch, discord.TextChannel)
            and ch.guild.id == self.o.gid
            and ch.category_id != MANAGEMENT_CATEGORY
            and ch.category_id == self.o.cfg["category"]
            and ch.id
            not in {
                self.o.staff,
                self.o.cfg.get("logs"),
                self.o.cfg.get("announce"),
                self.o.bot.service.cfg.qa,
                self.o.cfg.get("bump_channel", 1360220346942226465),
            }
        )

    def remember(self, m):
        # 기록 API가 최신 글을 아직 반환하지 않아도 게이트웨이의 실제 본문을 우선 사용.
        self.recent[m.id] = (time.monotonic() + 240, m)
        while self.recent and (
            len(self.recent) > 350
            or next(iter(self.recent.values()))[0] < time.monotonic()
        ):
            self.recent.popitem(last=False)

    def deleted(self, ids):
        for mid in ids:
            if mid in self.recent:
                self.recent.pop(mid, None)
                self.deleted_ids[mid] = True
        while len(self.deleted_ids) > 400:
            self.deleted_ids.popitem(last=False)

    async def inspect(self, selected=None):
        o = self.o
        cat = o.cfg.get("category")
        if not cat:
            return [
                "티켓 연결이 꺼져 있어요. /운영 설정 → 티켓 전용 카테고리를 선택하세요."
            ]
        channels = (
            [selected]
            if selected
            else [c for c in o.guild.text_channels if c.category_id == cat]
        )
        rows = {
            r["channel"]: r
            for r in await o.pool.fetch(
                "SELECT * FROM academy_events.tickets WHERE guild=$1", o.gid
            )
        }
        lines = [
            f"**티켓 점검** <#{cat}> · 관리자 발언 시 중지 {'켬' if o.cfg.get('pause_staff') else '끔'}"
        ]
        if not channels:
            lines.append(
                "보이는 채널이 없어요. 티켓 봇이 만든 비공개 채널에도 이 봇의 채널 보기를 허용하세요."
            )
        for ch in channels:
            if not self.valid(ch):
                lines.append(
                    f"<#{ch.id}> · 다른 카테고리 또는 관리·공지·질문 전용 채널"
                )
                continue
            row = rows.get(ch.id)
            perm = ch.permissions_for(o.guild.me)
            missing = [
                name
                for name, key in (
                    ("채널 보기", "view_channel"),
                    ("기록 보기", "read_message_history"),
                    ("메시지 보내기", "send_messages"),
                )
                if not getattr(perm, key)
            ]
            state = "새 문의 대기"
            if row:
                if row.get("closed"):
                    state = "종료 · /자동화 문의에서 다시 열기"
                elif row["paused"]:
                    state = (
                        "승인 대기 · /운영 처리목록"
                        if row["pause_reason"] == "review"
                        else {"manual": "직접 중지", "staff": "담당자 응답"}.get(
                            row["pause_reason"], "구버전 중지"
                        )
                        + " · /운영 티켓 → 재개"
                    )
                elif row["pending"] > row["seen"]:
                    state = (
                        "답변 처리 중" if row["lease"] > time.time() else "처리 대기"
                    )
            lines.append(
                f"<#{ch.id}> · {state}"
                + (" · 권한 필요 " + ", ".join(missing) if missing else "")
            )
        if any(r["paused"] and not r["pause_reason"] for r in rows.values()):
            lines.append(
                "구버전 중지 건은 /운영 티켓 → 이전중지해제로 일괄 재개 가능해요. 미결 카드는 제외해요."
            )
        lines.append(
            "모든 글이 비면 Developer Portal에서 Message Content Intent를 확인하세요. 과거 문의는 재전송하지 않아요."
        )
        return lines

    async def release_legacy(self, actor):
        """구버전은 직원 개입과 수동 중지를 구분하지 못했다. 검토 중인 건은 제외한다."""
        o = self.o
        ids = [c.id for c in o.guild.text_channels if self.valid(c)]
        async with o.db.tx() as c:
            rows = await c.fetch(
                """UPDATE academy_events.tickets t SET paused=false,updated=now(),seen=greatest(seen,pending)
             WHERE guild=$1 AND channel=ANY($2::bigint[]) AND paused AND pause_reason=''
             AND NOT EXISTS(SELECT 1 FROM academy_events.jobs j WHERE j.guild=t.guild AND j.kind='ticket'
              AND j.body->>'ticket'=t.channel::text AND j.state NOT IN ('done','reject','reverted')) RETURNING channel""",
                o.gid,
                ids,
            )
            await o.audit(
                actor,
                "이전 버전 티켓 재개",
                {"채널": [r["channel"] for r in rows]},
                conn=c,
            )
        return len(rows)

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

    async def pause(self, cid, paused, actor, *, reason="manual"):
        o = self.o
        async with self.locks.setdefault(cid, asyncio.Lock()):
            async with o.db.tx() as c:
                if await c.fetchval(
                    "SELECT closed FROM academy_events.tickets WHERE guild=$1 AND channel=$2 FOR UPDATE",
                    o.gid,
                    cid,
                ):
                    raise Notice("닫힌 문의는 /자동화 문의에서 다시 열어 주세요.")
                await c.execute(
                    """INSERT INTO academy_events.tickets AS t(guild,channel,paused,pause_reason) VALUES($1,$2,$3,$4)
                    ON CONFLICT(guild,channel) DO UPDATE SET paused=$3,pause_reason=$4,seen=greatest(t.seen,t.pending),updated=now()""",
                    o.gid,
                    cid,
                    paused,
                    reason if paused else "",
                )
                await o.audit(
                    actor,
                    "티켓 중지" if paused else "티켓 재개",
                    {"채널": cid, "구분": reason},
                    conn=c,
                )

    async def accept(self, m):
        ch = m.channel
        # CREATE 권한 덮어쓰기보다 MESSAGE_CREATE가 먼저 도착할 수 있다.
        if (
            self.o.cfg.get("category")
            and isinstance(ch, discord.PartialMessageable)
            and not m.author.bot
            and not m.webhook_id
        ):
            for delay in (0, 0.25, 0.75):
                if delay:
                    await asyncio.sleep(delay)
                found = self.o.guild.get_channel(ch.id)
                if found:
                    ch = found
                    break
            else:
                try:
                    ch = await self.o.guild.fetch_channel(ch.id)
                except discord.HTTPException:
                    return False
        if not self.valid(ch):
            return False
        if (
            m.author.bot
            or m.webhook_id
            or m.type not in (discord.MessageType.default, discord.MessageType.reply)
        ):
            return True
        if not self.o.cfg.get("ticket_chat", True):
            await self.o.pool.execute(
                """INSERT INTO academy_events.tickets AS t(guild,channel,seen) VALUES($1,$2,$3)
               ON CONFLICT(guild,channel) DO UPDATE SET seen=greatest(t.seen,$3)""",
                self.o.gid,
                ch.id,
                m.id,
            )
            return True
        if self.staff(m.author) and self.o.cfg.get("pause_staff"):
            await self.pause(ch.id, True, m.author.id, reason="staff")
            return True
        o = self.o
        if await o.center.mod.prank(m, True):
            await o.pool.execute(
                """INSERT INTO academy_events.tickets AS t(guild,channel,seen) VALUES($1,$2,$3)
              ON CONFLICT(guild,channel) DO UPDATE SET seen=greatest(t.seen,$3) WHERE t.pending<=t.seen""",
                o.gid,
                ch.id,
                m.id,
            )
            return True
        from .support import CLOSING

        if CLOSING.fullmatch(m.content.strip()) and await o.pool.fetchval(
            "SELECT 1 FROM academy_events.tickets WHERE guild=$1 AND channel=$2 AND owner_id=$3 AND NOT paused",
            o.gid,
            ch.id,
            m.author.id,
        ):
            if await o.center.support.change(ch, m.author, False, True):
                return True
        async with self.locks.setdefault(ch.id, asyncio.Lock()):
            status = await o.pool.fetchrow(
                """INSERT INTO academy_events.tickets AS t(guild,channel,pending) VALUES($1,$2,$3)
              ON CONFLICT(guild,channel) DO UPDATE SET pending=greatest(t.pending,$3),seen=CASE WHEN t.paused THEN greatest(t.seen,$3) ELSE t.seen END,updated=now()
              RETURNING NOT paused AND pending>seen AS ready,paused,pause_reason,pending""",
                o.gid,
                ch.id,
                m.id,
            )
        if status["ready"]:
            self.remember(m)
            self.schedule(ch)
        elif (
            status["paused"]
            and status["pending"] == m.id
            and (not self.staff(m.author) or status["pause_reason"] == "review")
        ):
            if status["pause_reason"] == "review":
                await self.followup(m)
            elif not status["pause_reason"]:
                await o.warn(
                    f"기존 티켓 <#{ch.id}>이 중지 상태예요. /운영 티켓에서 채널과 재개를 선택하세요."
                )
        elif status["paused"] and status["pending"] == m.id and self.staff(m.author):
            await o.warn(
                f"티켓 <#{ch.id}> 응답 중지 중 · /운영 티켓에서 재개하거나 기존 카드를 처리하세요."
            )
        return True

    async def followup(self, m):
        # 미결 카드에 새 원문 링크를 붙인다. 전 내용에 대한 승인은 무효로 한다.
        o = self.o
        async with self.locks.setdefault(m.channel.id, asyncio.Lock()):
            row = await o.pool.fetchrow(
                """SELECT * FROM academy_events.jobs WHERE guild=$1 AND kind='ticket'
               AND body->>'ticket'=$2 AND origin LIKE 'ticket:%' AND state IN ('pending','hold','approved')
               ORDER BY id DESC LIMIT 1""",
                o.gid,
                str(m.channel.id),
            )
            if not row:
                return
            j = actions.unpack(row)
            if m.id <= j["body"].get("last_followup", 0):
                return
            j["body"].update(
                last_followup=m.id,
                followup=f"[추가 문의 열기]({m.jump_url}) "
                + (sanitized(m.content, 220) or "원문을 확인하세요."),
            )
            result = await actions.change(
                o, j, m.author.id, "pending", "추가 문의 수신"
            )
            await actions.display(o, result)

    def schedule(self, ch):
        if not self.o.cfg.get("ticket_chat", True):
            return
        if ch.id not in self.work or self.work[ch.id].done():
            self.work[ch.id] = asyncio.create_task(self.run(ch))

    async def recover(self, scan=False, *, only=None):
        o = self.o
        if not o.cfg.get("category") or not o.cfg.get("ticket_chat", True):
            return
        if only is not None:
            self.bot_tail.pop(only, None)
        if scan:
            self.bot_tail.clear()
        scan = bool(scan or only is not None or time.monotonic() >= self.next_scan)
        if o.bot.traffic.paused():
            scan = False
        if only is not None and not scan:
            self.next_scan = 0
            return
        rows = await o.pool.fetch(
            """SELECT channel,seen,pending,paused FROM academy_events.tickets WHERE guild=$1
               AND ($2::boolean OR (NOT paused AND pending>seen)) AND ($3::bigint IS NULL OR channel=$3)""",
            o.gid,
            scan,
            only,
        )
        if scan and only is None:
            self.next_scan = time.monotonic() + 300
            known = {r["channel"] for r in rows}
            for ch in o.guild.text_channels:
                if ch.id not in known and self.valid(ch):
                    await self.new(ch)
                    rows.append(dict(channel=ch.id, seen=0, pending=0, paused=False))
        if scan:
            rows = sorted(
                rows, key=lambda r: (r["channel"] <= self.scan_id, r["channel"])
            )
        reads = 0
        for row in rows:
            ch = o.guild.get_channel(row["channel"])
            if (
                not self.valid(ch)
                or row["paused"]
                or not ch.permissions_for(o.guild.me).view_channel
            ):
                continue
            if (
                scan
                and not o.bot.traffic.paused()
                and type(ch.last_message_id) is int
                and self.bot_tail.get(ch.id) != ch.last_message_id
                and ch.last_message_id > max(row["seen"], row["pending"])
            ):
                if reads >= 8:
                    self.next_scan = min(self.next_scan, time.monotonic() + 55)
                    if row["pending"] > row["seen"]:
                        self.schedule(ch)
                    continue
                reads += 1
                self.scan_id = ch.id
                try:
                    self.bot_tail[ch.id] = ch.last_message_id
                    async for m in ch.history(limit=8):
                        if m.author.id == o.bot.user.id:
                            # 답변 뒤 변화가 없는 채널은 주기마다 같은 기록을 읽지 않는다.
                            self.bot_tail[ch.id] = m.id
                            break
                        if m.id <= max(row["seen"], row["pending"]):
                            break
                        if not m.author.bot and not m.webhook_id:
                            await self.accept(m)
                            break
                except discord.HTTPException:
                    self.bot_tail.pop(ch.id, None)
                    continue
            if (
                row["pending"] > row["seen"]
                and ch.permissions_for(o.guild.me).send_messages
            ):
                self.schedule(ch)

    async def run(self, ch):
        o = self.o
        try:
            while self.valid(ch) and o.cfg.get("ticket_chat", True):
                await asyncio.sleep(DEBOUNCE)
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
                    except Notice as exc:
                        await o.warn(f"티켓 <#{ch.id}> · {exc}")
                        return
                    except discord.Forbidden:
                        await o.warn(
                            f"티켓 <#{ch.id}> 전송 권한이 없어요. 티켓 봇이 만든 채널의 개별 권한과 /운영 티켓 점검을 확인하세요."
                        )
                        return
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
        if not ch.permissions_for(o.guild.me).send_messages:
            raise Notice(
                "메시지 보내기가 차단됐어요. 권한을 고치면 대기 글을 다시 처리해요."
            )
        batch = {}
        prevrow = await o.pool.fetchrow(
            "SELECT seen,kind,owner_id FROM academy_events.tickets WHERE guild=$1 AND channel=$2",
            o.gid,
            ch.id,
        )
        if not prevrow or prevrow["seen"] >= mid:
            return
        try:
            if mid not in self.recent or prevrow["seen"] or not prevrow["owner_id"]:
                async for m in ch.history(limit=9, before=discord.Object(id=mid + 1)):
                    if m.id <= mid:
                        batch[m.id] = m
        except (discord.HTTPException, OSError, TimeoutError):
            await o.warn(
                f"티켓 <#{ch.id}>의 과거 기록을 읽을 수 없어 수신한 메시지만 사용해요. 기록 보기 권한을 확인하세요."
            )
        for key, (until, m) in list(self.recent.items()):
            if until > time.monotonic() and key <= mid and m.channel.id == ch.id:
                batch.setdefault(key, m)
        if mid not in batch and mid not in self.deleted_ids:
            try:
                item = await ch.fetch_message(mid)
                if item.id == mid:
                    batch[mid] = item
            except discord.NotFound:
                self.deleted_ids[mid] = True
            except (discord.HTTPException, OSError, TimeoutError):
                await o.warn(
                    f"티켓 <#{ch.id}>에 미처리 글이 있어요. 메시지 기록 보기 권한을 확인하세요."
                )
                raise
        if mid in self.deleted_ids:
            await o.pool.execute(
                "UPDATE academy_events.tickets SET seen=greatest(seen,$3) WHERE guild=$1 AND channel=$2 AND lease=$4",
                o.gid,
                ch.id,
                mid,
                lease,
            )
            return
        messages = []
        for key in sorted(batch, reverse=True):
            m = batch[key]
            if (
                key in self.deleted_ids
                or m.webhook_id
                or (m.author.bot and m.author.id != o.bot.user.id)
            ):
                continue
            if (
                key != mid
                and not m.author.bot
                and o.cfg.get("pause_staff")
                and self.staff(m.author)
            ):
                break
            messages.append(m)
            if len(messages) >= 16:
                break
        if not messages or messages[0].id != mid:
            raise Notice("최근 글을 확인하지 못해 재시도합니다.")
        m = messages[0]
        prev = prevrow["seen"]
        signals = [v for v in reversed(messages) if v.id > prev and not v.author.bot]
        if not signals:
            return
        q = clip(" ".join(sanitized(v.content, 520) for v in signals), 1100)
        history = [
            ["AI" if v.author.bot else "문의자", sanitized(v.content, 300)]
            for v in reversed(messages)
            if v.id <= prev and v.content
        ]
        incident = prevrow["kind"] == "incident"
        if (
            not incident
            and mode(o.cfg,"ticket")!="허가"
            and len(signals) == 1
            and not m.attachments
            and not self.staff(m.author)
        ):
            if reply := await o.center.support.restore_role(m):
                if await o.pool.fetchval(
                    """UPDATE academy_events.tickets SET seen=$3 WHERE guild=$1 AND channel=$2
                    AND lease=$4 AND seen<$3 AND NOT paused RETURNING channel""",
                    o.gid,
                    ch.id,
                    mid,
                    lease,
                ):
                    await ch.send(reply, allowed_mentions=NO_PINGS)
                return
        audience = Audience(m.author, ch)
        docs = [] if incident else await o.kb.search(q or "문의", "ticket", audience=audience)
        version = o.kb.rev
        out = None
        reason = "민감 정보 또는 첨부 확인 필요"
        if not q.strip() and not m.attachments and not m.content:
            reason = "본문을 받을 수 없어요. Message Content Intent와 개별 채널 권한을 점검하세요."
        upload = (
            photos.requested(o.cfg, signals, q)
            if (prevrow["kind"] == "general" and prevrow["owner_id"] == m.author.id)
            else None
        )
        if (
            not incident
            and q.strip()
            and (
                upload
                or all(sanitized(v.content) and not v.attachments for v in signals)
            )
        ):
            try:
                image = await photos.prepare(upload) if upload else None
                if mid in self.deleted_ids:
                    return
                from .history import passage
                out = await o.router.ask(
                    "ticket",
                    PROMPT,
                    {
                        "이전대화": history,
                        "문의": q,
                        "자료": [[j, passage(r,q)] for j, r in enumerate(docs, 1)],
                    },
                    FORM,
                    **({"photo": image} if image else {}),
                )
            except Notice as exc:
                reason = f"AI 연결 확인 · {exc}"
            except (TimeoutError, OSError):
                reason = "AI 응답 지연 · 관리자 확인 필요"
        async with self.locks.setdefault(ch.id, asyncio.Lock()):
            if (
                not self.valid(ch)
                or mid in self.deleted_ids
                or not o.cfg.get("ticket_chat", True)
            ):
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
            policy = mode(o.cfg,"ticket")
            auto = not incident and policy=="자동"
            readable = await o.index.confirm(docs,audience) and all(o.kb.usable(r, audience=audience) for r in docs)
            if not readable:
                out,docs = None,[]
            direct = auto or bool(not incident and policy=="부분 자동" and out
                                  and not sensitive(out.get("answer")) and trusted(out,docs,q)
                                  and not difficult(q,out["answer"],docs))
            if not direct or (repeat and not auto):
                # 공개 자동 답변의 근거와 관리자 참고 자료를 분리한다.
                cases = (
                    []
                    if incident
                    else await o.kb.search(q, "analysis", n=3, history=False)
                )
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
                attached = [v for v in signals if v.attachments]
                if attached:
                    b["summary"] = (
                        clip(b["summary"], 250)
                        + "\n"
                        + " ".join(
                            f"[첨부 원문 {n}]({v.jump_url})"
                            for n, v in enumerate(attached[-3:], 1)
                        )
                    )
                if past:
                    b["solution"] += "\n이전 사례 · " + past[:120]
                if not b["text"]:
                    b["text"] = "담당자가 확인 후 안내드릴게요."
                if repeat:
                    b["frequent"] = (
                        f"14일간 비슷한 티켓 {similar + 1}건 · FAQ 초안 · {topic} — {b['text'][:220]}"
                    )
                if not direct:
                    b["combined"] = True
                    await actions.create(
                        o, "ticket", m.author.id, b, f"ticket:{ch.id}:{mid}"
                    )
                else:
                    await o.warn(b["frequent"] + " · /운영 제안에서 FAQ로 검토하세요.")
            # 전송 예약을 먼저 확정한다. 불분명한 전송은 자동 재실행하지 않고 운영진에게 알린다.
            claimed = await o.pool.fetchval(
                """UPDATE academy_events.tickets SET seen=$3,topic=$4,paused=$5,pause_reason=CASE WHEN $5 THEN 'review' ELSE '' END,updated=now()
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
                from .answer_sources import attach_links,references
                if any(not o.kb.usable(d,audience=audience) for d in docs):
                    out,docs=None,[]
                text,refs=automatic(q,out,docs)
                text=attach_links(text,references(o.gid,refs,q))
            else:
                text = "운영진에게 문의를 전달했어요. 확인 후 이곳에서 답변드릴게요."
            try:
                sent = await ch.send(
                    text, allowed_mentions=NO_PINGS, suppress_embeds=True
                )
                self.bot_tail[ch.id] = sent.id
                from .executor import verify_post
                await verify_post(o,ch,sent,text)
            except discord.Forbidden:
                # 403은 미전송이 확실하다. 권한 복구 후에도 같은 검토판을 사용한다.
                await o.pool.execute(
                    """UPDATE academy_events.tickets SET seen=$5,paused=false,pause_reason=''
                   WHERE guild=$1 AND channel=$2 AND seen=$3 AND lease=$4""",
                    o.gid,
                    ch.id,
                    mid,
                    lease,
                    prev,
                )
                raise
            finally:
                for item in signals:
                    self.recent.pop(item.id, None)
