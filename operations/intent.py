"""Compile literal management requests before consulting a creative planner."""
from __future__ import annotations
import re
import unicodedata
import discord
from ai import Notice

CHANNEL={"포럼작성","채널이름","채널주제","저속모드","채널이동","쓰기권한","보기권한","포스트잠금","포스트보관","메시지수정","메시지","공지","토론개설","투표"}
NEW={"채널생성","카테고리생성","포럼생성","역할생성"}
ROLE={"역할이름","역할지급","역할회수","쓰기권한","보기권한"}
GUILD={"서버이름","서버설명"}
EVENT={"행사이름","행사설명"}
POST={"포럼작성","메시지","공지","투표","토론개설"}
TOOLS=CHANNEL|NEW|ROLE|GUILD|EVENT|{"자동미니","자동안내"}
QUOTED=re.compile(r"""['"‘“「\x60]([^'"’”」\x60\n]+)['"’”」\x60]""")
LINK=re.compile(r"(?:https?://)?(?:\w+\.)?discord(?:app)?\.com/channels/(\d+)/(\d+)(?:/(\d+))?")
CHANGE=r"수정|변경|바꾸|바꿔|바꾼|바꿈|교체|고쳐|고치|개명|rename|설정|옮기|옮겨|이동"
NOUN=r"채널|게시판|포럼|스레드|카테고리|역할|서버|행사|예약\s*이벤트|포스트|방"
def key(s):
    return re.sub("[^가-힣a-z0-9]","",unicodedata.normalize("NFKC",str(s)).casefold())

def objects(g):
    return {c.id:c for c in [*getattr(g,"channels",()),*getattr(g,"text_channels",()),
                             *getattr(g,"forums",()),*getattr(g,"threads",())]}.values()

def pick(pool,s,chosen=None,what="채널",lookup=None):
    pool=list(pool)
    ids={x.id:x for x in pool}
    refs=re.findall(r"<@&(\d+)>" if what=="역할" else r"<#(\d+)>",s)
    found=set(map(int,refs))
    for n in re.findall(r"(?<![0-9@#&])\d{15,21}(?!\d)",s):
        if int(n) in ids or (lookup and lookup(int(n))):
            found.add(int(n))
        elif what=="채널":
            raise Notice("기재한 ID가 이 서버의 채널로 확인되지 않아요.")
    if not found:
        needle=key(s)
        scored=[]
        for x in pool:
            name=key(x.name)
            if name and (len(name)>1 or needle==name) and name in needle:
                scored.append((len(name),x.id))
        if scored:
            # Ignore shorter nested names only. Two distinct subjects must never
            # silently resolve to whichever happens to have more characters.
            names={i:key(ids[i].name) for _,i in scored}
            found={i for i,n in names.items() if not any(n!=m and n in m for m in names.values())}
            # Identical channel names may be disambiguated by category or explicit selection.
            if len(found)>1:
                sub={i for i in found if key(getattr(getattr(ids[i],"category",None),"name","")) and
                     key(ids[i].category.name) in needle}
                found=sub or found
                if chosen and chosen.id in found:
                    found={chosen.id}
    if chosen:
        if found and chosen.id not in found:
            raise Notice(f"지시문과 선택한 {what}이 달라요. 대상 {what}을 하나로 맞춰 주세요.")
        found.add(chosen.id)
        ids[chosen.id]=chosen
    if len(found)!=1:
        raise Notice(f"대상 {what}을 하나로 특정할 수 없어요. {what} ID 또는 멘션을 지정해 주세요.")
    i=next(iter(found))
    target=ids.get(i) or (lookup(i) if lookup else None)
    if not target or target.id!=i:
        raise Notice(f"현재 서버에서 {what}을 찾지 못했어요.")
    return target

