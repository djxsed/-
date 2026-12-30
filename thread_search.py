"""등록된 채널의 공개 스레드 원문을 질문에 맞춰 조회한다. 본문과 댓글 링크는 각각 유지한다."""
from __future__ import annotations

import discord

from . import community
from .discovery import FORBID, SENSITIVE
from .forums import HIDDEN, SPECIAL, PRIVATE_LINE
from .knowledge import sanitized
from .relevance import channel_weight, match_score, specific, DETAIL, compact
from .visibility import sensitive

ERRORS = (discord.HTTPException, discord.RateLimited, OSError, discord.InvalidData)


def eligible(kb, ch, t):
    return bool(ch and t.parent_id == ch.id and not t.is_private()
                and t.id not in kb.forums.removed and not HIDDEN.search(t.name)
                and not sensitive(t.name) and not community.HIDE.search(t.name)
                and not any(HIDDEN.search(tag.name) for tag in getattr(t,"applied_tags",()))
                and not getattr(ch,"nsfw",False) and not getattr(t,"nsfw",False)
                and ch.id not in kb.ops.cfg.get("source_removed",[])
                and kb.ops.cfg.get("discovery_channels",{}).get(str(ch.id))!="제외")


def valid(kb, doc, parent):
    tid = doc["thread"]
    if not parent or tid in kb.forums.removed or doc.get("version",0)!=kb.history.thread_versions.get(tid,0):
        return False
    if doc["mid"] in kb.ops.center.deleted:
        return False
    cfg = kb.ops.cfg.get("sources",{}).get(str(parent.id),{})
    if cfg and (cfg.get("scope")!="public" or cfg.get("label")!=doc["label"]):
        return False
    if (not cfg and parent.id not in SPECIAL or parent.id in kb.ops.cfg.get("source_removed",[])
            or kb.ops.cfg.get("discovery_channels",{}).get(str(parent.id))=="제외"
            or getattr(parent,"nsfw",False) or not kb.allowed(parent,"public")):
        return False
    t = kb.ops.guild.get_thread(tid)
    return t is None or eligible(kb,parent,t)


def extract(m, label, channel_id, title, question):
    if (m.webhook_id or m.author.bot or not m.content and not getattr(m, "embeds", None)
            or label in {"규정","심사","FAQ","회의","사례"}
            or SENSITIVE.search(question) or sensitive(m.content)
            or community.HIDE.search(m.content) or HIDDEN.search(m.content[:45])
            or m.content.lstrip().startswith(("/", "!", "//"))):
        return ""
    if channel_id in SPECIAL:
        if PRIVATE_LINE.search(title):
            return ""
        raw = "\n".join(v for v in m.content.splitlines() if not PRIVATE_LINE.search(v))
    elif label in community.KINDS:
        raw = community.extract(m,label,title=title,limit=4000)
    else:
        raw = m.content
    text = sanitized(raw,4000)
    if not text or FORBID.search(text) or sensitive(text):
        return ""
    return text


async def candidates(h, ev, sources, force):
    """활성 제목과 첫 글 근거를 먼저 본다. 중단한 페이지는 다음 검색 때 이어 본다."""
    ranked = {}
    for ch,cfg in sources.values():
        weight = channel_weight(ev.q,cfg["label"],ch.name)
        for t in getattr(ch,"threads",()):
            if not eligible(h.kb,ch,t):
                continue
            score = match_score(ev.words,t.name)
            if score and (not ev.named or specific(ev.words,t.name)):
                ranked[t.id] = (weight+score,ch,cfg,t)
    for _,doc in ev.rows[:8]:
        if not doc.get("forum") or doc.get("thread") or doc["source"] not in sources:
            continue
        ch,cfg = sources[doc["source"]]
        tid = doc["mid"]
        t = h.o.guild.get_thread(tid)
        if t is None and tid not in ranked and h.kb.discovery.available():
            try:
                t = await h.o.guild.fetch_channel(tid)
            except ERRORS as exc:
                h.failed(exc)
                continue
        if isinstance(t,discord.Thread) and eligible(h.kb,ch,t):
            ranked.setdefault(t.id,(channel_weight(ev.q,cfg["label"],ch.name),ch,cfg,t))
    old = len(ev.rows)
    for _,ch,cfg,t in sorted(ranked.values(),key=lambda r:r[0],reverse=True):
        if not h.kb.discovery.room():
            break
        await inspect_thread(h,ev,ch,cfg,t)
        if ev.enough() and (not force or len(ev.rows)>old):
            break


