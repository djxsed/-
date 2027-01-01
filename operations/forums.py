"""포럼 첫 글을 출처로 사용한다. 공개 범위·폐기·삭제 신호는 검색 캐시보다 우선한다."""

from __future__ import annotations

import asyncio
import re
import time
from collections import OrderedDict
import discord

from .knowledge import sanitized
from . import community
from .audience import readable

CAST = 1358058080926957618
GROUP = 1359473034418847744
SPECIAL = {CAST: "캐릭터 신청서", GROUP: "집단 개설 신청서"}
MEMBER = {"캐릭터", "집단", "종족", "역극", "이벤트", "유저이벤트", "신청서"} | community.KINDS
CHAR = re.compile(
    "캐릭터|캐신|주연|등장인물|캐릭|프로필|능력|스킬|캐검|오너|인물|누구|스탯"
)
TEAM = re.compile("집단|소속|세력|조직|협회|동아리|길드|단체|진영")
GENERIC = set(
    "능력 캐릭터 소속 어떤 알려줘 대해 하는 누구 정보 설정 심사 승인 관련 규칙 설명 질문 이름 개설 신청 신청서 캐신 집단 스킬 스탯 캐릭 집단명 캐릭터명 대해서 대한 이벤트 통과 반려 추가 수정 안건 정리 알려주세요 하람고 프로필".split()
)
HIDDEN = re.compile(r"폐기|구버전|비공개|열람금지|삭제요청|철회|반려|불합격")
PRIVATE_LINE = re.compile(
    r"오너|본명|연락처|디스코드|디코\s*태그|카톡|생년월일|실명|계좌|전화|이메일|사용자\s*ID|https?://|<@|@|[0-9]{12,}",
    re.I,
)


def terms(text):
    words = re.findall(r"[a-z0-9가-힣]{2,}", text.casefold())[:40]
    found = []
    for w in words:
        if w in GENERIC:
            continue
        base = re.sub(
            r"(?:이라는|에서는|에게|한테|님의|이란|이랑|인가요|은|는|의|를|을|이|가|과|와|에|란)$",
            "",
            w,
        )
        for part in (w, base):
            if 2 <= len(part) <= 40 and part not in GENERIC and part not in found:
                found.append(part)
    return found


