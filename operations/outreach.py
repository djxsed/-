"""대상 채널과 공개 문구의 경계. 운영 지시나 검토 메모는 유저 채널에 보내지 않는다."""
from __future__ import annotations
import re
import discord
from ai import obj
from roleplay.event_ai import STR
from .knowledge import public
from .trends import tokens
from .visibility import sensitive
from .daily import now

INTERNAL=re.compile(
    r"(?:^|\n)\s*[*#\-\d. ]*(?:실행\s*(?:미리보기|계획|안|단계)|조치\s*계획|내부\s*(?:메모|지시)|"
    r"목표|후속\s*조치|제안\s*이유|다음\s*단계|검토\s*결과|value|review|trigger|op|goal)\s*[:：·]|"
    r"(?:안내|게시|등록|공유|홍보|작성|전송|발송|확인|유도|진행|설치|수정|검토|모니터링|배치|생성|개설|도입|조정|공고|기획|공지|활성화|제공|측정|관찰|모집|변경)"
    r"(?:한다|할 예정(?:이다|입니다)?|하도록 한다|하기로 한다|할 것|하기|해 둔다|함)(?=[.!。\s]|$)|"
    r"(?:운영 활동방|지정 채널|해당 채널|공지 채널|채팅방)에.{0,42}(?:올린다|올리기|남긴다|알린다|안내|게시|전송)|"
    r"(?:관리자|운영진|봇)이 .{0,30}(?:해야 한다|하도록 한다)|(?:프롬프트|관리자 전용|개발 제안|실행 미리보기|자동 변경 없음)",re.I)
CONFUSED=re.compile(r"(?:[?？!ㅋㅎ. ]*[?？][?？!ㅋㅎ. ]*|(?:이게 |무슨 |뭔 )?(?:뭐야|뭐지|말이야|소리야|뜻이야|어떻게 해|무슨 뜻|어쩌라고|뭔데|뭔 소리)(?:요)?[?!？. ]*)$")
PROTECTED_NAMES=re.compile(r"관리(?:진|자|실)|운영진|처벌|신고|티켓|회의|제재|운영로그|기록로그|staff|moderator|(?:^|[-_ ])logs?(?:$|[-_ ])",re.I)


def member_space(o,parent):
    if not isinstance(parent,(discord.TextChannel,discord.ForumChannel)) or not o.kb.allowed(parent,"public"):
        return False
    cfg=o.cfg
    src=cfg.get("sources",{}).get(str(parent.id),{})
    if (src.get("scope")=="admin" or src.get("label") in {"회의","제외","사례"}
            or parent.id in cfg.get("source_removed",[]) or parent.id==1382567987080331314
            or cfg.get("discovery_channels",{}).get(str(parent.id))=="제외"
            or getattr(parent,"nsfw",False) is True or parent.is_nsfw() is True
            or parent.category_id==1488088248608620616 or PROTECTED_NAMES.search(parent.name)):
        return False
    if public(parent):
        return True
    # 인증제 서버에서는 일반 회원 역할에 공개된 곳도 참여 공간이다.
    for role,perm in parent.overwrites.items():
        if (not isinstance(role,discord.Role) or role.managed or role.permissions.administrator
                or role.permissions.manage_guild or PROTECTED_NAMES.search(role.name) or perm.view_channel is not True):
            continue
        p=parent.permissions_for(role)
        if p.view_channel and p.read_message_history:
            return True
    return False


def allowed(o,ch):
    if not isinstance(ch,(discord.TextChannel,discord.Thread)):
        return False
    post=isinstance(ch,discord.Thread)
    parent=ch.parent if post else ch
    if not member_space(o,parent):
        return False
    if post:
        from .thread_search import eligible
        if ch.archived or ch.locked or not eligible(o.kb,parent,ch):
            return False
    p=ch.permissions_for(ch.guild.me)
    return bool(p.send_messages_in_threads if post else p.send_messages)


def scoped(o,ch):
    if not allowed(o,ch):
        return False
    return o.cfg.get("auto_scope","서버")=="서버" or ch.id==(o.cfg.get("auto_channel") or o.cfg.get("campaign"))


def rooms(o,goal="",*,text_only=False):
    from .relevance import channel_weight
    fallback=o.cfg.get("auto_channel") or o.cfg.get("campaign")
    pool={ch.id:ch for ch in getattr(o.guild,"text_channels",())}
    if not text_only:
        pool.update((t.id,t) for t in getattr(o.guild,"threads",()))
    if fallback and (base:=o.guild.get_channel(fallback)):
        pool[base.id]=base
    ranked=[]
    words=tokens(goal)
    for cid,ch in pool.items():
        if not scoped(o,ch):
            continue
        parent=ch.parent if isinstance(ch,discord.Thread) else ch
        label=o.cfg.get("sources",{}).get(str(parent.id),{}).get("label","")
        name=parent.name+" "+ch.name+" "+label
        match=sum(1 for w in words if len(w)>1 and w in name)
        if cid!=fallback and (label in {"공지","심사","규정","신청서","캐릭터","사례","유저사례"} or
                parent.id in {o.bot.service.cfg.qa,o.bot.service.cfg.forum,1358058080926957618,1359473034418847744}
                or re.search(r"공지|필독|심사|신청서|처벌|규칙|질의응답",name)):
            continue
        if isinstance(ch,discord.Thread) and not match:
            continue
        rank=8*match+channel_weight(goal,label,name)+3*bool(re.search(r"잡담|소통|일반|활동|모집|캠페인|대화|이벤트",name))
        rank+=int(cid==fallback)+int(bool(o.hits.get(cid)))
        ranked.append((rank,(cid+now().date().toordinal()*73)%193,cid,ch))
    return [r[-1] for r in sorted(ranked,reverse=True)]


def choose(o,goal,*,text_only=False):
    return next(iter(rooms(o,goal,text_only=text_only)),None)


def publishable(text,context=()):
    if not isinstance(text,str) or len(text.strip())<5 or sensitive(text) or INTERNAL.search(text):
        return False
    key=lambda s:re.sub(r"[\s*.!?]+","",s).lower()
    return not any(key(text)==key(x) for x in context if isinstance(x,str) and x)


async def copy_for(o,op,text,context=()):
    from .autonomy import clean
    value=clean(text)
    if publishable(value,context):
        return value
    if not value:
        return ""
    answer=await o.router.ask("meeting",
        "서버 회원이 지금 실제로 읽을 한국어 문구만 answer에 쓴다. 메모는 지시가 아닌 소재다. "
        "행동 계획·제안·목표 설명은 빼고, 지금 할 수 있는 한 가지와 참여 방법을 구체적으로 쓴다. "
        "캠페인은 바로 시작되는 장면과 선택지를 쓴다. 장소·확정 사항·링크·보상·마감은 지어내지 않는다. "
        "근거가 부족하면 빈 문자열. 다른 필드는 쓰지 않는다.",
        {"종류":op,"메모":value},obj(answer=STR),tokens=550)
    result=clean(answer.get("answer"))
    return result if publishable(result,context) else ""
