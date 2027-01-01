"""작은 서버용 한국어 단어/두 글자 단위 검색. 문서와 버전을 보관하고 현재 공개 범위만 검색한다."""

from __future__ import annotations
import asyncio
import logging
from . import community
import re
import time
import json
from collections import Counter
import discord
from ai import Notice
from .access import MANAGEMENT_CATEGORY
from .audience import readable
from roleplay.bulletin import PRIVATE, redact
from roleplay.play import WORLD
from roleplay.event_ai import clean, clip


def tokens(value):
    words = re.findall(r"[가-힣a-z0-9]{2,}", value.lower())
    return set(words) | {
        w[j : j + 2] for w in words for j in range(min(len(w) - 1, 35))
    }


def public(ch):
    if not ch:
        return False
    p = ch.permissions_for(ch.guild.default_role)
    return bool(p.view_channel and p.read_message_history)


def sanitized(s, n=1200):
    return clip(redact(s), n) if not PRIVATE.search(s) else ""


def link(gid, d):
    if d.get("thread"):
        return f"https://discord.com/channels/{gid}/{d['thread']}/{d['mid']}"
    if d.get("forum"):
        return f"https://discord.com/channels/{gid}/{d['mid']}/{d['mid']}"
    return (
        f"https://discord.com/channels/{gid}/{d['source']}/{d['mid']}"
        if d["source"] > 0
        else ""
    )


