"""Bounded evidence packing over a streaming search of the entire admitted corpus."""
from __future__ import annotations
from collections import Counter,defaultdict
from datetime import date,datetime,timedelta,timezone
from difflib import SequenceMatcher
import asyncio,re,time,json,unicodedata,heapq
from .membership import permitted
from .routing import route, evidence, diversify, PLOT, RECRUIT
from .relevance import focus_words,category,FIELDS,NOTICE
from .visibility import sensitive
from .audience import current
KST=timezone(timedelta(hours=9))
DATE=re.compile(r"(?<!\d)((?:19|20)\d\d)\s*[년./-]\s*(\d{1,2})\s*[월./-]\s*(\d{1,2})(?!\d)\s*일?")
LINK=re.compile(r"https?://(?:\w+\.)?discord(?:app)?\.com/channels/(\d+)/(\d+)(?:/(\d+))?")
DERIV=re.compile(r"레트로|외전|재진행|리메이크|리부트|재현|패러디|스핀오프|회상|후속(?:작|편)|비정사|유저\s*이벤트|retro|remake|spin.off|sequel|(?:시즌|파트)\s*[2-9]",re.I)
UNOFF=re.compile(r"비공식|유저\s*(?:이벤트|설정|사례|소통)|자작|팬\s*설정|비정사")
OFFICIAL={"규정","심사","서버정보","FAQ","공지","세계관","이벤트"}
STAGES={k:re.compile(v) for k,v in {
 "배경":"발단|계기|배경|시작|서막|프롤로그|실종|사건의 원인",
 "인물":"등장|인물|주인공|학생회|교장|대장|지휘|선생|동료|이름[:：]",
 "진행":"진행|전개|작전|진입|전투|추적|공격|방어|조사|교전|격돌|대결|돌입|돌파|침입|싸움|타격",
 "선택·전환":"선택|배신|결단|반전|전환|포기|결심|도주|후퇴|폭로",
 "피해·보상":"사망|부상|전사했|희생|보상|획득|실종|구조",
 "결말":"결말|결과|엔딩|에필로그|종결|막을 내|패배|승리|전멸|최후|패했|끝났다|실패했|종료했|무너졌다",
 "영향":"여파|이후|후일담|영향|변화|후속|그 뒤|그 결과|계기가 되"}.items()}
ENT=re.compile(r"([가-힣a-zA-Z]{2,16}(?:학교|연합|협회|장관|교수|선생|대장|병원|교장|위원회|사건|작전|전투|전쟁|제국|도시|구역|동아리|광장|길드))")
NAMED=re.compile(r"(?:등장인물|이름|캐릭터|주인공|지휘관|소속|별칭|종족|약칭|일명|장소|사건명|영문)\s*[:：=]\s*([가-힣A-Za-z0-9_ -]{2,35})")
PAIR=re.compile(r"([가-힣a-zA-Z][가-힣a-zA-Z0-9 ·-]{1,32})\s*[(（]([가-힣A-Za-z][가-힣A-Za-z0-9 ·-]{1,31})[)）]")
PARTICIPANT=re.compile(r"^(?:참가|신청|참여|불참|탑승|저요|출석|가능|ㅇ|ㅋ|확인|손|줄|예약|합류|ㅊ|네|넵|좋아요|오오).{0,16}$")
STOP=re.compile(r"^(?:당시|이후|내용|진행|결과|진행내용|공식|원본|때의|무슨|설명|현재|과거|지금|최신|정리|최초|뭐야|알려|당시의|기록|후속|했어|최근|처음|변경|예전|지난|결말|어땠어|대한|얘기|당시엔|원래|년도|그때|작년|이전|오늘|지금의|처음에|알려줄래|[0-9]+년)$")
def norm(s):
    s=unicodedata.normalize("NFKC",s).casefold()
    s=re.sub("[^가-힣a-z0-9]","",s)
    # Permit Korean consonant strength variants without changing text used in the answer.
    return unicodedata.normalize("NFC",unicodedata.normalize("NFD",s).translate(str.maketrans("ᄊᄁᄄᄈᄍ","ᄉᄀᄃᄇᄌ")))
