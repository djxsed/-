"""질문별로 근거를 보강한다. 과거 DB 본문은 위치 힌트로만 쓰고 Discord 원문을 다시 확인한다."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import logging
import re
import time
import discord

from . import community
from .audience import readable
from .discovery import norm, DEF, DOUBT, FORBID
from .forums import SPECIAL, HIDDEN, MEMBER, TEAM, CHAR
from .visibility import sensitive
from .relevance import category, focus_words, channel_weight, match_score, descriptive, specific

OLD = re.compile(r"예전|옛날|당시|과거|이전|지난|오래전|작년|재작년|그때|20\d\d년|초창기|최초")
IGNORE = {"어떻게", "어디서", "무슨", "무엇", "설명", "기록", "과거", "관련", "포스트", "질문", "이벤트", "알려줄", "대해서", "다시", "어땠", "그때", "말해", "당시", "예전", "시절", "있었어", "찾아", "그거", "최근", "이전", "지난번", "포럼", "알려줘요", "했어", "뭐였어", "어땠어", "뭐였지", "났어", "어떻게"}
FACETS = (
    r"엔딩|결말|마지막|최후|결과|종결|끝났|끝나|마무리|승리|패배",
    r"이유|원인|때문|계기|배경",
    r"시기|날짜|언제|\d+년|\d+월|\d+일",
    r"장소|어디|위치",
    r"참여자|참가자|등장인물|주연|멤버",
)
FINDINGS = re.compile(r"모르|몰라|불명|알 수 없|확인되지 않|확인할 수 없|기억이 안|정보가 없|근거가 없")
ERRORS = (discord.HTTPException, discord.RateLimited, OSError, discord.InvalidData)
log = logging.getLogger("academy")


def identity(doc):
    return doc["source"], doc["mid"]


class Evidence:
    """키워드가 단지 언급됐는지, 물어본 내용까지 설명하는지를 구분한다."""
    def __init__(self, question):
        self.q = norm(question)
        self.category = category(question)
        raw = focus_words(question)
        self.facets = [re.compile(f) for f in FACETS if re.search(f, self.q)]
        self.words = [w for w in raw if w not in IGNORE and not OLD.fullmatch(w)
                      and not any(f.search(w) for f in self.facets)]
        self.words = self.words or [w for w in raw if not OLD.fullmatch(w) and w not in IGNORE]
        self.historical = bool(OLD.search(self.q))
        self.named = self.category in ("event", "species") and bool(self.words)
        self.thread_hits = set()
        self.rows = []
        self.seen = set()
        self.literals = set()
        self.explained = set()
        self.covered = set()
        self.old_match = False

    def add(self, doc, *, older=False):
        if self.named and not specific(self.words, doc["body"]):
            return
        key = identity(doc)
        if key in self.seen and key[0] > 0:
            return
        self.seen.add(key)
        body = norm(doc["body"]).removeprefix(norm(community.prefix(doc["label"])))
        if body in self.literals:
            return
        self.literals.add(body)
        hits = {w for w in self.words if w in body}
        facets = {x for x in self.facets if x.search(body)}
        # 질문을 그대로 인용한 글, 단순 언급, 모른다는 답은 탐색을 끝낼 근거가 아니다.
        clear = bool(hits and len(body.strip()) >= 8 and not FINDINGS.search(body)
                     and (not DOUBT.search(body) or DEF.search(body) and not body.endswith(("?", "？"))))
        clear = clear and descriptive(self.q, body, self.words)
        if clear and (DEF.search(body) or facets or len(body) >= 24):
            self.explained.update(hits)
            self.covered.update(facets)
            self.old_match |= older
        value = (bool(doc.get("priority")), bool(clear and facets), bool(clear and older and self.historical),
                 bool(clear), len(hits), bool(DEF.search(body)), len(facets))
        if self.named:
            value = (bool(clear and facets), bool(clear and doc.get("thread")),
                     bool(clear and doc.get("forum")), bool(clear), len(hits),
                     channel_weight(self.q,doc["label"],""), match_score(self.words,body))
        self.rows.append((value, doc))

    def enough(self):
        return (bool(self.words) and self.explained.issuperset(self.words)
                and self.covered.issuperset(self.facets) and (not self.historical or self.old_match))

    def result(self, n):
        # 서로 다른 키워드나 질문 부분을 설명하는 근거를 먼저 남긴다.
        chosen, other = [], []
        missing, details = set(self.words), set(self.facets)
        for value, doc in sorted(self.rows, key=lambda pair: pair[0], reverse=True):
            body = norm(doc["body"])
            hits = {word for word in missing if word in body}
            covered = {facet for facet in details if facet.search(body)}
            if doc.get("priority") or (value[3] and (hits or covered)):
                chosen.append(doc)
                missing.difference_update(hits)
                details.difference_update(covered)
            else:
                other.append(doc)
        return (chosen + other)[:n]


class History:
    def __init__(self, kb):
        self.kb, self.o = kb, kb.ops
        self.lock = asyncio.Lock()
        # 제한으로 끊긴 탐색은 같은 키워드에서 다음 페이지부터 계속한다.
        self.positions = OrderedDict()
        self.cache = OrderedDict()
        self.thread_versions = OrderedDict()

    def reset(self):
        self.cache.clear()

    def thread_change(self, tid, *, modified=False, parent=None):
        # 인용 중인 댓글과 같은 포스트의 검색 결과만 버린다.
        for key, (_, docs, _) in list(self.cache.items()):
            if ((not docs and parent and any(cid==parent for cid,_,_ in key[2]))
                    or any(d.get("thread")==tid or d.get("forum") and d["mid"]==tid for d in docs)):
                self.cache.pop(key, None)
        if modified:
            self.thread_versions[tid] = time.monotonic_ns()
            self.thread_versions.move_to_end(tid)
            if len(self.thread_versions)>2048:
                self.thread_versions.popitem(last=False)

    def remember(self, key, position):
        self.positions[key] = position
        self.positions.move_to_end(key)
        while len(self.positions) > 512:
            self.positions.popitem(last=False)

    def channels(self, ev, kind, audience):
        o = self.o
        admin = kind in ("server", "meeting", "analysis")
        sources = dict(o.cfg.get("sources", {}))
        for cid, name in SPECIAL.items():
            if not ev.category and (TEAM if "집단" in name else CHAR).search(ev.q):
                sources.setdefault(str(cid), dict(label=name, scope="public", latest=False))
        for key, cfg in sources.items():
            cid = int(key)
            if cid in SPECIAL and ev.category:
                continue
            if (cfg.get("latest") or cid in o.cfg.get("source_removed", [])
                    or o.cfg.get("discovery_channels", {}).get(key) == "제외"):
                continue
            ch = o.guild.get_channel(cid)
            scope = cfg["scope"]
            if not self.kb.allowed(ch, scope) or ch.nsfw is True:
                continue
            if not admin and (scope != "public" or not readable(ch, audience)):
                continue
            if isinstance(ch, discord.ForumChannel) and not self.kb.forums.visible(ch, scope):
                continue
            yield ch, cfg

    async def summaries(self, ev):
        # 통합 보고서는 관리실 분석에만 제공한다. 회원 답변에는 원문 권한을 전용하지 않는다.
        from .knowledge import sanitized
        rows = await self.o.pool.fetch(
            """SELECT day,report FROM academy_events.auto_days WHERE guild=$1 AND stage='done'
                AND EXISTS (SELECT 1 FROM unnest($2::text[]) AS x(word)
                    WHERE strpos(lower(report), x.word)>0) ORDER BY day DESC""",
            self.o.gid, ev.words)
        for row in rows:
            text = sanitized(row["report"], 850)
            if text:
                ev.add(dict(source=0, mid=0, label="일일 운영 요약 · 참고",
                            body=f"[{row['day']}] {text}"), older=True)
            if ev.enough():
                return

    async def find(self, ev, kind, audience, *, force=False, follow=False):
        o = self.o
        if (not o.pool or not o.guild or not ev.words or kind not in
                {"qa", "ticket", "public", "meeting", "analysis", "server"}
                or sensitive(ev.q) or FORBID.search(ev.q)):
            return
        if kind == "server":
            await self.summaries(ev)
            if ev.enough() and not force:
                return
        if o.cfg.get("discovery_mode") == "끔":
            return
        channels = list(self.channels(ev, kind, audience))
        if not channels:
            return
        def order(pair):
            ch, cfg = pair
            hint = community.HINTS.get(cfg["label"])
            return (channel_weight(ev.q,cfg["label"],ch.name), ch.id in SPECIAL, any(w in norm(ch.name) for w in ev.words),
                    bool(hint and hint.search(ev.q)), isinstance(ch, discord.ForumChannel))
        channels.sort(key=order, reverse=True)
        key = (kind, ev.q, tuple((ch.id, cfg["scope"], cfg["label"]) for ch,cfg in channels))
        async with self.lock:
            prior = self.cache.get(key)
            if prior and prior[0] > time.monotonic():
                for doc in prior[1]:
                    if kind in ("server", "meeting", "analysis") or self.kb.usable(doc, audience=audience):
                        ev.add(doc, older=True)
                if not force and (prior[2] or ev.enough()):
                    return
            rev = self.kb.rev
            old = len(ev.rows)
            sources = {ch.id:(ch,cfg) for ch,cfg in channels}
            # 제목·이미 선택된 첫 글과 관련된 스레드를 조회한 뒤 DB와 오래된 기록으로 확장한다.
            from .thread_search import candidates
            await candidates(self, ev, sources, force or follow)
            if ev.enough() and not force:
                # 충분한 근거가 있으면 다른 포럼의 보관 목록이나 DB 전체 검색을 건너뛴다.
                fresh = [d for _,d in ev.rows[old:]]
                if rev == self.kb.rev:
                    self.cache[key] = (time.monotonic()+120,fresh,True)
                    if len(self.cache)>64:
                        self.cache.popitem(last=False)
                else:
                    del ev.rows[old:]
                return
            # 이전 버전과 삭제된 글의 본문은 모델에 주지 않는다. 최신 원문만 재확인한다.
            hints = [] if (ev.enough() and len(ev.rows)>old) else await o.pool.fetch(
                """SELECT source,mid,max(stamp) AS ts FROM academy_events.docs
                    WHERE guild=$1 AND source=ANY($2::bigint[])
                    AND EXISTS (SELECT 1 FROM unnest($3::text[]) AS x(word)
                          WHERE strpos(lower(body),x.word)>0)
                    GROUP BY source,mid ORDER BY ts DESC""", o.gid, list(sources), ev.words)
            attempted = set(ev.seen)
            hint_key = ("db", tuple(sources), tuple(ev.words))
            start = self.positions.get(hint_key, 0)
            if start >= len(hints):
                start = 0
            for number, hint in enumerate(hints[start:], start):
                if "source" not in hint or "mid" not in hint:
                    continue
                pair = sources.get(hint["source"])
                if not pair or (hint["source"],hint["mid"]) in attempted:
                    continue
                if not self.kb.discovery.available():
                    self.remember(hint_key, number)
                    break
                ch, cfg = pair
                mid = hint["mid"]
                attempted.add((ch.id, mid))
                try:
                    if isinstance(ch, discord.ForumChannel):
                        t = o.guild.get_thread(mid) or await o.guild.fetch_channel(mid)
                        if isinstance(t, discord.Thread) and t.parent_id == ch.id:
                            await self.post(ev, ch, cfg, t)
                    else:
                        await self.message(ev, ch, cfg, await ch.fetch_message(mid))
                except ERRORS as exc:
                    self.failed(exc)
                if ev.enough() and len(ev.rows)>old:
                    self.positions.pop(hint_key, None)
                    break
            else:
                self.positions.pop(hint_key, None)

            def found():
                return ev.enough() and (not force or len(ev.rows) > old)
            if not found():
                await self.probe(ev, sources, found, attempted)
            if rev != self.kb.rev:
                del ev.rows[old:]
                return
            fresh = [d for _,d in ev.rows[old:]]
            previous = prior[1] if prior and prior[0] > time.monotonic() else []
            if fresh or found() or (self.kb.discovery.pause <= time.monotonic() and not self.positions):
                self.cache[key] = (time.monotonic()+120, (previous+fresh), found() or not self.positions)
                if len(self.cache)>64:
                    self.cache.popitem(last=False)

    def failed(self, exc):
        if isinstance(exc, discord.RateLimited) or getattr(exc,"status",None)==429:
            from discord_traffic import retry_seconds
            self.kb.discovery.pause = time.monotonic() + max(1,retry_seconds(exc))
            self.kb.forums.pause = self.kb.discovery.pause

    async def message(self, ev, ch, cfg, m):
        if getattr(m,"channel",ch).id != ch.id or m.webhook_id:
            return
        text = await self.kb.message_text(m, ch, cfg["label"], {})
        if text and any(w in norm(text) for w in ev.words):
            ev.add(dict(source=ch.id, mid=m.id, scope=cfg["scope"], label=cfg["label"],
                        body=text, historical=True), older=True)

    async def post(self, ev, ch, cfg, thread):
        f = self.kb.forums
        if (thread.parent_id != ch.id or thread.is_private() or thread.id in f.removed
                or HIDDEN.search(thread.name) or any(HIDDEN.search(t.name) for t in thread.applied_tags)):
            return
        from .thread_search import inspect_thread
        await inspect_thread(self,ev,ch,cfg,thread)
        if not isinstance(ch,discord.ForumChannel) or thread.id in ev.thread_hits:
            return
        data = await f.read(thread)
        if not data:
            return
        text, _, staff = data
        label = cfg["label"]
        if not staff and label not in MEMBER and ch.id not in SPECIAL:
            return
        if not any(w in norm(text) for w in ev.words):
            return
        if label in community.KINDS:
            text = community.prefix(label)+text
        elif label in MEMBER or ch.id in SPECIAL:
            text = "[포스트 참고 · 규정이나 승인 증명 아님] "+text
        doc = dict(source=ch.id, mid=thread.id, forum=True, label=label, scope=cfg["scope"],
                   body=text, historical=True, priority=ch.id in SPECIAL)
        if f.valid(doc,cfg["scope"]):
            ev.add(doc, older=True)

    async def probe(self, ev, sources, found, attempted):
        # 모든 페이지를 미리 가져오지 않고, 각 채널의 후보를 번갈아 확인한다.
        text = [cid for cid,(ch,_) in sources.items() if isinstance(ch,discord.TextChannel)]
        tasks = []
        fallback = []
        for ch, cfg in sources.values():
            if isinstance(ch,discord.ForumChannel) or (
                isinstance(ch,discord.TextChannel) and (ev.named or getattr(ch,"threads",None)
                or re.search(r"스레드|댓글|포스트",ev.q))):
                tasks.append(self.forum_pages(ev,ch,cfg,attempted,found))
        if text:
            tasks.append(self.keyword_pages(ev,text,sources,attempted,found,fallback))
        while tasks and not found():
            next_pass = []
            for stream in tasks:
                if found():
                    break
                try:
                    await anext(stream)
                    next_pass.append(stream)
                except StopAsyncIteration:
                    continue
                except ERRORS as exc:
                    self.failed(exc)
            if fallback:
                next_pass.extend(self.chat_pages(ev, *sources[cid], attempted, found)
                                 for cid in dict.fromkeys(fallback))
                fallback.clear()
            tasks = next_pass

    async def keyword_pages(self, ev, ids, sources, attempted, found, fallback, posts=None):
        d = self.kb.discovery
        if d.unavailable > time.monotonic():
            fallback.extend(ids)
            yield
            return
        for word in ev.words:
            for pos in range(0, len(ids), 72):
                group = ids[pos:pos+72]
                key = ("keyword",word,tuple(group))
                cursor = self.positions.get(key)
                while not found() and d.available():
                    try:
                        result = await d.page(word,group,cursor)
                    except discord.HTTPException as exc:
                        if exc.status in (400,403,404,405):
                            d.unavailable = time.monotonic()+300
                            fallback.extend(ids)
                            yield
                            return
                        raise
                    if not isinstance(result,dict):
                        return
                    if "retry_after" in result or result.get("code")==110000:
                        d.pause = time.monotonic()+max(1,float(result.get("retry_after",2)))
                        return
                    mids = []
                    for row in result.get("messages") or []:
                        for item in row if isinstance(row,list) else [row]:
                            try:
                                cid,mid = int(item["channel_id"]),int(item["id"])
                            except (TypeError,KeyError,ValueError):
                                continue
                            if cid not in group or (cursor and mid>=cursor):
                                continue
                            mids.append(mid)
                            if ((cid,mid) in attempted or item.get("webhook_id") or
                                    word not in norm(item.get("content") or "")):
                                continue
                            if posts is not None:
                                thread = posts[cid]
                                from .thread_search import inspect_thread
                                attempted.add((cid,mid))
                                await inspect_thread(self,ev,*sources[thread.parent_id],thread,mid=mid)
                                if found():
                                    return
                                continue
                            if not d.available():
                                return
                            attempted.add((cid,mid))
                            ch,cfg = sources[cid]
                            try:
                                await self.message(ev,ch,cfg,await ch.fetch_message(mid))
                            except discord.NotFound:
                                continue
                            if found():
                                return
                            self.remember(key,mid)
                    if not mids or (len(mids)<15 and int(result.get("total_results") or 0)<=len(mids)):
                        self.positions.pop(key,None)
                        break
                    cursor = min(mids)
                    self.remember(key,cursor)
                    yield
                yield

    async def chat_pages(self, ev, ch, cfg, attempted, found):
        # 검색 API가 지원되지 않는 경우에도 before로 계속 이전 기록을 읽는다.
        key = ("chat",ch.id,tuple(ev.words))
        before = self.positions.get(key)
        while not found() and self.kb.discovery.available():
            rows = [m async for m in ch.history(limit=100, before=discord.Object(id=before) if before else None)]
            if not rows or (before and rows[-1].id>=before):
                self.positions.pop(key,None)
                return
            for m in rows:
                if (ch.id,m.id) in attempted:
                    continue
                if not any(w in norm(m.content or "") for w in ev.words) and cfg["label"] not in ("유저사례","기타"):
                    continue
                attempted.add((ch.id,m.id))
                await self.message(ev,ch,cfg,m)
                if found():
                    return
            if len(rows)<100:
                self.positions.pop(key,None)
                return
            before = rows[-1].id
            self.remember(key,before)
            yield

    async def forum_pages(self, ev, ch, cfg, attempted, found):
        f = self.kb.forums
        key = ("posts",ch.id,tuple(ev.words))
        before = self.positions.get(key)
        # 제목 검색은 이미 메모리에 있는 모든 활성 글을 대상으로 한다.
        active = list(getattr(ch,"threads",()))
        pending = []
        def score(t):
            return match_score(ev.words,t.name)
        while True:
            if active is not None:
                batch,active = active,None
                archived = False
            else:
                if not hasattr(ch, "archived_threads") or not f.available():
                    break
                batch = [t async for t in ch.archived_threads(limit=100,before=before)]
                archived = True
            for t in sorted(batch,key=score,reverse=True):
                if (t.id in ev.thread_hits or t.parent_id!=ch.id or t.is_private()
                        or t.id in f.removed or HIDDEN.search(t.name)
                        or any(HIDDEN.search(tag.name) for tag in t.applied_tags)):
                    continue
                if not score(t) or (ev.named and not specific(ev.words,t.name)):
                    pending.append(t)
                    continue
                attempted.add((ch.id,t.id))
                await self.post(ev,ch,cfg,t)
                if found():
                    return
            if archived:
                if not batch or len(batch)<100:
                    self.positions.pop(key,None)
                    break
                stamp = batch[-1].archive_timestamp
                if not stamp or (before and stamp>=before):
                    break
                before = stamp
                self.remember(key,before)
            yield
        # 제목과 다른 키워드가 본문에만 있는 경우 포스트 ID를 묶어 검색한다.
        d = self.kb.discovery
        by_id = {t.id:t for t in pending}
        ids = list(by_id)
        if not ids:
            return
        fallback = []
        async for _ in self.keyword_pages(ev, ids, {ch.id: (ch,cfg)}, attempted, found, fallback, by_id):
            yield
        if found():
            return
        if ids:
            # 기한이 지난 임시 오류로 매번 같은 첫 글만 읽지 않도록 순서를 이어 간다.
            offset_key = ("bodies",ch.id,tuple(ev.words))
            start = self.positions.get(offset_key,0) % len(ids)
            for idx in range(start,start+len(ids)):
                if not self.kb.discovery.room():
                    return
                t = by_id[ids[idx%len(ids)]]
                if t.id in ev.thread_hits:
                    continue
                if (len([v for v in f.budget if time.monotonic()-v<60])>=24
                        or f.pause>time.monotonic() or self.o.bot.traffic.paused()):
                    return
                await self.post(ev,ch,cfg,t)
                self.remember(offset_key,idx+1)
                if found():
                    return
                yield


def passage(doc, question):
    """긴 글에서 모델에 전달할 구간을 질문에 맞춘다."""
    body = doc["body"]
    if len(body) <= 650 or not question:
        return body[:650]
    ev = Evidence(question)
    text = norm(body)
    positions = [text.find(w) for w in ev.words]
    positions.extend(m.start() for f in ev.facets for m in f.finditer(text))
    positions = [max(0, p-140) for p in positions if p>=0]
    def score(start):
        window = text[start:start+520]
        return sum(w in window for w in ev.words)+2*sum(bool(f.search(window)) for f in ev.facets)
    start = max([0, *positions], key=score)
    if start<100:
        return body[:650]
    return body[:100] + " … " + body[start:start+520]