class Forums:
    def __init__(self, kb):
        self.kb = kb
        self.o = kb.ops
        self.archives = {}
        self.archive_errors = set()
        self.cache = OrderedDict()
        self.removed = set()
        self.reading = {}
        self.lock = asyncio.Lock()
        self.budget = []
        self.pause = 0

    def drop(self, cid):
        self.archives.pop(cid, None)
        self.archive_errors.discard(cid)
        for mid, item in list(self.cache.items()):
            if item[3] == cid:
                self.cache.pop(mid, None)

    def forget(self, mid, deleted=False):
        self.kb.history.thread_change(mid, modified=True)
        for pending in self.reading.get(mid, ()):
            pending.set()
        self.cache.pop(mid, None)
        if deleted:
            self.removed.add(mid)
        self.kb.invalidate()

    def visible(self, parent, scope):
        o = self.o
        if not isinstance(parent, discord.ForumChannel) or not self.kb.allowed(
            parent, scope
        ):
            return False
        cid = parent.id
        cfg = o.cfg.get("sources", {}).get(str(cid), {})
        return (
            cid not in o.cfg.get("source_removed", [])
            and o.cfg.get("discovery_channels", {}).get(str(cid)) != "제외"
            and (scope == "admin" or cfg.get("scope") != "admin")
            and not getattr(parent, "nsfw", False) is True
        )

    def valid(self, d, scope="public"):
        parent = self.o.guild.get_channel(d["source"])
        tid = d.get("thread", d["mid"])
        if tid in self.removed or not self.visible(parent, scope):
            return False
        t = getattr(self.o.guild, "get_thread", lambda _: None)(tid)
        return not isinstance(t, discord.Thread) or (
            t.parent_id == parent.id
            and not t.is_private()
            and not HIDDEN.search(t.name)
            and not any(HIDDEN.search(tag.name) for tag in t.applied_tags)
        )

    def available(self):
        now = time.monotonic()
        self.budget = [t for t in self.budget if now - t < 60]
        if self.pause > now or len(self.budget) >= 24 or self.o.bot.traffic.paused():
            return False
        self.budget.append(now)
        return True

    def incomplete(self, cid):
        # 조회 예산이나 일시 오류로 빠진 포럼은 마지막 글이 같아도 다음 설정 주기에 확인한다.
        if str(cid) in self.o.cfg.get("sources", {}):
            self.o.pending_sources.add(cid)

    def failed(self, exc):
        if isinstance(exc, discord.RateLimited) or getattr(exc, "status", 0) == 429:
            self.pause = time.monotonic() + max(60, getattr(exc, "retry_after", 0) or 0)

    async def threads(self, forum, archived):
        active = {t.id: t for t in forum.threads}
        if archived:
            deadline, older = self.archives.get(forum.id, (0, []))
            if deadline < time.monotonic() and self.available():
                try:
                    older = [t async for t in forum.archived_threads(limit=80)]
                    self.archives[forum.id] = (time.monotonic() + 900, older)
                    self.archive_errors.discard(forum.id)
                except (discord.HTTPException, OSError, discord.RateLimited) as exc:
                    self.failed(exc)
                    self.archives[forum.id] = (time.monotonic() + 120, older)
                    self.archive_errors.add(forum.id)
            elif deadline < time.monotonic():
                self.incomplete(forum.id)
            if forum.id in self.archive_errors:
                self.incomplete(forum.id)
            for t in older:
                active.setdefault(t.id, t)
        return [
            t
            for t in sorted(active.values(), key=lambda t: t.id, reverse=True)
            if t.id not in self.removed
            and not t.is_private()
            and t.parent_id == forum.id
            and not HIDDEN.search(t.name)
            and not any(HIDDEN.search(tag.name) for tag in t.applied_tags)
        ]

    async def read(self, t, members=None):
        if t.id in self.removed:
            return None
        changed = asyncio.Event()
        running = self.reading.setdefault(t.id, set())
        running.add(changed)
        try:
            return await self._read(t, changed, members)
        finally:
            running.discard(changed)
            if not running:
                self.reading.pop(t.id, None)

    async def _read(self, t, changed, members=None):
        now = time.monotonic()
        old = self.cache.get(t.id)
        label = self.o.cfg.get("sources", {}).get(str(t.parent_id), {}).get("label")
        if old and old[0] > now and old[1] == t.name and old[4] == label:
            return old[2]
        if not self.available():
            self.incomplete(t.parent_id)
            return None
        try:
            m = await t.fetch_message(t.id)
        except discord.NotFound:
            self.removed.add(t.id)
            return None
        except (discord.HTTPException, OSError, discord.RateLimited) as exc:
            self.failed(exc)
            if not isinstance(exc, discord.Forbidden):
                self.incomplete(t.parent_id)
            return None
        if (
            m.id != t.id
            or m.webhook_id
            or (m.author.bot and m.author.id != self.o.bot.user.id and label != "유저사례")
        ):
            return None
        if community.HIDE.search(m.content) or HIDDEN.search(m.content[:45]) or m.content.lstrip().startswith(
            ("//", "!", "/")
        ):
            return None
        raw = m.content
        if label in community.KINDS:
            raw = community.extract(m, label, title=t.name)
            if not raw:
                return None
        if m.author.id == self.o.bot.user.id and not raw.strip():
            raw = "\n".join(
                str(part)
                for embed in m.embeds
                for part in (embed.title, embed.description)
                if part
            )
        if t.parent_id in SPECIAL or label in {"캐릭터","집단"}:
            from .visibility import sensitive
            raw = "\n".join(s for s in raw.splitlines() if not PRIVATE_LINE.search(s) and not sensitive(s))
            if PRIVATE_LINE.search(t.name):
                return None
        if not sanitized(t.name, 95):
            return None
        body = sanitized(raw, 4000)
        if not body:
            return None
        member = (
            m.author
            if isinstance(m.author, discord.Member)
            else getattr(t.guild, "get_member", lambda _: None)(m.author.id)
        )
        if members is None:
            members = {}
        if member is None:
            member = members.get(m.author.id)
        if (
            label
            and label not in MEMBER
            and m.author.id not in members
            and not member
            and m.author.id != self.o.bot.user.id
            and self.available()
        ):
            try:
                member = await t.guild.fetch_member(m.author.id)
                members[m.author.id] = member
            except (discord.HTTPException, discord.RateLimited) as exc:
                self.failed(exc)
                if isinstance(exc,discord.RateLimited) or getattr(exc,"status",0)==429:
                    raise
                members[m.author.id] = None
        staff = bool(
            m.author.id == self.o.bot.user.id
            or (
                member
                and (
                    member.guild_permissions.administrator
                    or member.guild_permissions.manage_guild
                    or t.parent.permissions_for(member).manage_messages
                )
            )
        )
        stamp = int((m.edited_at or m.created_at).timestamp() * 1_000_000)
        val = (f"{t.name[:95]}\n{body}", stamp, staff)
        # Discord 응답을 기다리던 중 수정·삭제 신호가 온 본문은 다시 저장하지 않는다.
        if changed.is_set():
            return None
        self.cache[t.id] = (now + 600, t.name, val, t.parent_id, label)
        if len(self.cache) > 300:
            self.cache.popitem(last=False)
        return val

    async def collect(self, forum, cfg, members=None):
        rows = []
        if members is None:
            members = {}
        if not self.visible(forum, cfg["scope"]):
            return rows
        async with self.lock:
            threads = await self.threads(forum, True)
            for t in threads[:12]:
                data = await self.read(t,members)
                if not data:
                    continue
                body, stamp, staff = data
                label = cfg["label"]
                if label not in MEMBER and not staff:
                    continue
                if label in community.KINDS:
                    body = community.prefix(label) + body
                elif label in MEMBER or forum.id in SPECIAL:
                    body = "[포스트 참고 · 규정이나 승인 증명 아님] " + body
                rows.append(
                    (self.o.gid, forum.id, t.id, cfg["scope"], label, body, stamp)
                )
                if cfg.get("latest"):
                    break
        return rows

    async def lookup(self, q, kind, n, *, audience=None):
        """캐릭터와 집단은 해당 포럼에서 제목을 먼저 찾고, 근거가 생기면 중지한다."""
        if (
            kind not in {"qa", "ticket", "meeting", "server", "analysis", "public"}
            or not n
            or not self.o.guild
        ):
            return []
        from .relevance import category, focus_words
        team, char = bool(TEAM.search(q)), bool(CHAR.search(q))
        topic = category(q)
        if topic:
            team, char = topic=="group", topic=="character"
        if not (team or char):
            return []
        keys = [word for word in focus_words(q) if word not in GENERIC]
        if not keys:
            return []
        ids = (GROUP,) if team and not char else (CAST,) if char and not team else (GROUP, CAST)
        found = []
        async with self.lock:
            for cid in ids:
                forum = self.o.guild.get_channel(cid)
                cfg = self.o.cfg.get("sources", {}).get(str(cid), {})
                scope = cfg.get("scope", "public")
                if scope != "public" and kind not in {"meeting", "server", "analysis"}:
                    continue
                if not self.visible(forum, scope):
                    continue
                if kind not in {"meeting", "server", "analysis"} and not readable(forum, audience):
                    continue
                direct = team if cid == GROUP else char
                use_archive = (
                    direct
                    or bool(re.search("누구|어떤|소개|알려|대해|정체|설명|안건", q))
                    or (kind == "meeting" and len(q) < 240)
                )
                ts = await self.threads(forum, use_archive)

                def score(t):
                    name = t.name.casefold()
                    from .relevance import match_score,specific
                    return match_score(keys,name) if specific(keys,name) else 0

                ordered = sorted(ts, key=score, reverse=True)
                for t in ordered:
                    # 제목에 없는 정보는 공통 본문 검색에서 다룬다.
                    if not score(t):
                        break
                    data = await self.read(t)
                    if not data:
                        continue
                    doc = dict(
                        source=cid,
                        mid=t.id,
                        scope=scope,
                        forum=True,
                        priority=True,
                        label=SPECIAL[cid],
                        body=f"[{SPECIAL[cid]} · 신청 내용일 뿐 승인 여부 미확인]\n"
                        + data[0],
                    )
                    if self.valid(doc, scope):
                        found.append(doc)
                        break
                if len(found) >= n or (found and not (team and char)):
                    break
        return found
