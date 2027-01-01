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
from .relevance import (category, focus_words, channel_weight, match_score, descriptive, specific,
                        compact, content_only, unusable, DETAIL, PROFILE, FIELDS, application_match, NOTICE, NARRATIVE)

OLD = re.compile(r"예전|옛날|당시|과거|이전|지난|오래전|작년|재작년|그때|20\d\d년|초창기|최초")
IGNORE = {"어떻게", "어디서", "무슨", "무엇", "설명", "기록", "과거", "관련", "포스트", "질문", "이벤트", "알려줄", "대해서", "다시", "어땠", "그때", "말해", "당시", "예전", "시절", "있었어", "찾아", "그거", "최근", "이전", "지난번", "포럼", "알려줘요", "했어", "뭐였어", "어땠어", "뭐였지", "났어", "어떻게"}
FACETS = (
    r"엔딩|결말|마지막|최후|결과|종결|끝났|끝나|마무리|승리|패배",
    r"이유|원인|때문|계기|배경",
    r"시기|날짜|언제|시작일|일시|마감|개최|\d+년|\d+월|\d+일",
    r"장소|어디|위치",
    r"참여자|참가자|등장인물|주연|멤버",
)
FINDINGS = re.compile(r"모르|몰라|불명|알 수 없|확인되지 않|확인할 수 없|기억이 안|정보가 없|근거가 없|확인하기 어려|확인하기 힘|설명되어 있지|설명이 없|소개글이 필요|자료가 부족|자료에는.{0,32}없")
ERRORS = (discord.HTTPException, discord.RateLimited, OSError, discord.InvalidData)
log = logging.getLogger("academy")


def identity(doc):
    return doc["source"], doc["mid"]


