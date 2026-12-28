"""경고 원장. 자동 판정, 항의, 수동 결정이 같은 버전의 한 사건만 처리한다."""

from __future__ import annotations
import asyncio
import re
import time
from collections import defaultdict, deque
from datetime import timedelta

import discord
from ai import Notice, obj
from roleplay.event_ai import STR
from service import NO_PINGS
from .knowledge import sanitized
from .topics import select

MATURE = 1488088248608620616
PENALTIES = {1: 30, 2: 60, 3: 720, 4: 1440, 5: 0}
LIMITS = {"티켓장난": 2, "질문장난": 1}
RULES = {
    "도배": "즉시",
    "티켓장난": "즉시",
    "질문장난": "주의",
    "폭언": "주의",
    "성적표현": "주의",
    "홍보": "주의",
    "협박": "주의",
    "기타": "주의",
}
CUES = {
    "폭언": r"(?:씨발|시발|병신|개새끼|죽어|꺼져|좆|지랄|장애인|ㅂㅅ|ㅅㅂ)",
    "성적표현": r"섹스|성관계|야동|음란|자위|강간|성기|야짤|포르노",
    "협박": r"죽여버|찾아간다|신상|주소.*뿌|유포|협박|박제",
    "홍보": r"discord\.gg/|discord\.com/invite/",
    "기타": r"인종차별|정치질|경고.*회피|제재.*우회",
}
LABEL = {
    "caution": "주의 · 소명 대기",
    "review": "승인 대기",
    "appeal": "이의 접수",
    "running": "제재 처리 중",
    "failed": "실행 확인 필요",
    "dismissed": "해제",
    "applied": "경고 적용",
    "expired": "경고 차감",
    "blocked": "DM 미전달 · 보류",
    "limit": "장난 경고 상한 도달",
    "withdrawn": "관리자 취소",
    "contact": "주의 전달 중",
}


def protected(member, g):
    return (
        member.bot
        or member.id == getattr(g, "owner_id", None)
        or getattr(getattr(member, "guild_permissions", None), "administrator", False)
    )


def normalize(s):
    return re.sub(r"\s+", "", s.casefold())[:320]


def joke(s):
    return bool(
        re.fullmatch(
            r"(?:[ㅋㅎㅗ?？!\.]{4,}|(?:장난|심심해서|테스트|낚시|뻥)(?:임|이야|이에요|이었어|요)?[ㅋㅎ!?\. ]*|아무거나[ㅋㅎ]*)",
            s.strip(),
        )
    )


