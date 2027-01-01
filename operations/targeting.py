"""Resolve the subject of a change, independently of commentary and the new value."""
import asyncio
import re
import time
import unicodedata
import discord
from ai import Notice

def key(s):
    return re.sub("[^가-힣a-z0-9]","",unicodedata.normalize("NFKC",str(s)).casefold())

class NoTarget(Notice):
    """Only a genuine cache miss warrants a refresh. Ties must never trigger a guess."""

# Preserve an entire literal, including periods, punctuation and words like '공지'.
LITERAL=re.compile(r"""['"‘“「\x60][^'"’”」\x60\n]+['"’”」\x60]""")
AMEND=re.compile(r"이름|명칭|방제|채널명|서버명|역할명|토픽|주제|설명|개명|저속\s*모드|슬로우\s*모드")
VERB=re.compile(r"변경|교체|바꾸|바꿔|수정|설정|적용|조정|고쳐|옮기|개명")
def instruction(raw):
    """A verification clause can mention other resources. Never use it as the selector."""
    masked=LITERAL.sub(lambda m:"□"+" "*(len(m[0])-1),raw)
    field=AMEND.search(masked)
    if not field:return raw
    verb=VERB.search(masked,field.end())
    if not verb:return raw
    tail=masked[verb.end():]
    if re.match(r"\s*(?:하지|하지말|말고|하지마|금지|안\s*해)",tail):return raw
    # Only cut at the start of test/observation prose. An additional write
    # remains visible to the multi-action parser or causes an explicit stop.
    boundary=re.match(r"(?:한다|합니다|하고|한\s*(?:뒤|후)|하고서|해|하기|한다음)?\s*[,.。]?\s*",tail)
    later=tail[boundary.end():]
    if (not re.search(r"검증|확인|관찰|측정|정상|테스트|성공|표시되|기대\s*효과|예상\s*효과|점검",later[:72])
            or not (LITERAL.search(raw[:verb.start()]) or re.search("로\\s*$|초\\s*$",masked[:verb.start()]))):
        return raw
    if re.search(r"(?:하지\s*마|변경하지|취소해|하지\s*않|보류해)",later):
        raise Notice("실행과 취소가 함께 적혀 있어 변경을 멈췄어요.")
    if re.search(r"(?:이름|주제|설명|메시지|투표|권한|채널|역할|토론|공지).{0,24}(?:생성|개설|삭제|부여|전송|게시해|바꿔|바꾸|변경해|수정해|변경한다|수정한다|설정한다)",later):
        raise Notice("서로 다른 변경이 한 문장에 있어요. 각 변경을 한 줄씩 나누면 함께 확인할게요.")
    return raw[:verb.end()]

def segment_names(name):
    # Explicit separators for bilingual names and decorative prefixes. Hyphens
    # inside a channel name must not turn '예전-활동방' into a match for '활동방'.
    name=re.sub(r"(?<=[가-힣])[-_ ]+(?=[a-zA-Z])|(?<=[a-zA-Z])[-_ ]+(?=[가-힣])","|",str(name))
    pieces=re.split(r"[|┃│∥┆┊·•/／【】\[\]()（）]+",str(name))
    return {key(x) for x in pieces if len(key(x))>1}

def focus(s):
    # Names such as '이름없는 방' or '주제별 소통' may themselves contain a field name.
    masked=LITERAL.sub(lambda m:"x"*len(m[0]),s)
    fields=list(AMEND.finditer(masked))
    if fields and fields[-1].start():s=s[:fields[-1].start()]
    s=re.sub(r"(?:채널|포럼|스레드|포스트|카테고리|역할)(?:의|을|를)?\s*[:：]?\s*$","",s.strip())
    return s.strip(" \t#:：'‘’“”\"")

