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
    cleaned = [w for w in raw if w not in NOISE and not re.fullmatch(
        r"관련된|관련한|줄거리|스토리|시놉시스|설명글|배경|내용물|이야기|자세한|대해서|관한|관해|간단히|자세히|정리|요약|내용|소개|개요|정보|바탕|중심|추천|다루|어떤지|안건|무얼|뭐임|알려줘요|설명좀|찾아줘|대해선", w)]
    if category(q) in {"event", "species"}:
        # 분류어와 시리즈 공통 접두사 대신 실제 제목을 우선한다.
        cleaned = [w for w in cleaned if not re.fullmatch(
            r"(?:이벤트|종족|캠페인|행사)(?:인가|인지|에요|예요|일까|이었|인가요|였.*|이었.*|라는|라던데|로|란)?|(?:어땠|알려|관해|소개해|궁금|되었|설명해|말해).*", w)]
        suffix = re.split(r"[:：]", norm(q))[-1]
        if suffix != norm(q):
            sub = [w for w in cleaned if w in suffix]
            if sub:
                cleaned = sub
        # "제목이라는 이벤트"에서 뒷부분의 요청어를 검색 필수어로 만들지 않는다.
        marker = re.search(r"(?:이?라는|이?란)\s*(?:이벤트|행사|캠페인|종족)", norm(q))
        if marker:
            names = [w for w in cleaned if w in norm(q)[:marker.start()]]
            if names:
                cleaned = names
        if not cleaned:
            return []
    return sorted(cleaned, key=lambda x:norm(q).find(x)) if cleaned else raw


def channel_weight(q, label, name):
    """분류어는 채널 선정에만 쓴다. 키워드가 없는 글에 점수를 주지 않는다."""
    kind = category(q)
    if kind == "event":
        return 7 if label in ("이벤트","유저이벤트") else 6 if EVENT.search(name) else 4 if label in ("공지", "승인된 정사") else 0
    if kind == "species":
        return 7 if SPECIES.search(name) else 5 if label in ("세계관","유저사례") else 3 if "설정" in name else 0
    if kind == "bot":
        return 5 if label in ("FAQ","질문 기준") else 0
    for pattern, labels in (
        ("신청서|캐신|캐릭터|집단|소속|프로필", ("신청서","캐릭터 신청서","집단 개설 신청서")),
        ("규칙|규정|경고|처벌|금지|제재", ("규정","FAQ","심사")),
        ("세계관|시점|연표|설정|역사", ("세계관","승인된 정사")),
        ("공지|일정|발표|기간", ("공지",)),
        ("역극|지문|회차", ("역극","승인된 정사")),
        ("잡담|여론|반응|채팅|대화", ("유저소통",)),
    ):
        if re.search(pattern,q) and label in labels:
            return 6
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


ORDER = re.compile(r"순서|연표|타임라인|시간선|일람|목록|목차|전후|먼저|다음\s*(?:편|작|이벤트)")
ARROW = re.compile(r"(?:[-=]+>|[→⇒➜➝▶➔⟶]|\s>\s)")
QUESTION = re.compile(
    r"(?:[?？]+|뭐야|뭐임|뭔가요|뭔지|무엇인가요|알려\s*(?:줘|주세요|주라|줄래)|"
    r"궁금(?:해|합니다|해요)|설명해\s*(?:줘|주세요)|인가요|있나요|맞나요|찾아줘|아시는\s*분)[\s.!~ㅋㅎ]*$"
)
HEADER = re.compile(r"^\s*\[(?:[^\]\n]{0,55}(?:참고|증명|승인 여부|공개 대화|근거 아님)[^\]\n]{0,38})\]\s*")
REQUEST_ONLY = re.compile(r"모르겠|알 수 없|확인하기 어려|자료.{0,10}(?:부족|없어)|작성\s*중|추후\s*공개")
POINTER = re.compile(r"(?:아래|하단|댓글|본문|링크).{0,10}(?:확인|참고|봐|보세요)|(?:자세한|상세).{0,8}아래")


def content_only(body):
    return HEADER.sub("", norm(body)).strip(" \\ˋ\x60*_")


def unusable(q, body):
    """순서 질문 외에는 나열만 있는 글을 버린다. 질문에 답이 붙은 FAQ는 유지한다."""
    text = content_only(body)
    if not text or compact(q) == compact(text):
        return True
    if re.search(r"(?:어떤|무슨)\s*(?:행사|이벤트|종족)(?:인지|인가|야|일까|인가요)?[.!~ ]*$",text):
        return True
    if QUESTION.search(text) and not re.search(r"(?im)^\s*(?:답변|a)[.：:]\s*\S", text):
        return True
    if not ORDER.search(q) and (ARROW.search(text) or
            (category(q) in ("event", "species") and CATALOG.search(text))):
        rest = " ".join(line for line in text.splitlines()
                        if not ARROW.search(line) and not CATALOG.search(line))
        if not rest and CATALOG.search(text) and not ARROW.search(text):
            return len(compact(text))<24 or not DETAIL.search(text)
        if len(compact(rest)) < 12 or not DETAIL.search(rest):
            return True
    return False


def descriptive(q, body, words):
    text = content_only(body)
    if unusable(q, text):
        return False
    if ORDER.search(q) and (ARROW.search(text) or CATALOG.search(text)):
        return True
    detail = compact(text)
    for w in words:
        detail = detail.replace(compact(w), "")
    if REQUEST_ONLY.search(text) or (POINTER.search(text) and len(detail)<36):
        return False
    if category(q) not in ("event","species") or not words:
        return bool(detail)
    if not specific(words, text):
        return False
    return len(detail) >= 12 or (len(detail) >= 6 and bool(DETAIL.search(text) or
        re.search("진행|구출|결말|참여|협력|추적|목적|전투|생존|공격|탈출|종족|이벤트",text)))
