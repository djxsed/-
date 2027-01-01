"""채널별 원문을 봇에서 선별·요약한다. 글 단위로 근거와 열람 범위를 유지한다."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from collections import OrderedDict,Counter
from dataclasses import dataclass
import discord
from .audience import readable
from .discovery import FORBID, SENSITIVE
from .forums import SPECIAL, PRIVATE_LINE
from .relevance import (compact, specific, match_score, channel_weight, DETAIL, NARRATIVE,
                        content_only, unusable, NOTICE)
from .visibility import sensitive
from .thread_search import eligible, extract
from roleplay.rates import MODELS

LOG=logging.getLogger("academy")
FIELD=re.compile("성격|과거사|과거|소속|기원|관계|동기|기술|능력|약점|제약|결말|이후|영향|조건|방법|정정|변경|한계")
CLOSED={"사례","회의","제외"}
GENERIC=re.compile("이벤트|공지|포스트|신청서|역극|문의|관리자|공식|설명|서버|정보|스레드|설정|답변|유저|질문|종족|관련|대한|캐릭터|누구|안내|해당|알려줘")


@dataclass(frozen=True)
class Page:
    expires:float
    rows:list
    cursor:int
    full:bool


class Reader:
    def __init__(self,kb):
        self.kb=kb
        self.pages=OrderedDict()
        self.lock=asyncio.Lock()
        self.generation=0
        self.stats="아직 묶음 검색 기록이 없어요."

    def drop(self,cid=None):
        self.generation+=1
        if cid is None:
            self.pages.clear()
        else:
            for key in list(self.pages):
                if cid in key[:2]:
                    self.pages.pop(key,None)

    async def page(self,parent,room,cfg,before):
        kb=self.kb
        o=kb.ops
        is_thread=room.id!=parent.id
        label=cfg["label"]
        key=(parent.id,room.id,label,before,getattr(room,"last_message_id",None) if not before else None)
        async with self.lock:
            p=self.pages.get(key)
            if p and p.expires>time.monotonic():
                self.pages.move_to_end(key)
                return p
            if not kb.discovery.available():
                return None
            version=self.generation
            items=[]
            try:
                seq=room.history(limit=100,before=discord.Object(id=before) if before else None)
                if not hasattr(seq,"__aiter__"):
                    return None
                batch=[m async for m in seq]
                mids=[m.id for m in batch if not before or m.id<before]
                if not before and is_thread:
                    root=getattr(room,"starter_message",None)
                    if root and getattr(root,"id",None)==room.id and not any(m.id==room.id for m in batch):
                        batch=[root,*batch]
                for m in batch:
                    if (m.id in o.center.deleted or m.webhook_id or m.channel.id!=room.id
                            or kb.discovery.changed.get(m.id,0)>time.monotonic() or (before and m.id>=before)):
                        continue
                    own=m.author.bot and m.author.id==o.bot.user.id and label in {"이벤트","유저이벤트","공지"}
                    if is_thread:
                        value=extract(m,label,parent.id,room.name,"",own_post=own and m.id==room.id)
                    elif label in {"규정","심사","FAQ","서버정보","공지"} and not own:
                        # 일반 발언이 공식 규정으로 둔갑하지 않게 한다. 회원 REST 조회는 생략한다.
                        member=o.guild.get_member(m.author.id)
                        if (not member or not parent.permissions_for(member).manage_messages or m.author.bot
                                or m.content.lstrip().startswith(("[폐기]","[구버전]","//","!","/"))):
                            continue
                        from .knowledge import sanitized
                        value=sanitized(m.content or "",4000)
                    else:
                        value=extract(m,label,parent.id,"","",own_post=own)
                    if not value or sensitive(value) or FORBID.search(value) or value.lstrip().startswith(("[폐기]","[구버전]")):
                        continue
                    if label in {"캐릭터","집단","신청서"} or parent.id in SPECIAL:
                        value="\n".join(line for line in value.splitlines() if not PRIVATE_LINE.search(line))
                    if value:
                        items.append((m.id,m.author.id,value))
            except (discord.HTTPException,discord.RateLimited,discord.InvalidData,OSError) as exc:
                kb.history.failed(exc)
                return None
            if version!=self.generation:
                return None
            result=Page(time.monotonic()+90,items,min(mids,default=0),len(mids)>=100)
            self.pages[key]=result
            while len(self.pages)>36:
                self.pages.popitem(last=False)
            return result


def focused_text(doc,ev,limit):
    """보낸 발췌문과 실제 원문의 일치를 유지해 인용 검증을 지원한다."""
    text=doc.get("text") or doc["body"]
    if len(text)<=limit:
        return text
    # 긴 소개·댓글에서 이름보다 질문한 세부 조건의 위치를 우선한다.
    ranges=[]
    for f in (*ev.facets, *ev.fields):
        m=f.search(text)
        if m:
            ranges.append(m.start())
    for w in ev.words:
        start=text.casefold().find(w)
        if start>=0:
            ranges.append(start)
    locations=sorted(set([0,*ranges,*range(0,len(text),max(70,limit//2))]))
    def score(i):
        s=text[i:i+limit]
        return (sum(bool(f.search(s)) for f in ev.facets),sum(bool(f.search(s)) for f in ev.fields),
                bool(FIELD.search(s)),match_score(ev.words,s),len(DETAIL.findall(s)),-i)
    i=max((max(0,p-28) for p in locations),key=score)
    if i:
        left=max(text.rfind("\n",max(0,i-45),i),text.rfind(". ",max(0,i-45),i))
        if left>=0:
            i=left+1
    return text[i:i+limit].strip()


class Research:
    def __init__(self,kb,ev,kind,audience,*,deeper=False):
        self.kb,self.ev,self.kind,self.audience=kb,ev,kind,audience
        self.rev=kb.rev
        self.deeper=deeper
        self.read=set()
        self.passes=0
        self.visited=set()
        self.seen_rooms=set()
        self.partial=False
        self.channels={}
        self.first_terms=()
        self.initial=[]
        self.paid=False
        router=kb.ops.router
        feature={"public":"meeting","analysis":"server"}.get(kind,kind)
        if hasattr(router,"default"):
            self.paid=router.default(feature) in MODELS
        # 실제 자료가 적어도 끝까지 확인한다. 숫자는 원문 확인량이며 생성 토큰 수가 아니다.
        self.pages=max(2,min(8,int(kb.ops.cfg.get("research_pages",4))))
        if kind in ("event","npc"):
            self.pages=min(2,self.pages)

    def pools(self):
        kb,ev=self.kb,self.ev
        o=kb.ops
        for ch,cfg in kb.history.channels(ev,self.kind,self.audience):
            if cfg["scope"]!="public" or cfg["label"] in CLOSED or not readable(ch,self.audience):
                continue
            self.channels[ch.id]=(ch,cfg)
        # 일반 채팅은 공식 근거와 분리한다. 별도 등록되지 않은 채널은 공개 탐색 허용 범위만 본다.
        texts=getattr(o.guild,"text_channels",())
        for ch in texts if isinstance(texts,(list,tuple)) else ():
            if (ch.id in self.channels or str(ch.id) in o.cfg.get("sources",{})
                    or not kb.discovery.allowed(ch) or not kb.allowed(ch,"public")
                    or not readable(ch,self.audience)):
                continue
            self.channels[ch.id]=(ch,dict(label="유저소통",scope="public",unlisted=True))
        rooms={}
        for parent,cfg in self.channels.values():
            label=cfg["label"]
            ev.channel_names[parent.id]=parent.name
            weight=channel_weight(ev.q,label,parent.name)
            tier=o.cfg.get("discovery_channels",{}).get(str(parent.id))=="우선"
            def rank(room):
                post=room.id!=parent.id
                title=specific(ev.words,room.name)
                score=match_score(ev.words,room.name)
                noise=ev.category=="event" and NOTICE.search(room.name)
                return (not noise,bool(weight>=5 or title),title,weight,score,tier,post,
                        not cfg.get("unlisted"),getattr(room,"last_message_id",None) or 0)
            if isinstance(parent,discord.TextChannel):
                rooms[parent.id]=(rank(parent),parent,parent,cfg)
            if label in {"규정","심사","FAQ"}:
                continue
            for t in getattr(parent,"threads",()):
                if eligible(kb,parent,t) and (weight or tier or match_score(ev.words,t.name)):
                    rooms[t.id]=(rank(t),parent,t,cfg)
        return sorted(rooms.values(),key=lambda x:x[0],reverse=True)

    def synopsis(self):
        """첫 검색에서 어떤 쟁점이 아직 비었는지와 다음 포스트를 찾을 고유명사를 계산한다."""
        ev=self.ev
        sample=ev.result(max(40,len(ev.rows)))
        # 1차 요약은 문장 단위의 발췌식 요약이다. 본문이 아닌 제목·목록만 남았을 때는 탐색을 계속한다.
        self.initial=[]
        facts=set()
        concepts=Counter()
        size=0
        mentions=set()
        for doc in sample:
            text=doc.get("text") or content_only(doc["body"])
            if not specific(ev.words,doc["body"]) or unusable(ev.q,text):
                continue
            if ev.category=="event" and NOTICE.search(text) and not NARRATIVE.search(text):
                continue
            piece=focused_text(doc,ev,270)
            if not piece or unusable(ev.q,piece):
                continue
            if len(self.initial)<32:
                self.initial.append(piece)
            size+=len(compact(piece))
            facts.update(f for f in ev.fields if f.search(piece))
            mentions.add(doc.get("mid"))
            for word in set(re.findall(r"[가-힣a-zA-Z0-9]{3,14}",text)):
                if word not in ev.words and not GENERIC.search(word) and not word.endswith(("니다","해요","했다","였다","어요","해줘")):
                    concepts[word]+=1
        self.first_terms=tuple(k for k,n in concepts.most_common(8) if n>=2)[:4]
        if self.deeper or not ev.enough() or not mentions or not self.initial:
            return False
        if any(not any(f.search(piece) for piece in self.initial) for f in ev.facets):
            return False
        return bool((ev.facets and size>=45) or (len(facts)>=3 and size>=110)
                    or (size>=280 and len(mentions)>=3) or size>=580)

    async def run(self):
        kb,ev=self.kb,self.ev
        if (kb.ops.cfg.get("discovery_mode")=="끔" or not kb.ops.guild or SENSITIVE.search(ev.q)
                or sensitive(ev.q) or FORBID.search(ev.q) or not ev.words):
            return False
        rooms=self.pools()
        before={}
        for step in range(2):
            if not rooms or kb.rev!=self.rev:
                break
            self.passes=step+1
            if step:
                rooms.sort(key=lambda x:(x[0][1],x[0][2],any(w in x[2].name for w in self.first_terms),
                          x[2].id not in self.seen_rooms,x[0]),reverse=True)
            # 채널 하나의 긴 잡담이 전체 예산을 차지하지 않도록 한 바퀴씩 읽는다.
            done=0
            used=Counter()
            while rooms and done<self.pages:
                # 1차·2차에서 적합한 채널의 두 번째 페이지를 잡담방에 양보하지 않는다.
                if done==1 and len(rooms)>1:
                    rooms.sort(key=lambda x:(x[0][1],x[0][2],not used[x[2].id],x[0]),reverse=True)
                rank,parent,room,cfg=rooms.pop(0)
                if (used[room.id] and (used[room.id]>=2 or not rank[1])
                        and any(not used[row[2].id] for row in rooms)):
                    rooms.append((rank,parent,room,cfg))
                    continue
                if kb.rev!=self.rev:
                    self.partial=True
                    return False
                used[room.id]+=1
                self.seen_rooms.add(room.id)
                page=await kb.reader.page(parent,room,cfg,before.get(room.id,0))
                done+=1
                if not page:
                    self.partial=True
                    continue
                if not readable(parent,self.audience) or kb.rev!=self.rev or not kb.allowed(parent,"public"):
                    continue
                post=room.id!=parent.id
                if post and not eligible(kb,parent,room):
                    continue
                matched=post and specific(ev.words,room.name)
                if post and not page.full and not before.get(room.id) and any(m==room.id for m,_,_ in page.rows):
                    ev.thread_hits.add(room.id)
                for mid,uid,body in page.rows:
                    if mid in self.read or mid in ev.excluded or mid in kb.ops.center.deleted:
                        continue
                    self.read.add(mid)
                    if unusable(ev.q,body):
                        continue
                    exact=match_score(ev.words,body)
                    if not exact and not (matched and (DETAIL.search(body) or any(f.search(body) for f in ev.facets))):
                        continue
                    d=dict(source=parent.id,mid=mid,label=cfg["label"],scope="public",author_id=uid,
                           historical=True,member_note=True,unlisted=bool(cfg.get("unlisted")),body=body)
                    if post:
                        d.update(thread=room.id,forum=isinstance(parent,discord.ForumChannel),title=room.name,
                                 text=body,priority=parent.id in SPECIAL,version=kb.history.thread_versions.get(room.id,0),
                                 body=f"[포스트 참고 · 승인 근거 아님] {room.name}\n{body}")
                    if d.get("unlisted") and not post:
                        d["open_chat"]=True
                    ev.add(d,older=True)
                await asyncio.sleep(0)
                if page.full and page.cursor and page.cursor!=before.get(room.id):
                    before[room.id]=page.cursor
                    rooms.append((rank,parent,room,cfg))
                else:
                    self.visited.add(room.id)
            if self.synopsis():
                return True
        return False

    def digest(self,limit):
        """원문 수와 모델에 보낼 분량을 분리하고 같은 문장·같은 화자의 반복을 후순위로 보낸다."""
        ev=self.ev
        if self.rev!=self.kb.rev:
            return []
        rows=ev.result(max(1,len(ev.rows)))
        if not rows:
            self.log([],[])
            return []
        # 인용을 검증하려면 각 조각이 어느 한 원문의 일부여야 한다.
        budget=3400 if self.paid else 6100
        if self.kind in ("npc","event"):
            budget=min(2600,budget)
        cap=(18 if self.paid else 32) if limit>=3 else limit
        chosen=[]
        rest=[]
        authors=Counter()
        subjects=Counter()
        seen=set()
        details=set(ev.facets or ev.fields)
        for doc in rows:
            text=doc.get("text") or content_only(doc["body"])
            local=compact(text)
            if not local or local in seen:
                continue
            seen.add(local)
            uid=doc.get("author_id")
            topic=doc.get("thread") or doc["source"]
            cover={f for f in details if f.search(text)}
            if cover or (not uid or authors[uid]<3) and subjects[topic]<5:
                chosen.append(doc)
                details-=cover
            else:
                rest.append(doc)
            authors[uid]+=1
            subjects[topic]+=1
        result=[]
        remaining=budget
        final=chosen+rest
        for doc in final:
            if len(result)>=cap or remaining<68:
                break
            if doc.get("live") and not doc.get("reliable") and self.kind in ("ticket","qa","npc","event"):
                continue
            title=doc.get("title","")[:80]
            if len(final)<=4:
                span=min(1300,remaining//max(1,min(3,len(final)-len(result))))
            else:
                span=min(remaining,580 if len(result)<3 else 310 if len(result)<8 else 185)
            from .history import passage
            text=passage(doc,ev.q)[:span] if span>=1100 else focused_text(doc,ev,span)
            if title and not specific(ev.words,text):
                text=f"{title}\n{text}"
            if not specific(ev.words,text) and specific(ev.words,doc["body"]):
                # 근거 검색에서 이름이 잘릴 때 원문에서 해당 구절을 보존한다.
                label=next((l for l in doc["body"].splitlines() if specific(ev.words,l)), "")
                if label:
                    text=label[:100]+" … "+text
            if doc.get("member_note") or doc.get("priority"):
                text="[회원 자료 · 승인 근거 아님] "+text
            if doc.get("label"):
                text=f"[{doc['label']}] "+text
            text=text[:remaining]
            result.append(dict(doc,excerpt=text))
            remaining-=len(text)
        if result:
            # 질문 유형과 확인한 세부 항목별로 근거 번호를 묶는다. 숫자는 인용 ID와 동일하다.
            index={}
            for i,doc in enumerate(result,1):
                text=doc["excerpt"]
                for field in set(FIELD.findall(text)):
                    index.setdefault(field,[]).append(i)
            result[0]["outline"]={key:idx[:4] for key,idx in sorted(index.items())[:12]}
        self.log(rows,result)
        return result

    def log(self,rows,result):
        info=f"최근 원문 {len(self.read)}건 · 관련 자료 {len(rows)}건 · 요약 근거 {len(result)}건 · {self.passes}차 탐색"
        if getattr(self.ev,"archive_match",False) or getattr(self.ev,"archive_pages",0):
            info=f"보관 목록 {getattr(self.ev,'archive_count',0)}건 · 원문 확인 {len(self.ev.thread_hits)}개 포스트 · 관련 자료 {len(rows)}건 · 요약 근거 {len(result)}건" if not self.passes else info+f" · 보관 목록 {getattr(self.ev,'archive_count',0)}건"
        if self.partial or self.ev.partial:
            info+=" · 추가 탐색 여지 있음"
        self.kb.reader.stats=info
        if result:
            result[0]["research"]=info
        LOG.info("자료 탐색 · %s",info)