def detect(raw):
    s=QUOTED.sub(" □ ",raw)
    if re.search(r"바꾸지|수정하지|건드리지|금지해줘|변경하지",s):
        raise Notice("부정 지시가 섞여 있어요. 실행할 작업만 적어 주세요.")
    if re.search(r"하지\s*마|하지\s*않|보류해|철회|취소해|하지말",s):
        raise Notice("보류·취소가 포함된 지시는 실행하지 않아요. 적용할 작업만 적어 주세요.")
    if re.search(r"(?:음성|스테이지)\s*(?:채널|방).{0,16}(?:추가|생성|개설|만들)|포럼.{0,24}태그.{0,20}(?:추가|수정|변경)|(?:역할|채널).{0,12}색상.{0,15}(?:바꿔|변경)",s):
        raise Notice("요청한 종류의 생성·태그·색상 변경은 실행할 수 없어요.")
    if re.search(r"(?:관리자|모든)\s*권한|토큰\s*공개|역할.{0,15}삭제|서버.{0,8}삭제|메시지.{0,8}삭제|영구\s*삭제",s):
        raise Notice("지원하지 않는 삭제 또는 권한 변경이에요. 다른 작업으로 대체하지 않았어요.")
    if re.search(r"(?:자동\s*미니|미니\s*이벤트).{0,20}(?:켜|꺼|끄|활성|비활성)",s):
        return "자동미니"
    if re.search(r"(보기|열람|읽기|쓰기|메시지\s*보내기)\s*(?:권한|허용|금지|거부|차단)",s):
        return "쓰기권한" if re.search("쓰기|보내기",s) else "보기권한"
    if re.search(r"(?:포럼|포스트).{0,24}(?:글|게시물|포스트|게시글).{0,30}(?:써|만들|작성|등록|생성|올려|개설)",s) or re.search(r"포스트.{0,12}(?:만들|작성|생성|올려|개설)",s):
        return "포럼작성"
    if re.search(r"(포스트|스레드).{0,20}(잠금|잠가|잠그|보관|닫아|열어|아카이브)",s):
        return "포스트잠금" if re.search("잠금|잠가|잠그",s) else "포스트보관"
    if re.search(r"(메시지|메세지|공지|게시글).{0,18}(?:수정|고쳐|교체|편집)",s) and not re.search(r"(채널|방)\s*(이름|명|주제)",s):
        return "메시지수정"
    if re.search(r"저속|슬로우\s*모드|slowmode",s,re.I): return "저속모드"
    if re.search(r"카테고리",s) and re.search("옮겨|옮기|이동",s): return "채널이동"
    if re.search(r"역할.{0,22}(지급|부여|회수|제거)",s):
        return "역할회수" if re.search("회수|제거",s) else "역할지급"
    what=re.findall(r"(?:예약\s*이벤트|디스코드\s*이벤트|행사|채널|카테고리|포럼|스레드|포스트|역할|서버|게시판)",s)
    noun=what[-1] if what else ""
    if re.search(r"(?:이름|명칭|채널명|역할명|방제|서버명|개명|rename)",s,re.I) and re.search(CHANGE+r"|으로|로\s*해|→|=>",s,re.I):
        if re.search(r"(?:설명|주제).{0,40}(?:"+CHANGE+")",s):
            raise Notice("이름과 설명을 각각 한 줄에 작성해 주세요.")
        return "역할이름" if noun=="역할" else "서버이름" if noun=="서버" else "행사이름" if "이벤트" in noun or noun=="행사" else "채널이름"
    if re.search(r"주제|토픽|채널\s*설명|서버\s*설명|행사\s*설명|예약\s*이벤트\s*설명",s) and re.search(CHANGE+r"|으로|로\s*해",s):
        return "서버설명" if noun=="서버" else "행사설명" if "이벤트" in noun or noun=="행사" else "채널주제"
    if re.search(r"(?:생성|개설|만들|만드|추가해|만든)",s):
        if "투표" in s: return "투표"
        if noun in ("스레드","포스트") or "토론방" in s: return "토론개설"
        if noun in ("채널","게시판","포럼","역할","카테고리"):
            if "포럼" in s: return "포럼생성"
            return noun+"생성" if noun in ("역할","카테고리") else "채널생성"
    if re.search(r"(?:전송|보내|올려|게시해|게시하|공지해)",s) and QUOTED.search(raw):
        return "공지" if "공지" in s else "메시지"
    if re.search(r"(?:<#\d+>|채널|게시판|방을|방의).{0,50}(?:로|으로)\s*(?:바꿔|변경|개명)",s):
        return "채널이름"
    return None

