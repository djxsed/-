"""문의 패널과 본인 확인. 외부 봇 티켓은 답변만 하고 수명 주기는 건드리지 않는다."""

from __future__ import annotations
import asyncio
from datetime import timedelta
import re
import time

import discord
from ai import Notice
from roleplay.event_ai import clip
from service import NO_PINGS, review_roles
from . import actions
from .knowledge import sanitized
from .tickets import FORM, PROMPT, trusted, REVIEW

CATEGORY = 1366194804802715728
KINDS = {"general": "일반 문의", "incident": "사건 문의"}
CLOSING = re.compile(
    r"^(?:해결(?:했|됐|되었)(?:어요|습니다|다)?|(?:티켓\s*)?닫아\s*주(?:세요|셔도 돼요)|문의\s*종료)[! .~]*$"
)


class Support:
    def __init__(self, h):
        self.h = h
        self.o = h.o
        self.mutex = asyncio.Lock()
        self.queue = {}
        self.answers = {}
        self.last_busy = {}
        self.limit = asyncio.Semaphore(2)

    async def panel(self, channel, title, body, existing=None):
        o = self.o
        if channel.guild.id != o.gid or o.tickets.valid(channel):
            raise Notice("티켓 전용 카테고리 밖에 패널을 설치해 주세요.")
        if not o.cfg.get("category"):
            raise Notice("/운영 설정에서 티켓 카테고리를 먼저 지정해 주세요.")
        card = discord.Embed(title=title[:100], description=body[:1000], color=0x43BC83)
        view = self.h.view(
            "panel",
            0,
            0,
            [
                (k, label)
                for k, label in [
                    ("general", "📩 일반 문의"),
                    ("incident", "⚠️ 사건 문의"),
                ]
                if o.cfg.get(k, True)
            ],
        )
        opts = dict(embed=card, view=view, allowed_mentions=NO_PINGS)
        if existing:
            msg = await channel.get_partial_message(existing).edit(**opts)
        else:
            msg = await channel.send(**opts)
        values = {
            "panel_id": msg.id,
            "panel_channel": channel.id,
            "panel_title": title,
            "panel_body": body,
        }
        if any(o.cfg.get(k) != v for k, v in values.items()):
            await o.configure(o.bot.user.id, values)
        return msg

    async def open(self, i, kind):
        o = self.o
        if (
            i.guild_id != o.gid
            or kind not in KINDS
            or i.message.id != o.cfg.get("panel_id")
            or i.channel_id != o.cfg.get("panel_channel")
        ):
            raise Notice("지금 사용 중인 문의 패널을 이용해 주세요.")
        category = o.guild.get_channel(o.cfg.get("category", 0))
        if not isinstance(category, discord.CategoryChannel):
            raise Notice("티켓 카테고리를 확인해 주세요.")
        if not o.cfg.get(kind, True):
            raise Notice("지금은 이 문의 유형을 잠시 쉬고 있어요.")
        uid = i.user.id
        async with self.mutex:
            old = await o.pool.fetchval(
                "SELECT channel FROM academy_events.tickets WHERE guild=$1 AND owner_id=$2 AND kind=$3 AND closed IS NULL",
                o.gid,
                uid,
                kind,
            )
            if old:
                if o.guild.get_channel(old):
                    return f"이미 열린 문의가 있어요. <#{old}>에서 이어 주세요."
                try:
                    await o.guild.fetch_channel(old)
                except discord.NotFound:
                    await self.removed(old)
                else:
                    return f"이미 열린 문의가 있어요. <#{old}>에서 이어 주세요."
            if not await o.pool.fetchval(
                """INSERT INTO academy_events.ticket_slots AS t(guild,uid,kind,nonce) VALUES($1,$2,$3,$4)
                ON CONFLICT(guild,uid,kind) DO UPDATE SET nonce=$4,started=now()
                WHERE t.started<now()-interval '3 minutes' RETURNING nonce""",
                o.gid,
                uid,
                kind,
                i.id,
            ):
                raise Notice("문의 채널을 준비하고 있어요. 잠시 후 다시 확인해 주세요.")
            try:
                permissions = {
                    o.guild.default_role: discord.PermissionOverwrite(
                        view_channel=False
                    ),
                    i.user: discord.PermissionOverwrite(
                        view_channel=True,
                        read_message_history=True,
                        send_messages=True,
                        attach_files=True,
                    ),
                    o.guild.me: discord.PermissionOverwrite(
                        view_channel=True,
                        send_messages=True,
                        read_message_history=True,
                        manage_channels=True,
                    ),
                }
                ch = await o.guild.create_text_channel(
                    f"ticket-{kind}-{str(i.id)[-6:]}",
                    category=category,
                    overwrites=permissions,
                    reason=f"문의 개설 {i.id}",
                )
                await o.pool.execute(
                    """INSERT INTO academy_events.tickets(guild,channel,owner_id,kind) VALUES($1,$2,$3,$4)
                    ON CONFLICT(guild,channel) DO UPDATE SET owner_id=$3,kind=$4""",
                    o.gid,
                    ch.id,
                    uid,
                    kind,
                )
                first = await ch.send(
                    f"**{KINDS[kind]}** · 편하게 말씀해 주세요. 이곳은 본인과 서버 관리자만 볼 수 있어요.\n"
                    + (
                        "언제, 어디서 있었던 일인지와 메시지 링크를 알려 주시면 운영진이 살펴볼게요."
                        if kind == "incident"
                        else "궁금한 점이나 빠진 역할 이름을 적어 주세요. 비밀번호 같은 정보는 보내지 마세요."
                    ),
                    view=self.h.view(
                        "ticket",
                        ch.id,
                        0,
                        [("close", "문의 닫기"), ("open", "다시 열기")],
                    ),
                    allowed_mentions=NO_PINGS,
                )
                await o.pool.execute(
                    "UPDATE academy_events.tickets SET header=$3 WHERE guild=$1 AND channel=$2",
                    o.gid,
                    ch.id,
                    first.id,
                )
                await o.audit(uid, "문의 개설", {"채널": ch.id, "종류": kind})
                return f"문의방을 열었어요. <#{ch.id}>에 편하게 남겨 주세요."
            finally:
                await o.pool.execute(
                    "DELETE FROM academy_events.ticket_slots WHERE guild=$1 AND uid=$2 AND kind=$3 AND nonce=$4",
                    o.gid,
                    uid,
                    kind,
                    i.id,
                )

    async def removed(self, cid):
        await self.o.pool.execute(
            "UPDATE academy_events.tickets SET paused=true,closed=coalesce(closed,now()),pause_reason='removed' WHERE guild=$1 AND channel=$2",
            self.o.gid,
            cid,
        )

    async def change(self, ch, actor, opening, automatic=False):
        o = self.o
        if not o.tickets.valid(ch):
            raise Notice("현재 티켓 카테고리를 확인해 주세요.")
        async with self.mutex:
            r = await o.pool.fetchrow(
                "SELECT * FROM academy_events.tickets WHERE guild=$1 AND channel=$2 AND owner_id IS NOT NULL",
                o.gid,
                ch.id,
            )
            if r and r["pause_reason"] in ("deleting", "removed"):
                raise Notice("삭제 처리 중인 문의예요.")
            if not r:
                raise Notice("이 봇이 직접 연 문의만 닫거나 다시 열 수 있어요.")
            if actor.id != r["owner_id"] and not actor.guild_permissions.administrator:
                raise Notice("문의 당사자와 관리자만 사용할 수 있어요.")
            if bool(r["closed"]) != opening:
                return "이미 요청한 상태예요."
            if automatic and (
                r["kind"] != "general" or not o.cfg.get("auto_close", True)
            ):
                return ""
            if not opening and await self.pending(ch.id):
                raise Notice(
                    "검토 중인 문의가 있어요. 관리실에서 결정을 마친 뒤 닫을게요."
                )
            member = (
                actor
                if r["owner_id"] == actor.id
                else await o.guild.fetch_member(r["owner_id"])
            )
            summary = r["summary"] or ""
            if not opening:
                initial_last = getattr(ch, "last_message_id", None)
                recent = [
                    m
                    async for m in ch.history(limit=16)
                    if not m.author.bot and not m.webhook_id and m.content
                ]
                excerpts = [
                    sanitized(m.content, 140)
                    for m in reversed(recent[:5])
                    if not CLOSING.fullmatch(m.content.strip())
                ]
                summary = (
                    KINDS[r["kind"]]
                    + " · "
                    + (
                        r["topic"]
                        or next((x[:80] for x in excerpts if x), "첨부 또는 단순 문의")
                    )
                )
                if r["kind"] == "general" and len(excerpts) > 1:
                    try:
                        async with asyncio.timeout(12):
                            out = await o.router.ask(
                                "ticket",
                                "개인정보를 제외하고 문의 내용과 확인된 결과만 한 문장으로 요약해요.",
                                {"문의": excerpts},
                                tokens=260,
                            )
                        summary = sanitized(out["answer"], 240) or summary
                    except (Notice, TimeoutError, OSError):
                        pass
                if getattr(
                    ch, "last_message_id", None
                ) != initial_last or await self.pending(ch.id):
                    raise Notice(
                        "정리하는 동안 대화가 이어졌어요. 마지막 메시지를 확인한 후 다시 닫아 주세요."
                    )
            updated = await o.pool.fetchval(
                """UPDATE academy_events.tickets t SET archive_message=NULL,closed=CASE WHEN $3 THEN NULL ELSE now() END,summary=$4,
                paused=NOT $3,pause_reason=CASE WHEN $3 THEN '' ELSE 'closed' END,seen=greatest(pending,seen),updated=now()
                WHERE guild=$1 AND channel=$2 AND (closed IS NOT NULL)=$3 AND
                (NOT $3 OR NOT EXISTS(SELECT 1 FROM academy_events.tickets u WHERE u.guild=t.guild AND u.owner_id=t.owner_id AND u.kind=t.kind AND u.closed IS NULL))
                RETURNING channel""",
                o.gid,
                ch.id,
                opening,
                summary,
            )
            if not updated:
                raise Notice("다른 열린 문의가 있거나 상태가 바뀌었어요.")
            try:
                await ch.set_permissions(
                    member,
                    view_channel=True,
                    read_message_history=True,
                    send_messages=opening,
                    attach_files=opening,
                    reason="문의 상태 변경",
                )
            except Exception:
                await o.pool.execute(
                    "UPDATE academy_events.tickets SET closed=$3,paused=$4,pause_reason=$5 WHERE guild=$1 AND channel=$2",
                    o.gid,
                    ch.id,
                    r["closed"],
                    r["paused"],
                    r["pause_reason"],
                )
                raise
            text = (
                "다시 열었어요. 이어서 말씀해 주세요!"
                if opening
                else f"**문의 정리** · {summary}\n여기까지 보관해 둘게요. 더 필요한 게 있으면 ‘다시 열기’를 눌러 주세요."
            )
            marker = await ch.send(
                text,
                view=self.h.view(
                    "ticket",
                    ch.id,
                    0,
                    [("close", "문의 닫기")] if opening else [("open", "다시 열기")],
                ),
                allowed_mentions=NO_PINGS,
            )
            if not opening:
                await o.pool.execute(
                    "UPDATE academy_events.tickets SET archive_message=$3 WHERE guild=$1 AND channel=$2 AND closed IS NOT NULL",
                    o.gid,
                    ch.id,
                    marker.id,
                )
            await o.audit(
                actor.id,
                "문의 재개" if opening else "문의 종료",
                {"채널": ch.id, "정리": summary},
            )
            return text

    async def pending(self, cid):
        return await self.o.pool.fetchval(
            """SELECT 1 FROM academy_events.jobs WHERE guild=$1 AND body->>'ticket'=$2
           AND state NOT IN ('done','reject','reverted') LIMIT 1""",
            self.o.gid,
            str(cid),
        )

    async def cleanup(self):
        o = self.o
        days = o.cfg.get("retention", 0)
        if not days:
            return
        rows = await o.pool.fetch(
            """SELECT * FROM academy_events.tickets WHERE guild=$1 AND kind='general'
            AND owner_id IS NOT NULL AND archive_message IS NOT NULL AND pause_reason='closed' AND closed<now()-make_interval(days=>$2) AND summary<>'' ORDER BY closed LIMIT 4""",
            o.gid,
            days,
        )
        for r in rows:
            ch = o.guild.get_channel(r["channel"])
            if not o.tickets.valid(ch) or not r["header"] or await self.pending(ch.id):
                continue
            async with self.mutex:
                # 종료 후 관리자가 추가 기록을 남겼다면 자동 삭제 후보에서 제외한다.
                try:
                    last = await anext(ch.history(limit=1), None)
                except discord.HTTPException:
                    continue
                if (
                    not last
                    or last.id != r["archive_message"]
                    or last.author.id != o.bot.user.id
                ):
                    await o.pool.execute(
                        "UPDATE academy_events.tickets SET archive_message=NULL WHERE guild=$1 AND channel=$2 AND archive_message=$3",
                        o.gid,
                        ch.id,
                        r["archive_message"],
                    )
                    continue
                if not await o.pool.fetchval(
                    """UPDATE academy_events.tickets SET pause_reason='deleting' WHERE guild=$1
                    AND channel=$2 AND closed=$3 AND pause_reason='closed' AND archive_message=$4 RETURNING channel""",
                    o.gid,
                    ch.id,
                    r["closed"],
                    r["archive_message"],
                ):
                    continue
                try:
                    await o.audit(
                        o.bot.user.id,
                        "종료된 일반 문의 정리",
                        {"채널": ch.id, "요약": r["summary"][:110]},
                    )
                    await ch.delete(reason="설정한 문의 보관 기간 경과")
                    await self.removed(ch.id)
                except Exception as exc:
                    await o.warn(
                        f"문의 정리 확인 필요 · {ch.id} · {type(exc).__name__}"
                    )

    async def restore_role(self, m):
        o = self.o
        if (
            not o.cfg.get("restore_roles", False)
            or not o.cfg.get("grant")
            or not re.search(
                "누락|없어|빠[졌진]|사라|복구|돌려|빼먹|뺀|받지 못", m.content
            )
        ):
            return
        roles = [
            r
            for rid in o.cfg["grant"]
            if (r := o.guild.get_role(rid))
            and (r.name in m.content or r.mention in m.content)
        ]
        if len(roles) != 1 or m.mentions or m.attachments:
            return
        role = roles[0]
        try:
            member, role = await actions.subject(
                o, {"uid": m.author.id, "role": role.id}
            )
            if role in member.roles:
                return "확인해 보니 해당 역할은 이미 있어요. 안 보이는 채널이 있으면 이름을 알려 주세요."
            if o.staff_channel().permissions_for(role).view_channel:
                return
            if role.permissions.view_audit_log or role.permissions.mention_everyone:
                return
            # 관리자가 회수한 역할은 재지급하지 않는다. 최근 심사에서 빠진 역할은 본인 글과 상태도 대조한다.
            evidence = None
            async for event in o.guild.audit_logs(
                action=discord.AuditLogAction.member_role_update,
                limit=25,
                after=discord.utils.utcnow() - timedelta(days=7),
            ):
                if getattr(event.target, "id", None) != member.id:
                    continue
                if role in getattr(event.after, "roles", []):
                    return
                if role not in getattr(event.before, "roles", []):
                    continue
                if event.user_id != member.id and event.user_id not in o.cfg.get(
                    "restore_agents", []
                ):
                    return
                evidence = f"log:{event.id}"
                break
            if not evidence:
                approved = await o.pool.fetchval(
                    """SELECT tid FROM academy_events.applications WHERE guild=$1 AND applicant=$2
                    AND status='passed' AND updated>now()-interval '1 day' ORDER BY updated DESC LIMIT 1""",
                    o.gid,
                    member.id,
                )
                if not approved or role not in review_roles(
                    o.guild, o.bot.service.role_ids
                ):
                    return
                thread = o.bot.get_channel(approved)
                if (
                    not thread
                    or thread.owner_id != member.id
                    or thread.parent_id != o.bot.service.cfg.forum
                ):
                    return
                first = await thread.fetch_message(approved)
                if first.author.id != member.id or not any(
                    str(r.emoji) == "✅" and r.me for r in first.reactions
                ):
                    return
                evidence = f"review:{approved}"
            if not await o.pool.fetchval(
                "INSERT INTO academy_events.tasks VALUES($1,$2) ON CONFLICT DO NOTHING RETURNING job",
                o.gid,
                f"restore:{evidence}:{role.id}",
            ):
                return
            await member.add_roles(role, reason=f"검증된 본인 역할 복구 · {evidence}")
            await o.audit(member.id, "역할 복구", {"역할": role.id, "기록": evidence})
            return f"기록을 확인해서 **{role.name}** 역할을 다시 드렸어요. 지금은 잘 보이시나요?"
        except (Notice, discord.HTTPException, OSError, TimeoutError):
            return

    def enqueue(self, m):
        uid = m.author.id
        if uid in self.queue:
            self.queue[uid].append(m)
            del self.queue[uid][:-5]
        else:
            self.queue[uid] = [m]
            self.h.spawn(self.answer(uid))

    async def answer(self, uid):
        o = self.o
        await asyncio.sleep(1.4)
        msgs = [x for x in self.queue.pop(uid) if x.id not in self.h.deleted]
        if not msgs or not o.cfg.get("qa_chat", True):
            return
        m = msgs[-1]
        q = clip(" ".join(sanitized(x.content, 500) for x in msgs), 1000)
        out = None
        docs = []
        try:
            o.bot.service.quota.check(uid, "qa")
        except Notice as exc:
            if self.last_busy.get(uid, 0) > time.monotonic():
                return
            self.last_busy[uid] = time.monotonic() + 45
            if len(self.last_busy) > 512:
                self.last_busy.pop(next(iter(self.last_busy)))
            return await m.reply(
                str(exc), mention_author=False, allowed_mentions=NO_PINGS
            )
        if len(msgs) == 1 and (reply := await self.restore_role(m)):
            return await m.reply(reply, mention_author=False, allowed_mentions=NO_PINGS)
        if q and all(sanitized(x.content) and not x.attachments for x in msgs):
            try:
                with o.bot.service.quota.use(uid, "qa"):
                    async with self.limit:
                        docs = await o.kb.search(q, "qa")
                        version = o.kb.rev
                        if m.id in self.h.deleted:
                            return
                        # 공개 자료가 동일하고 검증을 통과한 일반 질문만 짧게 재사용한다.
                        key = (
                            version,
                            q,
                            tuple((d["source"], d.get("mid"), d["body"]) for d in docs),
                        )
                        expires, cache = self.answers.get(key, (0, None))
                        if expires > time.monotonic():
                            out = cache
                        else:
                            out = await o.router.ask(
                                "qa",
                                PROMPT.replace("티켓 담당자", "공개 질문방 담당자"),
                                {
                                    "문의": q,
                                    "자료": [
                                        [j, d["body"]] for j, d in enumerate(docs, 1)
                                    ],
                                },
                                FORM,
                                tokens=1100,
                            )
                        if m.id in self.h.deleted:
                            return
                if o.kb.rev != version or not all(o.kb.usable(d) for d in docs):
                    out = None
                if out and trusted(out, docs, q):
                    ref = docs[out["source"] - 1]
                    if all(o.kb.usable(d) for d in docs):
                        if expires <= time.monotonic():
                            self.answers[key] = (time.monotonic() + 180, out)
                            if len(self.answers) > 96:
                                self.answers.pop(next(iter(self.answers)))
                        return await m.reply(
                            sanitized(out["answer"], 1050)
                            + (
                                f"\n-# 참고한 공개 대화 · <https://discord.com/channels/{o.gid}/{ref['source']}/{ref['mid']}>"
                                if ref.get("live")
                                else ""
                            ),
                            mention_author=False,
                            allowed_mentions=NO_PINGS,
                            suppress_embeds=True,
                        )
            except (Notice, OSError, TimeoutError) as exc:
                if "기다려" in str(exc) or "분 동안" in str(exc) or "초 후" in str(exc):
                    return await m.reply(
                        str(exc), mention_author=False, allowed_mentions=NO_PINGS
                    )
        await self.escalate(m, q, out)
        await m.reply(
            "제가 확실히 안내하기 어려운 부분이라 운영진에게 확인을 부탁드렸어요. 개인 정보는 이곳에 남기지 말아 주세요.",
            mention_author=False,
            allowed_mentions=NO_PINGS,
        )

    async def escalate(self, m, q, out=None):
        out = out or {}
        b = dict(
            qa=True,
            dest=m.channel.id,
            uid=m.author.id,
            action="답변",
            jump=m.jump_url,
            reply_id=m.id,
            combined=True,
            summary=sanitized(out.get("summary", ""), 330)
            or q
            or "원문 및 첨부 확인 필요",
            cause=sanitized(out.get("cause", ""), 240) or "근거를 직접 확인해 주세요.",
            solution=sanitized(out.get("solution", ""), 310)
            or "원문과 정책을 확인해 답변을 수정하거나 사건 문의로 안내해 주세요.",
            text=sanitized(out.get("answer", ""), 700) if not REVIEW.search(q) else "",
        )
        b["text"] = (
            b["text"] or "자세한 확인을 위해 일반 문의로 상황을 알려 주시겠어요?"
        )
        await actions.create(self.o, "ticket", m.author.id, b, f"qa:{m.id}")