def grams(s):
    return set(s[i:i+2] for i in range(len(s)-1))
def dates(s):
    for m in DATE.finditer(s):
        try: d=date(*map(int,m.groups()))
        except ValueError:continue
        prefix=s[max(0,m.start()-30):m.start()]
        tags=re.findall(r"세계관|작중|극중|설정상|인게임|실제|디스코드|현실|진행일|개최일|원본",prefix)
        world=d>datetime.now(KST).date() or d.year<2015 or tags and tags[-1] in ("세계관","작중","극중","설정상","인게임")
        yield d.isoformat(),"설정" if world else "현실 후보"
def references(text,gid):
    for g,room,mid in LINK.findall(text):
        raw=mid or room
        if g==str(gid) and 0<len(raw)<=19 and 0<int(raw)<2**63:
            yield int(raw)

def metadata(text,m,gid):
    refs=list(references(text,gid))
    reply=getattr(getattr(m,"reference",None),"message_id",None)
    if reply:refs.append(reply)
    text=LINK.sub(" ",text)
    val=norm(text)
    terms=list(dict.fromkeys(re.findall("[가-힣A-Za-z0-9]{2,30}",text)))
    names=list(dict.fromkeys(x.strip() for x in NAMED.findall(text)))
    places=list(dict.fromkeys(ENT.findall(text)))
    meta=dict(words=terms[:64],people=names,events=places,dates=list(dates(text)),reply=reply,
              stages=[k for k,v in STAGES.items() if v.search(text)],url=m.jump_url)
    return val,list(grams(val)),meta,list(dict.fromkeys(refs))

def keywords(q,cfg):
    terms=[w for w in focus_words(q) if not STOP.fullmatch(w)]
    if not terms and not sensitive(q): terms=re.findall(r"[가-힣A-Za-z]{2,22}",q)[:4]
    words=list(dict.fromkeys(norm(x) for x in terms if len(norm(x))>=2))[:8]
    # Series names often appear on individual episodes without the word "series".
    if category(q)=="event" and len(words)>1:
        focus=[w for w in words if w not in {"시리즈","본편","회차","시즌","스토리","진행","에피소드","공식","어떤","당시","뭐하는","관련","작품"}]
        if focus: words=focus
    phrase="".join(words)
    keys=[phrase] if 2<=len(phrase)<=50 else []
    original=norm(q)
    for a,b in cfg.get("aliases",{}).items():
        if norm(a) in words+[phrase] or norm(b) in words+[phrase] or any(len(x)>=3 and x in original for x in (norm(a),norm(b))):
            keys.extend([norm(a),norm(b)])
    return list(dict.fromkeys(keys+[w for w in words if len(w)>1]))

def same(x,y):
    if min(len(x),len(y))<4 or abs(len(x)-len(y))>2:return False
    return SequenceMatcher(None,x,y,autojunk=False).ratio()>=.78