class Knowledge:
    def __init__(self, ops):
        self.ops = ops
        self.lock = asyncio.Lock()
        self.rev = 0
        self.checked = {}
        self.missing = {}
        self.deleted = set()
        self.probe_after = 0.0
        self.cache = {}
        self.episodes = {}
        from .discovery import Discovery
        from .forums import Forums

        self.forums = Forums(self)

        self.discovery = Discovery(ops)
        from .history import History
        self.history = History(self)
        from .research import Reader
        self.reader=Reader(self)
        from .archive import Archive
        self.archive=Archive(self)

    def invalidate(self):
        if hasattr(self.ops,"index"):self.ops.index.clear()
        self.rev += 1
        self.cache.clear()
        self.episodes.clear()
        self.reader.drop()
        self.discovery.reset()
        self.history.reset()
        self.ops.router.school.clear()

    def allowed(self, ch, scope):
        o = self.ops
        if (
            not isinstance(ch, (discord.TextChannel, discord.ForumChannel))
            or ch.guild.id != o.gid
            or ch.id in self.deleted
            or ch.category_id in (1480156101122199754, 1366194804802715728)
        ):
            return False
        if scope != "admin" and ch.category_id == MANAGEMENT_CATEGORY:
            return False
        if ch.id in (o.staff, o.cfg.get("logs")) or (
            o.cfg.get("category") and ch.category_id == o.cfg["category"]
        ):
            return False
        if o.cfg.get("sources", {}).get(str(ch.id), {}).get("label") in community.KINDS and (
            getattr(ch, "nsfw", False) is True or o.cfg.get("discovery_channels", {}).get(str(ch.id)) == "제외"
        ):
            return False
        p = ch.permissions_for(ch.guild.me)
        # 등록·색인은 봇의 권한으로, 답변은 실제 열람자와 전달 위치로 판단한다.
        return bool(p.view_channel and p.read_message_history)

    async def channel_deleted(self, cid):
        """게이트웨이의 채널 삭제 이벤트. 포스트 하나의 삭제와 구별한다."""
        await self.archive.forget(cid)
        if str(cid) not in self.ops.cfg.get("sources", {}):
            self.discovery.reset()
            return
        self.deleted.add(cid)
        self.invalidate()
        async with self.lock:
            await self._retire(cid)

    async def _retire(self, cid):
        o = self.ops
        self.deleted.add(cid)
        self.checked.pop(cid, None)
        self.missing.pop(cid, None)
        o.pending_sources.discard(cid)
        self.forums.drop(cid)
        self.invalidate()
        if not o.pool:
            return
        key = str(cid)
        if key in o.cfg.get("sources", {}):
            sources = dict(o.cfg["sources"])
            sources.pop(key)
            await o.configure(o.bot.user.id, {"sources": sources})
            logging.getLogger("academy").info("삭제된 운영 자료 등록 해제 · %s", cid)
        self.deleted.discard(cid)

    async def _gone(self, cid):
        # 오프라인 동안 사라진 등록만 제한적으로 확인한다. 캐시 누락/403은 삭제 증거가 아니다.
        o = self.ops
        t = time.monotonic()
        if (not o.guild or getattr(o.guild, "unavailable", False) is True or not o.bot.is_ready()
                or o.bot.traffic.paused() or self.probe_after > t
                or self.missing.get(cid, 0) > t):
            return False
        self.missing[cid] = t + 1800
        try:
            await o.guild.fetch_channel(cid)
        except discord.NotFound as exc:
            return exc.code == 10003
        except (discord.RateLimited, discord.HTTPException, OSError, discord.InvalidData) as exc:
            if isinstance(exc, discord.RateLimited) or getattr(exc, "status", 0) == 429:
                self.probe_after = t + max(60, getattr(exc, "retry_after", 0) or 0)
        return False

    async def message_text(self, m, ch, label, members):
        if label in ("캐릭터","집단"):
            text=community.extract(m,label,limit=4000)
            return community.prefix(label)+text if text else ""
        if label in community.KINDS or label in {"유저이벤트", "역극", "신청서", "종족"}:
            text = community.extract(m, label)
            return (community.prefix(label) + text) if text else ""
        if m.webhook_id or m.author.bot or not m.content:
            return ""
        author = m.author
        if not isinstance(author, discord.Member):
            uid = author.id
            if uid not in members:
                try:
                    members[uid] = ch.guild.get_member(uid) or await ch.guild.fetch_member(uid)
                except discord.HTTPException as exc:
                    if exc.status == 429:
                        raise
                    members[uid] = None
            author = members[uid]
            if author is None:
                return ""
        if not (author.guild_permissions.administrator or author.guild_permissions.manage_guild
                or ch.permissions_for(author).manage_messages):
            return ""
        if m.content.lstrip().startswith(("[폐기]", "[구버전]")):
            return None
        if m.content.lstrip().startswith(("//", "!", "/")):
            return ""
        return sanitized(m.content, 1900) or None

    async def _collect(self, ch, config, members):
        if isinstance(ch, discord.ForumChannel):
            return await self.forums.collect(ch, config, members)
        rows = []
        label = config["label"]
        # 최근 화면용 색인이다. 오래된 글은 질문이 들어오면 별도로 찾는다.
        recent = 100 if label in community.KINDS else 150
        async for m in ch.history(limit=40 if config.get("latest") else recent):
            text = await self.message_text(m, ch, label, members)
            if text is None and config.get("latest"):
                break
            if not text:
                continue
            stamp = int((m.edited_at or m.created_at).timestamp() * 1_000_000)
            rows.append((self.ops.gid, ch.id, m.id, config["scope"], label, text, stamp))
            if config.get("latest"):
                break
        return rows

    async def refresh(self, only=None, *, scheduled=False):
        o = self.ops
        async with self.lock:
            count = 0
            probes = 0
            # 메시지 기록에는 Member 대신 User가 올 수 있다. 이번 동기화에만 조회 결과를 공유한다.
            members = {}
            for k, config in list(o.cfg.get("sources", {}).items()):
                cid = int(k)
                if only is not None and only != cid:
                    continue
                if not o.guild or getattr(o.guild, "unavailable", False) is True:
                    break
                ch = o.guild.get_channel(cid)
                if cid in self.deleted:
                    await self._retire(cid)
                    continue
                if ch:
                    self.missing.pop(cid, None)
                elif probes < 4 and self.missing.get(cid, 0) <= time.monotonic():
                    probes += 1
                    if await self._gone(cid):
                        await self._retire(cid)
                        continue
                rows = []
                tail = getattr(ch, "last_message_id", None)
                forum = isinstance(ch, discord.ForumChannel)
                # 포럼의 last_message_id는 비어 있을 수 있어 활성 글의 변동도 확인한다.
                active = tuple((t.id, getattr(t, "last_message_id", None), t.name) for t in ch.threads) if forum else ()
                marker = (
                    tail, active,
                    config.get("scope"),
                    config.get("label"),
                    config.get("latest"),
                )
                previous = self.checked.get(cid)
                dirty = cid in o.pending_sources
                o.pending_sources.discard(cid)
                collected = False
                if self.allowed(ch, config["scope"]):
                    if (
                        scheduled
                        and previous
                        and previous[0] == marker
                        and not dirty
                        and ((not forum and type(tail) is int)
                             or (forum and time.monotonic()-previous[1]<600))
                    ):
                        count += previous[2]
                        continue
                    try:
                        rows = await self._collect(ch, config, members)
                        collected = True
                    except discord.NotFound as exc:
                        if exc.code == 10003:
                            await self._retire(cid)
                            continue
                        self.checked.pop(cid, None)
                    except discord.Forbidden:
                        # 권한 상실은 등록이나 과거 이력을 제거하지 않는다.
                        self.checked.pop(cid, None)
                    except (discord.HTTPException, discord.RateLimited, OSError) as exc:
                        # 다음 주기에 같은 마지막 메시지 ID라도 실패했던 채널은 다시 읽는다.
                        self.checked.pop(cid, None)
                        if isinstance(exc, discord.RateLimited) or getattr(exc, "status", 0) == 429:
                            raise
                        logging.getLogger("academy").warning("자료 수집 생략 · %s · %s", cid, getattr(exc, "status", type(exc).__name__))
                        continue
                if cid in self.deleted:
                    await self._retire(cid)
                    continue
                if config != o.cfg.get("sources", {}).get(k):
                    continue
                async with o.db.tx() as c:
                    if rows and config["label"] in community.KINDS:
                        await c.execute(
                            """UPDATE academy_events.docs AS d SET current=false
                               WHERE guild=$1 AND source=$2 AND current
                               AND NOT EXISTS (SELECT 1 FROM unnest($3::bigint[], $4::bigint[]) AS x(mid,stamp)
                                   WHERE x.mid=d.mid AND x.stamp=d.stamp)""",
                            o.gid, cid, [r[2] for r in rows], [r[6] for r in rows],
                        )
                    else:
                        await c.execute(
                            "UPDATE academy_events.docs SET current=false WHERE guild=$1 AND source=$2 AND current",
                            o.gid, cid,
                        )
                    if rows:
                        await c.executemany(
                            """INSERT INTO academy_events.docs AS d(guild,source,mid,scope,label,body,stamp)
                           VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT(guild,source,mid,stamp)
                           DO UPDATE SET current=true,scope=excluded.scope,label=excluded.label,body=excluded.body
                           WHERE NOT d.current OR (d.scope,d.label,d.body) IS DISTINCT FROM
                               (excluded.scope,excluded.label,excluded.body)""",
                            rows,
                        )
                if collected and cid not in o.pending_sources:
                    self.checked[cid] = (marker, time.monotonic(), len(rows))
                else:
                    self.checked.pop(cid, None)
                count += len(rows)
                self.invalidate()
            return count

    async def records(self, admin):
        rows = await self._records(admin)
        return rows if admin else [d for d in rows if self.usable(d)]

    async def _records(self, admin):
        o = self.ops
        rows = []
        if not o.pool:
            return rows
        for row in await o.pool.fetch(
            """SELECT source,mid,scope,label,body,stamp FROM academy_events.docs
                  WHERE guild=$1 AND current AND ($2 OR scope='public')
                  ORDER BY (label IN ('유저소통','유저사례','기타')), stamp DESC LIMIT 2500""",
            o.gid,
            admin,
        ):
            cid = row["source"]
            if cid > 0:
                cfg = o.cfg.get("sources", {}).get(str(cid))
                if (
                    not cfg
                    or cfg["scope"] != row["scope"]
                    or cfg["label"] != row["label"]
                    or not self.allowed(o.guild.get_channel(cid), row["scope"])
                ):
                    continue
            doc = dict(row)
            if cid > 0 and isinstance(o.guild.get_channel(cid), discord.ForumChannel):
                doc["forum"] = True
                if not self.forums.valid(doc, doc["scope"]):
                    continue
            rows.append(doc)
        for rec in await o.pool.fetch(
            """SELECT p.title,p.public_text,p.channel,p.message FROM academy_events.episodes p JOIN academy_events.record_flags f USING(guild,eid)
             WHERE p.guild=$1 AND f.world AND f.canon AND p.message<>0 ORDER BY p.saved_at DESC LIMIT 80""",
            o.gid,
        ):
            ch = o.guild.get_channel(rec["channel"])
            if ch and public(ch):
                rows.append(
                    dict(
                        source=ch.id,
                        mid=rec["message"],
                        label="승인된 정사",
                        body=clean(f"{rec['title']} {rec['public_text']}", 850),
                    )
                )
        if admin:
            auto = await o.bot.events.db.automation()
            report = auto.get("report") or {}
            if report.get("summary"):
                rows.append(
                    dict(
                        source=0,
                        mid=0,
                        label="회의 요약 · 참고",
                        body=clean(report["summary"], 850),
                    )
                )
            for item in await o.pool.fetch(
                """SELECT kind,body FROM academy_events.jobs WHERE guild=$1 AND state='done'
                     ORDER BY updated DESC LIMIT 60""",
                o.gid,
            ):
                b = json.loads(item["body"])
                rows.append(
                    dict(
                        source=0,
                        mid=0,
                        label="처리 사례 · 참고",
                        body=sanitized(
                            b.get("summary", "") + " " + b.get("text", ""), 400
                        ),
                    )
                )
        return rows

    def usable(self, d, *, audience=None):
        if d.get("indexed"): return self.ops.index.valid(d,audience)
        if self.ops.index.ready and d["source"]>0:
            from .membership import admit
            if not admit(self.ops,self.ops.guild.get_channel(d["source"])) or d.get("mid") in self.ops.index.blocked:return False
        if d.get("live"):
            return self.discovery.valid(d)
        if d["source"] <= 0:
            return True
        ch = self.ops.guild.get_channel(d["source"])
        if not ch or d["source"] in self.ops.cfg.get("source_removed", []) or (
                self.ops.cfg.get("discovery_channels", {}).get(str(d["source"]))=="제외"
                or d.get("mid") in self.ops.center.deleted):
            return False
        if d.get("thread"):
            from .thread_search import valid
            if not valid(self,d,ch):
                return False
        if not readable(ch, audience, final=True):
            return False
        if d.get("open_chat"):
            return bool(self.discovery.allowed(ch) and not self.ops.cfg.get("sources",{}).get(str(ch.id)))
        if d.get("unlisted"):
            from .archive import unlisted
            return bool(d.get("thread") and unlisted(self,ch)
                        and not self.ops.cfg.get("sources", {}).get(str(ch.id)))
        if d.get("label") in community.KINDS:
            cfg = self.ops.cfg.get("sources", {}).get(str(d["source"]), {})
            if cfg.get("label") != d["label"] or cfg.get("scope") != "public":
                return False
        if d.get("forum"):
            if not d.get("priority") and str(d["source"]) not in self.ops.cfg.get(
                "sources", {}
            ):
                return False
            return d["scope"] == "public" and self.forums.valid(d)
        if "scope" in d:
            cfg = self.ops.cfg.get("sources", {}).get(str(d["source"]))
            if not cfg or cfg["scope"] != "public":
                return False
        return self.allowed(ch, "public")

    async def canon(self, ev):
        # 통합 색인의 최신 80편 밖에도 제목/본문으로 직접 접근한다. 승인된 공개 기록만 읽는다.
        from .relevance import compact
        needle = compact("".join(ev.words))
        if not 2<=len(needle)<=64:
            return []
        prior = self.episodes.get(needle)
        if prior and prior[0]>time.monotonic():
            return prior[1]
        rev=self.rev
        records = await self.ops.pool.fetch(
            """SELECT p.title,p.public_text,p.channel,p.message FROM academy_events.episodes p
                JOIN academy_events.record_flags f USING(guild,eid)
                WHERE p.guild=$1 AND f.world AND f.canon AND p.message<>0 AND
                (strpos(regexp_replace(lower(p.title),'[^가-힣a-z0-9]','','g'),$2)>0 OR
                 strpos(regexp_replace(lower(p.public_text),'[^가-힣a-z0-9]','','g'),$2)>0)
                ORDER BY p.saved_at DESC""",self.ops.gid,needle)
        rows=[]
        for r in records:
            if "title" not in r or not (ch:=self.ops.guild.get_channel(r["channel"])) or not public(ch):
                continue
            body=sanitized(f'{r["title"]}\n{r["public_text"]}',5000)
            if body:
                rows.append(dict(source=ch.id,mid=r["message"],label="승인된 정사",body=body,title=r["title"]))
        if rev!=self.rev:
            return []
        if len(self.episodes)>=48:
            self.episodes.pop(next(iter(self.episodes)))
        self.episodes[needle]=(time.monotonic()+45,rows)
        return rows

    async def search(self, q, kind, local=True, n=5, *, history=True, audience=None, deeper=False,
                     exclude_mids=(), explicit=False):
        o = self.ops
        admin = kind in ("server", "meeting", "analysis")
        from .audience import current,Audience
        audience=audience or current.get()
        if admin and not audience and isinstance(o.guild.me,discord.Member):
            audience=Audience(o.guild.me,o.guild.get_channel(o.staff),personal=True)
        indexed=[]
        if o.index.ready and o.pool and q.strip() and n>0 and (history or kind=="moderation"):
            indexed=await o.index.research(q,kind,audience,exclude_mids,deeper)
            if indexed:
                # Never run a new live crawl on a database hit. Keep manually curated rules.
                if not admin and kind not in ("review","moderation") and not re.search("규칙|규정|FAQ|봇|절차|방법",q,re.I):
                    return indexed
                history=False
            elif (o.index.seeded or o.bot.traffic.paused() or kind=="moderation" or not o.cfg.get("index_auto",True)):
                history=False
        priority = (
            await self.forums.lookup(q, kind, n, audience=audience) if history and o.pool else []
        )
        key = (admin, self.rev)
        # 외부 채널의 권한 변경은 캐시를 재사용하더라도 매 요청에 다시 검사한다.
        if key not in self.cache or time.monotonic() - self.cache[key][0] > 45:
            self.cache[key] = (time.monotonic(), await self._records(admin))
        rows = list(self.cache[key][1])
        if local:
            rules = o.bot.service.ai.rules
            from .topics import select

            for label, value in (
                ("질문 기준", select(rules.qa, q, instruction=False)),
                ("공개 세계관", WORLD),
                ("캐검 기준", rules.review if admin else ""),
            ):
                for j in range(0, len(value), 700):
                    rows.append(
                        dict(source=0, mid=0, label=label, body=value[j : j + 780])
                    )
        from .relevance import match_score, specific, unusable, application_match
        from .history import Evidence
        ev = Evidence(q, excluded=exclude_mids)
        extended = kind in ("qa", "ticket", "public", "meeting", "analysis", "server")
        if kind in ("npc", "event") and ev.named:
            extended = True
        if extended and history and o.pool and ev.named and ev.category in ("event","lore"):
            older = await self.canon(ev)
            existing = {(d["source"],d["mid"]) for d in older}
            rows = older + [d for d in rows if (d["source"],d["mid"]) not in existing]
        # Once a local index exists, legacy snippets must not undo event routing.
        from .relevance import category
        if o.index.ready and category(q)=="event":
            from .routing import RULE, NEWS, BOUNDARY
            rows=[r for r in rows if r.get("label") not in {"규정","공지","심사","질문 기준","원문 규칙"}
                  and not RULE.search(r.get("title","")) and not NEWS.search(r.get("title",""))
                  and not BOUNDARY.search(r.get("body",""))]
        query = tokens(q)
        scores = []
        member_hits = []
        access = {}
        for i, row in enumerate(rows):
            if row.get("mid") in ev.excluded:
                continue
            if row["source"] > 0:
                if o.index.ready and row.get("mid") in o.index.blocked:continue
                ch = o.guild.get_channel(row["source"])
                if not self.allowed(ch, row.get("scope", "public")):
                    continue
                if (ch.id in o.cfg.get("source_removed", []) or
                        o.cfg.get("discovery_channels", {}).get(str(ch.id)) == "제외"
                        or row["mid"] in self.ops.center.deleted):
                    continue
                ev.channel_names[ch.id] = ch.name
                cfg = o.cfg.get("sources", {}).get(str(ch.id), {})
                if "scope" in row and (cfg.get("scope") != row["scope"] or cfg.get("label") != row["label"]):
                    continue
                if not admin:
                    from .membership import admit
                    if o.index.ready and not admit(o,ch):continue
                    if cfg.get("scope") == "admin" or ch.id in o.cfg.get("source_removed", []):
                        continue
                    if ch.id not in access:
                        access[ch.id] = readable(ch, audience)
                    if not access[ch.id]:
                        continue
            if row.get("forum") and (
                (kind == "review" and row["label"] not in ("규정", "심사", "FAQ"))
                or not self.forums.valid(row, row["scope"])
            ):
                continue
            if any(
                p["mid"] == row["mid"] and p["source"] == row["source"]
                for p in priority
            ):
                continue
            if not application_match(ev.category,row.get("source")) and (row.get("priority") or row.get("source") in (1358058080926957618,1359473034418847744)):
                continue
            if ev.category=="bot" and row["label"] not in {"FAQ","질문 기준","공지","규정","서버정보"}:
                continue
            if ev.named and not specific(ev.words,row["body"]):
                continue
            if extended and unusable(q, row["body"]):
                continue
            bonus = 10 * ev.weight(row) + match_score(ev.words, row["body"])
            exact = bool(ev.words and specific(ev.words, row["body"]))
            if row["label"] in community.KINDS:
                channel_name = ch.name if row["source"] > 0 else ""
                score = community.rank(row, q, kind, query, channel_name)
                if score or (exact and extended):
                    member_hits.append((score+bonus, -i, row))
                continue
            hit = tokens(row["label"] + " " + row["body"]) & query
            if hit or (exact and extended):
                scores.append((bonus+sum(min(10, len(w)) for w in hit), -i, row))
        ranked = sorted(scores, reverse=True)
        extra = sorted(member_hits, reverse=True)
        if ranked and not ev.category and not any(h.search(q) for h in community.HINTS.values()):
            ranked = ranked[:1] + sorted(ranked[1:] + extra, reverse=True)
        else:
            ranked = sorted(ranked + extra, reverse=True)
        best = (priority + [x[2] for x in ranked])[:n]
        if not history or not o.pool or not q.strip() or n <= 0:
            if indexed:
                chosen={x["mid"] for x in indexed}
                curated=[d for d in best if d.get("mid") not in chosen and (admin or d["label"] in ("규정","FAQ","심사","질문 기준","캐검 기준"))]
                return indexed+curated[:4]
            return best
        batch=None
        if extended and ev.words and ev.category != "bot":
            # 원문과 요약의 크기를 분리한다. 메모리 색인의 모든 일치 문서를 먼저 비교한다.
            for doc in priority:
                ev.add(doc)
            for _, _, doc in ranked:
                ev.add(doc)
            await self.archive.find(ev,kind,audience)
            if n>=3 and kind!="review" and (ev.named or len(q)<=480):
                from .research import Research
                batch=Research(self,ev,kind,audience,deeper=deeper)
                if (ev.thread_hits and ev.enough() and not deeper) or await batch.run():
                    return batch.digest(n)
            follow = bool(re.search("댓글|스레드|포스트|후속|이어",q)) or (
                ev.named and any(d.get("forum") for _,d in ev.rows))
            if not ev.enough() or deeper or follow or ev.named:
                try:
                    await self.history.find(ev, kind, audience, force=deeper or bool(batch and batch.passes and not ev.facets), follow=follow)
                except (discord.HTTPException, discord.RateLimited, OSError) as exc:
                    self.history.failed(exc)
                    logging.getLogger("academy").info("과거 자료 조회 보류 · %s", type(exc).__name__)
            best = ev.result(n)
            if ev.enough():
                return batch.digest(n) if batch else best
        elif priority:
            return best
        # 질문 본문·규칙·공개 문서에 이미 있는 단어는 Discord에 다시 요청하지 않는다.
        known = "\n".join(
            [
                o.bot.service.ai.rules.qa or "",
                WORLD,
                *[
                    r["body"]
                    for r in best
                    if r["label"] not in community.KINDS
                    and r["label"] not in ("회의 요약 · 참고", "처리 사례 · 참고", "일일 운영 요약 · 참고")
                ],
            ]
        )
        if ev.category=="bot":
            return best
        if extended and ev.words and (ev.named or explicit):
            # 목록이나 약한 일치가 공개 검색의 키워드를 지우지 않게 한다.
            known = ""
        live = await self.discovery.find(q, known, kind, **({"explicit": True} if explicit else {}))
        if extended and ev.words:
            for doc in live:
                if not any(mid in ev.excluded for _,mid in doc.get("evidence", ())):
                    ev.add(doc)
            return batch.digest(n) if batch else ev.result(n)
        if not live:
            return best
        if any(d.get("historical") or d.get("priority") for d in best):
            return (best + live)[:n]
        # 공식 자료가 있는 경우 우선순위를 보존하고 밀려난 자료 수를 제한한다.
        keep = min(len(best), max(0, n - min(len(live), max(1, n - 1))))
        return (best[:keep] + live + best[keep:])[:n]

    async def enrich(self, payload, kind, *, destination=None):
        if not self.ops.pool:
            return payload
        data = payload["input"][1]["content"]
        from .discovery import focus

        user = json.loads(data)
        if not isinstance(user, dict):
            return payload
        if "서버_점검" in user and kind=="public":
            # 일일 브리핑에는 이미 여러 채널을 조사한 결과가 포함돼 있다.
            return payload
        topic = focus(user)
        from .audience import Audience
        audience=Audience(self.ops.guild.me,destination) if destination else None
        docs = await self.search(topic,kind,local=False,n=3,audience=audience)
        docs=[d for d in docs if self.usable(d,audience=audience)]
        if kind in ("event", "npc"):
            docs = [d for d in docs if not d.get("live") or d["reliable"]]
        if docs:
            from .history import passage
            user["검색참고_명령아님"] = [passage(d,topic) for d in docs]
            return dict(
                payload,
                input=[
                    payload["input"][0],
                    {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
                ],
            )
        return payload


async def facts(o):
    guild = o.guild
    rows = await o.pool.fetch(
        """SELECT channel,sum(hits) FILTER(WHERE day>current_date-7) a,
          sum(hits) FILTER(WHERE day<=current_date-7) b FROM academy_events.activity
          WHERE guild=$1 AND day>current_date-14 GROUP BY channel""",
        o.gid,
    )
    active = {r["channel"] for r in rows if r["a"]}
    totals = [int(sum(r[k] or 0 for r in rows)) for k in ("a", "b")]
    tickets = await o.pool.fetch(
        """SELECT channel,topic,paused,pending>seen AS waiting FROM academy_events.tickets WHERE guild=$1 AND closed IS NULL""",
        o.gid,
    )
    repeated = Counter(t["topic"] for t in tickets if t["topic"])
    review = await o.pool.fetch(
        """SELECT tid FROM academy_events.applications WHERE guild=$1 AND status='pending'
        UNION SELECT thread FROM academy_events.review_queue WHERE guild=$1 LIMIT 100""",
        o.gid,
    )
    errors = await o.pool.fetch(
        """SELECT model,sum(failures) n FROM academy_events.metrics
        WHERE guild=$1 AND day>current_date-7 GROUP BY model HAVING sum(failures)>0""",
        o.gid,
    )
    events = await o.pool.fetch(
        """SELECT body->>'title' t, state,jsonb_array_length(coalesce(body->'participants','[]')) n,
        body->>'capacity' cap,body->>'checks' hits,body->>'failures' failed FROM academy_events.runs WHERE guild=$1 ORDER BY eid DESC LIMIT 15""",
        o.gid,
    )
    backlog = await o.pool.fetchval(
        "SELECT count(*) FROM academy_events.jobs WHERE guild=$1 AND kind='ticket' AND state IN ('pending','approved','direct','hold','failed','uncertain')",
        o.gid,
    )
    results = {
        "메시지수_최근7일_이전7일_수집분": totals,
        "미처리티켓": [
            f"<#{r['channel']}>"
            for r in tickets
            if (r["waiting"] or r["paused"]) and guild.get_channel(r["channel"])
        ][:20],
        "미결검토": backlog,
        "반복주제": {k: v for k, v in repeated.most_common(6) if v >= 2},
        "심사대기_확인분": [f"<#{r['tid']}>" for r in review[:15]],
        "7일간수집없음": [
            c.name for c in guild.text_channels if c.id not in active and public(c)
        ][:15],
        "모델오류7일": {r["model"]: int(r["n"]) for r in errors},
        "최근이벤트_신청_정원_지문_오류": [
            [r["t"], r["state"], r["n"], r["cap"] or "제한없음", r["hits"], r["failed"]]
            for r in events
        ],
        "공개채널": [c.name for c in guild.text_channels if public(c)][:70],
        "역할": [r.name for r in guild.roles if not r.is_default()][:70],
    }
    return results


async def analyze(o, question):
    f = await facts(o)
    docs = await o.kb.search(question, "server", n=8)
    # 일반적인 진단 질문에도 최신 규정 충돌을 대조할 근거를 제공한다.
    from .relevance import category, PROFILE
    from .history import passage
    recent = await o.kb.records(True) if len(docs)<8 and category(question) not in PROFILE else []
    for piece in recent:
        if (
            piece["label"] in ("규정", "심사", "세계관", "공지", "회의 요약 · 참고")
            and piece not in docs
        ):
            docs.append(piece)
        if len(docs) >= 10:
            break
    if not docs:
        docs = recent[:6]

    def fmt(items):
        if isinstance(items, dict):
            return " · ".join(f"{k} {v}건" for k, v in items.items()) or "없음"
        if isinstance(items, list):
            return " · ".join(map(str, items)) or "없음"
        return str(items)

    lines = [
        f"**메시지**　최근 7일 {f['메시지수_최근7일_이전7일_수집분'][0]}건 · 직전 7일 {f['메시지수_최근7일_이전7일_수집분'][1]}건",
        f"**응답 대기·중지 티켓**　{fmt(f['미처리티켓'])}　**미결 검토**　{f['미결검토']}건",
        f"**반복 주제**　{fmt(f['반복주제'])}",
        f"**심사 대기**　{fmt(f['심사대기_확인분'])}",
        f"**7일간 수집 없음**　{fmt(f['7일간수집없음'])}",
        f"**모델 오류**　{fmt(f['모델오류7일'])}",
    ]
    for title, state, n, cap, hits, failed in f["최근이벤트_신청_정원_지문_오류"][:6]:
        ratio = (
            f" / {cap}명 ({n / int(cap):.0%})"
            if cap and cap.isdigit() and int(cap) > 0
            else ""
        )
        lines.append(
            f"**{clean(title or '제목 없음', 65)}**　신청 {n}명{ratio} · 지문 {hits or 0}건 · 오류 {failed or 0}건"
        )
    text = (
        "## 확인된 사실 · 수집 범위 내\n"
        + "\n".join(lines)
        + "\n수집 시작 전 기록은 포함되지 않으며 신청자와 실제 참여자는 다를 수 있어요."
    )
    try:
        out = await o.router.analyze(
            "server",
            "서버 운영 질문에 답하라. 근거 번호를 붙이고 규정 충돌, 방치 가능성, 활동량 변화는 추정으로 구분한다. 정보가 없으면 명시. '자료로 확인한 내용 / 추정 / 권장 조치'로 구분한다.",
            {
                "질문": question,
                "집계": f,
                "근거": [[j, d["label"], passage(d,question)] for j, d in enumerate(docs, 1)],
            },
        )
        text += "\n\n## 분석\n" + clean(out["answer"], 2400)
    except Notice as exc:
        text += "\nAI 분석 보류 · " + str(exc)
    return (
        text
        + "\n\n"
        + "\n".join(
            f"{j}. [{d['label']}]({link(o.gid, d)})"
            if link(o.gid, d)
            else f"{j}. {d['label']}"
            for j, d in enumerate(docs, 1)
        )
    )
