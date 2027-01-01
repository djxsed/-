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


SCHEDULE = re.compile(r"언제|몇\s*시|일정|신청|참[가여]\s*(?:법|방|하|할|해)|접수|모집|기한|공지|마감|링크|어디서")
STORY = re.compile(r"줄거리|스토리|결말|사건|전개|내용|어떤\s*이벤트|엔딩|서사|배경|정체|왜|무슨\s*일")
NARRATIVE = re.compile(r"겨루|줄거리|스토리|사건|전개|결말|배경|이야기|서사|작전|구출|추적|구조|탐사|탈출|저지|막아|벌어|전투|싸우|폭발|침공|전쟁|패배|승리|진실|수사|조사|실종|사라|수색|침입|격돌|최후|엔딩|미션|모험|생존|잠입|배신|공격|발견|추리|기억|정체|목표|시놉시스|임무|반전|대결")
NOTICE = re.compile(r"모집|마감|개최\s*(?:안내|예정)|신청|정원|공지|접수|일정|참가자|시간표|알림|참여\s*방법|참가\s*방법")
DETAIL = re.compile(DETAIL.pattern + "|" + NARRATIVE.pattern + "|인물|본인|목표|구성|소속|체질|관계|목적|조직|역할|성격|과거|약점|제약|한계|대가|특기|직책|비밀|기술|스킬|고유|창설|설립|출신|단체|대표|직업|특징|약점|무기|대장")
PROFILE = ("character","group","species","event","lore")
FIELDS = {
    "character": ("소속|직책|역할|직업|학년|속해|소속된|출신", "성격|성향|태도|말투|성품", "기술|능력|스킬|특기|무기|다루|사용한다|조작", "제약|단점|한계|약점|대가|반동|제한|부작용", "과거|사연|배경|서사|이력|출생|태어", "목표|목적|동기", "관계|친구|가족|동료", "외형|생김새|모습"),
    "group": ("목적|목표|임무|활동|역할", "본거지|위치|거점", "창설|설립|역사|기원|시작", "대표|조직|단원|수장|구성|구조|멤버", "갈등|관계|적대|동맹"),
    "event": ("발단|계기|배경|시작|사건|실종", "목표|목적|임무|작전|탐사|저지|조사|구출", "전개|과정|전투|추적|전쟁|도중", "결말|결과|엔딩|종결|끝났|승리|패배|최후", "영향|여파|이후|변화"),
    "species": ("외형|생김새", "기원|유래|탄생", "특징|특성|체질|능력", "약점|한계", "분포|서식|생태|사회"),
    "lore": ("배경|기원|역사|유래|연표", "작동|원리|구조|특징", "영향|결과|변화|여파")
}
NOISE.update("캐야 캐인가 캐인가요 캐인지 캐야요 목표 성격 인물 특성 능력치 과거사 과거 이력 특징 소속 성향 직책 서사 한계 약점 제약 대가 기원 유래 역사 배경 활동 목적 관계 등장인물 참여자 구성 외형 기술 스킬 멤버 내용 일정 모집 참가 신청 기간 방법 알려 설명해 자세하게 구체적으로 전부 상세히 전체 자세한 알려주세요 요약해줘 종족 설정 세계관 정보 줄거리 스토리 엔딩 결말 정체 조직 중요한 포스트 댓글 스레드 관련 소식 알려줄래 대해선 언제 어디서 끝났 어떻게 어때".split())


def category(q):
    forced = re.fullmatch(r"「[^」]+」 (이벤트|모집 일정|캐릭터|집단|종족|서버정보|세계관|규정|역극)",q)
    if forced:
        return {"이벤트":"event","모집 일정":"schedule","캐릭터":"character","집단":"group",
                "종족":"species","서버정보":"server","세계관":"lore","규정":"rule","역극":"rp"}[forced[1]]
    if BOT.search(q):
        return "bot"
    if re.search(r"규칙|규정|금지|위반|경고|제재|허용|제한\s*횟수|신청\s*(?:양식|기준)|심사\s*기준", q):
        return "rule"
    if EVENT.search(q) or re.search(r"줄거리|엔딩|시놉시스|시즌.+결말|시리즈|본편|외전|정사.{0,10}사건",q):
        return "schedule" if SCHEDULE.search(q) and not STORY.search(q) else "event"
    if re.search("집단|세력|조직|동아리|길드|단체|진영",q) and not re.search("캐릭터|캐릭|캐신|프로필",q):
        return "group"
    if re.search("캐릭터|캐릭|캐신|프로필|과거사|인물|성격|누구|어떤 캐",q):
        return "character"
    if SPECIES.search(q):
        return "species"
    if re.search("집단|세력|조직|동아리|길드|단체|진영|협회",q):
        return "group"
    if re.search("능력|소속|약점|특기|직책|주연", q):
        return "character"
    if re.search("세계관|역사|연표|기원|시간선|시점|설정|유래|지명|시대", q):
        return "lore"
    if re.search("공지|발표|일정|모집|마감",q):
        return "schedule"
    if re.search("서버|인증|채널|이용법|입장|역할|문의|레벨|보상",q):
        return "server"
    if re.search("역극|지문|회차|턴제",q):
        return "rp"
    return ""


def application_match(topic, cid):
    from .forums import CAST, GROUP
    return not topic or (topic=="character" and cid==CAST) or (topic=="group" and cid==GROUP)