def extract(body,keys,stages,limit):
    if len(body)<=limit:return body
    spans=[]
    for rx in [STAGES[k] for k in stages if k in STAGES]+[re.compile(re.escape(k),re.I) for k in keys]:
        if m:=rx.search(body):spans.append(m.start())
    if not spans:spans=[0,len(body)-100]
    size=max(100,limit//min(3,len(spans))-5)
    ranges=[]
    for i in spans:
        start=max(0,min(len(body)-size,i-size//3))
        if not any(a<=i<b for a,b in ranges):ranges.append((start,start+size))
        if len(ranges)>=3:break
    return " … ".join(body[a:b] for a,b in sorted(ranges))[:limit]

def pack(items,kind,requested,keys,trace):
    ranked=sorted(diversify(items,trace.get("topic")),key=lambda x:x["score"],reverse=True)
    unique={}
    for d in ranked:
        fingerprint=(d["room"],d["norm"])
        unique.setdefault(fingerprint,d)
    ranked=list(unique.values())
    picked=[]
    used=Counter()
    authors=Counter()
    parents=Counter()
    contents=set()
    have=set()
    for _ in range(13 if kind in ("qa","ticket","public") else 8):
        def utility(x):
            gain=len((set(x["facts"])&requested)-have) if x["primary"] else 0
            return (x["score"]+gain*32-min(64,used[x["room"]]*14)-min(16,authors[x["author"]]*5)
                    -min(42,parents[x["parent"]]*12)+int(not parents[x["parent"]] and x["preferred"])*22)
        best=max((x for x in ranked if x["norm"] not in contents and
                 (not x["derived"] or not any(y["primary"] for y in picked) or used[x["room"]]<1)),key=utility,default=None)
        if best is None:break
        picked.append(best)
        used[best["room"]]+=1
        parents[best["parent"]]+=1
        authors[best["author"]]+=1
        contents.add(best["norm"])
        if best["primary"]:have.update(best["facts"])
    docs=[]
    budget=7600 if kind in ("qa","ticket","public") else 4200
    for i,x in enumerate(picked):
        size=min(1050,max(240,(budget//max(1,len(picked)-i))-100))
        title=x["title"][:72]
        stamp=x["stamp"].astimezone(KST).date().isoformat()
        what=f"{x['channel']} / {title}" if x["room"]!=x["parent"] else title
        hdr=f"[{x['trust']} · {x['relation']} · {what} · 실제 게시 {stamp} · {','.join(x['facts'])}]"
        body=extract(x["body"],keys,x["facts"],size)
        excerpt=f"{hdr}\n{body}"
        budget-=len(excerpt)
        doc=dict(indexed=True,loaded=time.time(),source=x["parent"],thread=x["room"] if x["room"]!=x["parent"] else 0,
                 mid=x["mid"],body=excerpt,excerpt=excerpt,label=x["label"],scope="public",stamp=stamp,title=what,
                 rank=x["score"],relation=x["relation"],primary=x["primary"],facts=x["facts"],token=x["token"])
        docs.append(doc)
    if not docs:trace["missing"]=sorted(requested)
    if docs:
        trace["missing"]=sorted(requested-have)
        docs[0]["outline"]={"원자료 후보":[i for i,x in enumerate(docs,1) if x["primary"]],
            "항목":{k:[i for i,x in enumerate(docs,1) if k in x["facts"] and x["primary"]] for k in sorted(requested)},
            "미확인":trace["missing"],"날짜 단서":trace["dates"][:12],
            "판정":"설정 날짜와 실제 게시일을 분리. 파생·모집·회원 자료는 보조 단서. 원문 근거만 종합하고 미확인은 부정하지 말 것."}
    return docs

async def investigate(index,q,kind,audience,exclude,deeper):
    o=index.o
    audience=audience or current.get()
    who=getattr(getattr(audience,"member",None),"id",0)
    cfg=o.cfg
    keys=keywords(q,cfg)
    result=[]
    trace=dict(keys=keys.copy(),expanded=[],dates=[],count=0,channels=[],excluded=Counter(),posts=[],selected=[],cache=False,api=0,missing=[],rounds=0)
    index.traces[who]=trace
    if not keys or sensitive(q):
        trace["end"]="안전한 검색어 없음"
        return []
    allowed={}
    for ch in o.guild.channels:
        if permitted(o,ch,audience):
            allowed[ch.id]=ch
        else:trace["excluded"]["보호·권한·제외 또는 비채팅"]+=1
    trace["channels"]=[c.name for c in allowed.values()]
    if not allowed:
        trace["end"]="열람 가능한 범위 없음"
        return []
    cachekey=(q,kind,who,tuple(allowed),tuple(sorted(exclude)),deeper,getattr(getattr(audience,"channel",None),"id",0),o.kb.rev)
    cached=index.cache.get(cachekey)
    if cached and cached[0]>time.monotonic() and all(index.valid(d,audience) for d in cached[1]):
        index.traces[who]=dict(cached[2],cache=True,api=0,recovery="")
        return cached[1]
    generation=index.generation
    blocked=set(exclude)|o.center.deleted|index.blocked
    rooms=await index.db.fetch("SELECT room,parent,title,previous,archived FROM academy_events.search_rooms WHERE guild=$1 AND parent=ANY($2::bigint[]) AND NOT removed",o.gid,list(allowed))
    expanded=set()
    branch=bool(DERIV.search(q))
    historic=bool(re.search("당시|과거|예전|원본|초기|최초|옛날|작년|지난|처음|이전",q))
    latest=not historic and bool(re.search("현재|지금|최근|최신|규[정칙]|요즘|변경",q))
    topic=category(q)
    trace["topic"]=topic
    routes={cid:route(q,ch,cfg.get("sources",{}).get(str(cid),{}).get("label","일반"),
                       cfg.get("discovery_channels",{}).get(str(cid))=="우선") for cid,ch in allowed.items()}
    trace["routes"]=[(v["name"],v["weight"],v["preferred"]) for v in sorted(routes.values(),key=lambda r:(r["weight"],r["preferred"]),reverse=True)]
    event=topic=="event" or (topic not in ("schedule","rule","bot","server") and bool(re.search("이벤트|스토리|결말|진행|사건|전투|엔딩|전쟁|역극",q)))
    requested={"배경","인물","진행","선택·전환","결말","영향"} if event else set()
    if re.search("사망|부상|보상",q):requested.add("피해·보상")
    if event and re.search("공식|정사",q):requested.add("공식성")
    other=[re.compile(p) for p in FIELDS.get(topic,())] if not event else []
    required=[p for p in other if p.search(q)] or other
    requested.update(p.pattern.split("|")[0] for p in required)
    capacity=max(32,min(1600,int(cfg.get("index_candidates",240))))
    bins=defaultdict(list)
    seen=set()
    base=keys[0]
    refs=set(references(q,o.gid))
    real={d for d,k in dates(q) if k=="현실 후보"}
    leads=set()
    discovered=set()
    priorities=cfg.get("discovery_channels",{})
    states={}
    possible=defaultdict(set)
    direct_rooms=set()
    covered=set()
    original_keys=set(keys)
    trace["dropped"]=[]
    tick=0
    seen_terms=set()
    async def search(c,turn,terms,linked,days,targets):
        nonlocal tick
        probes=set().union(*(grams(x) for x in terms)) if terms else set()
        if not probes and not linked and not days and not targets:return
        query="""SELECT parent,room,mid,author,stamp,edited,body,norm,meta,refs FROM academy_events.search_docs
        WHERE guild=$1 AND parent=ANY($2::bigint[]) AND
        (grams && $3::text[] OR mid=ANY($4::bigint[]) OR refs && $4::bigint[]
          OR stamp <@ ANY($5::tstzrange[]) OR room=ANY($6::bigint[]))"""
        import asyncpg
        windows=[]
        for day in days:
            start=datetime.fromisoformat(day).replace(tzinfo=KST)
            pad=timedelta(days=(1,3,8,20,45)[min(4,max(0,turn-1))])
            windows.append(asyncpg.Range(start-pad,start+timedelta(days=1)+pad))
        async for r in c.cursor(query,o.gid,list(allowed),list(probes),list(linked),windows,list(targets),prefetch=150):
            tick+=1
            if tick%150==0:await asyncio.sleep(0)
            mid=r["mid"]
            rid,pid=r["room"],r["parent"]
            if (mid in seen or mid in blocked or rid in blocked or rid not in states):continue
            title,match,derived,official,label,name,reg=states[rid]
            value=r["norm"]
            primary_hit=base in value or match>=3 or rid in discovered or any(z in value for z in expanded)
            direct=mid in linked or bool(linked.intersection(r["refs"]))
            adj=bool(windows and any((not w.lower or w.lower<=r["stamp"]<w.upper) for w in windows))
            hits=sum(x in value for x in keys[1:])
            contextual=sum(x in value for x in leads)
            if adj and event and rid!=pid and not derived and not NOTICE.search(title) and (
                label=="이벤트" or re.search("공식|이벤트|스토리|진행",name+title)):
                if rid not in possible[pid]:
                    possible[pid].add(rid)
            if not (primary_hit or direct or match>=2 or (len(keys)>1 and hits>=min(2,len(keys)-1))
                    or (adj and (hits or contextual or (event and label in {"이벤트","역극"} and match)))
                    or contextual>=2 or rid in targets):
                if not (len(base)>=4 and any(same(base,norm(t)) for t in re.findall(r"[가-힣A-Za-z]{4,30}",r["body"])[:20] if abs(len(t)-len(base))<=1)):
                    continue
            seen.add(mid)
            trace["count"]+=1
            if trace["count"]%240==0:await asyncio.sleep(0)
            body=r["body"]
            if (not value or value==norm(q) or PARTICIPANT.match(body.strip()) or
                (len(body)<95 and re.search(r"(알려줘|뭐야|궁금|인가요|뭔가요|무엇인가|뭔지|\?)\s*[?.!]*$",body))):
                trace["excluded"]["참가·중복 질문·단문"]+=1
                continue
            meta=json.loads(r["meta"])
            if event and (pid==getattr(o.bot.service.cfg,"qa",None) or re.search("질의응답|질문방|봇.?명령",name)
                    or (meta.get("bot") and re.search(r"질문.{0,400}답변|[-#] 참고 · |원자료 미확인|확인하지 못했어요",body,re.S))):
                trace["excluded"]["질문방·생성 답변 재인용"]+=1
                continue
            derived=derived or (not branch and bool(DERIV.search(body[:100])) and match<3)
            off=official and not (UNOFF.search(body[:100]) or derived)
            announcement=bool(NOTICE.search(title+" "+body[:100])) and not (match and "진행" in title)
            facts=meta["stages"] if event else [p.pattern.split("|")[0] for p in required if p.search(body)]
            if event and off and not announcement and (label=="이벤트" or re.search("공식|정사",name+title)):
                facts=list(facts)+["공식성"]
            story=event and (bool(facts) or bool(re.search("지문|스토리|진행|본편|전투",title)))
            if announcement and not story and event: facts=[]
            primary=not derived and (not announcement or not event or "진행" in title) and (
                primary_hit or direct or match>=2 or contextual>=2 or adj and (hits+contextual>=1))
            if not off and label in {"유저사례","유저소통","유저이벤트"} and not branch: primary=False
            # An actual player-authored event can have its own original episodes.
            # Do not upgrade an alternate edition or treat it as an official event.
            member_event=(topic=="event" and (label=="유저이벤트" or re.search(r"(?:회원|유저)\s*이벤트",name))
                          and match>=2 and rid!=pid and not re.search(r"공식|정사|원본",q)
                          and not DERIV.search(re.sub(r"(?:회원|유저)\s*이벤트","",title+" "+body[:100]))
                          and not RECRUIT.search(title+" "+body[:240]) and PLOT.search(body))
            if member_event:
                primary,derived,off,announcement=True,False,False,False
                facts=[x for x in facts if x!="공식성"]
            if kind=="review" and label not in {"규정","심사","FAQ","세계관","신청서","캐릭터","집단","종족"}:continue
            if kind=="moderation" and label not in {"규정","FAQ"}:continue
            score=match*15+min(18,hits*6)+42*int(primary_hit)+min(18,contextual*8)+direct*18+adj*21
            bump,primary,facts,story,note=evidence(routes[pid],title=title,body=body,match=match,
                    topic=topic,primary=primary,derived=derived,story=story,announcement=announcement,
                    facts=facts,linked=direct,reg=reg)
            if note and not primary:trace["excluded"][note]+=1
            score+=bump+int(off)*(32 if primary or not event else 0)
            score+=int(story)*18+min(36,len(facts)*10)+min(12,len(body)//20)
            score-=int(derived)*100+int(announcement and event and topic!="schedule")*39+bool(UNOFF.search(label+title))*20
            if mid==rid and match>=2:score+=10
            if direct and rid!=pid and not derived:direct_rooms.add(rid)
            if label=="규정" and re.search("규[정칙]|제재|금지|허용",q):score+=85
            if label in {"캐릭터","신청서","집단","종족"} and topic in {"character","group","species"}:score+=30
            if event and label=="이벤트":score+=20
            if latest or historic and not event:
                years=(datetime.now(KST)-r["stamp"]).days/365
                score+=round(min(35,years*18))*(1 if historic else -1)
            if event and mid==rid and announcement:score-=15
            if len(value)<6:score-=42
            relation="날짜만 일치·동일 사건 미확인" if not primary and not derived and match==1 and not contextual else "파생 자료" if derived else "모집·공지" if announcement else "진행 기록" if story else "관련 기록"
            relation=note or ("회원 이벤트 원문" if member_event else relation)
            item=dict(member_event=bool(member_event),preferred=routes[pid]["preferred"],parent=pid,room=rid,mid=mid,title=title,channel=name,body=body,norm=value,
                      stamp=r["stamp"],author=r["author"],token=(r["edited"] or r["stamp"]).isoformat(),
                      label=label,score=score,primary=primary,derived=derived,facts=facts,relation=relation,
                      trust=("운영 분류 " if off else "참고 ")+label)
            def add(group,limit):
                h=bins[group]
                if len(h)<limit:heapq.heappush(h,(score,mid,item))
                elif score>h[0][0]:heapq.heapreplace(h,(score,mid,item))
            add("all",capacity)
            if primary:
                add(("parent",pid),5)
                for fact in facts:add("fact:"+fact,6)
                # Independent time slices stop a busy opening from crowding out later scenes.
                add(("day",r["stamp"].date(),pid),2)
                add(("post",rid),3)
            if primary_hit or direct or (turn==0 and hits) or (adj and contextual and event and (story or off)):
                if rid!=pid and not derived and not announcement:discovered.add(rid)
                if len(refs)<160:
                    refs.update(r["refs"])
                    if mid==rid or r["refs"]:refs.add(mid)
                if len(real)<14:
                    for d,k in meta["dates"]:
                        tag=f"{d} {k}"
                        if tag not in trace["dates"]:trace["dates"].append(tag)
                        if k=="현실 후보":real.add(d)
                if len(leads)<36:
                    leads.update(norm(x) for x in meta["events"]+meta["people"] if 2<=len(x)<=32)
                    for a,b in PAIR.findall(title+" "+body[:500]):
                        if base in norm(a):expanded.add(norm(b))
                        if base in norm(b):expanded.add(norm(a))
    async with index.db.acquire() as c,c.transaction(isolation="repeatable_read",readonly=True):
        for turn in range(max(2,min(6,int(cfg.get("index_hops",3))+int(deeper)))):
            trace["rounds"]=turn+1
            candidates_by_date=set().union(*possible.values()) if possible else set()
            targets=set(discovered)|direct_rooms
            if turn and candidates_by_date and not targets and len(candidates_by_date)<=4:
                targets.update(candidates_by_date)
                trace["date_posts"]=len(candidates_by_date)
            for r in rooms:
                rid,pid=r["room"],r["parent"]
                if str(rid) in cfg.get("excluded_posts",[]) or rid in o.kb.forums.removed:continue
                channel=allowed[pid]
                src=cfg.get("sources",{}).get(str(pid),{})
                label=src.get("label","일반")
                title=r["title"]
                text=norm(title+" "+r["previous"])
                hit=4 if norm(title)==base else 3 if base in text else 2 if (
                    any(x in text for x in expanded) or same(norm(title),base) or
                    (len(keys)>1 and sum(x in text for x in keys[1:])>=min(2,len(keys)-1))) else 0
                if not hit and turn and any(x in text for x in leads):hit=1
                if hit>=2 or (turn and hit and real) or rid in refs:targets.add(rid)
                if rid in direct_rooms:hit=max(hit,2)
                if rid in candidates_by_date and rid in targets and rid not in discovered and hit==0:hit=1
                derived=not branch and bool(DERIV.search(title+" "+label+" "+channel.name))
                off=label in OFFICIAL and not UNOFF.search(title+channel.name)
                if label=="세계관" and re.search("회원|유저|자작",channel.name):off=False
                states[rid]=(title,hit,derived,off,label,channel.name,bool(src))
                if hit and len(trace["posts"])<18 and title not in trace["posts"]:trace["posts"].append(title)
                if hit>=2:
                    for a,b in PAIR.findall(title):
                        if base in norm(a):expanded.add(norm(b))
                        if base in norm(b):expanded.add(norm(a))
            if turn:
                for x in sorted(expanded):
                    if x and x not in keys:keys.append(x)
            terms=set(keys)|leads
            new=(terms-seen_terms)
            links=set(refs)-{x for x in refs if ("ref",x) in seen_terms}
            todo=targets-{x for x in targets if ("room",x) in seen_terms}
            if turn and not (new or links or todo or real):break
            seen_terms.update(terms)
            seen_terms.update(("ref",x) for x in links)
            seen_terms.update(("room",x) for x in todo)
            await search(c,turn,new,links,sorted(real),todo)
            facts={k[5:] for k in bins if isinstance(k,str) and k.startswith("fact:")}
            if turn and requested and requested<=facts and not (expanded-set(keys) or leads-seen_terms or discovered-targets):break
    # The same source may be selected for several phases. Keep the richest exact excerpt.
    candidates={mid:x for bag in bins.values() for _,mid,x in bag}
    trace["expanded"]=sorted((expanded|leads)-set(trace["keys"]))[:40]+[f"참조 {x}" for x in sorted(refs)[:10]]
    trace["excluded"]["파생·모집은 보조"]=sum(x["derived"] or x["relation"]=="모집·공지" for x in candidates.values())
    choices=sorted(candidates.values(),key=lambda x:x["score"],reverse=True)
    shortlist=choices[:capacity]
    # Retain the best excerpts of distinct days and posts even if a single
    # prolific thread already occupies all globally ranked candidates.
    for unit in ("day","post","parent"):
        exemplars=[max(bag,key=lambda row:row[0])[2] for k,bag in bins.items() if isinstance(k,tuple) and k[0]==unit]
        exemplars.sort(key=lambda d:d["score"],reverse=True)
        shortlist.extend(exemplars[:capacity])
    shortlist.extend(x for k,bag in bins.items() if isinstance(k,str) and k.startswith("fact:") for _,_,x in bag)
    for k,bag in bins.items():
        if isinstance(k,tuple) and k[0]=="parent" and routes[k[1]]["preferred"]:
            shortlist.extend(x for _,_,x in bag)
    result=pack(shortlist,kind,requested,keys,trace)
    result=[d for d in result if index.valid(d,audience)]
    picked_ids={x["mid"] for x in result}
    trace["dropped"]=[(x["title"],x["mid"],x["score"],"파생 자료" if x["derived"] else "중복·관련도·입력 분량") for x in choices if x["mid"] not in picked_ids][:8]
    trace["selected"]=[(d["title"],d["mid"],d["rank"],d["relation"]) for d in result]
    trace["end"]=("항목별 근거 확보" if result and not trace["missing"] else "원문 단서·조사 범위 소진, 일부 항목 미확인" if result else "열람 범위 내 원자료 미발견")
    if not result or trace["missing"] or not any(x["primary"] for x in result):
        gaps=await index.db.fetch("""SELECT error,count(*) n FROM academy_events.search_tasks WHERE guild=$1
                     AND parent=ANY($2::bigint[]) GROUP BY error""",o.gid,list(allowed))
        trace["gaps"]=[(r["error"] or "수집 중",r["n"]) for r in gaps]
        if not rooms:trace["end"]="초기 색인 전"
        elif not any(d["primary"] for d in result):trace["end"]="원자료 미확인 · 보조 단서만 있거나 자료 없음"
        if gaps:trace["end"]+=" · 미수집 구간 있음"
        if result:result[0]["outline"]["수집 상태"]=trace["gaps"][:6]
    if len(index.traces)>90:index.traces.pop(next(iter(index.traces)))
    if generation==index.generation:
        if len(index.cache)>100:index.cache.pop(next(iter(index.cache)))
        index.cache[cachekey]=(time.monotonic()+120,result,trace)
    return result
