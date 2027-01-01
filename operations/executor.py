"""Validated snapshots and Discord read/write adapters for reviewed changes."""
from __future__ import annotations
import re
from datetime import timedelta
import discord
from ai import Notice
from service import NO_PINGS
from .intent import TOOLS, NEW, CHANNEL, GUILD, ROLE, EVENT, POST, direct
from .access import MANAGEMENT_CATEGORY

FIELDS={"채널이름":"name","채널주제":"topic","저속모드":"slowmode_delay","포스트잠금":"locked","포스트보관":"archived",
        "행사설명":"description","행사이름":"name","서버이름":"name","서버설명":"description","역할이름":"name"}
BITS={"쓰기권한":"send_messages","보기권한":"view_channel"}
REVERSIBLE=set(FIELDS)|set(BITS)|{"FAQ","규정"}|{"채널이동","역할지급","역할회수","메시지수정","자동미니"}
def check(permission,name):
    if not permission: raise Notice(f"봇에 {name} 권한이 필요해요.")
def shown(v):
    return "기본값" if v is None else "켜짐" if v is True else "꺼짐" if v is False else str(v)[:180]
def address(s):
    parts=[s.get("name",""),s.get("role_name",""),s.get("category","")]
    parts.extend(f"{k}={s[k]}" for k in ("target","role","uid","mid","event","parent","receipt") if s.get(k))
    return " ".join(x for x in parts if x) or "서버"
def preview(steps):
    return "\n".join(f"{i}. **{s['op']}** {address(s)} · {shown(s.get('before'))} → {str(s['value']) if isinstance(s['value'],str) else shown(s['value'])} {s.get('content','')}" for i,s in enumerate(steps,1))

def protect(o,ch):
    from .membership import HIDDEN
    base=ch.parent if isinstance(ch,discord.Thread) else ch
    if (not base or HIDDEN.search(base.name) or not ch or ch.guild.id!=o.gid or ch.id in {o.staff,o.cfg.get("logs"),1382567987080331314}
        or (ch.category_id if not isinstance(ch,discord.CategoryChannel) else ch.id) in
           {MANAGEMENT_CATEGORY,1480156101122199754,1366194804802715728,o.cfg.get("category") or -1}
        or base.id in o.cfg.get("source_removed",[])
        or o.cfg.get("sources",{}).get(str(base.id),{}).get("scope")=="admin"
        or (isinstance(ch,discord.Thread) and ch.is_private())):
        raise Notice("대상이 없거나 관리실·티켓·보호 구역이에요.")

def validate(s):
    op,v=s["op"],s["value"]
    if op not in TOOLS|{"FAQ","규정"}: raise Notice("지원되지 않는 실행 단계예요. 다시 작성해 주세요.")
    if op in BITS:
        if v is not None and type(v) is not bool: raise Notice("잘못된 권한 값이에요.")
    elif op in {"포스트보관","포스트잠금","역할지급","역할회수","자동미니"}:
        if type(v) is not bool: raise Notice("켜기·끄기 값을 확인해 주세요.")
    elif op=="저속모드":
        if type(v) is not int or not 0<=v<=21600: raise Notice("저속모드는 0~21600초 사이예요.")
    elif op=="채널이동":
        if v is not None and type(v) is not int: raise Notice("이동할 카테고리가 필요해요.")
    else:
        size={"FAQ":10000,"규정":10000,"자동안내":450,"채널주제":1024,"서버설명":120,"행사설명":1000,"메시지수정":1900,"메시지":1900,"공지":1900,"투표":260}.get(op,100)
        if not isinstance(v,str) or len(v)>size or (not v.strip() and not s.get("rollback")) or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]",v):
            raise Notice(f"{op}에 필요한 변경값을 1~{size}자로 확인해 주세요.")
        if op in NEW|{"채널이름","역할이름","서버이름","토론개설","포럼작성"} and any(x in v for x in ("\n","@everyone","@here","<@")):
            raise Notice("이름에는 멘션이나 줄바꿈을 넣지 마세요.")
        if op=="서버이름" and len(v)<2: raise Notice("서버 이름은 두 글자 이상이어야 해요.")

