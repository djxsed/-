"""Admission to the shared corpus and permission to disclose are separate checks."""
import discord,re
from .audience import readable,current
from .access import MANAGEMENT_CATEGORY

HIDDEN=re.compile(r"관리(?:진|자|실)|운영진|신고|티켓|회의|비공개|비밀|개인정보|운영로그|기록로그|staff|moderator|private|(?:^|[-_ ])logs?(?:$|[-_ ])",re.I)
def ordinary(o,r):
    if not isinstance(r,discord.Role) or r.id==o.gid or r.managed or HIDDEN.search(r.name): return False
    if r.id in o.cfg.get("managers",{}).values() or r.id in (getattr(o.bot.service,"manager_roles",None) or []): return False
    return not any(getattr(r.permissions,n,False) is True for n in ("administrator","manage_guild","manage_channels","manage_roles","kick_members","ban_members","moderate_members","manage_messages"))

def admit(o,ch,*,base=False,register=False):
    if isinstance(ch,discord.Thread):
        from .thread_search import eligible
        if not eligible(o.kb,ch.parent,ch) or str(ch.id) in o.cfg.get("excluded_posts",[]): return False
        ch=ch.parent
    if not isinstance(ch,(discord.TextChannel,discord.ForumChannel)) or not o.kb.allowed(ch,"public"): return False
    cfg=o.cfg
    key=str(ch.id)
    src=cfg.get("sources",{}).get(key,{})
    pref=cfg.get("discovery_channels",{}).get(key)
    cat=getattr(ch,"category",None)
    if (ch.id==1382567987080331314 or ch.category_id in (MANAGEMENT_CATEGORY,1488088248608620616)
            or ch.nsfw is True or ch.is_nsfw() is True or HIDDEN.search(ch.name)
            or (cat and isinstance(cat.name,str) and HIDDEN.search(cat.name))): return False
    if not register and (src.get("scope")=="admin" or src.get("label") in {"회의","제외","사례"}
                          or ch.id in cfg.get("source_removed",[])): return False
    if not base:
        mode=cfg.get("discovery_mode","공개")
        if pref=="제외" or (not src and (mode=="끔" or mode=="지정" and pref!="우선")): return False
    p=ch.permissions_for(ch.guild.default_role)
    if p.view_channel and p.read_message_history: return True
    roles=cfg.get("auth_roles",[])
    entries=getattr(ch,"overwrites",{})
    if roles:
        candidates=[o.guild.get_role(x) for x in roles]
    else:
        candidates=[r for r,v in entries.items() if v.view_channel is True] if isinstance(entries,dict) else []
    for r in candidates:
        if not ordinary(o,r): continue
        p=ch.permissions_for(r)
        if p.view_channel and p.read_message_history: return True
    # Explicit material grants never replace the caller/recipient check.
    return bool(not roles and (register or src.get("scope")=="public") and
                not (isinstance(entries,dict) and any(v.view_channel is True for v in entries.values())))

def permitted(o,ch,audience=None,*,final=False):
    if not admit(o,ch): return False
    if isinstance(ch,discord.Thread): ch=ch.parent
    audience=audience or current.get()
    if audience is not None:
        user=audience.member
        if isinstance(user,discord.Member):
            if user.guild.id!=o.gid: return False
            p=ch.permissions_for(user)
            if not (p.view_channel and p.read_message_history): return False
    return readable(ch,audience,final=final)
