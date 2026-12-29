"""공개 질문 자료를 항목 단위로 골라 SLM 입력을 제한한다."""

import re
from functools import lru_cache

FRIENDLY = "부드러운 해요체로 먼저 결론부터 알려 주고 필요한 경우 다음 행동을 한 가지 짚어 주세요. 형식적인 인사와 추궁은 피하고 어려운 말은 풀어 써요."
TOPICS = {
    1: "세계관|시간선|레볼|종족|년도|시점",
    2: "세력|협회|하람고|엘라시온|aml",
    3: "등급|하위|중위|상위|총합",
    4: "스탯|체력|속도|지능|냉철|힘",
    5: "스킬|위력|기술|쿨타임",
    6: "캐신|캐릭터|캐검|심사",
    7: "오리진",
    8: "레벨|보상|경험치",
    9: "역극|활동|지문",
    10: "교칙|학생회",
    11: "규칙|경고|주의|처벌|제재|욕설|도배|차단|타임아웃|분쟁|협박|비난|회피|위반|노쇼|난입|개인정보|금지|수위|장난|이의|동시|제재|피폐|홍보|창작|저작권|필독|도배|정치|차별",
    12: "링크|주소",
    13: "npc|캐시|요금|응답|버그|기억|사용|봇|명령|사용법|티켓|이벤트|검사|질문|이의|자동화|수정|신청|오류|버튼|/",
}


@lru_cache(maxsize=4)
def sections(raw):
    parts = re.split(r"(?m)(?=^\[\d+\. )", raw)
    return {
        int(m[1]): s.strip("━ \n") for s in parts if (m := re.match(r"\[(\d+)\.", s))
    }


def select(raw, q):
    from .knowledge import tokens

    docs = sections(raw)
    if not docs:
        return raw[:3800]
    keys = tokens(q)

    def rank(n):
        return (
            bool(re.search(TOPICS.get(n, "(?!)"), q, re.I)),
            len(keys & tokens(docs[n])),
            n == 13,
        )

    scored = sorted((n for n in docs if n), key=rank, reverse=True)
    best = [n for n in scored if any(rank(n)[:2])][:3] or [13]
    blocks = [docs.get(0, "")[:540]]
    for n in best:
        if n not in docs:
            continue
        bits = re.split(r"(?m)(?=^■)", docs[n])
        if len(docs[n]) > 1650 and len(bits) > 1:
            bits = [
                bits[0],
                *sorted(bits[1:], key=lambda b: len(tokens(b) & keys), reverse=True),
            ]
        blocks.append("".join(bits)[:1850])
    return "\n".join(blocks)[:4100] or raw[:2100]
