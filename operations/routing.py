"""Separate subject identity, channel purpose and evidence quality."""
import re
from .relevance import category,channel_weight,NOTICE,NARRATIVE

RULE=re.compile(r"규칙|규정|필독|수칙|규약|rule(?:s)?\b|가이드라인",re.I)
NEWS=re.compile(r"공지|모집|알림|뉴스|안내방|announcements?|news\b",re.I)
STORY=re.compile(r"이벤트|시나리오|본편|스토리|진행기록|지문|역극|챕터|회차|캠페인|event|roleplay",re.I)
RECRUIT=re.compile(r"참가[자 ]*(?:모집|신청|접수|마감)|참여\s*(?:신청|모집)|제작\s*공지|모집\s*(?:글|공고|안내|마감)|참여하실|참가하실|참가\s*양식|선착순|카메오|티저|사전\s*접수|신청서\s*양식")
PLOT=re.compile(NARRATIVE.pattern+r"|임무|적을|구해내|지켜야|탈환|빼앗|배경|목적|시놉|발단|대치|대결|에필로그|프롤로그|잠복|수호|승부|조별|보스|공략|겨루|출격|붕괴|작전|추격|저항|전술|결전|임무|에피소드")
BOUNDARY=re.compile(r"이전까지|이전\s*(?:시점|기준)|기본\s*시점|적용(?:된|됩)|표기가?\s*없|시점으로\s*자동|기준으로\s*자동|이후부터|규칙에\s*따라")
def route(q, ch, label, preferred):
    name=str(ch.name)
    cat=getattr(getattr(ch,"category",None),"name","")
    cat=cat if isinstance(cat,str) else ""
    intent=category(q)
    is_rule=label in ("규정","심사") or bool(RULE.search(name))
    news=label=="공지" or bool(NEWS.search(name))
    match=channel_weight(q,label,name)
    if intent=="event":
        if is_rule:match=-10
        elif news:match=-6
        elif label in ("이벤트","승인된 정사"):match=12
        elif STORY.search(name):match=max(9,match)
        elif STORY.search(cat):match=max(6,match)
    elif intent=="schedule" and news:match=11
    elif intent not in ("rule","server","bot","schedule","") and (news or is_rule):
        match=-5
    return dict(weight=match,boost=16*int(preferred),news=news,rule=is_rule,
                preferred=preferred,label=label,name=name)

def evidence(source,*,title,body,match,topic,primary,derived,story,announcement,facts,linked,reg):
    """Boilerplate and schedule material cannot satisfy plot coverage."""
    weight=source["weight"]
    points=weight*4+source["boost"]+int(reg)*3
    note=None
    if topic=="event":
        detail=bool(PLOT.search(body))
        titled=match>=2
        recruitment=bool(RECRUIT.search(title+" "+body[:240]))
        # A rule using an event as a date cutoff does not describe the event.
        if source["rule"] or (BOUNDARY.search(body) and not titled):
            return -125,False,[],False,"규정·시점 단서"
        if source["news"] or recruitment or NOTICE.search(title) and not (STORY.search(title) and detail):
            return points-60,False,[],False,"모집·공지"
        if announcement and not (titled and detail):
            return points-48,False,[],False,"모집·공지"
        if derived:
            return points-60,False,[],False,"파생 자료"
        if not (titled or linked or detail or story or weight>=6):
            return points-30,False,[],False,"단순 언급"
        if len(body.strip())<10 and not detail:
            return points-65,False,[],False,"짧은 언급"
        if titled:points+=38
        if detail:points+=25
        if titled and not recruitment and not announcement and not detail and not story and not facts:
            note="본문·설명"
        if story and not (titled or detail or linked or weight>=6):
            return points-40,False,[],False,"관련 단서"
    elif topic=="schedule" and (source["news"] or announcement):
        points+=44
        note="모집·일정"
    elif topic in {"group","character","species","rp","lore"} and weight<0:
        return points-40,False,[],False,"보조 자료"
    return points,primary,facts,story,note

def diversify(items,topic):
    """Compare different threads before a prolific parent fills the context."""
    if not items:return []
    if topic=="event":
        main=[d for d in items if d["primary"] and not d["derived"]]
        if main:
            # A verified story should stand on its own. Keep cross-post references
            # for discovery, not copied boilerplate from rules and sign-ups.
            first_party=[x for x in main if not x.get("member_event") and
                         (x["label"] in {"이벤트","승인된 정사"} or x["trust"].startswith("운영 분류"))]
            return [x for x in main if not x.get("member_event")] if first_party else main
        # Keep a small number of leads only. Do not treat them as a story.
        return [d for d in items if d["relation"]!="규정·시점 단서"]
    if topic in {"character","group","species","lore","rp"} and any(x["primary"] for x in items):
        return [x for x in items if x["primary"] or x["relation"]!="보조 자료"]
    return items