def value_for(raw,op):
    q=list(QUOTED.finditer(raw))
    if op in {"역할지급","역할회수"}: return op=="역할지급",raw
    if op in ("포스트잠금","포스트보관","자동미니"):
        negative=bool(re.search("풀어|해제|열어|비활성|꺼|끄|중지",raw))
        return not negative,raw
    if op in ("쓰기권한","보기권한"):
        words=re.findall("허용|금지|거부|차단|초기화",raw)
        if len(set(words))!=1: raise Notice("권한을 허용·거부·초기화 중에서 지정해 주세요.")
        return {"허용":True,"금지":False,"거부":False,"차단":False,"초기화":None}[words[0]],raw
    if op=="저속모드":
        secs=re.findall(r"(\d+)\s*(초|분|시간)",raw)
        if len(secs)!=1: raise Notice("저속모드의 시간을 숫자와 단위로 입력해 주세요.")
        return int(secs[0][0])*{"초":1,"분":60,"시간":3600}[secs[0][1]],raw
    if op=="포럼작성":
        if len(q)!=2:raise Notice("상위 포럼과 따옴표로 감싼 제목, 본문을 차례로 적어 주세요.")
        return q[0][1],QUOTED.sub(" ",raw)
    if q:
        last=q[-1]
        if len(q)==1 and re.match(r"\s*(?:의\s*)?(?:채널|역할|이름|주제|설명|카테고리)",raw[last.end():]) and op not in NEW:
            pass
        else:
            return last[1],raw[:last.start()]+" "+raw[last.end():]
    m=re.search(r"(?:이름|명칭|채널명|서버명|역할명|방제|주제|토픽|설명)(?:을|를|은|는)?\s*[:：]?\s*(.+?)(?:으?로\s*(?:변경|수정|바꿔|바꾸|해줘|교체|설정)|\s*(?:→|=>))",raw)
    arrow=re.search(r"(?:→|=>)\s*(.+?)\s*$",raw)
    m=arrow or m
    if not m or m[1].strip() in ("", "변경","수정"):
        raise Notice(f"{op}에 적용할 값을 따옴표로 감싸 주세요.")
    return m[1].strip(),raw[:m.start(1)]