async def inspect(o,s,*,verify=False):
    """Fresh state, including rechecking permission and identity before each write."""
    from .actions import subject,current
    validate(s)
    op,v=s["op"],s["value"]
    g=o.guild
    if s.get("ticket") and not o.tickets.valid(g.get_channel(s["ticket"])):
        raise Notice("티켓 범위가 바뀌었어요.")
    if op in ("FAQ","규정"):return await current(o,dict(action=op,label=s["label"])),None
    if s.get("delivery"):
        dest=await g.fetch_channel(s["target"])
        if s.get("receipt"):
            msg=await dest.fetch_message(s["receipt"])
            if msg.author.id!=o.bot.user.id:raise Notice("작성자 불일치")
            return msg.content,msg
        perms=dest.permissions_for(g.me)
        check(perms.read_message_history and (perms.send_messages_in_threads if isinstance(dest,discord.Thread) else perms.send_messages),"게시 및 기록 보기")
        return None,dest
    if s.get("automatic") and not verify:
        from .blueprint import permits
        if not permits(o,s):raise Notice("자동 변경 권한이나 대상 범위가 달라져 중단했어요.")
    if s.get("creative") and not verify:
        from .blueprint import legal,scoped
        room=g.get_channel_or_thread(s["target"])
        if not o.cfg.get("autonomy") or not scoped(o,room) or op not in legal(o,room,{}):
            raise Notice("자율운영 범위 또는 허용된 작업이 달라졌어요.")
    if op=="자동안내":
        if not s.get("creative") or not s.get("trigger"): raise Notice("질문 조건이 필요해요.")
        if s.get("receipt"):
            return await o.pool.fetchval("""SELECT data->>'answer' FROM academy_events.initiatives WHERE guild=$1 AND id=$2 AND channel=$3
                   AND data->>'trigger'=$4""",o.gid,s["receipt"],s["target"],s["trigger"]),None
        return None,None
    if op=="자동미니":
        cfg,_=await o.bot.events.db.config()
        if not cfg: raise Notice("이벤트 설정이 없어요.")
        return await current(o,{"action":op}),None
    if op in EVENT:
        if not verify: check(g.me.guild_permissions.manage_events,"이벤트 관리")
        event=await g.fetch_scheduled_event(s["event"],with_counts=False)
        return getattr(event,FIELDS[op]) or "",event
    if op in GUILD:
        if not verify: check(g.me.guild_permissions.manage_guild,"서버 관리")
        guild=await o.bot.fetch_guild(o.gid)
        return getattr(guild,FIELDS[op]) or "",guild
    if op in {"역할지급","역할회수"}:
        member,role=await subject(o,s)
        if not verify: check(g.me.guild_permissions.manage_roles,"역할 관리")
        return role in member.roles,(member,role)
    if op in ROLE:
        if not verify: check(g.me.guild_permissions.manage_roles,"역할 관리")
        role=await g.fetch_role(s["role"])
        from .membership import ordinary
        if (not ordinary(o,role) or role.is_default() or role.managed or not role.is_assignable()
            or role.permissions.administrator or role.permissions.manage_guild or role.permissions.manage_roles):
            raise Notice("상위 역할이나 관리 역할은 변경할 수 없어요.")
        if op=="역할이름": return role.name,role
    if op in NEW:
        isrole=op=="역할생성"
        if not verify: check(g.me.guild_permissions.manage_roles if isrole else g.me.guild_permissions.manage_channels,
                             "역할 관리" if isrole else "채널 관리")
        parent=await g.fetch_channel(s["parent"]) if s.get("parent") else None
        if parent:
            protect(o,parent)
            if not isinstance(parent,discord.CategoryChannel): raise Notice("대상 카테고리가 사라졌어요.")
            if not verify: check(parent.permissions_for(g.me).manage_channels,"채널 관리")
        if s.get("receipt"):
            result=await (g.fetch_role(s["receipt"]) if isrole else g.fetch_channel(s["receipt"]))
            if parent and result.category_id!=parent.id: raise Notice("생성된 채널의 카테고리가 달라요.")
            return result.name,result
        existing=await (g.fetch_roles() if isrole else g.fetch_channels())
        if any(x.name==v and (isrole or not parent or x.category_id==parent.id) for x in existing):
            raise Notice("같은 이름이 이미 있어요. 중복 생성을 중단했어요.")
        return None,parent
    ch=await g.fetch_channel(s["target"])
    protect(o,ch)
    perms=ch.permissions_for(g.me)
    thread=isinstance(ch,discord.Thread)
    if not verify: check(perms.view_channel,"채널 보기")
    if op in {"채널주제","저속모드"} and not isinstance(ch,(discord.TextChannel,discord.ForumChannel)):
        raise Notice("채널 주제와 저속모드는 일반 채팅 또는 포럼에서만 지원해요.")
    if op in {"포스트보관","포스트잠금"} and not thread: raise Notice("대상 포스트나 스레드 ID를 지정해 주세요.")
    if op in BITS:
        if isinstance(ch,discord.CategoryChannel):
            for child in ch.channels:
                if child.permissions_synced:protect(o,child)
        if thread: raise Notice("역할 권한은 상위 포럼에서 변경해 주세요.")
        if not verify: check(perms.manage_roles,"권한 관리")
        return getattr(ch.overwrites_for(role),BITS[op]),(ch,role)
    if op=="채널이동":
        if thread or isinstance(ch,discord.CategoryChannel): raise Notice("일반 채널만 카테고리를 옮길 수 있어요.")
        cat=await g.fetch_channel(v) if v else None
        if cat:
            protect(o,cat)
            if not isinstance(cat,discord.CategoryChannel): raise Notice("대상이 카테고리가 아니에요.")
        if not verify: check(perms.manage_channels and (not cat or cat.permissions_for(g.me).manage_channels),"채널 관리")
        return ch.category_id,(ch,cat)
    if op in FIELDS:
        if not verify: check(perms.manage_threads if thread else perms.manage_channels,"스레드 관리" if thread else "채널 관리")
        return getattr(ch,FIELDS[op]) if op!="채널주제" else ch.topic or "",ch
    if op=="포럼작성":
        if not isinstance(ch,discord.ForumChannel) or not s.get("content") or len(s["content"])>1900:
            raise Notice("상위 포럼과 1~1900자의 본문을 확인해 주세요.")
        if not verify:
            check(perms.send_messages and perms.read_message_history,"포럼 글 작성과 읽기")
            if ch.flags.require_tag:raise Notice("태그가 필수인 포럼은 직접 게시해 주세요.")
        if s.get("receipt"):
            t=await g.fetch_channel(s["receipt"])
            msg=await t.fetch_message(t.id)
            if t.parent_id!=ch.id or msg.author.id!=o.bot.user.id or msg.content!=s["content"]:
                raise Notice("상위 포럼 또는 게시글 본문 검증 실패")
            return t.name,t
        if any(t.name==v for t in ch.threads):raise Notice("같은 제목의 활성 포스트가 있어요.")
        return None,ch
    if op=="토론개설":
        if not isinstance(ch,discord.TextChannel) or ch.is_news(): raise Notice("공개 토론 스레드가 가능한 일반 채널을 골라 주세요.")
        if not verify: check(perms.create_public_threads and perms.send_messages_in_threads,"공개 스레드 만들기 및 쓰기")
        if s.get("receipt"):
            child=await g.fetch_channel(s["receipt"])
            if child.parent_id!=ch.id: raise Notice("스레드의 상위 방이 달라요.")
            return child.name,child
        if any(t.name==v for t in ch.threads): raise Notice("같은 제목의 토론방이 있어요.")
        return None,ch
    if not isinstance(ch,(discord.TextChannel,discord.Thread)): raise Notice("메시지 작성이 가능한 방을 선택하세요.")
    if not verify:
        check(perms.read_message_history,"기록 보기")
        check(perms.send_messages_in_threads if thread else perms.send_messages,"메시지 전송")
        if op=="투표": check(perms.send_polls,"투표 만들기")
        if thread and (ch.archived or ch.locked): raise Notice("닫힌 포스트에는 게시할 수 없어요.")
    if mid:=s.get("mid") or s.get("receipt"):
        msg=await ch.fetch_message(mid)
        if msg.author.id!=o.bot.user.id: raise Notice("이 봇이 작성한 글만 수정할 수 있어요.")
        return (msg.poll.question if op=="투표" and msg.poll else msg.content),msg
    if op=="메시지수정": raise Notice("원본 메시지 링크가 필요해요.")
    return None,ch

