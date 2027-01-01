"""모델이 생성한 문자열에서 링크를 해석하지 않는다. 검증된 출처 ID로만 링크를 만든다."""
from __future__ import annotations

import re
import discord
from ai import Notice
from .knowledge import link
from .relevance import category, focus_words, match_score
from .audience import Audience
from .visibility import sensitive

URL = re.compile(r"https://discord\.com/channels/\d+/\d+/\d+")
LABELS = {"신청서","댓글","스레드","포스트","회원 자료","원문"}


def references(gid, docs, question=""):
    from .community import KINDS
    words = focus_words(question) if question else []
    result = []
    for d in docs:
        if category(question)=="event" and d.get("indexed") and not d.get("primary"):continue
        if d["source"]<=0 or not d.get("mid"):
            continue
        if not d.get("indexed") and words and not match_score(words,d["body"]):
            continue
        if d.get("priority") and category(question) not in ("","character","group"):
            continue
        name = ("댓글" if d.get("thread") and d["thread"]!=d["mid"] else
                "신청서" if d.get("priority") else "포스트" if d.get("forum") else
                "스레드" if d.get("thread") else "회원 자료" if d.get("label") in KINDS else "원문")
        if d.get("indexed"):
            label=re.sub(r"[^가-힣a-zA-Z0-9 /._·-]","",d["title"])[:50].strip()
            name=f"{label or '원문'} · {d['stamp']}"
        url = link(gid,d)
        if d.get("indexed") and any(old==name for old,_ in result):
            continue
        if URL.fullmatch(url) and all(v != url for _,v in result):
            result.append((name,url))
        if len(result)>=9:
            break
    return tuple(result)


def attach_links(text, links):
    parts = []
    seen=set()
    for label,url in links:
        if (label not in LABELS and not re.fullmatch(r"[가-힣a-zA-Z0-9 /._·-]{1,50} · \d{4}-\d\d-\d\d",label)) or not URL.fullmatch(url) or url in seen or url in text:
            continue
        seen.add(url)
        if not label:
            continue
        line = f"[{label} {len(parts)+1}]({url})" if label in LABELS else f"[{label}]({url})"
        candidate = text+"\n-# 참고 · "+" · ".join(parts+[line])
        if len(candidate.encode("utf-16-le"))>3900:
            break
        parts.append(line)
    return text + ("\n-# 참고 · "+" · ".join(parts) if parts else "")


def descriptors(docs):
    # 관리실 검토 중에는 자료 본문을 복제하지 않고 권한 재검사에 필요한 정보만 저장한다.
    keys = ("indexed","loaded","token","source","mid","scope","label","forum","thread","priority","version","unlisted","open_chat","live","ids","term","evidence")
    return tuple({k:d[k] for k in keys if k in d} for d in docs if d["source"]>0)


def destination(o,b):
    if not b.get("slash"):
        from .actions import channel
        return channel(o,b["dest"])
    ch = o.guild.get_channel_or_thread(b["dest"])
    if (not isinstance(ch,(discord.TextChannel,discord.Thread,discord.VoiceChannel,discord.StageChannel))
            or ch.guild.id!=o.gid or ch.category_id==1480156101122199754
            or isinstance(ch,discord.Thread) and (ch.is_private() or ch.archived or ch.locked)):
        raise Notice("요청 채널을 확인할 수 없어요. 비공개·종료된 스레드는 직접 확인해 주세요.")
    if b.get("dest")!=b.get("asked_in"):
        raise Notice("질문을 받은 채널에만 답할 수 있어요.")
    return ch


async def verify(o,b,ch):
    if sensitive(b.get("text")):
        raise Notice("개인정보가 포함된 문안은 게시할 수 없어요.")
    if b.get("reply_id") and b["reply_id"] in o.center.deleted:
        raise Notice("삭제된 질문에는 답변을 게시하지 않아요.")
    if not b.get("sources") and not b.get("slash"):
        return
    user = o.guild.get_member(b["uid"]) or await o.guild.fetch_member(b["uid"])
    if not ch.permissions_for(user).view_channel:
        raise Notice("질문자가 현재 이 채널에 접근할 수 없어요.")
    audience = Audience(user,ch)
    if not await o.index.confirm(b.get("sources",()),audience):
        raise Notice("승인 대기 중 근거가 수정 또는 삭제됐어요. 최신 자료로 다시 확인해 주세요.")
    for doc in b.get("sources",()):
        if not o.kb.usable(doc,audience=audience):
            raise Notice("출처 또는 열람 권한이 달라졌어요. 답변과 근거를 다시 확인해 주세요.")