def direct(o,request,*,target=None,role=None,member=None,kind=None,explicit=False):
    g=o.guild
    out=[]
    parts=[request] if explicit else [s.strip() for s in re.split(r"(?:\n+|;|(?:하고|한 뒤|한 후|그리고|바꾸고|바꾼 뒤|변경 후)\s+(?=(?:<#|#|[가-힣A-Za-z]+.{0,14}(?:이름|채널|역할|주제|투표|설명|게시))))",request) if s.strip()]
    if QUOTED.search(request) and any(";" in m[1] or "하고 " in m[1] for m in QUOTED.finditer(request)):
        parts=request.splitlines()
    if len(parts)>6: raise Notice("한 번에 여섯 단계까지 검토할 수 있어요.")
    if len(parts)>1 and any(not detect(s) for s in parts):
        # A multi-line creative brief belongs to the general planner only if it contains no commands.
        if not any(detect(s) for s in parts) and not kind: return None
        raise Notice("작업을 구분하지 못했어요. 한 줄에 대상·작업·변경값 하나씩 적어 주세요.")
    for raw in parts:
        found=None if explicit else detect(raw)
        if kind and found and kind!=found:
            raise Notice(f"선택 작업 {kind}과 요청 내용 {found}이 달라요.")
        op=kind or found
        if not op:
            if re.search(r"(?:<#\d+>|채널|역할|포럼|서버|카테고리|스레드|게시판).{0,24}(?:이름|명칭|방제|주제|토픽|아이콘|색상|권한).{0,18}(?:고쳐|바꿔|변경|수정|적용|하고|해줘|으로|변경해|교체|설정|조정|변경해줘)|(?:채널명|역할명|방제|개명|rename)",raw,re.I):
                raise Notice("대상과 동작을 확정하지 못했어요. 이름·주제 등 변경 항목과 적용할 값을 명시해 주세요.")
            if re.search(r"(?:채널|역할|권한|포럼|서버|메시지|카테고리|스레드|행사|이벤트).{0,38}(?:삭제|차단|수정해|폐쇄|제거|이전해|변경해|바꿔|지급해|취소해|복구해)",raw):
                raise Notice("실행할 동작이 불분명하거나 지원되지 않아요. 작업 종류와 대상, 적용할 값을 확인해 주세요.")
            return None
        if op not in TOOLS: return None
        if not explicit and len(QUOTED.findall(raw))>=2 and op!="포럼작성":
            first=QUOTED.search(raw)
            if re.search("주제|이름|명칭|설명|채널명|역할명",raw[:first.start()]):
                raise Notice("적용할 값이 여러 개예요. 대상과 작업을 한 줄에 하나씩 적어 주세요.")
        val,subject=(raw.strip(),"") if explicit else value_for(raw,op)
        if explicit and op=="저속모드" and str(val).isdecimal(): val=int(val)
        if explicit and op in {"쓰기권한","보기권한"}:
            if val not in {"허용","거부","초기화"}: raise Notice("권한은 허용·거부·초기화 중 선택해 주세요.")
            val={"허용":True,"거부":False,"초기화":None}[val]
        if explicit and op in {"역할지급","역할회수"}: val=op=="역할지급"
        if explicit and op=="자동미니":
            if val not in {"켜기","끄기"}: raise Notice("켜기 또는 끄기를 지정해 주세요.")
            val=val=="켜기"
        step=dict(op=op,value=val,target=0)
        if op=="포럼작성":step["content"]=list(QUOTED.finditer(raw))[1][1]
        links=LINK.findall(subject)
        if any(int(server)!=o.gid for server,_,_ in links): raise Notice("다른 서버 링크는 사용할 수 없어요.")
        if op in CHANNEL:
            if op=="메시지수정":
                if len(links)!=1 or not links[0][2]: raise Notice("수정할 봇 메시지의 원본 링크가 필요해요.")
                step["mid"]=int(links[0][2])
            subject=LINK.sub(lambda m:f"<#{m[2]}>",subject)
            subject=re.sub(r"<@!?\d+>|<@&\d+>","",subject)
            ch=pick((x for x in objects(g) if op not in ("쓰기권한","보기권한") or not isinstance(x,discord.CategoryChannel)),subject,target,lookup=g.get_channel_or_thread)
            step.update(target=ch.id,name=ch.name)
            if op=="채널이동":
                cat=pick(g.categories,str(val),what="카테고리",lookup=g.get_channel)
                if not isinstance(cat,discord.CategoryChannel): raise Notice("이동할 카테고리 ID가 필요해요.")
                step.update(value=cat.id,category=cat.name)
        if op in ROLE:
            r=pick(g.roles,re.sub(r"<#\d+>|<@!?\d+>","",subject),role,"역할",g.get_role)
            step.update(role=r.id,role_name=r.name)
            if op in ("역할회수","역할지급"):
                if not member: raise Notice("지급·회수 대상 멤버를 직접 골라 주세요.")
                if any(int(i)!=member.id for i in re.findall(r"<@!?(\d+)>",raw)):
                    raise Notice("선택한 멤버와 요청 대상이 달라요.")
                step["uid"]=member.id
        if op in EVENT:
            event=pick(g.scheduled_events,subject,None,"예약 행사")
            step.update(event=event.id,name=event.name)
        if op in {"채널생성","포럼생성"} and ("카테고리" in subject or re.search(r"<#\d+>",subject)):
            requested=pick(g.categories,subject,None,"카테고리",g.get_channel)
            if not isinstance(requested,discord.CategoryChannel):raise Notice("상위 카테고리가 필요해요.")
            if target and requested.id not in (target.id,getattr(target,"category_id",None)):raise Notice("카테고리 지정이 서로 달라요.")
            step.update(parent=requested.id,category=requested.name)
        if op in NEW and target:
            if op=="역할생성" or op=="카테고리생성": raise Notice("이 작업에는 대상 채널이 필요 없어요.")
            cat=target if isinstance(target,discord.CategoryChannel) else target.category
            if not cat: raise Notice("새 채널을 둘 카테고리를 확인해 주세요.")
            step.update(parent=cat.id,category=cat.name)
        out.append(step)
    return out or None
