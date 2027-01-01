"""공개 보관 스레드의 제목과 탐색 위치만 저장한다. 근거는 매번 실제 글을 읽어 검증한다."""
from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
import discord

from .audience import readable
from .forums import SPECIAL
from .relevance import channel_weight, specific, match_score, compact
from .thread_search import eligible, inspect_thread, ERRORS

log=logging.getLogger("academy")
DDL="""
CREATE TABLE IF NOT EXISTS academy_events.archive_titles (
 guild bigint NOT NULL, parent bigint NOT NULL, thread bigint NOT NULL,
 title text NOT NULL, PRIMARY KEY(guild,parent,thread));
CREATE TABLE IF NOT EXISTS academy_events.archive_walk (
 guild bigint NOT NULL, parent bigint NOT NULL, cursor_at timestamptz, complete boolean NOT NULL,
 updated timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(guild,parent));
ALTER TABLE academy_events.archive_titles ENABLE ROW LEVEL SECURITY;
ALTER TABLE academy_events.archive_walk ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON academy_events.archive_titles,academy_events.archive_walk FROM PUBLIC;
"""
BLOCK={"회의","제외","사례","규정","심사","FAQ"}


def unlisted(kb,ch):
    if kb.ops.cfg.get("discovery_mode")=="끔":
        return False
    if kb.discovery.allowed(ch):
        return True
    if not kb.discovery.allowed(ch,base=True,member=True):
        return False
    if (kb.ops.cfg.get("discovery_mode")=="지정" and
            kb.ops.cfg.get("discovery_channels",{}).get(str(ch.id))!="우선"):
        return False
    from .outreach import member_space
    return member_space(kb.ops,ch)