async def write(o,s,obj,actor):
    from .actions import apply
    op,v=s["op"],s["value"]
    why=f"검토된 운영 작업 · {actor}"
    g=o.guild
    if s.get("delivery"):
        from .actions import send_text
        import json
        body=await o.pool.fetchval("SELECT body FROM academy_events.jobs WHERE guild=$1 AND id=$2",o.gid,s["delivery"])
        b=json.loads(body)
        if b.get("dest")!=s["target"] or b["text"]!=v:raise Notice("전송 내용이 바뀌었어요.")
        s["receipt"]=await send_text(o,b,"text",readback=False)
        return
    if op in ("FAQ","규정"):
        await apply(o,dict(action=op,before=s["before"],value=v,label=s["label"]))
        return
    if s.get("automatic"):
        from .blueprint import permits
        if not permits(o,s):raise Notice("자동 실행 권한이 변경됐어요.")
    if s.get("creative") or s.get("automatic"):
        from . import budget
        with budget.scope(o): await budget.reserve("actions")
    if op=="자동안내":
        import json
        ch=g.get_channel_or_thread(s["target"])
        data=dict(kind=op,goal=s["trigger"],trigger=s["trigger"],answer=v,answered=False,anchor=ch.last_message_id or 1,
                  steps=0,cursor=ch.last_message_id or discord.utils.time_snowflake(discord.utils.utcnow()),log=[],responses=0)
        s["receipt"]=await o.pool.fetchval("""INSERT INTO academy_events.initiatives(guild,origin,channel,data,due)
          VALUES($1,$2,$3,$4,now()+interval '5 minutes') ON CONFLICT(guild,origin) DO UPDATE SET origin=excluded.origin RETURNING id""",
          o.gid,s["key"],ch.id,json.dumps(data))
        o.steward.active.add(ch.id)
    elif op in FIELDS:
        await obj.edit(**{FIELDS[op]:v},reason=why)
    elif op in BITS:
        ch,role=obj
        ow=ch.overwrites_for(role)
        setattr(ow,BITS[op],v)
        await ch.set_permissions(role,overwrite=None if ow.is_empty() else ow,reason=why)
    elif op=="채널이동":
        await obj[0].edit(category=obj[1],sync_permissions=False,reason=why)
    elif op in {"역할지급","역할회수"}:
        user,role=obj
        await (user.add_roles if v else user.remove_roles)(role,reason=why)
    elif op=="자동미니":
        await apply(o,dict(action=op,value=v,before=s["before"]))
    elif op in NEW:
        if op=="역할생성": result=await g.create_role(name=v,permissions=discord.Permissions.none(),reason=why)
        elif op=="카테고리생성": result=await g.create_category(v,reason=why)
        else: result=await (g.create_forum if op=="포럼생성" else g.create_text_channel)(v,category=obj,reason=why)
        s["receipt"]=result.id
    elif op=="포럼작성":
        post=await obj.create_thread(name=v,content=s["content"],allowed_mentions=NO_PINGS,reason=why)
        s["receipt"]=post.thread.id
    elif op=="토론개설":
        s["receipt"]=(await obj.create_thread(name=v,type=discord.ChannelType.public_thread,reason=why)).id
    elif op=="메시지수정":
        await obj.edit(content=v,allowed_mentions=NO_PINGS)
    elif op in {"메시지","공지"}:
        s["receipt"]=(await obj.send(v,allowed_mentions=NO_PINGS)).id
    elif op=="투표":
        poll=discord.Poll(question=v,duration=timedelta(hours=24))
        for answer in ("찬성","반대","더 논의해요"): poll.add_answer(text=answer)
        s["receipt"]=(await obj.send(poll=poll,allowed_mentions=NO_PINGS)).id
    else: raise Notice("지원되지 않는 작업이에요.")