async def inspect_thread(h, ev, ch, cfg, t, *, mid=None):
    if not eligible(h.kb,ch,t) or SENSITIVE.search(ev.q):
        return
    if not mid and t.id in ev.thread_hits:
        return
    is_forum = isinstance(ch,discord.ForumChannel)
    label = cfg["label"]
    if label in {"규정","심사","FAQ","회의","사례"}:
        return
    version = h.thread_versions.get(t.id,0)
    budget = h.kb.discovery
    name = sanitized(t.name,96)
    if not name or FORBID.search(name):
        return
    key = ("comment",ch.id,t.id,tuple(ev.words))
    before = h.positions.get(key)
    anchor = specific(ev.words,name)
    start_size = len(ev.rows)

    def add(m):
        nonlocal anchor
        if (m.id in h.o.center.deleted or getattr(m.channel,"id",None) not in (t.id,ch.id)
                or h.thread_versions.get(t.id,0)!=version):
            return
        body = extract(m,label,ch.id,name,ev.q)
        if not body:
            return
        starter = m.id==t.id
        matches = bool(match_score(ev.words,body))
        if starter and specific(ev.words, body):
            anchor = True
        author = getattr(t,"owner_id",None)==m.author.id
        if not matches and not (anchor and (starter or author or DETAIL.search(body)
                                           or any(f.search(body) for f in ev.facets))):
            return
        if not starter and (len(compact(body))<5 or body.endswith(("?","？"))):
            return
        tag = "첫 글" if starter else "작성자 댓글" if author else "회원 댓글"
        doc = dict(source=ch.id, mid=m.id, thread=t.id, version=version, scope=cfg["scope"],
                   label=label, forum=is_forum, historical=True, member_note=True,
                   priority=ch.id in SPECIAL, body=f"[{tag} 참고 · 규정이나 승인 근거 아님] {name}\n{body}")
        ev.add(doc,older=True)

    try:
        if mid:
            if not budget.available():
                return
            m = await t.fetch_message(mid)
            if m.id==mid and m.channel.id==t.id:
                add(m)
            return
        if not hasattr(t,"history"):
            return
        ev.thread_hits.add(t.id)
        # 본문이 첫 색인의 길이 제한에 잘렸거나 댓글만 검색된 경우에도 원문을 확인한다.
        if (ch.id,t.id) not in ev.seen and budget.available():
            try:
                m = t.starter_message if getattr(t,"starter_message",None) else (
                    await t.fetch_message(t.id) if is_forum else await ch.fetch_message(t.id))
                if m.id==t.id:
                    if community.HIDE.search(m.content) or HIDDEN.search(m.content[:45]):
                        return
                    add(m)
            except discord.NotFound:
                if is_forum:
                    h.kb.forums.forget(t.id,True)
                    return
        if getattr(t,"last_message_id",None)==t.id:
            return
        def rank(m):
            return (match_score(ev.words,m.content or ""), sum(bool(f.search(m.content or "")) for f in ev.facets),
                    bool(DETAIL.search(m.content or "")), m.author.id==getattr(t,"owner_id",None))
        while budget.available():
            batch = [m async for m in t.history(limit=100, before=discord.Object(id=before) if before else None)]
            for m in sorted(batch,key=rank,reverse=True):
                if m.channel.id!=t.id or m.id==t.id:
                    continue
                add(m)
                if ev.enough() and len(ev.rows)>start_size+1:
                    break
            if (len(batch)<100 or ev.enough() or (before and batch[-1].id>=before)):
                h.positions.pop(key,None)
                break
            before = batch[-1].id
            h.remember(key,before)
            # 키워드와 무관한 제목은 한 번에 한 페이지씩 순환한다.
            if not anchor:
                break
    except ERRORS as exc:
        h.failed(exc)
