"""Persistent incremental corpus. Discord I/O only in a slow, single background lane."""
from __future__ import annotations
import asyncio, json, logging, time, re
from datetime import datetime,timedelta,timezone
import discord
from .membership import admit,permitted
from .visibility import sensitive
from .ledger import delay,failure
from .investigate import investigate,metadata
from .thread_search import eligible

LOG=logging.getLogger("academy")
KST=timezone(timedelta(hours=9))
DDL="""
CREATE TABLE IF NOT EXISTS academy_events.search_rooms(
 guild bigint,parent bigint,room bigint,title text,archived bool DEFAULT false,done bool DEFAULT false,
 oldest bigint DEFAULT 0,latest bigint DEFAULT 0,removed bool DEFAULT false,previous text DEFAULT '',
 touched timestamptz DEFAULT now(), PRIMARY KEY(guild,room));
CREATE TABLE IF NOT EXISTS academy_events.search_docs(
 guild bigint,category bigint,parent bigint,room bigint,mid bigint,author bigint,stamp timestamptz,
 edited timestamptz,body text,label text,refs bigint[],norm text,grams text[],meta jsonb,
 PRIMARY KEY(guild,mid));
CREATE INDEX IF NOT EXISTS ac_room_time ON academy_events.search_docs(guild,room,mid);
CREATE INDEX IF NOT EXISTS ac_day ON academy_events.search_docs(guild,stamp);
CREATE INDEX IF NOT EXISTS ac_grams ON academy_events.search_docs USING gin(grams);
CREATE INDEX IF NOT EXISTS ac_refs ON academy_events.search_docs USING gin(refs);
CREATE TABLE IF NOT EXISTS academy_events.search_tasks(
 guild bigint,parent bigint,room bigint,kind text,lo bigint DEFAULT 0,hi bigint DEFAULT 0,cur bigint DEFAULT 0,
 priority int DEFAULT 0,due timestamptz DEFAULT now(),tries int DEFAULT 0,error text DEFAULT '',rev int DEFAULT 0,
 PRIMARY KEY(guild,room,kind,lo,hi));
CREATE TABLE IF NOT EXISTS academy_events.search_removed(guild bigint,mid bigint,PRIMARY KEY(guild,mid));
ALTER TABLE academy_events.search_rooms ENABLE ROW LEVEL SECURITY;
ALTER TABLE academy_events.search_docs ENABLE ROW LEVEL SECURITY;
ALTER TABLE academy_events.search_tasks ENABLE ROW LEVEL SECURITY;
ALTER TABLE academy_events.search_removed ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON academy_events.search_rooms,academy_events.search_tasks,academy_events.search_docs,academy_events.search_removed FROM PUBLIC;
"""
ROOM="""INSERT INTO academy_events.search_rooms AS r(guild,parent,room,title,archived)
 VALUES($1,$2,$3,$4,$5) ON CONFLICT(guild,room) DO UPDATE SET
 previous=CASE WHEN excluded.title<>r.title THEN left(r.title||chr(10)||r.previous,400) ELSE r.previous END,
 title=excluded.title,archived=excluded.archived,removed=false
 WHERE r.title<>excluded.title OR r.archived<>excluded.archived OR r.removed"""
TASK="""INSERT INTO academy_events.search_tasks AS t(guild,parent,room,kind,lo,hi,priority)
 VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT(guild,room,kind,lo,hi) DO UPDATE SET
 priority=excluded.priority WHERE t.priority<excluded.priority"""
PUT="""INSERT INTO academy_events.search_docs AS d(guild,category,parent,room,mid,author,stamp,edited,body,label,refs,norm,grams,meta)
 SELECT $1::bigint,$2,$3,$4,$5::bigint,$6,$7,$8,$9,$10,$11,$12,$13,$14
 WHERE NOT EXISTS (SELECT 1 FROM academy_events.search_removed WHERE guild=$1 AND mid=$5)
 ON CONFLICT(guild,mid) DO UPDATE SET edited=excluded.edited,body=excluded.body,refs=excluded.refs,norm=excluded.norm,
 grams=excluded.grams,meta=excluded.meta,label=excluded.label WHERE coalesce(d.edited,d.stamp)<=coalesce(excluded.edited,excluded.stamp)"""