class Moderation:
    def __init__(self, center):
        self.h = center
        self.o = center.o
        self.buffers = defaultdict(lambda: deque(maxlen=12))
        self.hold = {}
        self.slots = asyncio.Semaphore(2)
        self.repeats = defaultdict(deque)
        self.locks = defaultdict(asyncio.Lock)

    def policy(self, rule):
        return self.o.cfg.get("rules", {}).get(rule, RULES.get(rule, "주의"))

    def mode(self):
        return self.o.cfg.get("warning", "허가")

    def candidate(self, m):
        if self.mode() == "끔" or protected(m.author, self.o.guild):
            return
        text = m.content.strip()
        if not text:
            return
        key = (m.channel.id, m.author.id)
        now = time.monotonic()
        q = self.buffers[key]
        norm = normalize(text)
        if any(mid == m.id for _, mid, _ in q):
            return
        q.append((now, m.id, norm))
        if self.hold.get(key, 0) > now:
            return
        if (
            self.policy("도배") != "끔"
            and len(norm) >= 2
            and sum(v == norm and now - t < 12 for t, _, v in q) >= 5
        ):
            self.hold[key] = now + 300
            self.h.spawn(
                self.offer(m, "도배", "12초 안에 같은 내용을 5번 이상 보냈어요.")
            )
            return
        custom = self.o.cfg.get("triggers", "").split(",")
        rule = next((k for k, p in CUES.items() if re.search(p, text, re.I)), None)
        if not rule and any(w.strip() and w.strip() in text for w in custom):
            rule = "기타"
        if not rule or self.policy(rule) == "끔":
            return
        mature = getattr(m.channel, "category_id", None) == MATURE
        if rule in ("폭언", "성적표현"):
            recent = [v for t, _, v in q if now - t < 100 and re.search(CUES[rule], v)]
            if (
                len(recent) < (5 if mature else 3)
                and len(re.findall(CUES[rule], text)) < (6 if mature else 4)
                and not (m.mentions and not mature)
            ):
                return
        self.hold[key] = now + 90
        if len(self.h.tasks) < 18:
            self.h.spawn(self.classify(m, rule, mature))

    async def classify(self, m, rule, mature):
        o = self.o
        text = sanitized(m.content, 540)
        if not text:
            return
        try:
            async with self.slots:
                refs = await o.kb.search(
                    rule + " 금지 규칙", "qa", local=False, n=2, history=False
                )
                out = await o.router.ask(
                    "server",
                    "운영 규칙 위반만 분류한다. 신고·인용·비판·일반 농담·일회성 욕·역극·창작 대사는 제외한다. 수위방에서는 심각한 실제 피해만 본다. 모호하면 definite=false. quote는 원문, reason은 위반 근거다.",
                    {
                        "규칙": select(o.bot.service.ai.rules.qa, "서버 규칙 제재")[
                            :2100
                        ],
                        "추가": [x["body"][:400] for x in refs],
                        "판정기준": o.cfg.get("moderation_note", ""),
                        "수위방": mature,
                        "항목": rule,
                        "현재": text,
                        "직전": self.h.context(m)[:3],
                    },
                    obj(definite={"type": "boolean"}, reason=STR, quote=STR),
                    tokens=500,
                )
            if (
                out["definite"]
                and len(out["quote"].strip()) >= 2
                and out["quote"] in text
                and sanitized(out["reason"])
            ):
                await self.offer(m, rule, sanitized(out["reason"], 300))
        except Exception as exc:
            await o.warn(
                f"규칙 판단 보류 · {type(exc).__name__} · 자동 경고는 적립하지 않았어요."
            )

    async def prank(self, m, ticket):
        rule = "티켓장난" if ticket else "질문장난"
        if (
            self.mode() == "끔"
            or self.policy(rule) == "끔"
            or protected(m.author, self.o.guild)
        ):
            return False
        key = (rule, m.author.id, m.channel.id if ticket else 0)
        q = self.repeats[key]
        t = time.monotonic()
        while q and t - q[0][0] > 600:
            q.popleft()
        if m.attachments or not joke(m.content):
            q.clear()
            return False
        if any(x[1] == m.id for x in q):
            return True
        q.append((t, m.id))
        if len(q) == 1:
            await m.reply(
                "혹시 어떤 도움이 필요하신가요? 상황이나 궁금한 점을 조금만 더 적어 주세요. 장난으로 반복해서 보내면 경고를 받을 수 있어요.",
                mention_author=False,
                allowed_mentions=NO_PINGS,
            )
        elif len(q) == (2 if ticket else 4):
            await self.offer(
                m,
                rule,
                f"내용을 요청한 뒤에도 10분 안에 장난성 메시지가 총 {len(q)}번 이어졌어요.",
            )
        return True

    async def offer(self, m, rule, reason):
        if (
            self.mode() == "끔"
            or self.policy(rule) == "끔"
            or protected(m.author, self.o.guild)
        ):
            return
        if rule not in LIMITS:
            # 원문을 없애는 대리 발화 봇의 짧은 삭제 지연을 반영한다.
            await asyncio.sleep(2.5)
            if m.id in self.h.deleted:
                return
        await self.create(
            m.author,
            rule,
            reason,
            m.jump_url,
            f"msg:{m.id}",
            self.policy(rule) == "즉시",
        )

    async def create(
        self, user, rule, reason, link, origin, instant=False, manual=False
    ):
        o = self.o
        if protected(user, o.guild):
            raise Notice("서버 소유자·관리자·봇은 자동 조치에서 제외해요.")
        async with o.db.tx() as c:
            await c.execute("SELECT pg_advisory_xact_lock($1::bigint)", user.id)
            if not manual and await c.fetchval(
                """SELECT 1 FROM academy_events.mod_cases WHERE guild=$1 AND uid=$2 AND rule=$3 AND
                (state IN ('contact','caution','review','appeal','blocked','running') OR created>now()-interval '10 minutes') LIMIT 1""",
                o.gid,
                user.id,
                rule,
            ):
                return
            r = await c.fetchrow(
                """INSERT INTO academy_events.mod_cases(guild,uid,origin,rule,reason,link,state,due)
                VALUES($1,$2,$3,$4,$5,$6,$7,now()+make_interval(hours=>$8)) ON CONFLICT DO NOTHING RETURNING *""",
                o.gid,
                user.id,
                origin,
                rule,
                reason[:500],
                link,
                "review" if instant else "contact",
                0 if instant else o.cfg.get("appeal_hours", 24),
            )
        if not r:
            return
        if not instant:
            try:
                await user.send(
                    f"잠깐만 확인 부탁드려요. **주의 #{r['id']} · {rule}**\n{reason[:340]}\n{link}\n아직 경고는 없어요. <t:{int(r['due'].timestamp())}:f>까지 이 DM에 답장하거나 서버에서 `/이의`로 사정을 알려 주세요. 접수하면 검토가 끝날 때까지 적립을 멈춰요.",
                    allowed_mentions=NO_PINGS,
                )
                state = "caution"
            except (discord.HTTPException, OSError, TimeoutError):
                state = "blocked"
            r = await o.pool.fetchrow(
                "UPDATE academy_events.mod_cases SET state=$3 WHERE guild=$1 AND id=$2 AND state='contact' RETURNING *",
                o.gid,
                r["id"],
                state,
            )
            if not r:
                return
        if instant and (manual or self.mode() == "자동"):
            return await self.resolve(r, True, o.bot.user.id)
        await self.display(r)
        return r

    async def display(self, r):
        state = r["state"]
        text = f"**경고 검토 #{r['id']} · {LABEL[state]}**  <@{r['uid']}> · {r['rule']}\n{r['reason']}\n{r['link']}\n"
        if state == "caution":
            text += f"소명 기한 <t:{int(r['due'].timestamp())}:f>\n"
        if r["appeal"]:
            text += "본인 소명 · " + r["appeal"][:660] + "\n"
        if r["outcome"]:
            text += r["outcome"][:300]
        options = []
        if state in ("review", "appeal"):
            options = [("apply", "경고 승인"), ("clear", "사유 인정 · 해제")]
        elif state in ("caution", "blocked", "failed"):
            options = [("clear", "적립 없이 종료")]
        elif state == "applied":
            options = [("revoke", "경고 취소")]
        await self.h.card("case", r, text, options)

    async def appeal(self, uid, number, text):
        o = self.o
        if not text.strip():
            raise Notice("확인할 내용을 조금만 더 적어 주세요.")
        r = await o.pool.fetchrow(
            """UPDATE academy_events.mod_cases SET state='appeal',rev=rev+1,updated=now(),
              appeal=right(appeal || E'\\n' || $4,900) WHERE guild=$1 AND uid=$2 AND id=$3
              AND state IN ('contact','caution','review','blocked','appeal') RETURNING *""",
            o.gid,
            uid,
            number,
            text.strip()[:900],
        )
        if not r:
            raise Notice(
                "본인에게 열려 있는 주의 번호를 확인해 주세요. 이미 결정된 건은 사건 문의로 알려 주세요."
            )
        await self.display(r)
        return "사정을 알려 주셔서 고마워요. 경고 적립을 멈추고 운영진에게 전달했어요."

    async def account(self, c, uid):
        o = self.o
        await c.execute(
            "INSERT INTO academy_events.strikes(guild,uid) VALUES($1,$2) ON CONFLICT DO NOTHING",
            o.gid,
            uid,
        )
        r = await c.fetchrow(
            "SELECT *, now() AS stamp FROM academy_events.strikes WHERE guild=$1 AND uid=$2 FOR UPDATE",
            o.gid,
            uid,
        )
        score = r["score"]
        while score and r["decay"] and r["decay"] <= r["stamp"]:
            await c.execute(
                """UPDATE academy_events.mod_cases SET state='expired',rev=rev+1 WHERE id=(
                SELECT id FROM academy_events.mod_cases WHERE guild=$1 AND uid=$2 AND state='applied' ORDER BY updated,id LIMIT 1)""",
                o.gid,
                uid,
            )
            r = await c.fetchrow(
                """UPDATE academy_events.strikes SET score=score-1,
                decay=CASE WHEN score>1 THEN decay+interval '1 month' END WHERE guild=$1 AND uid=$2 RETURNING *,now() AS stamp""",
                o.gid,
                uid,
            )
            score = r["score"]
        return score

    async def resolve(self, r, apply, actor):
        o = self.o
        uid = r["uid"]
        async with self.locks[uid]:
            allowed = (
                ("review", "appeal")
                if apply
                else ("review", "caution", "appeal", "blocked", "failed", "applied")
            )
            if r["state"] not in allowed:
                raise Notice("지금은 해당 결정을 내릴 수 없어요.")
            undo = r["state"] == "applied"
            async with o.db.tx() as c:
                score = await self.account(c, uid)
                if await c.fetchval(
                    "SELECT 1 FROM academy_events.mod_cases WHERE guild=$1 AND uid=$2 AND state='running'",
                    o.gid,
                    uid,
                ):
                    raise Notice("다른 조치가 진행 중이에요.")
                cap = LIMITS.get(r["rule"])
                limited = apply and (
                    score >= 5
                    or (
                        cap
                        and await c.fetchval(
                            "SELECT count(*) FROM academy_events.mod_cases WHERE guild=$1 AND uid=$2 AND rule=$3 AND state='applied'",
                            o.gid,
                            uid,
                            r["rule"],
                        )
                        >= cap
                    )
                )
                state = (
                    ("limit" if limited else "running")
                    if apply
                    else ("withdrawn" if undo else "dismissed")
                )
                claimed = await c.fetchrow(
                    """UPDATE academy_events.mod_cases SET state=$4,rev=rev+1,updated=now()
                    WHERE guild=$1 AND id=$2 AND rev=$3 AND state=$5 RETURNING *""",
                    o.gid,
                    r["id"],
                    r["rev"],
                    state,
                    r["state"],
                )
                if not claimed:
                    raise Notice(
                        "먼저 처리했거나 새 이의가 도착했어요. 최신 카드를 확인해 주세요."
                    )
                if undo:
                    await c.execute(
                        "UPDATE academy_events.strikes SET score=greatest(0,score-1),decay=CASE WHEN score>1 THEN decay END WHERE guild=$1 AND uid=$2",
                        o.gid,
                        uid,
                    )
                await o.audit(
                    actor, "경고 결정", {"번호": r["id"], "상태": state}, conn=c
                )
            note = ""
            if state == "running":
                level = score + 1
                until = None
                try:
                    member = await o.guild.fetch_member(uid)
                    if (
                        protected(member, o.guild)
                        or member.top_role >= o.guild.me.top_role
                    ):
                        raise Notice("관리 권한 또는 역할 순서 확인 필요")
                    if level == 5:
                        await o.guild.ban(
                            member,
                            reason=f"누적 경고 5회 · #{r['id']}",
                            delete_message_seconds=0,
                        )
                        note = "서버 차단"
                    else:
                        target = discord.utils.utcnow() + timedelta(
                            minutes=PENALTIES[level]
                        )
                        if (
                            not member.timed_out_until
                            or member.timed_out_until < target
                        ):
                            await member.timeout(
                                target, reason=f"경고 {level}회 · #{r['id']}"
                            )
                            until = target
                        note = (
                            f"{PENALTIES[level]}분 타임아웃 (기존의 더 긴 제한은 유지)"
                        )
                    state = "applied"
                    note = f"누적 {level}회 · " + note
                except Exception as exc:
                    state = "failed"
                    note = f"경고 미적립 · {type(exc).__name__} · 실제 반영 여부와 역할 순서를 확인해 주세요."
                async with o.db.tx() as c:
                    claimed = await c.fetchrow(
                        """UPDATE academy_events.mod_cases SET state=$3,level=$4,until_at=$5,outcome=$6,updated=now(),rev=rev+1
                        WHERE guild=$1 AND id=$2 AND state='running' RETURNING *""",
                        o.gid,
                        r["id"],
                        state,
                        level,
                        until,
                        note,
                    )
                    if not claimed:
                        raise Notice(
                            "처리 결과가 불분명해요. 실제 조치를 확인해 주세요."
                        )
                    if state == "applied":
                        await c.execute(
                            "UPDATE academy_events.strikes SET score=$3,decay=coalesce(decay,now()+interval '1 month') WHERE guild=$1 AND uid=$2",
                            o.gid,
                            uid,
                            level,
                        )
                    await o.audit(
                        actor, "경고 결과", {"번호": r["id"], "결과": note}, conn=c
                    )
            if state in ("applied", "dismissed", "withdrawn"):
                try:
                    user = await o.bot.fetch_user(uid)
                    if undo and r["until_at"]:
                        member = await o.guild.fetch_member(uid)
                        if (
                            member.timed_out_until
                            and abs(
                                (member.timed_out_until - r["until_at"]).total_seconds()
                            )
                            < 1
                        ):
                            await member.timeout(None, reason="경고 취소")
                    if undo and r["level"] == 5:
                        await o.warn(
                            f"#{r['id']} 경고 취소 · 다른 차단 사유를 확인 후 서버 차단을 수동 해제해 주세요."
                        )
                    await user.send(
                        f"검토 #{r['id']} · {r['reason'][:240]}\n"
                        + (
                            note
                            + " 조치가 적용됐어요. 이의가 있으면 운영진에게 알려 주세요."
                            if state == "applied"
                            else "해당 건은 경고에서 제외했어요. 기다려 주셔서 고마워요."
                        ),
                        allowed_mentions=NO_PINGS,
                    )
                except (discord.HTTPException, OSError, TimeoutError):
                    await o.warn(
                        f"#{r['id']} 결정 안내 또는 제한 해제 확인이 필요해요."
                    )
            await self.display(claimed)
            return claimed

    async def sweep(self):
        o = self.o
        for r in await o.pool.fetch(
            "SELECT uid FROM academy_events.strikes WHERE guild=$1 AND decay<=now() AND score>0",
            o.gid,
        ):
            async with o.db.tx() as c:
                await self.account(c, r["uid"])
        if self.mode() == "끔":
            return
        rows = await o.pool.fetch(
            """UPDATE academy_events.mod_cases SET state='review',rev=rev+1,updated=now()
            WHERE guild=$1 AND state='caution' AND due<=now() RETURNING *""",
            o.gid,
        )
        for row in rows:
            if (
                self.mode() == "자동"
                and self.policy(row["rule"]) != "끔"
                and row["rule"] != "수동"
            ):
                try:
                    await self.resolve(row, True, o.bot.user.id)
                except Notice as exc:
                    await o.warn(str(exc))
            else:
                await self.display(row)