class Evidence:
    """검색 중단 기준과 모델에 넘길 자료 수를 분리한다."""
    def __init__(self, question, *, excluded=()):
        self.q = norm(question)
        self.category = category(question)
        raw = focus_words(question)
        self.fields = tuple(re.compile(f) for f in FIELDS.get(self.category, ()))
        self.facets = [re.compile(f) for f in FACETS if re.search(f, self.q)]
        self.facets.extend(f for f in self.fields if f.search(self.q))
        self.depth = {}
        self.story = False
        self.preferred = False
        self.words = [w for w in raw if w not in IGNORE and not OLD.fullmatch(w)
                      and not any(f.search(w) for f in self.facets)]
        self.words = self.words or [w for w in raw if not OLD.fullmatch(w) and w not in IGNORE]
        self.historical = bool(OLD.search(self.q.replace("과거사","")))
        self.named = (self.category in PROFILE or (self.category=="schedule" and "이벤트" in self.q)) and bool(self.words)
        self.thread_hits = set()
        self.rows = []
        self.seen = set()
        self.explained = set()
        self.covered = set()
        self.old_match = False
        self.excluded = set(excluded)
        self.channel_names = {}
        self.want_chat = bool(community.HINTS["유저소통"].search(self.q))
        self.targeted = False
        self.partial = False

    def weight(self, doc):
        return channel_weight(self.q, doc["label"], self.channel_names.get(doc["source"], ""))

    def add(self, doc, *, older=False):
        key = identity(doc)
        if doc["mid"] in self.excluded:
            return
        if key in self.seen and key[0] > 0 and not doc.get("thread"):
            return
        body = content_only(doc["body"])
        if unusable(self.q, body):
            return
        flat = compact(body)
        hits = {w for w in self.words if compact(w) in flat}
        if self.named and not specific(self.words, body):
            return
        if not hits and not doc.get("priority"):
            return
        self.seen.add(key)
        title = doc.get("title") or (body.split("\n", 1)[0] if doc.get("forum") else "")
        post = bool(doc.get("thread") or doc.get("forum"))
        matched_title = bool(title and specific(self.words, title))
        weight = self.weight(doc)
        # 문장 길이만으로 근거를 확정하지 않는다. 메타데이터/제목을 뺀 실제 본문도 확인한다.
        content = content_only(doc.get("text") or (body.partition("\n")[2] if post and "\n" in body else body))
        facets = {x for x in self.facets if x.search(content)}
        chat = doc["label"] == "유저소통" and not self.want_chat and not post
        clear = bool(hits and content and not FINDINGS.search(content)
                     and descriptive(self.q, body, self.words)
                     and not unusable(self.q, content)
                     and not (DOUBT.search(content) and not DEF.search(content) and not post)
                     and (len(compact(content))>=6 or facets or DEF.search(content)))
        if (self.category=="event" and (NOTICE.search(content) or doc["label"]=="공지")
                and not NARRATIVE.search(re.sub(r"스토리|줄거리|이야기|이벤트|사건명","",content))):
            return
        if self.named and (not clear or (post and not specific(self.words,content) and
                not (DETAIL.search(content) or DEF.search(content) or facets
                     or re.search(r"목표|저지|임무|구출|협력|진행|탈출|출발|전투|보호|가담|잠입|파괴|추적|참여|시작|소속|서식|체질|생존|종족|이벤트", content)))):
            return
        if chat and (not clear or (self.named and not (
                facets or DEF.search(content) or DETAIL.search(content) or
                re.search("이벤트|종족|작전|행사|진행|도전|시작|종료", content)))):
            return
        # 일반 채팅은 보조 자료다. 전용 채널과 포스트를 보기 전에 검색이 끝나면 안 된다.
        sections = {f for f in self.fields if f.search(content)}
        relevant = weight >= 5 or doc.get("priority") or (matched_title and weight!=1 and doc["label"]!="공지")
        if clear and not chat and relevant:
            source = (doc["source"], doc.get("thread") or doc["mid"])
            seen, size = self.depth.setdefault(source, (set(),0))
            self.depth[source] = (seen | sections, max(size,len(compact(content))))
            # 소개 한 줄이나 접수 안내로 끝내지 않는다. 여러 단락/댓글의 정보 밀도를 합산한다.
            self.preferred |= bool(weight>=5 or doc.get("priority"))
            if self.category=="event" and weight>=5 and not NOTICE.search(content):
                # 복수의 사건 단서가 있거나 서술이 충분한 원문에서만 탐색 완료로 본다.
                cues = set(NARRATIVE.findall(content))
                self.story |= bool((len(cues)>=2 and len(compact(content))>=19) or
                                   (cues and len(compact(content))>=52))
        if clear and not chat and (not self.named or relevant) and (post or DEF.search(body) or facets or len(flat)>=12 or weight):
            self.explained.update(hits)
            self.covered.update(facets)
            self.old_match |= older
            self.targeted |= bool(weight or doc.get("priority") or matched_title)
        value = (bool(clear), bool(relevant), bool(clear and facets), not chat,
                 weight, matched_title, bool(doc.get("priority")), len(sections), len(hits), post, bool(older and self.historical),
                 match_score(self.words, body), bool(DETAIL.search(content)), bool(DEF.search(content)),
                 bool(doc.get("thread")), min(len(content), 320))
        self.rows.append((value, doc))

    def enough(self):
        if (not self.words or not self.explained.issuperset(self.words)
                or not self.covered.issuperset(self.facets)
                or (self.historical and not self.old_match)):
            return False
        if not self.named:
            return True
        if not (self.targeted and self.preferred):
            return False
        return bool(self.facets or self.category=="schedule" or self.story or
                    any(len(fields)>=2 or size>=90 for fields,size in self.depth.values()))

    def result(self, n):
        # 같은 글의 색인·원문·재인용은 한 번만, 동급의 잡담은 서로 다른 화자를 먼저.
        chosen, rest, extra = [], [], []
        missing, details = set(self.words), set(self.facets or self.fields)
        keys, literals, authors = set(), set(), set()
        for value, doc in sorted(self.rows, key=lambda pair: pair[0], reverse=True):
            body = content_only(doc["body"])
            key = identity(doc)
            text = compact(body)
            if (key[0] > 0 and key in keys) or text in literals:
                continue
            if (self.category=="event" and self.preferred and doc["label"]=="공지"
                    and not NARRATIVE.search(doc.get("text") or body)):
                continue
            if (not self.want_chat and doc["label"]=="유저소통" and
                    not (doc.get("thread") or doc.get("forum")) and self.enough()):
                continue
            keys.add(key)
            literals.add(text)
            hits = {w for w in missing if compact(w) in text}
            covered = {f for f in details if f.search(doc.get("text") or body)}
            author = doc.get("author_id")
            if value[0] and (hits or covered):
                chosen.append(doc)
                missing.difference_update(hits)
                details.difference_update(covered)
            elif author and author in authors and not (doc.get("thread") or doc.get("forum")):
                extra.append(doc)
            else:
                rest.append(doc)
            if author:
                authors.add(author)
        return (chosen + rest + extra)[:n]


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
            self.kb.reader.drop(tid)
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
            if application_match(ev.category,cid) and (ev.category or (TEAM if "집단" in name else CHAR).search(ev.q)):
                sources.setdefault(str(cid), dict(label=name, scope="public", latest=False))
        # 명시 등록이 없는 포럼은 공개 검색 설정과 열람 범위를 동시에 만족할 때만 보조로 쓴다.
        if kind in {"qa","ticket","public","meeting","analysis","server"} and ev.words:
            public_forums = getattr(o.guild,"forums",())
            for ch in public_forums if isinstance(public_forums,(tuple,list)) else ():
                if str(ch.id) in sources or ch.id in SPECIAL:
                    continue
                if (self.kb.discovery.allowed(ch) and readable(ch, audience) and
                        (channel_weight(ev.q, "", ch.name) or match_score(ev.words, ch.name)
                         or o.cfg.get("discovery_channels",{}).get(str(ch.id))=="우선"
                         or any(specific(ev.words, t.name) for t in ch.threads))):
                    sources[str(ch.id)] = dict(label="공개 포스트",scope="public",unlisted=True)
        for key, cfg in sources.items():
            cid = int(key)
            if cid in SPECIAL and not application_match(ev.category,cid):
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
                {"qa", "ticket", "public", "meeting", "analysis", "server", "event", "npc"}
                or sensitive(ev.q) or FORBID.search(ev.q)):
            return
        if kind == "server":
            await self.summaries(ev)
            if ev.enough() and not force and not ev.named:
                return
        if o.cfg.get("discovery_mode") == "끔":
            return

        channels = list(self.channels(ev, kind, audience))
        if not channels:
            return
        ev.channel_names.update((ch.id, ch.name) for ch, _ in channels)

        def order(pair):
            ch, cfg = pair
            hint = community.HINTS.get(cfg["label"])
            return (ch.id in SPECIAL, channel_weight(ev.q,cfg["label"],ch.name),
                    match_score(ev.words, ch.name), bool(hint and hint.search(ev.q)),
                    o.cfg.get("discovery_channels", {}).get(str(ch.id)) == "우선",
                    isinstance(ch, discord.ForumChannel), not cfg.get("unlisted"),
                    cfg["label"] != "유저소통")
        channels.sort(key=order, reverse=True)
        key = (kind, ev.q, tuple((ch.id, cfg["scope"], cfg["label"]) for ch,cfg in channels))
        async with self.lock:
            prior = self.cache.get(key)
            if prior and prior[0] > time.monotonic():
                for doc in prior[1]:
                    if (doc["mid"] not in o.center.deleted and
                        (kind in ("server","meeting","analysis") or self.kb.usable(doc,audience=audience))):
                        ev.add(doc,older=True)
                if not force and prior[2] and ev.enough():
                    return
            rev, old = self.kb.rev, len(ev.rows)
            attempted = set(ev.seen)
            before = self.kb.discovery.counts["조회"]
            # 전용 채널을 선택한 뒤 그 안의 포스트와 보관 글부터 읽는다.
            groups = ({}, {}, {})
            for ch, cfg in channels:
                special, weight, match, hint, selected, forum, *_ = order((ch,cfg))
                primary = special or weight >= 5 or (weight!=1 and (match or hint or selected))
                tier = 0 if primary else 1 if forum or cfg["label"]!="유저소통" else 2
                groups[tier][ch.id] = (ch,cfg)
            from .thread_search import candidates

            def found():
                return ev.enough() and (not (force or follow) or len(ev.rows)>old)

            for sources in groups:
                if not sources:
                    continue
                await candidates(self, ev, sources, force or follow)
                if found():
                    break
                await self.hints(ev, sources, attempted, found)
                if found():
                    break
                await self.probe(ev, sources, found, attempted)
                if found() or not self.kb.discovery.room():
                    break
            if rev != self.kb.rev:
                del ev.rows[old:]
                return
            # 빈 결과와 미완료 페이지를 '검색 완료'로 캐시하지 않는다.
            fresh = [d for d in ev.result(12) if d.get("historical") and d["source"]>0]
            if fresh:
                self.cache[key] = (time.monotonic()+120, fresh, found() and not ev.partial)
                self.cache.move_to_end(key)
                if len(self.cache)>64:
                    self.cache.popitem(last=False)
            if self.kb.discovery.room():
                count = self.kb.discovery.counts["조회"] - before
                self.kb.discovery.status = f"관련 채널 {len(channels)}개 · 추가 조회 {count}회 · " + (
                    "설명 확인" if found() else "추가 확인 필요")

    async def hints(self, ev, sources, attempted, found):
        """지난 색인은 위치 힌트로만 쓰고, 새 글 순서보다 제목 전체와 관련 채널을 우선한다."""
        o = self.o
        ids = [cid for cid, (_,cfg) in sources.items() if not cfg.get("unlisted")]
        if not ids or not self.kb.discovery.room():
            return
        query = list(dict.fromkeys([*ev.words, *[p for w in ev.words for p in w.split() if len(p)>1]]))
        hints = await o.pool.fetch(
            """SELECT source,mid,max(stamp) AS ts FROM academy_events.docs
               WHERE guild=$1 AND source=ANY($2::bigint[])
               AND EXISTS (SELECT 1 FROM unnest($3::text[]) AS x(word)
                           WHERE strpos(lower(body),x.word)>0)
               GROUP BY source,mid ORDER BY bool_or(strpos(lower(body),$4)>0) DESC,
                       array_position($2::bigint[],source),ts DESC,mid DESC""",
            o.gid, ids, query, " ".join(ev.words))
        key = ("db", tuple(ids), tuple(ev.words))
        start = self.positions.get(key,0)
        if start>=len(hints):
            start=0
        # 일반 대화의 같은 단어 수백 건이 포럼과 다른 채널의 조회 기회를 소진하지 않게 한다.
        reads = 0
        for number,hint in enumerate(hints[start:],start):
            if "source" not in hint or "mid" not in hint:
                continue
            cid,mid = hint["source"],hint["mid"]
            if (cid not in ids or (cid,mid) in attempted or mid in ev.excluded or mid in o.center.deleted):
                continue
            if reads>=max(4,min(8,len(ids)*2)) or not self.kb.discovery.room():
                self.remember(key,number)
                ev.partial=True
                return
            ch,cfg = sources[cid]
            attempted.add((cid,mid))
            reads += 1
            try:
                if isinstance(ch,discord.ForumChannel):
                    t = o.guild.get_thread(mid)
                    if t is None and self.kb.discovery.available():
                        t = await o.guild.fetch_channel(mid)
                    if isinstance(t,discord.Thread) and t.parent_id == ch.id:
                        await self.post(ev,ch,cfg,t)
                elif self.kb.discovery.available():
                    await self.message(ev,ch,cfg,await ch.fetch_message(mid))
            except ERRORS as exc:
                self.failed(exc)
            if found():
                break
        self.positions.pop(key,None)

    def failed(self, exc):
        if isinstance(exc, discord.RateLimited) or getattr(exc,"status",None)==429:
            from discord_traffic import retry_seconds
            self.kb.discovery.pause = time.monotonic() + max(1,retry_seconds(exc))
            self.kb.forums.pause = self.kb.discovery.pause

    async def message(self, ev, ch, cfg, m, members=None):
        if (getattr(m,"channel",ch).id != ch.id or m.webhook_id or m.id in ev.excluded
                or m.id in self.o.center.deleted or (unusable(ev.q,m.content or "") and not getattr(m,"embeds",None))):
            return
        text = await self.kb.message_text(m, ch, cfg["label"], members if members is not None else {})
        if text and match_score(ev.words,text):
            ev.add(dict(source=ch.id, mid=m.id, scope=cfg["scope"], label=cfg["label"],
                        body=text, author_id=m.author.id, historical=True), older=True)

    async def post(self, ev, ch, cfg, thread):
        f = self.kb.forums
        if (thread.parent_id != ch.id or thread.is_private() or thread.id in f.removed
                or HIDDEN.search(thread.name) or any(HIDDEN.search(t.name) for t in thread.applied_tags)):
            return
        from .thread_search import inspect_thread
        await inspect_thread(self,ev,ch,cfg,thread)
        if cfg.get("unlisted") or not isinstance(ch,discord.ForumChannel) or thread.id in ev.thread_hits:
            return
        data = await f.read(thread)
        if not data:
            return
        text, _, staff = data
        label = cfg["label"]
        if not staff and label not in MEMBER and ch.id not in SPECIAL:
            return
        if not match_score(ev.words,text):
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
        while tasks and not found() and self.kb.discovery.room():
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
        verified = False
        members = {}
        parts = [part for word in ev.words for part in word.split() if len(part)>=2]
        phrase = " ".join(ev.words)
        words = list(dict.fromkeys(([phrase] if len(phrase)<=48 else []) + ev.words + parts))
        for word in words:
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
                    rows = [item for row in result.get("messages") or []
                            for item in (row if isinstance(row, list) else [row]) if isinstance(item,dict)]
                    # Discord의 시간순 응답 안에서도 완전 일치와 설명문을 먼저 검토한다.
                    def rank(item):
                        text = item.get("content") or ""
                        return (specific(ev.words,text),match_score(ev.words,text),bool(DETAIL.search(text)))
                    for item in sorted(rows,key=rank,reverse=True):
                        try:
                            cid,mid = int(item["channel_id"]),int(item["id"])
                        except (TypeError,KeyError,ValueError):
                            continue
                        if cid not in group or (cursor and mid>=cursor):
                            continue
                        mids.append(mid)
                        body = item.get("content") or ""
                        if ((cid,mid) in attempted or item.get("webhook_id") or mid in ev.excluded
                                or mid in self.o.center.deleted or unusable(ev.q,body)
                                or not match_score(ev.words, body)
                                or (posts is None and ev.named and not specific(ev.words,body))):
                            continue
                        verified = True
                        if posts is not None:
                            thread = posts[cid]
                            from .thread_search import inspect_thread
                            attempted.add((cid,mid))
                            await inspect_thread(self,ev,*sources[thread.parent_id],thread,mid=mid)
                            if not found() and thread.id not in ev.thread_hits:
                                await inspect_thread(self,ev,*sources[thread.parent_id],thread)
                            if found():
                                return
                            continue
                        if not d.available():
                            return
                        attempted.add((cid,mid))
                        ch,cfg = sources[cid]
                        try:
                            await self.message(ev,ch,cfg,await ch.fetch_message(mid),members)
                        except discord.NotFound:
                            continue
                        if found():
                            return
                    if not mids or (len(mids)<15 and int(result.get("total_results") or 0)<=len(mids)):
                        self.positions.pop(key,None)
                        break
                    cursor = min(mids)
                    self.remember(key,cursor)
                    yield
                yield

        # 어절 분리 때문에 검색 API가 빈 페이지를 반환하면 관련 채널 원문도 살핀다.
        if posts is None and not verified and not found():
            for cid in ids:
                ch,cfg = sources[cid]
                if (channel_weight(ev.q,cfg["label"],ch.name) or match_score(ev.words,ch.name)
                        or (ev.named and cfg["label"]=="유저소통")):
                    fallback.append(cid)
            if fallback:
                yield

    async def chat_pages(self, ev, ch, cfg, attempted, found):
        # 검색 API가 지원되지 않는 경우에도 before로 계속 이전 기록을 읽는다.
        key = ("chat",ch.id,tuple(ev.words))
        before = self.positions.get(key)
        while not found() and self.kb.discovery.available():
            stream = ch.history(limit=100, before=discord.Object(id=before) if before else None)
            if not hasattr(stream,"__aiter__"):
                return
            rows = [m async for m in stream]
            if not rows or (before and rows[-1].id>=before):
                self.positions.pop(key,None)
                return
            for m in rows:
                if (ch.id,m.id) in attempted:
                    continue
                if not match_score(ev.words,m.content or "") and cfg["label"] not in ("유저사례","기타"):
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
                if (not hasattr(ch, "archived_threads") or not self.kb.discovery.room()
                        or not f.available() or not self.kb.discovery.available()):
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
            if archived:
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
    """문서 각 부분의 서로 다른 근거를 골라 원래 순서대로 제공한다."""
    if doc.get("excerpt"):
        return doc["excerpt"]
    body = doc["body"]
    if not question:
        return body[:650]
    ev = Evidence(question)
    if len(body)<=1250:
        return body
    # 겹치는 창을 써서 항목 이름과 내용이 페이지 경계에서 갈리는 일을 줄인다.
    windows = {i:body[i:i+300] for i in range(0,len(body),235)}
    missing = set(ev.facets)
    fields = set(ev.fields)
    chosen = []
    for _ in range(min(4,len(windows))):
        def rank(i):
            text = windows[i]
            return (sum(bool(f.search(text)) for f in missing),
                    sum(bool(f.search(text)) for f in fields), match_score(ev.words,text),
                    min(4,len(DETAIL.findall(text))), -i)
        i = max(windows,key=rank)
        piece = windows.pop(i)
        missing = {f for f in missing if not f.search(piece)}
        fields = {f for f in fields if not f.search(piece)}
        chosen.append(i)
    result = body[:96]
    end=96
    for i in sorted(chosen):
        result += (" … " if i>end else "") + body[max(i,end):i+300]
        end=i+300
    return result