KEY="guild=$1 AND room=$2 AND kind=$3 AND lo=$4 AND hi=$5 AND rev=$6"
def parent(ch): return ch.parent if isinstance(ch,discord.Thread) else ch

def roomrow(o,ch):
    return (o.gid,parent(ch).id,ch.id,ch.name,bool(getattr(ch,"archived",False)))
def allowed_file(a):
    return a.size<=48000 and a.filename.lower().endswith((".txt",".md",".csv",".log")) and (
        not getattr(a,"content_type",None) or a.content_type.startswith("text/"))
def body_of(m):
    text=[m.content or ""]
    for e in m.embeds:
        text.extend([e.title or "",e.description or "",e.footer.text or ""])
        text.extend(f"{x.name} {x.value}" for x in e.fields)
    return "\n".join(text).strip()

class Index:
    def __init__(self,o):
        self.o=o
        self.ready=False
        self.worker=None
        self.cache={}
        self.traces={}
        self.generation=0
        self.locks=[asyncio.Lock() for _ in range(12)]
        self.last_seed=0
        self.pending={}
        self.blocked=set()
        self.paused=0
        self.http=0
        self.data_lock=asyncio.Lock()
        self.reader=asyncio.Lock()
        self.boosted={}
        self.last_probe=0
        self.rooms={}
        self.health={}
        self.last_ai={}
        self.invalid={}
        self.seeded=False
    @property
    def db(self): return self.o.pool
    def clear(self):
        self.cache.clear()
        self.generation+=1
        # AI cache keys already include the exact material. Evict on deletions and setting changes only.
        if hasattr(self.o,"center") and not self.ready:self.o.center.support.answers.clear()
    async def install(self):
        await self.db.execute(DDL)
        self.ready=True
    def remember(self,uid,docs):
        if len(self.last_ai)>80:self.last_ai.pop(next(iter(self.last_ai)))
        self.last_ai[uid]=[{k:v for k,v in d.items() if k in {"source","thread","mid","title","stamp","label","loaded"}} for d in docs if d.get("indexed")]
    def valid(self,d,audience=None):
        o=self.o
        ch=o.guild.get_channel(d["source"])
        room=d.get("thread") or d["source"]
        live=o.guild.get_thread(room) if d.get("thread") else None
        return (permitted(o,ch,audience,final=True) and d.get("loaded",0)>=self.invalid.get(d["mid"],0) and room not in self.blocked
            and room not in o.kb.forums.removed and d["mid"] not in o.center.deleted and d["mid"] not in self.blocked
            and (not live or admit(o,live)) and str(room) not in o.cfg.get("excluded_posts",[])
            and d.get("label")==o.cfg.get("sources",{}).get(str(ch.id),{}).get("label","일반"))
    async def confirm(self,docs,audience):
        originals={d["mid"]:d for d in docs if d.get("indexed")}
        if not originals:return True
        if not self.ready or not all(self.valid(d,audience) for d in originals.values()):return False
        rows=await self.db.fetch("""SELECT d.mid,coalesce(d.edited,d.stamp) stamp FROM academy_events.search_docs d
           JOIN academy_events.search_rooms r USING(guild,parent,room) WHERE d.guild=$1 AND NOT r.removed AND d.mid=ANY($2::bigint[])""",
           self.o.gid,list(originals))
        return len(rows)==len(originals) and all(datetime.fromisoformat(originals[r["mid"]]["token"])==r["stamp"] for r in rows)
    async def search(self,q,kind,audience,exclude=(),deeper=False):
        async with self.locks[hash(q)%len(self.locks)]:
            return await investigate(self,q,kind,audience,exclude,deeper)
    async def research(self,q,kind,audience,exclude=(),deeper=False):
        """Investigate first. On missing evidence, consume only relevant outstanding work."""
        from .audience import current
        from .relevance import category
        audience=audience or current.get()
        who=getattr(getattr(audience,"member",None),"id",0)
        o=self.o
        async with self.locks[hash(q)%len(self.locks)]:
            async def query():
                return await investigate(self,q,kind,audience,exclude,deeper)
            docs=await query()
            tr=self.traces.get(who,{})
            topic=category(q)
            if (not tr.get("keys") or not tr.get("routes") or not o.cfg.get("index_auto",True)
                    or kind not in ("qa","public","ticket","event","npc","review","meeting","analysis","server")
                    or not topic or topic=="bot"):
                return docs
            strong=[d for d in docs if d.get("primary")]
            desired=set()
            if re.search("결말|끝|결과|엔딩|승패",q):desired.add("결말")
            if re.search("영향|여파|후일담",q):desired.add("영향")
            known={f for d in strong for f in d.get("facts",())}
            if strong and (topic!="event" or (desired<=known and
                 bool(known & {"진행","결말","배경","선택·전환"}))):
                return docs
            if self.reader.locked() or o.action_lock.locked() or self.paused>time.monotonic() or o.bot.traffic.paused():
                return docs
            core=tr["keys"][0]
            key=(topic,core,who)
            now=time.monotonic()
            if self.boosted.get(key,0)>now:return docs
            self.boosted={k:v for k,v in self.boosted.items() if v>now}
            self.boosted[key]=now+75
            async with self.reader:
                calls=self.http
                previous=self.generation
                try:
                    count=await self.focus_pages(q,core,audience,kind)
                except (discord.HTTPException,discord.RateLimited,OSError):
                    count=0
                if count or self.generation!=previous:
                    self.clear()
                    docs=await query()
                trace=self.traces.get(who,{})
                trace.update(api=self.http-calls,recovery=f"관련 작업 {count}건 처리 · 남은 구간은 백그라운드에서 계속")
                return docs

    async def focus_pages(self,q,core,audience,kind):
        from .routing import route
        from .investigate import norm
        o=self.o
        sources={}
        for ch in o.guild.channels:
            if not permitted(o,ch,audience):continue
            label=o.cfg.get("sources",{}).get(str(ch.id),{}).get("label","일반")
            preferred=o.cfg.get("discovery_channels",{}).get(str(ch.id))=="우선"
            r=route(q,ch,label,preferred)
            if r["weight"]<0:continue
            sources[ch.id]=r
        if not sources:return 0
        if not self.seeded or not self.last_seed:await self.seed()
        if self.pending:await self.flush()
        # One deduplicated lane for the server. A diagnostic is always DB-only.
        foreground=kind in ("qa","ticket","public") and time.monotonic()>=self.last_probe
        used=set()
        count=0
        for _ in range(3):
            if self.paused>time.monotonic() or not o.kb.discovery.room() or o.action_lock.locked():break
            tasks=await self.db.fetch("""SELECT t.*,s.oldest,s.title,s.previous
                 FROM academy_events.search_tasks t JOIN academy_events.search_rooms s USING(guild,room)
                 WHERE guild=$1 AND t.parent=ANY($2::bigint[]) AND NOT s.removed AND tries<4 AND due<=now()
                   AND kind IN ('archive','history','delta') AND lo>=0 AND hi=0 ORDER BY due,room""",o.gid,list(sources))
            ranked=[]
            for task in tasks:
                rid,pid=task["room"],task["parent"]
                r=sources[pid]
                if rid in self.blocked or str(rid) in o.cfg.get("excluded_posts",[]):continue
                titled=core in norm(task["title"]+" "+task["previous"])
                if not titled and (rid!=pid or (r["weight"]<5 and not r["preferred"])):continue
                score=200*titled+5*r["weight"]+r["boost"]+10*(task["kind"]=="archive")-45*(pid in used)
                ranked.append((score,task))
            if not ranked:break
            ranked.sort(key=lambda x:x[0],reverse=True)
            # Raise every matching forum, not just the first configured priority.
            promote={t["room"] for _,t in ranked if t["priority"]<2}
            if promote:
                await self.db.execute("""UPDATE academy_events.search_tasks SET priority=2
                    WHERE guild=$1 AND room=ANY($2::bigint[]) AND priority<2 AND tries<4
                    AND kind IN ('history','archive','delta')""",o.gid,list(promote))
            if not foreground:break
            task=ranked[0][1]
            if not permitted(o,o.guild.get_channel(task["parent"]),audience):break
            if task["kind"]!="archive" and not o.kb.discovery.available():break
            self.last_probe=time.monotonic()+20
            used.add(task["parent"])
            await self.consume(task)
            count+=1
        return count

    async def metadata(self,ch):
        if not self.ready or ch.guild.id!=self.o.gid: return
        self.clear()
        self.rooms.pop(ch.id,None)
        self.last_seed=0
        if admit(self.o,ch):
            self.blocked.discard(ch.id)
            await self.db.execute(ROOM,*roomrow(self.o,ch))
        elif isinstance(ch,discord.Thread):
            await self.remove_room(ch.id)
    async def remove_room(self,cid):
        if not self.ready:return
        self.rooms.pop(cid,None)
        self.blocked.add(cid)
        self.clear()
        async with self.db.acquire() as c,c.transaction():
            await c.execute("UPDATE academy_events.search_rooms SET removed=true WHERE guild=$1 AND ($2=parent OR $2=room)",self.o.gid,cid)
            await c.execute("DELETE FROM academy_events.search_tasks WHERE guild=$1 AND ($2=parent OR $2=room)",self.o.gid,cid)
    async def remove(self,mids,edit_room=None):
        if not self.ready:return
        ids=list(mids)
        self.o.router.school.clear()
        self.blocked.update(ids)
        for mid in ids:self.invalid[mid]=time.time()
        for i in ids:self.pending.pop(i,None)
        self.clear()
        async with self.data_lock,self.db.acquire() as c,c.transaction():
            if edit_room:
                pid=await c.fetchval("SELECT parent FROM academy_events.search_rooms WHERE guild=$1 AND room=$2",self.o.gid,edit_room)
                if pid:
                    await c.executemany(TASK,[(self.o.gid,pid,edit_room,"edit",i,0,5) for i in ids])
            else:
                await c.executemany("INSERT INTO academy_events.search_removed VALUES($1,$2) ON CONFLICT DO NOTHING",[(self.o.gid,i) for i in ids])
            await c.execute("DELETE FROM academy_events.search_docs WHERE guild=$1 AND mid=ANY($2::bigint[])",self.o.gid,ids)
    def observe(self,m):
        if not self.ready or not self.o.cfg.get("index_auto",True) or not admit(self.o,m.channel): return
        self.pending[m.id]=m
        if len(self.pending)>2000:
            self.pending.pop(next(iter(self.pending)))
            self.last_seed=0
    async def store(self,c,ch,batch,*,edited=False,file=None,manual=False):
        o=self.o
        base=parent(ch)
        if not admit(o,ch): return
        label=o.cfg.get("sources",{}).get(str(base.id),{}).get("label","일반")
        rows=[]
        files=[]
        hidden=[]
        for m in batch:
            if m.id in o.center.deleted or (m.id in self.blocked and not edited) or m.channel.id!=ch.id: continue
            text=body_of(m).replace("\x00","")
            attachments=[a for a in m.attachments if allowed_file(a)]
            if attachments and file is None:
                files.append((o.gid,base.id,ch.id,"file",m.id,0,3 if manual else 0))
            if file:text+="\n"+"\n".join(file)
            from .forums import PRIVATE_LINE
            from .discovery import FORBID
            from .investigate import LINK,references
            original=text
            text=LINK.sub(" 원문참조 ",text)
            text=re.sub(r"<(?:@!?\d+|@&\d+|#\d+)>"," ",text)
            text="\n".join(t for t in text.splitlines() if not (sensitive(t) or PRIVATE_LINE.search(t) or FORBID.search(t)))
            if not text.strip() or re.search(r"^\s*\[(폐기|구버전|비공개)\]",text):
                if m.edited_at or file is not None: hidden.append((o.gid,m.id,m.edited_at or m.created_at))
                continue
            norm,grams,meta,refs=metadata(text,m,o.gid)
            refs=list(set(refs)|set(references(original,o.gid)))
            meta.update(acl=base.id,bot=bool(m.author.bot),proxy=bool(m.webhook_id))
            rows.append((o.gid,base.category_id,base.id,ch.id,m.id,m.author.id,m.created_at,m.edited_at,text,label,refs,norm,grams,json.dumps(meta,ensure_ascii=False)))
        if not admit(o,ch): return
        await c.execute(ROOM,*roomrow(o,ch))
        if hidden:
            await c.executemany("DELETE FROM academy_events.search_docs WHERE guild=$1 AND mid=$2 AND coalesce(edited,stamp)<=$3",hidden)
        if rows: await c.executemany(PUT,rows)
        await c.execute("UPDATE academy_events.search_rooms SET touched=now() WHERE guild=$1 AND room=$2",o.gid,ch.id)
        if files: await c.executemany(TASK,files)
    async def flush(self):
        if not self.pending:return
        groups={}
        for mid,m in list(self.pending.items())[:300]:
            groups.setdefault(m.channel,[]).append(m)
        async with self.data_lock,self.db.acquire() as c,c.transaction():
            for ch,batch in groups.items(): await self.store(c,ch,batch)
        for batch in groups.values():
            for m in batch:self.pending.pop(m.id,None)
        self.clear()
    async def seed(self,only=None,mode="자동",lo=0,hi=0):
        o=self.o
        manual=mode!="자동"
        channels=[c for c in o.guild.channels if admit(o,c) and (not only or c.id==only or any(t.id==only for t in getattr(c,"threads",[])))]
        ids=[c.id for c in channels]
        if only and not ids:
            pid=await self.db.fetchval("SELECT parent FROM academy_events.search_rooms WHERE guild=$1 AND room=$2",o.gid,only)
            if pid and admit(o,o.guild.get_channel(pid)): ids=[pid]
        if not ids:
            if not manual:self.last_seed=time.monotonic()
            return 0
        objects=[*channels,*[t for t in o.guild.threads if t.parent_id in ids and admit(o,t)]]
        archive=o.kb.archive
        await archive.load(ids)
        async with self.db.acquire() as c,c.transaction():
            await c.executemany(ROOM,[roomrow(o,ch) for ch in objects])
            if archive.ready:
                await c.execute("""INSERT INTO academy_events.search_rooms(guild,parent,room,title,archived)
                 SELECT guild,parent,thread,title,true FROM academy_events.archive_titles
                 WHERE guild=$1 AND parent=ANY($2::bigint[]) ON CONFLICT DO NOTHING""",o.gid,ids)
            exists=await c.fetch("SELECT * FROM academy_events.search_rooms WHERE guild=$1 AND parent=ANY($2::bigint[]) AND NOT removed",o.gid,ids)
            if manual:
                revoked=await c.fetch("""SELECT room FROM academy_events.search_tasks WHERE guild=$1 AND parent=ANY($2::bigint[])
                   AND ($3::bigint=0 OR parent=$3 OR room=$3) AND tries>=4 AND error NOT LIKE '%429%'""",o.gid,ids,only or 0)
                for rr in revoked:
                    self.blocked.discard(rr["room"])
                    self.rooms.pop(rr["room"],None)
                await c.execute("""UPDATE academy_events.search_tasks SET error='',tries=0,due=now(),rev=rev+1,priority=6
                 WHERE guild=$1 AND parent=ANY($2::bigint[]) AND ($3::bigint=0 OR parent=$3 OR room=$3) AND error<>'' AND (tries>=4 OR due<=now()) AND NOT (error LIKE '%429%' AND due>now())""",o.gid,ids,only or 0)
            tasks=[]
            live={ch.id:ch for ch in objects}
            for r in exists:
                pid,rid=r["parent"],r["room"]
                if only and only not in (rid,pid):continue
                if rid in self.blocked or str(rid) in o.cfg.get("excluded_posts",[]): continue
                priority=3 if manual else int(o.cfg.get("discovery_channels",{}).get(str(pid))=="우선")
                def add(k,a=0,b=0):tasks.append((o.gid,pid,rid,k,a,b,priority))
                obj=live.get(rid)
                if rid==pid and obj and hasattr(obj,"archived_threads") and not archive.done(pid):
                    add("archive",lo,hi)
                if isinstance(obj,discord.ForumChannel):continue
                if lo or hi:
                    add("range",lo,hi)
                    continue
                elif mode=="보완": add("repair")
                if mode!="신규" and not r["done"]:add("history")
                if (r["latest"] or r["done"]) and (manual or obj and (getattr(obj,"last_message_id",0) or 0)>r["latest"]):
                    add("delta",r["latest"])
            if tasks: await c.executemany(TASK,tasks)
        if not manual:
            self.last_seed=time.monotonic()
            self.seeded=True
        return len(tasks)
    async def page(self,r):
        o=self.o
        pid,rid,k=r["parent"],r["room"],r["kind"]
        key=(o.gid,rid,k,r["lo"],r["hi"],r["rev"])
        ch=o.guild.get_channel_or_thread(rid)
        base=o.guild.get_channel(pid)
        if not admit(o,base) or str(rid) in o.cfg.get("excluded_posts",[]): 
            await self.db.execute("DELETE FROM academy_events.search_tasks WHERE "+KEY,*key)
            return
        if k=="archive":
            a=o.kb.archive
            await a.load([pid])
            if not a.done(pid):
                if not o.kb.discovery.room(): return
                self.http+=1
                batch=await a.page(base,strict=True)
                if batch:
                    batch=[t for t in batch if admit(o,t)]
                    await self.db.executemany(ROOM,[roomrow(o,t) for t in batch])
                    for thread in batch:
                        if len(self.rooms)>=100:self.rooms.pop(next(iter(self.rooms)))
                        self.rooms[thread.id]=thread
                    self.clear()
                    window=bool(r["lo"] or r["hi"])
                    todo=await self.db.fetch("SELECT room FROM academy_events.search_rooms WHERE guild=$1 AND room=ANY($2::bigint[]) AND ($3::bool OR NOT done) AND NOT removed",o.gid,[t.id for t in batch],window)
                    await self.db.executemany(TASK,[(o.gid,pid,x["room"],"range" if window else "history",r["lo"],r["hi"],r["priority"]) for x in todo])
            if a.done(pid):
                await self.db.execute("DELETE FROM academy_events.search_tasks WHERE "+KEY,*key)
            else:
                await self.db.execute("UPDATE academy_events.search_tasks SET due=now(),tries=0,error='' WHERE "+KEY,*key)
            return
        if not ch:
            ch=self.rooms.get(rid)
            if not ch:
                self.http+=1
                ch=await o.guild.fetch_channel(rid)
                if len(self.rooms)>=100:self.rooms.pop(next(iter(self.rooms)))
                self.rooms[rid]=ch
        if not admit(o,ch) or parent(ch).id!=pid:
            await self.remove_room(rid)
            return
        single=k in ("edit","file")
        low=r["lo"]
        if k=="history" and o.cfg.get("index_days"):
            low=discord.utils.time_snowflake(discord.utils.utcnow()-timedelta(days=o.cfg["index_days"]))
        cursor=r["cur"] or r["hi"]
        if not cursor and k=="history":cursor=r["oldest"]
        self.http+=1
        if single:
            batch=[await ch.fetch_message(low)]
            done=True
        else:
            seq=ch.history(limit=100,before=discord.Object(id=cursor) if cursor else None,oldest_first=False)
            raw=[m async for m in seq]
            batch=[m for m in raw if m.id>low]
            done=len(raw)<100 or len(batch)<len(raw)
            if raw and cursor and min(m.id for m in raw)>=cursor: raise ValueError("cursor")
        first=min((m.id for m in batch),default=cursor)
        high=max((m.id for m in batch),default=0)
        if k=="file":
            # Network I/O precedes the database transaction and its locks.
            decoded=[]
            for a in [x for x in batch[0].attachments if allowed_file(x)][:3]:
                self.http+=1
                raw=await a.read()
                try:decoded.append(raw.decode("utf-8-sig").replace("\x00",""))
                except UnicodeError: continue
        async with self.data_lock,self.db.acquire() as c,c.transaction():
            current=await c.fetchval("SELECT 1 FROM academy_events.search_tasks WHERE "+KEY+" FOR UPDATE",*key)
            if not current:return
            await self.store(c,ch,batch,edited=k=="edit",file=decoded if k=="file" else None,manual=r["priority"]>=3)
            if k=="history":
                await c.execute("""UPDATE academy_events.search_rooms SET oldest=$3,latest=greatest(latest,$4),done=$5,touched=now()
                    WHERE guild=$1 AND room=$2""",o.gid,rid,first,high,done)
            if k=="delta":
                await c.execute("UPDATE academy_events.search_rooms SET latest=greatest(latest,$3),touched=now() WHERE guild=$1 AND room=$2",o.gid,rid,high)
            if k in ("range","file","edit","repair"):
                await c.execute("UPDATE academy_events.search_rooms SET touched=now() WHERE guild=$1 AND room=$2",o.gid,rid)
            if k=="repair" and not low and not r["hi"]:
                await c.execute("""DELETE FROM academy_events.search_docs WHERE guild=$1 AND room=$2
                  AND mid>=$3 AND ($4::bigint=0 OR mid<$4) AND NOT(mid=ANY($5::bigint[])) AND stamp<now()-interval '1 minute'""",
                  o.gid,rid,0 if done else first,cursor,[m.id for m in batch])
            if done:await c.execute("DELETE FROM academy_events.search_tasks WHERE "+KEY,*key)
            else:await c.execute("UPDATE academy_events.search_tasks SET cur=$7,due=now(),error='',tries=0,priority=CASE WHEN priority>=3 THEN 3 ELSE 0 END,rev=rev+1 WHERE "+KEY,*key,first)
        if k=="edit": self.blocked.discard(low)
        self.clear()
    async def step(self,only_edits=False,manual_only=False):
        if self.paused>time.monotonic() or self.o.bot.traffic.paused():return
        if self.o.action_lock.locked():return
        r=await self.db.fetchrow("""SELECT t.*,s.oldest FROM academy_events.search_tasks t JOIN academy_events.search_rooms s USING(guild,room)
          WHERE guild=$1 AND due<=now() AND tries<4 AND (NOT s.removed OR t.priority=6) AND (NOT $2::boolean OR kind='edit') AND (NOT $3::boolean OR t.priority>=3) ORDER BY t.priority DESC,due,room LIMIT 1""",self.o.gid,only_edits,manual_only)
        if not r or self.reader.locked():return
        async with self.reader:
            await self.consume(r)
    async def consume(self,r):
        try:
            await self.page(r)
        except Exception as exc:
            message,transient=failure(exc)
            status=getattr(exc,"status",0)
            retry=delay(exc)*2**r["tries"]
            if status==429 or isinstance(exc,discord.RateLimited):
                self.paused=time.monotonic()+retry
                await self.db.execute("UPDATE academy_events.search_tasks SET due=greatest(due,now()+$2::double precision*interval '1 second') WHERE guild=$1",self.o.gid,retry)
            if status==404 and r["kind"] in ("edit","file"):
                await self.remove([r["lo"]])
            elif status in (403,404) and r["kind"] not in ("file","archive"):
                self.blocked.add(r["room"])
                await self.db.execute("UPDATE academy_events.search_rooms SET removed=true WHERE guild=$1 AND room=$2",self.o.gid,r["room"])
            LOG.warning("색인 보류 · %s · %s · %s",r["room"],r["kind"],message)
            await self.db.execute("""UPDATE academy_events.search_tasks SET due=now()+$7::double precision*interval '1 second',
                error=$8,tries=tries+$9,rev=rev+1 WHERE """+KEY,self.o.gid,r["room"],r["kind"],r["lo"],r["hi"],r["rev"],retry,message,1 if transient else 4)
    def tick(self):
        if self.ready and (not self.worker or self.worker.done()):
            self.worker=asyncio.create_task(self.work())
    async def work(self):
        while not self.o.bot.is_closed() and self.o.bot.is_ready():
            try:
                await self.flush()
                auto=self.o.cfg.get("index_auto",True)
                if auto and (not self.last_seed or time.monotonic()-self.last_seed>900):await self.seed()
                if auto or self.o.cfg.get("index_manual"): await self.step(manual_only=not auto)
                elif await self.db.fetchval("SELECT 1 FROM academy_events.search_tasks WHERE guild=$1 AND kind='edit' LIMIT 1",self.o.gid):
                    await self.step(only_edits=True)
            except Exception: LOG.exception("색인 작업 보류")
            await asyncio.sleep(max(4,self.o.cfg.get("index_seconds",12)))