def resolve(pool,s,chosen=None,what="채널",lookup=None,old=None):
    ids={x.id:x for x in pool}
    explicit=set(map(int,re.findall(r"<@&(\d+)>" if what=="역할" else r"<#(\d+)>",s)))
    for n in re.findall(r"(?<![0-9@#&])\d{15,21}(?!\d)",s):
        if int(n) in ids or (lookup and lookup(int(n))):explicit.add(int(n))
        elif what=="채널":raise NoTarget("지정된 채널 ID를 이 서버에서 확인할 수 없어요.")
    found=explicit.copy()
    if not found:
        prefix=focus(s)
        needle=key(prefix)
        if needle.endswith("의") and not any(key(c.name)==needle for c in ids.values()):needle=needle[:-1]
        named_change=what=="채널" and bool(AMEND.search(s))
        def find(names):
            hits={i:n for i,n in names if n and (len(n)>=2 or n==needle)
                  and (needle.endswith(n) if named_change else n in needle)}
            return {i for i,n in hits.items() if not any(n!=m and n in m for m in hits.values())}
        exact={i for i,c in ids.items() if key(c.name)==needle and needle}
        if not exact:
            exact={i for i,c in ids.items() if needle in segment_names(c.name)}
        if exact:found=exact
        else:
            found=find((i,key(c.name)) for i,c in ids.items())
            if not found and what=="채널":
                found=find((i,n) for i,c in ids.items() for n in segment_names(c.name))
        if what=="채널" and found:
            # A category cited as context and a thread with the same name do
            # not outrank the channel that the requested operation specifies.
            types=[(r"(?:스레드|포스트)\s*(?:의|을|를)?\s*(?:이름|잠|보관|닫|열)",(discord.Thread,)),
                   (r"카테고리\s*(?:의)?\s*(?:이름|명칭)",(discord.CategoryChannel,)),
                   (r"포럼\s*(?:의)?\s*(?:이름|명칭|에|글)",(discord.ForumChannel,)),
                   (r"채널\s*(?:의)?\s*(?:명|이름|명칭|주제|설명|토픽)",(discord.TextChannel,discord.ForumChannel,discord.VoiceChannel,discord.StageChannel))]
            for pattern,cls in types:
                if re.search(pattern,s):
                    found={i for i in found if isinstance(ids[i],cls)}
                    break
        if len(found)>1:
            scoped={i for i in found if (cat:=key(getattr(getattr(ids[i],"category",None),"name",""))) and cat in needle}
            if scoped:found=scoped
            if chosen and chosen.id in found:found={chosen.id}
        if not found and old and needle and not chosen:
            found={i for i in ids if needle in old.get(i,()) and not isinstance(ids[i],discord.CategoryChannel)}
    if chosen:
        if found and chosen.id not in found:
            raise Notice(f"선택한 {what}과 문장 속 대상이 달라 변경을 멈췄어요.")
        found.add(chosen.id)
        ids[chosen.id]=chosen
    if len(found)>1:
        raise Notice(f"같은 조건의 {what}이 {len(found)}개여서 변경하지 않았어요. 카테고리 이름 하나만 덧붙여 주세요.")
    if found:
        i=next(iter(found))
        obj=ids.get(i) or (lookup(i) if lookup else None)
        if obj and obj.id==i:return obj
    raise NoTarget(f"현재 서버에서 요청한 {what}을 찾지 못했어요.")

async def refresh(o):
    """At most one list refresh per guild/minute, on missing targets only."""
    if not hasattr(o,"_target_lock"):o._target_lock=asyncio.Lock()
    async with o._target_lock:
        now=time.monotonic()
        if getattr(o,"_target_expiry",0)>now:return o._target_pool
        old={}
        if o.index.ready and o.pool:
            rows=await o.pool.fetch("""SELECT room,previous FROM academy_events.search_rooms
                 WHERE guild=$1 AND room=parent AND NOT removed AND previous<>''""",o.gid)
            for r in rows:
                old[r['room']]={key(v) for v in r['previous'].splitlines() if len(key(v))>1}
        fresh=[]
        if not o.bot.traffic.paused() and hasattr(o.guild,"fetch_channels"):
            try:fresh=await o.guild.fetch_channels()
            except (discord.HTTPException,discord.RateLimited,OSError):pass
        o._target_pool=(fresh,old)
        o._target_expiry=now+60
        return o._target_pool
