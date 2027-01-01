"""등록된 채널의 공개 스레드 원문을 질문에 맞춰 조회한다. 본문과 댓글 링크는 각각 유지한다."""
from __future__ import annotations

import discord

from . import community
from .discovery import FORBID, SENSITIVE, DEF
from .forums import HIDDEN, SPECIAL, PRIVATE_LINE
from .knowledge import sanitized
from .relevance import channel_weight, match_score, specific, DETAIL, compact, unusable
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
    from .archive import unlisted
    if doc.get("unlisted") and (cfg or not unlisted(kb,parent)):
        return False
    if (not cfg and parent.id not in SPECIAL and not doc.get("unlisted") or parent.id in kb.ops.cfg.get("source_removed",[])
            or kb.ops.cfg.get("discovery_channels",{}).get(str(parent.id))=="제외"
            or getattr(parent,"nsfw",False) or not kb.allowed(parent,"public")):
        return False
    t = kb.ops.guild.get_thread(tid)
    return t is None or eligible(kb,parent,t)


def extract(m, label, channel_id, title, question, *, own_post=False):
    profile = channel_id in SPECIAL or label in {"캐릭터","집단"}
    if (m.webhook_id or (m.author.bot and not own_post) or not m.content and not getattr(m, "embeds", None)
            or label in {"규정","심사","FAQ","회의","사례"}
            or SENSITIVE.search(question) or (not profile and sensitive(m.content))
            or community.HIDE.search(m.content) or HIDDEN.search(m.content[:45])
            or m.content.lstrip().startswith(("/", "!", "//"))):
        return ""
    if own_post:
        raw = "\n".join([m.content or ""] + [part for e in getattr(m,"embeds",())[:3]
                                              for part in (e.title, e.description) if part])
    elif profile:
        if PRIVATE_LINE.search(title):
            return ""
        raw = "\n".join(v for v in m.content.splitlines() if not PRIVATE_LINE.search(v) and not sensitive(v))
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
                ranked[t.id] = ((weight,score),ch,cfg,t)
    # 색인에 남은 보관 글은 순위를 정한 뒤 필요한 시점에만 다시 연다.
    for _,doc in ev.rows:
        if not doc.get("forum") or doc.get("thread") or doc["source"] not in sources:
            continue
        ch,cfg = sources[doc["source"]]
        tid = doc["mid"]
        score = (channel_weight(ev.q,cfg["label"],ch.name), match_score(ev.words,doc["body"]))
        ranked.setdefault(tid,(score,ch,cfg,None))
    old = len(ev.rows)
    for tid,(_,ch,cfg,t) in sorted(ranked.items(),key=lambda item:item[1][0],reverse=True):
        if not h.kb.discovery.room():
            ev.partial=True
            break
        if t is None:
            t = h.o.guild.get_thread(tid)
            if t is None and h.kb.discovery.available():
                try:
                    t = await h.o.guild.fetch_channel(tid)
                except ERRORS as exc:
                    h.failed(exc)
                    continue
        if not isinstance(t,discord.Thread) or not eligible(h.kb,ch,t):
            continue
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
    subject = ""

    def add(m):
        nonlocal anchor, subject
        if ((m.id!=t.id and (ch.id,m.id) in ev.seen) or m.id in ev.excluded or m.id in h.o.center.deleted or getattr(m.channel,"id",None) not in (t.id,ch.id)
                or h.thread_versions.get(t.id,0)!=version):
            return
        starter = m.id==t.id
        own = bool(starter and m.author.bot and m.author.id == h.o.bot.user.id
                   and label in {"이벤트","유저이벤트","공지"})
        body = extract(m,label,ch.id,name,ev.q,own_post=own)
        if not body or unusable(ev.q,body):
            return
        matches = bool(match_score(ev.words,body))
        if starter and specific(ev.words,body):
            anchor = True
            if not specific(ev.words,name):
                # 원문에 실제로 등장한 명칭만 짧게 보존한다. 검색어 자체를 근거로 넣지 않는다.
                subject = next((line[:120] for line in body.splitlines()
                                if specific(ev.words,line[:120])), "")
        author = getattr(t,"owner_id",None)==m.author.id
        if not matches and not (anchor and (starter or DETAIL.search(body) or DEF.search(body)
                                            or len(compact(body))>=12
                                            or any(f.search(body) for f in ev.facets))):
            return
        if not starter and (len(compact(body))<5 or body.endswith(("?","？"))):
            return
        tag = "첫 글" if starter else "작성자 댓글" if author else "회원 댓글"
        title = name if starter or not subject else name + " · " + subject
        doc = dict(source=ch.id, mid=m.id, thread=t.id, version=version, scope=cfg["scope"],
                   title=title, text=body, author_id=m.author.id, unlisted=bool(cfg.get("unlisted")),
                   label=label, forum=is_forum, historical=True, member_note=True,
                   priority=ch.id in SPECIAL, body=f"[{tag} 참고 · 규정이나 승인 근거 아님] {title}\n{body}")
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
        if (ch.id,t.id) not in ev.seen or not anchor or any(
                d["mid"]==t.id and len(d["body"])>=1700 for _,d in ev.rows):
            try:
                cached = getattr(t,"starter_message",None)
                if not cached and not budget.available():
                    ev.partial=True
                    return
                m = cached or (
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
        # 긴 보관 글은 설정과 공지가 모인 첫 구간도 읽는다. 잠금을 풀거나 댓글을 쓰지 않는다.
        if (getattr(t,"archived",False) is True and anchor and not before
                and isinstance(getattr(t,"message_count",None),int) and t.message_count>100
                and budget.available()):
            async for m in t.history(limit=100,after=discord.Object(id=t.id),oldest_first=True):
                if m.channel.id==t.id and m.id!=t.id:
                    add(m)
        # 순위는 작성자 신분 대신 같은 페이지의 모든 설명과 세부 근거를 비교해서 정한다.
        while budget.available():
            batch = [m async for m in t.history(limit=100, before=discord.Object(id=before) if before else None)]
            for m in batch:
                if m.channel.id!=t.id or m.id==t.id:
                    continue
                add(m)
            if (len(batch)<100 or (ev.enough() and len(ev.rows)>start_size)
                    or (before and batch[-1].id>=before)):
                h.positions.pop(key,None)
                break
            before = batch[-1].id
            h.remember(key,before)
            # 키워드와 무관한 제목은 한 번에 한 페이지씩 순환한다.
            if not anchor:
                ev.partial=True
                break
        else:
            ev.partial=True
    except ERRORS as exc:
        h.failed(exc)