class Archive:
    def __init__(self,kb):
        self.kb=kb
        self.o=kb.ops
        self.ready=False
        self.lock=asyncio.Lock()
        self.worker=None
        self.walk={}
        self.ring=0
        self.names=OrderedDict()

    async def install(self):
        try:
            await self.o.pool.execute(DDL)
            self.ready=True
        except Exception as exc:
            log.warning("보관 포스트 색인 저장 불가 · 실시간 조회 유지 · %s",type(exc).__name__)

    async def forget(self,cid):
        self.walk.pop(cid,None)
        for k in list(self.names):
            if k[0]==cid:
                self.names.pop(k,None)
        if self.ready:
            for table in ("archive_titles","archive_walk"):
                await self.o.pool.execute(f"DELETE FROM academy_events.{table} WHERE guild=$1 AND parent=$2",self.o.gid,cid)

    def sources(self,ev=None,kind="qa",audience=None):
        o=self.o
        if o.cfg.get("discovery_mode")=="끔":
            return
        listed=dict(o.cfg.get("sources",{}))
        for cid,label in SPECIAL.items():
            listed.setdefault(str(cid),dict(label=label,scope="public"))
        extras=[*(getattr(o.guild,"forums",()) or ()),*(getattr(o.guild,"text_channels",()) or ())]
        for ch in extras:
            if str(ch.id) not in listed and unlisted(self.kb,ch):
                listed[str(ch.id)]=dict(label="공개 포스트",scope="public",unlisted=True)
        from .relevance import application_match
        for key,cfg in listed.items():
            cid=int(key)
            if (cfg.get("scope")!="public" or cfg.get("latest") or cfg.get("label") in BLOCK
                    or cid in o.cfg.get("source_removed",[]) or o.cfg.get("discovery_channels",{}).get(key)=="제외"
                    or (ev and cid in SPECIAL and not application_match(ev.category,cid))):
                continue
            ch=o.guild.get_channel(cid)
            if (not self.kb.allowed(ch,"public") or ch.nsfw is True or ch.category_id==1488088248608620616
                    or (ev and not readable(ch,audience)) or not hasattr(ch,"archived_threads")):
                continue
            yield cid,(ch,cfg)

    async def load(self,ids):
        if self.ready and (missing:=[cid for cid in ids if cid not in self.walk]):
            rows=await self.o.pool.fetch("""SELECT * FROM academy_events.archive_walk
                WHERE guild=$1 AND parent=ANY($2::bigint[])""",self.o.gid,missing)
            for r in rows:
                self.walk[r["parent"]]=(r["cursor_at"],r["complete"],r["updated"])
            for cid in missing:
                self.walk.setdefault(cid,(None,False,None))

    def done(self,cid):
        _,end,ts=self.walk.get(cid,(None,False,None))
        return end and ts and datetime.now(timezone.utc)-ts<timedelta(hours=12)

    async def page(self,ch,strict=False):
        async with self.lock:
            cid=ch.id
            if self.done(cid) or not self.kb.discovery.available():
                return []
            cursor=self.walk.get(cid,(None,))[0]
            try:
                rows=[t async for t in ch.archived_threads(limit=100,before=cursor)]
            except ERRORS as exc:
                if strict: raise
                self.kb.history.failed(exc)
                return []
            last=getattr(rows[-1],"archive_timestamp",None) if rows else None
            end=len(rows)<100 or not isinstance(last,datetime) or bool(cursor and last>=cursor)
            # A complete walk already indexed all earlier pages. Stop the next incremental
            # walk at a fully known page, but never truncate an interrupted first walk.
            if self.ready and strict and not end and cursor is None and self.walk.get(cid,(None,False))[1]:
                ids=[t.id for t in rows]
                existing=await self.o.pool.fetchval("""SELECT count(*) FROM academy_events.archive_titles
                  WHERE guild=$1 AND parent=$2 AND thread=ANY($3::bigint[])""",self.o.gid,cid,ids)
                if existing==len(ids):end=True
            good=[t for t in rows if eligible(self.kb,ch,t)]
            if ch.id in self.kb.deleted or ch.id in self.o.cfg.get("source_removed",[]) or (
                    self.o.cfg.get("sources",{}).get(str(ch.id),{}).get("scope")=="admin"):
                return []
            if not self.ready:
                for t in good:
                    self.names[(cid,t.id)]=t.name
                    if len(self.names)>5000:
                        self.names.popitem(last=False)
            if self.ready:
                if good:
                    await self.o.pool.executemany("""INSERT INTO academy_events.archive_titles
                       (guild,parent,thread,title) VALUES($1,$2,$3,$4)
                       ON CONFLICT(guild,parent,thread) DO UPDATE SET title=excluded.title
                       WHERE archive_titles.title<>excluded.title""",
                       [(self.o.gid,cid,t.id,t.name[:120]) for t in good])
                await self.o.pool.execute("""INSERT INTO academy_events.archive_walk
                    (guild,parent,cursor_at,complete) VALUES($1,$2,$3,$4)
                    ON CONFLICT(guild,parent) DO UPDATE SET cursor_at=excluded.cursor_at,
                    complete=excluded.complete, updated=now()""",self.o.gid,cid,None if end else last,end)
            self.walk[cid]=(None if end else last,end,datetime.now(timezone.utc))
            return good

    def tick(self):
        if self.ready and (not self.worker or self.worker.done()) and self.kb.discovery.room():
            self.worker=self.o.center.spawn(self.background())

    async def background(self):
        try:
            src=dict(self.sources())
            await self.load(src)
            ids=sorted(src,key=lambda i:(not isinstance(src[i][0],discord.ForumChannel),i))
            for cid in ids[self.ring:]+ids[:self.ring]:
                if not self.done(cid):
                    self.ring=(ids.index(cid)+1)%len(ids)
                    await self.page(src[cid][0])
                    break
        except Exception as exc:
            log.info("보관 포스트 순환 보류 · %s",type(exc).__name__)

    async def find(self,ev,kind,audience):
        if not ev.words or ev.category in ("rule","bot") or not self.kb.discovery.room():
            return
        if not ev.named and not ev.historical and (len(ev.q)>95 or len(ev.words)>5):
            return
        try:
            await self.lookup(ev,kind,audience)
        except Exception as exc:
            log.warning("보관 글 탐색 보류 · 기존 검색 계속 · %s",type(exc).__name__)

    async def lookup(self,ev,kind,audience):
        src=dict(self.sources(ev,kind,audience))
        if not src:
            return
        h=self.kb.history
        d=self.kb.discovery
        await self.load(src)
        weights={cid:channel_weight(ev.q,cfg["label"],ch.name) for cid,(ch,cfg) in src.items()}
        byid={}
        candidates={}
        def add(cid,tid,name,t=None):
            if tid in self.kb.forums.removed or tid in ev.thread_hits:
                return
            if t:
                byid[tid]=t
            if specific(ev.words,name):
                candidates[tid]=(weights[cid],match_score(ev.words,name),cid)
        for cid,(ch,cfg) in src.items():
            ev.channel_names[cid]=ch.name
            # 진행 중인 글은 기존 Reader의 페이지 캐시와 검색을 이용한다.
            if any(specific(ev.words,t.name) and eligible(self.kb,ch,t) for t in getattr(ch,"threads",())):
                ev.active_match=True
        if not self.ready:
            for (cid,tid),name in self.names.items():
                if cid in src:
                    add(cid,tid,name)
        if self.ready:
            words=[f"%{compact(w)}%" for w in ev.words if compact(w)]
            rows=await self.o.pool.fetch("""SELECT parent,thread,title FROM academy_events.archive_titles
                WHERE guild=$1 AND parent=ANY($2::bigint[]) AND
                regexp_replace(lower(title),'[^가-힣a-z0-9]','','g') LIKE ANY($3::text[])""",
                self.o.gid,list(src),words)
            for row in rows:
                add(row["parent"],row["thread"],row["title"])
        async def read():
            for tid,(_,_,cid) in sorted(candidates.items(),key=lambda x:x[1],reverse=True):
                ch,cfg=src[cid]
                t=byid.get(tid) or self.o.guild.get_thread(tid)
                if not t:
                    if not d.available():
                        break
                    try:
                        t=await self.o.guild.fetch_channel(tid)
                    except discord.NotFound:
                        await self.o.pool.execute("""DELETE FROM academy_events.archive_titles
                           WHERE guild=$1 AND parent=$2 AND thread=$3""",self.o.gid,cid,tid)
                        continue
                    except ERRORS as exc:
                        h.failed(exc)
                        continue
                if not isinstance(t,discord.Thread) or not eligible(self.kb,ch,t) or not specific(ev.words,t.name):
                    continue
                ev.archive_match=True
                await inspect_thread(h,ev,ch,cfg,t)
                if ev.enough() and any(doc.get("thread")==tid for _,doc in ev.rows):
                    return True
            candidates.clear()
            return False
        if await read():
            return
        ids=sorted(src,key=lambda i:(weights[i],isinstance(src[i][0],discord.ForumChannel)),reverse=True)
        # 우선 분야에 깊이를 배정하되 같은 분야 포럼도 번갈아 읽는다.
        todo=[i for i in ids if not self.done(i) and (weights[i]>=5 or isinstance(src[i][0],discord.ForumChannel))]
        for _ in range(1 if getattr(ev,"active_match",False) else 10 if any(w>=5 for w in weights.values()) else 4):
            if not todo or not d.room():
                break
            cid=todo.pop(0)
            page=await self.page(src[cid][0])
            ev.archive_pages=getattr(ev,"archive_pages",0)+1
            ev.archive_count=getattr(ev,"archive_count",0)+len(page)
            for t in page:
                add(cid,t.id,t.name,t)
            if await read():
                return
            if page and not self.done(cid):
                pos=next((k for k,i in enumerate(todo) if weights[i]+3<weights[cid]),len(todo))
                todo.insert(pos,cid)
        # 제목에 없는 단어도 보관 댓글에서 찾는다. 페이지 위치를 질문별로 순환한다.
        if any(not self.done(cid) for cid in todo):
            ev.partial=True
        if self.ready and not getattr(ev,"active_match",False) and d.room() and d.unavailable<=time.monotonic():
            key=("archive-body",tuple(src),tuple(ev.words))
            offset=h.positions.get(key,0)
            block=await self.o.pool.fetch("""SELECT parent,thread FROM academy_events.archive_titles
                WHERE guild=$1 AND parent=ANY($2::bigint[]) ORDER BY array_position($2::bigint[],parent),thread DESC
                OFFSET $3 LIMIT 288""",self.o.gid,ids,offset)
            start=len(block)
            for j in range(0,len(block),72):
                if not d.available():
                    start=j
                    break
                group={r["thread"]:r["parent"] for r in block[j:j+72]}
                try:
                    result=await d.page(" ".join(ev.words)[:64],list(group),None)
                except ERRORS as exc:
                    if getattr(exc,"status",0) in (400,403,404,405):
                        d.unavailable=time.monotonic()+300
                    h.failed(exc)
                    break
                if not isinstance(result,dict) or "retry_after" in result or result.get("code")==110000:
                    d.pause=time.monotonic()+max(1,float(result.get("retry_after",2) if isinstance(result,dict) else 2))
                    break
                for row in result.get("messages") or []:
                    for item in row if isinstance(row,list) else [row]:
                        if not isinstance(item,dict) or not specific(ev.words,item.get("content") or ""):
                            continue
                        tid=int(item.get("channel_id") or 0)
                        if tid not in group or not item.get("id"):
                            continue
                        t=byid.get(tid) or self.o.guild.get_thread(tid)
                        if not t and d.available():
                            try:
                                t=await self.o.guild.fetch_channel(tid)
                            except ERRORS as exc:
                                h.failed(exc)
                                continue
                        ch,cfg=src[group[tid]]
                        if isinstance(t,discord.Thread) and eligible(self.kb,ch,t):
                            await inspect_thread(h,ev,ch,cfg,t,mid=int(item["id"]))
                            if not ev.enough():
                                await inspect_thread(h,ev,ch,cfg,t)
                            if ev.enough():
                                return
            h.remember(key,offset+start if start==288 or start<len(block) else 0)
