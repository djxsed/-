"""질문에서 찾을 대상과 자료 종류를 분리한다. 특정 행사나 종족 이름을 하드코딩하지 않는다."""
from __future__ import annotations
import re
from .discovery import norm, terms, QUOTE, FORBID
from .visibility import sensitive

BOT = re.compile(r"(?:봇|엘라시온|명령어|/질문).{0,55}(?:기능|응답|정확도|버그|사용법|명령어|오류|개선|모델|설정법)|질문.{0,15}(?:정확도|기능|성능)")
EVENT = re.compile("이벤트|캠페인|행사|시나리오")
SPECIES = re.compile("종족|종류의 생물|종족설정")
CATALOG = re.compile("순서표|순서도|순서 목록|시간선|연표|일람|목차|목록|타임라인|참고 순서")
DETAIL = re.compile("개요|줄거리|스토리|진행 방식|사건|배경|특징|특성|생태|외형|기원|능력|살아|살고|시작된|기반으로|개최|이야기|서사|겨루|참가")
NOISE = set("종족 종족명 이벤트 축제 행사 어떤 무슨 인가요 인가 뭔가요 뭔지 이게 뭐야 무얼 설명 소개 간략히 내용 대한 대해 알려줘 알려줄 알려주라 설명해줘 궁금해 정리해줘 하는 캐릭터 캐릭 집단 단체 능력 오너 누구 프로필 세력 설정 개요".split())


def compact(s):
    return re.sub(r"[^가-힣0-9a-z]+", "", norm(s))


def category(q):
    if BOT.search(q):
        return "bot"
    if SPECIES.search(q):
        return "species"
    if EVENT.search(q):
        return "event"
    return ""


def focus_words(q):
    if sensitive(q) or FORBID.search(q):
        return []
    raw = terms(q, limit=10)
    if not raw:
        return []
    quoted = [m[1].strip() for m in QUOTE.finditer(norm(q)) if m[1].strip() in raw]
    if quoted:
        return quoted
    cleaned = [w for w in raw if w not in NOISE]
    if category(q) in {"event", "species"}:
        # 분류어와 시리즈 공통 접두사 대신 실제 제목을 우선한다.
        cleaned = [w for w in cleaned if not re.fullmatch(
            r"(?:이벤트|종족|캠페인|행사)(?:인가|인지|에요|예요|일까|이었|인가요)?|(?:어땠|알려|관해|소개해|궁금|되었|설명해|말해).*", w)]
        suffix = re.split(r"[:：]", norm(q))[-1]
        if suffix != norm(q):
            sub = [w for w in cleaned if w in suffix]
            if sub:
                cleaned = sub
        if not cleaned:
            return []
    return sorted(cleaned, key=lambda x:norm(q).find(x)) if cleaned else raw


def channel_weight(q, label, name):
    kind = category(q)
    if kind == "event":
        return 5 if label in ("이벤트","유저이벤트") else 4 if EVENT.search(name) else 1 if label=="공지" else 0
    if kind == "species":
        return 6 if SPECIES.search(name) else 4 if label in ("세계관","유저사례") else 2 if "설정" in name else 0
    if kind == "bot":
        return 5 if label in ("FAQ","질문 기준") else 0
    return 0


def match_score(words, text):
    value = compact(text)
    if not words or not value:
        return 0
    pieces = [compact(w) for w in words if compact(w)]
    if not pieces:
        return 0
    return sum(len(w) for w in pieces if w in value) + (24 if "".join(pieces) in value else 0)


def specific(words, text):
    head = [compact(w) for w in words[:2] if compact(w)]
    return bool(head and all(w in compact(text) for w in head))


def descriptive(q, body, words):
    if category(q) not in ("event","species") or not words:
        return True
    if not specific(words, body):
        return False
    if CATALOG.search(body) and not CATALOG.search(q) and not DETAIL.search(body):
        return False
    detail = re.sub(r"\[[^\]]{1,70}\]", "", body)
    for w in words:
        detail = detail.replace(w, "")
    if re.search(r"(?:아래|하단|댓글|본문|링크).{0,10}(?:확인|참고|봐|보세요)|(?:자세한|상세).{0,8}아래|작성\s*중|추후\s*공개",detail) and not DETAIL.search(detail):
        return False
    return bool(DETAIL.search(detail) and len(compact(detail))>=7 or len(compact(detail))>=12)