async def freeze(o,steps,request):
    seen=set()
    if not steps or len(steps)>6: raise Notice("실행안은 1~6단계로 작성해 주세요.")
    for s in steps:
        if s.get("receipt") or s.get("rollback"): raise Notice("기존 실행 기록을 새 지시로 사용할 수 없어요.")
        identity=(s.get("target"),s.get("role"),s.get("event"),s.get("uid"),s.get("mid"),
                  "배정" if s["op"] in ("역할지급","역할회수") else s["op"])
        if identity in seen: raise Notice("한 대상에 같은 종류의 변경을 두 번 지정했어요.")
        seen.add(identity)
        try:
            s["before"],_=await inspect(o,s)
        except discord.HTTPException as exc:
            raise Notice(f"실행 불가 · {s['op']} · {address(s)} · 사전 조회 HTTP {exc.status} · 접근 권한과 대상을 확인해 주세요.") from exc
    if len(preview(steps).encode("utf-16-le"))>1996:
        raise Notice("승인 화면에 변경 내역을 모두 표시하기 어려워요. 작업을 나누어 주세요.")
    return dict(action="실행계획",summary=request[:800],combined=True,frozen=1,steps=steps,
                target=steps[0].get("target"),solution="승인한 단계만 실행하고 실제 값을 다시 확인해요.",proposal="",text="")

async def compile_request(o,request,**kw):
    from .targeting import NoTarget, refresh
    try:
        steps=direct(o,request,**kw)
    except NoTarget as exc:
        if "채널" not in str(exc):raise
        steps=direct(o,request,refreshed=await refresh(o),**kw)
        for step in steps or ():
            step["resolved_after_refresh"]=True
    return await freeze(o,steps,request) if steps else None

async def verify_post(o,ch,msg,expected):
    actual=await ch.fetch_message(msg.id)
    if actual.author.id!=o.bot.user.id or actual.content!=expected:
        raise Notice("메시지 전송 후 실제 내용이 다릅니다. 자동으로 다시 보내지 않아요.")
    return actual