def focus_words(q):
    if sensitive(q) or FORBID.search(q):
        return []
    if re.fullmatch(r"「[^」]+」 (이벤트|모집 일정|캐릭터|집단|종족|서버정보|세계관|규정|역극)",q):
        return [norm(q[1:q.index("」")])]
    raw = terms(q, limit=10)
    if not raw:
        return []
    quoted = [m[1].strip() for m in QUOTE.finditer(norm(q)) if m[1].strip() in raw]
    if quoted:
        return quoted
    cleaned = [w for w in raw if w not in NOISE and not re.fullmatch(
        r"진행한|진행된|개최한|개최된|공식|작년|지난해|예전에|열렸던|관련된|관련한|줄거리|스토리|시놉시스|설명글|배경|내용물|이야기|자세한|대해서|관한|관해|간단히|자세히|정리|요약|내용|소개|개요|정보|바탕|중심|추천|다루|어떤지|안건|무얼|뭐임|알려줘요|설명좀|찾아줘|대해선", w)]
    topic = category(q)
    if topic in PROFILE or (topic=="schedule" and EVENT.search(q)):
        cleaned = [w for w in cleaned if not re.fullmatch(
            r"(?:소속|능력|과거사|성격|관계|약점|목표|스킬|배경|특징|한계|기술|활동|기원|결말|일정|모집|참가|신청|기간|조건|방법|이야기|엔딩|줄거리|스토리|설정|집단|세력|조직|캐릭터|캐릭|인물|세계관|종족|누구|정보|댓글|포스트)(?:이랑|랑|이나|하고|까지|부터|도|과|와|은|는|이|가|에|에서|의|을|를|인지|인가요|야|인가|이야|지|였.*)?|(?:정리해|포함해|알려|궁금|자세히|설명해|구체적|어떻|어떤|무엇|뭔|뭐|어디|누구|열리|열려|끝나|끝났|어떡|참여하|모집하|신청하).*",w)]
        # 명사 내부의 조사를 잘못 잘라낸 경우 원래 표기를 복원한다.
        direct = re.search(r"([가-힣a-z0-9]{2,30}?)(?:이?라는|이?란|의)\s*(?:캐릭터|캐릭|인물|집단|단체|세력|이벤트|종족|능력|과거사|소속|성격|세계관|기원|약점|설정|줄거리|참가|모집)",norm(q))
        if direct and direct[1] not in NOISE:
            cleaned = [direct[1] if direct[1].startswith(w) else w for w in cleaned]
            if not cleaned:
                cleaned=[direct[1]]
        # 분류어와 시리즈 공통 접두사 대신 실제 제목을 우선한다.
        cleaned = [w for w in cleaned if not re.fullmatch(
            r"(?:이벤트|종족|캠페인|행사)(?:야|이야|니|인가|인지|에요|예요|일까|이었|인가요|였.*|이었.*|라는|라던데|로|란)?|(?:어땠|알려|관해|소개해|궁금|되었|설명해|말해).*", w)]
        suffix = re.split(r"[:：]", norm(q))[-1]
        if suffix != norm(q):
            sub = [w for w in cleaned if w in suffix]
            if sub:
                cleaned = sub
        # "제목이라는 이벤트"에서 뒷부분의 요청어를 검색 필수어로 만들지 않는다.
        marker = re.search(r"(?:이?라는|이?란)\s*(?:이벤트|행사|캠페인|종족|캐릭터|집단|세력|조직|단체)", norm(q))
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
        if label=="공지" or NOTICE.search(name):
            return 1
        return 10 if label in ("이벤트","유저이벤트") else 8 if EVENT.search(name) else 6 if label in ("승인된 정사","역극") else 0
    routes = {
        "schedule": (("공지","서버정보"), "공지|발표|일정|모집|소식", ("이벤트","유저이벤트")),
        "character": (("캐릭터 신청서","캐릭터"), "캐신|캐릭터|관캐|통과방|인물|프로필", ("신청서","유저사례")),
        "group": (("집단 개설 신청서","집단"), "집단|단체|조직|세력", ("신청서","세계관")),
        "species": (("종족",), "종족|생물", ("세계관","유저사례")),
        "lore": (("세계관","승인된 정사"), "설정|연표|세계관|역사", ("종족","역극")),
        "server": (("서버정보","FAQ"), "필독|안내|인증|서버정보", ("규정","공지","질문 기준")),
        "rule": (("규정","심사"), "규칙|규정|판정|필독", ("FAQ","질문 기준")),
        "rp": (("역극","승인된 정사"), "역극|회차", ("이벤트","유저이벤트")),
        "bot": (("FAQ","질문 기준"), "사용법|명령어", ("공지",)),
    }
    if kind in routes:
        labels,rx,alternates = routes[kind]
        return 10 if label in labels else 8 if re.search(rx,name) else 5 if label in alternates else 0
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
    if category(q)=="event" and NOTICE.search(text) and not NARRATIVE.search(text):
        return False
    if category(q) not in PROFILE or not words:
        return bool(detail)
    if not specific(words, text):
        return False
    return len(detail) >= 12 or (len(detail) >= 6 and bool(DETAIL.search(text) or
        re.search("진행|구출|결말|참여|협력|추적|목적|전투|생존|공격|탈출|종족|이벤트",text)))
