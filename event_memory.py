"""장소별 진행 기록. 진행이 확정되기 전에는 회차나 장소의 기억을 바꾸지 않는다."""

from __future__ import annotations

import re

from ai import digest

from .event_acting import can_speak
from .event_continuity import snapshot
from .event_performance import _key, _overlap, battle_context, past_actions
from .event_scene import safe_fragment, staged
from .event_style import MARKER, QUOTED, action_only, outcomes, sound_only, take_order

MEMORY_RULE = """화자_구분은 현재 접수의 원문 행 번호 기준이다. 이번_지문은 참가자들이 쓴 글이다. 각 행의 나·내·나는 그 행의 화자이고, roles 안의 나는 그 roles.name이다. 지문 속 인용·효과음·다른 참가자에게 건넨 말은 내 대사가 아니다. 직전 장면, 과거 주연의 대사나 설정 예문을 방금 들은 말로 오인해 대답하지 않는다.
확정_제약은 마지막 공개 상태다. 자세·물건·부상에 변화가 있으면 그 원인과 과정부터 쓴다. 처리한 공격을 다시 판정하지 않는다. 시야가 가려지면 소리와 마지막 위치로 대응한다. 발소리만으로 주인이나 의도를 단정하지 않는다.
접수_공격후보와 이번_변화의 번호는 압축 전 원문 기준이다. 접수_공격후보가 비었으면 새 공격이 있다는 근거부터 원문에서 확인한다. 기록은 과거의 순서와 제약을 확인할 때만 쓴다. 가장 최근 사실과 이번_지문이 앞선 자세·위치·관계를 갱신한다.
기록의 접수·언급 주제는 관찰 후보이고 결과는 게시된 장면이다. 이번_변화는 원문을 찾아갈 행 번호와 관찰 후보이다. 대사·추측·준비·시도를 성공한 사건으로 확정하지 않는다. 원문이 우선한다.
새로운 화자가 끼어들거나 구조, 인계, 합류, 거리 변화가 일어나면 그 때문에 주연의 판단이나 행동이 실제로 바뀌어야 한다. 참가자끼리 주고받은 말을 자기에게 한 질문으로 오해하지 않는다.
이미 해결된 공격을 다시 막지 않는다. 남은 부상은 전술을 바꾸는 제약이다. 새 충돌 없이 이전 방어, 효과음, 수치, 대사를 재생하지 않는다. 먼저 공격할 때는 새 행동으로 쓴다.
note에는 이번에 실제로 달라진 인물별 위치·상태, 관계·목표, 물건의 주인과 미결 약속만 짧게 쓴다. 기존 요약을 복사하거나 미공개 계획을 쓰지 않는다."""

# 역할 이름과 관찰 종류만 남긴다. Discord 댓글 본문이나 화자 ID를 새로 보관하지 않는다.
_CHANGES = (
    (
        "구조·받침",
        r"부축|구해(?:주|드|낸|줬)|구출|구조한|업어|끌어안|끌어내|(?:몸|동료|쓰러진 이|환자)[을를]?\s*받[치쳐]",
    ),
    ("내려놓음", r"내려\s*놓|내려\s*준|내려\s*주|지면에\s*세운"),
    (
        "거리 벌림",
        r"거리[가를]?\s*(?:벌|멀|넓)|뒤로\s*물러|뒷걸음|뒤로\s*빠|떨어져\s*서",
    ),
    ("거리 좁힘", r"거리[가를]?\s*(?:좁|줄)|다가간|접근한"),
    (
        "등장·지원",
        r"등장|난입|나타나|나타난|합류|가세|지원군|뛰어든|실루엣이\s*(?:나오|드러)",
    ),
    ("퇴장·이동", r"퇴장|떠난|사라[지진]|이동한|들어선|도착|빠져나"),
    ("준비", r"준비\s*운동|자세를\s*(?:잡|고쳐)|준비한|준비를"),
    ("연대·협상", r"동맹|동료|휴전|화합|협력|협상|결별|배신"),
    ("회복·처치", r"치료(?!법)|회복(?!력)|지혈|수리|응급처치"),
    ("인계·소유", r"건네|건넨|건넸|넘겨|빼앗|가져간|맡긴|돌려준"),
    (
        "이전 충돌의 여파",
        r"상쇄[된됐]|(?:참격|일격|공격|검격)을\s*(?:대응해낸|받아낸|막아낸|피해낸)|이미\s*끝난",
    ),
    ("미결 약속·목표", r"계약|약속|맹세|목표|거래|거절|요구|제안"),
    ("시야 제한", r"시야.{0,10}(?:차단|가리|가린|막|닫)|앞이 보이지 않|눈앞.{0,8}가려"),
    ("한 명만 관찰", r"(?:단\s*)?한\s*명만\s*보|혼자만\s*보|만이?\s*모습을\s*보"),
    (
        "소리 단서",
        r"발소리|발걸음.{0,8}소리|(?:소음|소리).{0,8}들려|달려가.{0,12}(?:소음|소리)",
    ),
    ("회상·단서", r"회상|기억|참사|데자뷰|단서|과거의|잔재|그때"),
)
_UNCERTAIN = re.compile(
    r"듯(?:이)?\s*보|(?:것|거)\s*같|착각|환영일|보일\s*뿐|인\s*척|아마도|지도\s*모|가정하면|만약|실패|하지\s*않|하지\s*못|지\s*못했|려(?:다|고|는|던)|시도|하려\s*한다|기\s*직전|않았다"
)
_CHANGE_PATTERNS = [(tag, re.compile(pattern)) for tag, pattern in _CHANGES]
_PIN = re.compile(
    r"구조·받침|내려놓음|인계·소유|도망|전달|약속|계약|협력|동료|휴전|동맹|배신|목표|대가|조건|정체|단서|유물|열쇠|증거|소유|양도|건네|맡기|빼앗|사망|부상|경련|골절|회복|수리|봉인|해방|구출|합류|인계|도착|이동|결별|퇴장|사라진|고백|약점|치료"
)
_CRITICAL = re.compile(
    r"등장|합류|개입|서막|시작|도입|목표|미션|핵심|퇴장|전용|일 때만|해야만|인 경우|금물|봉쇄|재발동|불가능|해제|일회용|반드시|절대|금지|불가|제한|예외|조건|규칙|전제|미공개|비공개|결말|승리|패배|재사용|쿨타임|약점|비용|대가|봉인|트리거|해야\s*한|하면\s*안|할 수 없|중요|고정|^\s*\d+화"
)
_ENTRY = re.compile(
    r"등장|합류|난입|참전|트리거|출현|개입|[0-9]+화|초반|중반|후반|호출|소환"
)
_PRIVATE = re.compile(
    r"https?://|<[@#]|[0-9]{15,}|비공개|운영진|미공개|메타|시스템\s*프롬프트|배역[a-f0-9]{10}|참여자[a-f0-9]{10}"
)
_MARKS = re.compile(r"[\x60ˋ][^\x60ˋ\n]*[\x60ˋ]|〔[^〕\n]*〕|[*_#~]")
_WORDS = re.compile(r"[가-힣a-zA-Z0-9]{2,}")
_SUFFIX = re.compile(
    r"(?:에게서|에게|한테|으로|에서|부터|까지|처럼|에도|이나|[의은는이가을를에와과])$"
)
_IGNORE = {
    "한다",
    "있다",
    "않는",
    "이번",
    "그가",
    "자신",
    "다시",
    "그때",
    "그대로",
    "함께",
    "있던",
    "향해",
    "같은",
    "위력",
    "지문",
    "그런",
    "것을",
    "했다",
    "장소",
    "보고",
    "사용",
    "이후",
}


def terms(text):
    result = set()
    for word in _WORDS.findall(text.lower()):
        if len(word) > 2:
            word = _SUFFIX.sub("", word)
        if len(word) >= 2 and word not in _IGNORE:
            result.add(word)
    return result


def _speaker(row):
    name = row.get("화자", "")
    match = re.fullmatch(r"배역[a-f0-9]{10}\((.+)\)", name)
    if match:
        name = match[1]
    if re.fullmatch(r"참여자[a-f0-9]{10}", name) or _PRIVATE.search(name):
        return ""
    return name[:36].strip()


def participants(lines):
    """일반 메시지 화자도 같은 묶음 안에서 구별한다. 원문이나 ID를 저장하지 않는다."""
    aliases = {}
    return [
        _speaker(row)
        or aliases.setdefault(row.get("화자", ""), f"참가자{len(aliases) + 1}")
        for row in lines
    ]


def intake(lines, profile):
    """현재 접수의 인물과 행동을 순서대로 색인한다. 짧은 사건을 긴 댓글 중간에서도 찾는다."""
    people = list(dict.fromkeys(n for row in lines if (n := _speaker(row))))
    entries = []
    for index, row in enumerate(lines, 1):
        who = _speaker(row)
        text = row["지문"]
        visible = action_only(text).replace(chr(96), "")
        # "사라진 듯 보인다"와 퇴장, 구조 시도와 성공을 구분한다.
        clauses = re.split(r"[,，.!?。\n]", visible)
        certain = "\n".join(c for c in clauses if not _UNCERTAIN.search(c))
        actions = [tag for tag, pattern in _CHANGE_PATTERNS if pattern.search(certain)]
        if any(
            _UNCERTAIN.search(c) and any(p.search(c) for _, p in _CHANGE_PATTERNS)
            for c in clauses
        ):
            actions.append("추정·시도·불발(미확정)")
        actions.extend(outcomes(text))
        if (
            "퇴장·이동" in actions
            and re.search(
                r"(?:옆|뒤|측면|앞|배후|사각)(?:으?로|을|를|까지)?\s*이동", certain
            )
            and not re.search(r"퇴장|떠난|빠져나", certain)
        ):
            actions[actions.index("퇴장·이동")] = "위치 변경"
        targets = [n for n in people if n != who and n in visible]
        for target in targets:
            obj = re.escape(target) + r"[을를]\s*"
            if re.search(obj + r"내린다", certain) and "내려놓음" not in actions:
                actions.append("내려놓음")
            if (
                re.search(obj + r"(?:받치|받쳐)", certain)
                and "구조·받침" not in actions
            ):
                actions.append("구조·받침")
        # 따옴표 속 언급은 사건의 성립과 구분한다. 물건·사건의 주제어만 별도 색인한다.
        discussed = QUOTED.findall(text)
        if any(_PIN.search(x) for x in discussed):
            actions.append("관련 발언")
        topics = list(
            dict.fromkeys(
                re.findall(
                    r"열쇠|유물|단서|목걸이|반지|증거|봉인|암호|계약|휴전|동료|협력|약속|배신|목표|거래|회복(?!력)|부상|참사|사망",
                    text,
                )
            )
        )
        if index in profile["공격후보_행번호"]:
            actions.append("새 공격 후보")
        if index in profile["답할_행번호"]:
            actions.append("질문·요청")
        if not actions:
            continue
        entries.append(
            {
                "행": index,
                "화자": who or "참가자",
                "변화": actions,
                **({"언급": targets[:4]} if targets else {}),
                **({"주제": topics[:5]} if topics else {}),
            }
        )
    return entries


def _facts(text):
    """공개 문장에서 서식을 제거하고 상태·선택·결과만 남긴다. 대사를 연기 예문으로 넘기지 않는다."""
    for raw in text.splitlines():
        if _PRIVATE.search(raw) or not safe_fragment(raw, len(raw)):
            continue
        action = _MARKS.sub("", past_actions(raw)).strip(' -“”"')
        for sentence in re.split(r"(?<=[.!?。])\s+", action):
            if len(sentence) >= 5:
                # 끝을 자르면서 부정·실패를 반대로 저장하지 않는다.
                compact = (
                    sentence
                    if len(sentence) <= 160
                    else sentence[:76] + " … " + sentence[-76:]
                )
                yield ("미확정 · " if _UNCERTAIN.search(sentence) else "") + compact
        for quote in QUOTED.findall(raw):
            if _PIN.search(quote) or re.search(
                r"대신|약속|고른|부탁|하겠|하자|거절|원해|싫어|동의", quote
            ):
                content = _MARKS.sub("", quote[1:-1])
                yield "주연 본인 발언 · " + (
                    content
                    if len(content) <= 100
                    else content[:46] + " … " + content[-46:]
                )


def _select(items, keywords, budget, *, last=1):
    """선택은 관련도와 핵심 제약으로, 출력은 원래 순서로 유지한다."""
    if not items:
        return []
    scores = []
    for i, line in enumerate(items):
        score = 5 * len(terms(line) & keywords) + 3 * bool(_PIN.search(line))
        if i >= len(items) - last:
            score += 8
        scores.append((score, i))
    kept = set()
    for _, i in sorted(scores, reverse=True):
        if len(items[i]) + 1 <= budget:
            budget -= len(items[i]) + 1
            kept.add(i)
    return [x for i, x in enumerate(items) if i in kept]


def _summary(messages):
    groups = {}
    for name, text in messages:
        if name:
            groups.setdefault(name, []).extend(_facts(text))
    rows = []
    for name, parts in groups.items():
        selected = _select(
            list(dict.fromkeys(parts)), set(), max(180, 510 // len(groups))
        )
        if selected:
            rows.append(name + " · " + " / ".join(selected))
    return rows


def _event_tags(index):
    return list(
        dict.fromkeys(
            row["화자"]
            + (" → " + ", ".join(row["언급"]) if row.get("언급") else "")
            + " · "
            + ", ".join(row["변화"])
            + (" (언급 주제 " + ", ".join(row["주제"]) + ")" if row.get("주제") else "")
            for row in index
        )
    )


def remember_turn(e, r, p):
    """선작성·재작성 때는 호출하지 않는다. 전송과 접수 공지가 완료된 경우에만 한 번 반영한다."""
    if not any(name for name, _ in p["messages"]):
        return
    key = f"{e.episode}화 {r.turns + 1}턴"
    story = r.story
    if story.get("last") == key:
        return
    # 새로 만든 연기만 최근 몇 턴 동안 메시지 ID에 연결한다. 참가자 원문은 보관하지 않는다.
    if p.get("posted"):
        posts = story.setdefault("posts", [])
        posts.append(
            {
                "turn": key,
                "before": snapshot(e, r),
                "rows": [
                    [p["posted"].get(str(j), 0), name, body]
                    for j, (name, body) in enumerate(p["messages"])
                ],
            }
        )
        while len(posts) > 1 and (
            len(posts) > 8
            or sum(len(body) for item in posts for _, _, body in item["rows"]) > 20000
        ):
            posts.pop(0)
    story["physical"] = snapshot(e, r, p["messages"])
    said = story.setdefault("said", [])
    said.append(
        [
            h
            for name, text in p["messages"]
            if name in e.cast
            for h in _voices(name, text)
        ][:48]
    )
    del said[:-4]
    notes = story.setdefault("timeline", [])
    anchors = story.setdefault("anchors", [])
    changes = _event_tags(p.get("changes", []))
    actors = _summary(p["messages"])
    if not notes and (r.recent or r.public_log) and not r.entry:
        older = list(_facts(r.public_log or r.recent))
        legacy = {"시점": "이전 기록", "결과": _select(older, set(), 410, last=2)}
        if r.note:
            legacy["연출용"] = r.note[:460]
        notes.append(legacy)
        anchors.extend(
            "이전 기록 · " + x
            for x in older
            if _PIN.search(x) and not x.startswith("미확정 · ")
        )
    # note는 연출용이다. 공개 작가에게는 실제 게시한 문장에서 추린 결과만 제공한다.
    note = {
        "시점": key,
        "접수": _select(changes, set(), 400, last=3),
        "결과": _select(actors, set(), 700, last=2),
    }
    if p.get("note") and p.get("note") != r.note and not p.get("discard_note"):
        note["연출용"] = p["note"][:460]
    notes.append(note)
    del notes[:-12]
    for name, text in p["messages"]:
        if not name:
            continue
        for fact in _facts(text):
            if _PIN.search(fact) and not fact.startswith("미확정 · "):
                anchors.append(f"{key} · {name} · {fact}")
    # 최근 일반 턴을 넘어 장기 약속과 획득·해제 내역은 따로 보존한다.
    for change in changes:
        if _PIN.search(change) and "미확정" not in change:
            anchors.append(f"{key} · 참가자 지문 · {change}")
    # 잦은 접전과 이동으로 장기 약속이나 소유권 변경이 먼저 밀려나지 않게 한다.
    anchors = list(dict.fromkeys(anchors))
    if len(anchors) > 72:
        reserve = [
            i
            for i, x in enumerate(anchors)
            if re.search(
                "약속|계약|휴전|동맹|사망|봉인|인계|유물|열쇠|증거|결별|목표|단서", x
            )
        ][-28:]
        retain = set(reserve)
        for i in range(len(anchors) - 1, -1, -1):
            if len(retain) >= 72:
                break
            retain.add(i)
        anchors = [anchors[i] for i in sorted(retain)]
    story["anchors"] = anchors
    story["last"] = key


def _past_record(value):
    # R8~R10은 주연의 의문문까지 그대로 남겼다. 발화자를 보존하되 과거의 반문을 다시 쓰지 않는다.
    def summarize(match):
        body = match[1].strip()
        if "?" in body or "？" in body:
            subjects = re.findall(
                "약속|거래|동료|유물|정체|증거|열쇠|목적|행선지|휴전|동맹|계약|구조|이유",
                body,
            )
            return "주연 본인의 이전 질문" + (
                " (" + ", ".join(dict.fromkeys(subjects)) + ")" if subjects else ""
            )
        return "주연 본인의 과거 발언 · " + body

    return re.sub(r"(?:발언 요지 |주연 본인 발언 · )([^/\n]+)", summarize, value)


def recall(r, query, *, private=False):
    """직전의 결과와 연관된 옛 사건을 분리해 전달한다. 미공개 메모는 공개 경로로 복사하지 않는다."""
    timeline = r.story.get("timeline", [])
    if not timeline:
        return {}
    keywords = terms(query)
    selected = []
    for row in timeline:
        content = {k: v for k, v in row.items() if k != "연출용" or private}
        content["결과"] = [_past_record(x) for x in row.get("결과", [])]
        selected.append((len(keywords & terms(str(content))), content))
    recent = [row for _, row in selected[-2:]]
    older = sorted(
        enumerate(selected[:-2]), key=lambda x: (x[1][0], x[0]), reverse=True
    )
    indices = sorted(i for i, (score, _) in older[:2] if score > 0)
    seen = str(recent + [selected[i][1] for i in indices])
    anchors = [
        x for x in r.story.get("anchors", []) if x.split(" · ", 2)[-1] not in seen
    ]
    return {
        "이전_주요사건": [
            _past_record(x) for x in _select(anchors, keywords, 650, last=2)
        ],
        "관련_기록": [selected[i][1] for i in indices],
        "최근_경과": recent,
    }


def select_text(text, query, budget, *, protected=None):
    """긴 원고에서 문맥 단위로 선별한다. 조건·예외는 예산 밖이어도 원문으로 보존한다."""
    if len(text) <= budget:
        return text
    rows = []
    for line in text.splitlines():
        if len(line) > 650:
            rows.extend(re.split(r"(?<=[.!?。])\s+", line))
        else:
            rows.append(line)
    terms_here = terms(query)
    keep = {0}
    ranks = []
    heading = 0
    parents = {}
    for i, row in enumerate(rows):
        if re.match(r"^\s*(?:#{1,4}\s|\[|【|제?\d+화|.{1,18}[:：]\s*$)", row):
            heading = i
        parents[i] = heading
        if _CRITICAL.search(row) or protected and protected.search(row):
            keep.add(i)
        ranks.append((len(terms(row) & terms_here), i))
    if not rows or not any(score for score, _ in ranks):
        # 근거가 약할 때 잘못된 필터링으로 핵심 설정이 사라지지 않게 한다.
        return text
    for i in tuple(keep):
        keep.update([parents[i], max(0, i - 1), min(i + 1, len(rows) - 1)])
    # 고정 규칙이 많아도 현재 질문에 직접 일치하는 상위 대목은 남긴다.
    for score, i in sorted(ranks, reverse=True)[:4]:
        if score:
            keep.update([parents[i], i, max(0, i - 1), min(i + 1, len(rows) - 1)])
    size = sum(len(rows[i]) + 1 for i in keep)
    for score, i in sorted(ranks, reverse=True):
        if not score or size >= budget:
            break
        for j in (parents[i], i, max(0, i - 1), min(i + 1, len(rows) - 1)):
            if j not in keep:
                keep.add(j)
                size += len(rows[j]) + 1
    return "\n".join(row for i, row in enumerate(rows) if i in keep)


def plan_context(data, e, r, available, lines):
    """원본 명단은 유지한다. 긴 대기 배역은 출현 조건을, 현장 배역은 최신 프로필을 우선한다."""
    current = "\n".join(x["지문"] for x in lines)
    query = f"{e.episode}화\n{r.place}\n{r.entry}\n{r.focus}\n{current}"
    local = set(available)
    involved = {
        name
        for name in available
        if name in current or name == r.focus or name in r.recent
    }
    if not involved and available:
        involved.add(available[0])
    query += "\n" + "\n".join(sorted(involved))
    # 대명사만 쓰인 턴도 직전의 인계·목표·장소를 기준으로 원고를 찾는다.
    if r.story.get("timeline"):
        latest = r.story["timeline"][-1]
        query += "\n" + str(latest.get("결과", [])) + str(latest.get("접수", []))
    keywords = terms(query)
    for name in list(data["주연"]):
        if name not in local:
            del data["주연"][name]
    total = sum(len(text) for text in data["주연"].values())
    if total > 6500 or len(available) >= 5:
        for name, info in data["주연"].items():
            if name in involved:
                continue
            pieces = info.splitlines()
            relevant = {0}
            for i, line in enumerate(pieces):
                if (
                    _ENTRY.search(line)
                    or _CRITICAL.search(line)
                    or len(terms(line) & keywords) >= 2
                ):
                    relevant.update(range(max(0, i - 1), min(len(pieces), i + 2)))
            # 명단과 개입 조건으로 선택한 뒤 본문 작성 직전에 전체 설정에서 다시 읽는다.
            data["주연"][name] = (
                "\n".join(line for i, line in enumerate(pieces) if i in relevant)
                or "현장 개입 근거가 생기면 원설정 참조"
            )
    data["큰_이야기"] = select_text(
        e.plot, query, 6500, protected=re.compile(rf"(?<!\d){e.episode}화")
    )
    data["기타"] = select_text(e.extra, query, 3200)
    data["지난_회차"] = select_text(e.last, query, 2400)
    if (
        staged(e)
        and r.story.get("timeline")
        and r.story["timeline"][-1].get("연출용") == r.note
    ):
        for item in data["각_장소"]:
            if item["장소"] == r.place:
                item["기억"] = ""
    return query


def dialogue_hash(name, line):
    normalized = re.sub(r"[\W_]", "", take_order(line)[1])
    return digest(name, normalized)[:20] if len(normalized) >= 7 else ""


def selected_inputs(lines, changes):
    """대량 접수의 요약에서 짧은 합류·인계가 사라져도 원문과 비교할 수 있게 한다."""
    selected = []
    for row in changes:
        raw = lines[row["행"] - 1]["지문"]
        sentences = re.split(r"(?<=[.?!。])\s+|\n+", raw)
        important = [
            s
            for s in sentences
            if any(p.search(s) for _, p in _CHANGE_PATTERNS)
            or _PIN.search(s)
            or re.search("받치|받쳐|내린다", s)
        ]
        text = " ".join(important) or raw
        if len(text) > 250:
            text = text[:120] + " … " + text[-120:]
        selected.append({"행": row["행"], "화자": row["화자"], "발췌": text})
    if len(selected) <= 14:
        return selected
    priority = {
        "구조·받침",
        "내려놓음",
        "등장·지원",
        "연대·협상",
        "인계·소유",
        "퇴장·이동",
    }
    by_id = {item["행"]: item for item in changes}
    picked = sorted(
        selected,
        key=lambda x: (bool(priority.intersection(by_id[x["행"]]["변화"])), x["행"]),
        reverse=True,
    )[:14]
    return sorted(picked, key=lambda x: x["행"])


def turn_history(r, acting, directed):
    def read(text):
        if (
            r.story.get("timeline")
            and (acting or directed or len(text) > 200)
            and not r.entry
        ):
            return ""
        # 같은 회차의 짧은 대화는 표기된 화자 순서를 그대로 유지한다.
        # 새 회차, 이전 질문, 출처 불명 대사는 과거 답변을 유도하지 않게 걷어낸다.
        if (
            (
                not QUOTED.search(text)
                or (
                    r.turns
                    and not re.search("[?？]", text)
                    and any(
                        text.startswith(n + " ") or "\n" + n + " " in text
                        for n in r.leads
                    )
                )
            )
            and not acting
            and not directed
            and len(text) <= 200
            and not re.search(r"(?:〔|방어 ·|위력 |피격 ·|반격 ·)", text)
        ):
            return text
        return past_actions(_MARKS.sub("", text))

    return read


def episode_facts(e, r):
    """회차 요약용으로 공개 확정된 이번 회차 핵심 사실만 선별한다."""
    prefix = f"{e.episode}화 "
    anchors = [
        x
        for x in r.story.get("anchors", [])
        if x.startswith(prefix) and " · 참가자 지문 · " not in x
    ]
    return _select(anchors, set(), 1000, last=2)


def combat_history(e, r, names, profile, data):
    """최근 동작과 부상을 그대로 두 번 예시로 보여주지 않는다."""
    memory = battle_context(e, r, names)
    known = (
        str(data.get("진행_요약", ""))
        + data.get("직전_연기", "")
        + data.get("공개_기억", "")
    )
    fresh = profile["공격후보_행번호"]
    result = {}
    for name, records in memory.items():
        if not isinstance(records, dict):
            result[name] = records
            continue
        state = [x for x in records.get("상태변화", []) if x not in known]
        # 공격이 끝난 턴에도 기술 사용·소모는 보존하고, 방어 표지를 다음 동작으로 오인하지 않게 한다.
        moves = records.get("최근기술", [])
        if not fresh:
            # 지난 타격의 대상과 궤도를 현재 공격처럼 다시 제시하지 않는다.
            moves = [
                _MARKS.sub("", x).strip()
                for x in moves
                if re.search("재사용|소모|쿨타임|일회용|사용 불가", x)
            ]
        if not r.turns and not r.after and e.episode > 1:
            # 새 회차는 기술의 소모만 보존한다. 직전 타격의 애니메이션은 재입력하지 않는다.
            moves = [
                m for m in moves if re.search("재사용|소모|쿨타임|일회용|사용 불가", m)
            ]
            state = state[-2:]
        physical = data.get("확정_제약", {}).get(name, {})
        if physical:
            state = [
                x
                for x in state
                if not any(
                    side in physical
                    and side in x.replace(" ", "")
                    and re.search("경련|뼈소리|꺾인|꺾[이였]|불에 탄|화상", x)
                    and not re.search("치유|부러|절단|회복|마비|소모|사용 불가", x)
                    for side in ("왼팔", "오른팔")
                )
            ]
        moves = [x for x in moves if x and x not in known and x not in state]
        if state or moves or fresh:
            result[name] = {"상태변화": state, "최근기술": moves}
    return result


def _voices(name, text):
    for row in text.splitlines():
        if "위력" in row and row.strip().startswith(chr(96)):
            continue
        bits = QUOTED.findall(row) or (
            [] if row.strip().startswith(("-#", "〔")) else [row]
        )
        for bit in bits:
            if sound_only(bit):
                continue
            for fragment in dict.fromkeys(
                [bit, *re.split(r"(?<=[.!?。！？])\s+", bit)]
            ):
                if h := dialogue_hash(name, fragment):
                    yield h


def _actor_history(e, r):
    """구버전의 최근 메시지도 같은 배역에 한해서 대조한다. 지문의 화자를 넘겨 짚지 않는다."""
    said = {h for group in r.story.get("said", []) for h in group}
    actions = {}
    speaker = ""
    names = sorted(e.cast, key=len, reverse=True)
    # 구버전은 해시가 없다. 해당 장소에 공개된 대사만 가져온다.
    older = "" if r.story.get("said") else r.public_log.removesuffix(r.recent)
    for row in older.splitlines():
        for name in names:
            if row.startswith((name + " ", name + "　")):
                speaker = name
                row = row[len(name) :].strip()
                break
        if speaker:
            said.update(_voices(speaker, row))
    speaker = ""
    for row in r.recent.splitlines():
        for name in names:
            if row.startswith((name + " ", name + "　")):
                speaker = name
                row = row[len(name) :].strip()
                break
        if not speaker:
            continue
        said.update(_voices(speaker, row))
        action = past_actions(_MARKS.sub("", row))
        for line in re.split(r"(?<=[.?!。])\s+", action):
            if len(_key(line)) >= 14:
                actions.setdefault(speaker, []).append(_key(line))
    # 최근 몇 턴에 걸쳐 같은 동작을 한 줄씩 끌어와 재조립하는 경우도 잡는다.
    for turn in r.story.get("timeline", [])[-4:]:
        for row in turn.get("결과", []):
            name, _, body = row.partition(" · ")
            if name in e.cast:
                for fragment in body.split(" / "):
                    if (
                        not fragment.startswith(
                            ("주연 본인 발언", "발언 요지", "미확정")
                        )
                        and len(_key(fragment)) >= 14
                    ):
                        actions.setdefault(name, []).append(_key(fragment))
    return said, actions


def _same_action(text, previous):
    key = _key(text)
    if len(key) < 14:
        return False
    if _overlap(key, previous):
        return True
    # 동일한 검의 길이를 한 번만 병기한 경우. 양쪽에 다른 수치가 있다면 변화로 둔다.
    if "검날" in key:
        for other in previous:
            if "검날" not in other or (
                re.search(r"\d", key) and re.search(r"\d", other)
            ):
                continue
            if re.sub(r"(?:검은)?\d+m검날", "검날", key) == re.sub(
                r"(?:검은)?\d+m검날", "검날", other
            ):
                return True
    return False


_CLASH = re.compile(
    r"(?:참격|검격|검기|주먹|화살|일격|공격|칼날|불길).{0,22}(?:충돌|막아|막는|받아내|쳐내|스쳐|정면으로 맞)"
)
_AFTER = re.compile(
    r"경련|휘청|비명|무릎이.{0,6}꺾|요동친|검끝이.{0,6}떨|타오르며.{0,6}구부러|흘러내린다"
)
_RESPONSE = re.compile(
    r"둘|두 사람|두 명|사이|양쪽|양편|간격|거리|부축|구한|구해|받치|합류|구조|끼어|새 얼굴|제자|선생|지원|동료|내려놓|내려놓은|내려준"
)
_RELOCATE = {"구조·받침", "거리 벌림", "내려놓음", "등장·지원"}


def review_replay(e, r, out, profile, changes, *, apply=False):
    """이미 게시한 대사와 끝난 충돌을 찾는다. 보강 후에도 실패한 부분만 걷어 낸다."""
    if not (r.recent or r.story or r.public_log):
        return ""
    said, prior = _actor_history(e, r)
    tags = {tag for item in changes for tag in item["변화"]}
    incoming = bool(profile["공격후보_행번호"])
    shifted = bool(tags & _RELOCATE) and not incoming
    revised = []
    rescued = set()
    dropped = False
    for part in out["roles"]:
        name = part["name"]
        previous = prior.get(name, [])
        words = []
        repeat = False
        for row in part["speech"].splitlines():
            # 같은 줄에 새 대사가 함께 있으면 재사용한 인용구만 제거한다.
            if (
                any(h in said for h in _voices(name, row))
                and len(QUOTED.findall(row)) > 1
            ):
                row = QUOTED.sub(
                    lambda m, actor=name: (
                        "" if dialogue_hash(actor, m[0]) in said else m[0]
                    ),
                    row,
                )
                repeat = True
            if dialogue_hash(name, row) in said:
                repeat = True
                continue
            words.append(row)
        order, body = take_order(part["action"])
        kept = []
        for line in body.splitlines():
            if dialogue_hash(name, line) in said:
                repeat = True
                continue
            for bit in re.split(r"(?<=[.?!。])\s+", line):
                if _same_action(bit, previous) and (
                    not incoming or (len(_key(bit)) >= 18 and not MARKER.search(bit))
                ):
                    repeat = True
                    continue
                kept.append(bit)
        # 정황 변화가 있고 이전 방어를 되풀이하는 경우만 보정. 새 기술과 직접 답변은 보존한다.
        stale = shifted and (
            repeat
            or any(_CLASH.search(x) for x in kept)
            and ("이전 충돌의 여파" in tags or _CLASH.search(r.recent))
        )
        if stale:
            trimmed = [
                x
                for x in kept
                if not (
                    (
                        _CLASH.search(x)
                        or _AFTER.search(x)
                        or re.search(r"〔(?:방어|피격)", x)
                        or sound_only(x)
                    )
                    and not _RESPONSE.search(x)
                    and not re.search("반격|대신|바꿔|향해|발동|시전|돌진|기회|틈을", x)
                )
            ]
            repeat |= len(trimmed) != len(kept)
            kept = trimmed
        if not repeat:
            revised.append(part)
            continue
        dropped = True
        if not apply:
            return (
                "같은 배역이 직전 대사나 이미 처리한 동작을 반복했다. 이번_변화의 마지막 위치와 합류·구조를 원문에서 다시 확인하고, "
                "남아 있는 부상이 지금의 선택을 어떻게 바꾸는지 새 행동과 직접 대사로 쓴다. 새로 공격받지 않았다면 과거의 방어를 재현하지 않는다."
            )
        action = "\n".join(kept).strip()
        speech = "\n".join(words).strip()
        if not MARKER.sub("", action).strip() or sound_only(action):
            action = ""
        if (
            (not action and not speech or stale and not action)
            and name in e.cast
            and name not in rescued
            and not out.get("finished")
            and not (incoming and len(out["roles"]) > 1)
        ):
            rescued.add(name)
            action, reply = _reaction_to_change(tags, e, name, r)
            # 복창형 대사만 남았을 때는 지금의 판단으로 이어 준다.
            echo = re.fullmatch(
                r".{1,70}(?:다니|라니)[,， ]+.{0,8}(?:재미있|흥미롭|우습|웃기).{0,16}",
                speech,
            )
            speech = reply if echo else speech or reply
        if action or speech:
            revised.append(
                dict(
                    part,
                    action=(f"〔순서:{order}〕" if order and action else "") + action,
                    speech=speech,
                )
            )
    if apply and dropped:
        out["roles"] = revised
        if revised and any(p["action"] for p in revised):
            out["progress"] = True
        out["discard_note"] = True
        out["note"] = (
            " ".join(
                past_actions(_MARKS.sub("", p["action"])) for p in revised
            ).strip()[:500]
            or r.note
        )
        if shifted and rescued and not any(_CLASH.search(p["action"]) for p in revised):
            out["narration"] = "\n".join(
                x for x in out["narration"].splitlines() if not _CLASH.search(x)
            )
            out["picture"] = "없음"
    return ""


def _reaction_to_change(tags, e, name, r):
    """무료 재작성까지 옛 사건만 돌려준 경우에 한해 현장 변화에 짧게 반응한다."""
    polite = bool(re.search("존댓말|존대|경어", e.cast[name]["info"]))
    if "거리 벌림" in tags and "내려놓음" in tags:
        move = "둘 사이가 벌어지자 한쪽을 향하던 몸을 비스듬히 튼다. 두 사람을 시야에 담으려 물러선 한 걸음만큼 정면이 빈다."
        words = (
            "두 분을 한눈에 담기엔 이쪽이 낫겠네요."
            if polite
            else "한 명만 쫓았다간, 다른 쪽에 등을 내주겠군."
        )
    elif "시야 제한" in tags:
        move = (
            "시야를 가린 쪽에서 몸을 비켜 세우고 소리가 난 쪽에 귀를 기울인다."
            if "소리 단서" in tags
            else "보이지 않는 상대를 쫓지 않고 몸을 낮춘다."
        )
        words = (
            "…눈으로 쫓을 수는 없겠네요."
            if polite
            else "…안 보여. 여기서 놓칠 순 없는데."
        )
    elif "구조·받침" in tags:
        move = "부축하는 팔을 보자 시선이 그 손을 따라 올라간다. 새로 끼어든 쪽으로 몸을 돌리는 사이 옆이 휑하니 빈다."
        words = (
            "한발 늦었네요. 그 손이 먼저 닿을 줄이야."
            if polite
            else "…내가 한발 늦었어. 그 손이 먼저 닿을 줄이야."
        )
    elif "거리 벌림" in tags:
        move = "벌어진 거리를 곧장 좁히지 않고 옆으로 돌아, 비어 있던 길에 먼저 발을 들인다."
        words = (
            "이번엔 제가 자리를 골라 보죠." if polite else "이번엔 내가 자리를 고르지."
        )
    elif not tags and not r.turns:
        move = "입을 다물고 천천히 호흡을 고른다."
        words = "…아직 할 일이 남았네요." if polite else "…내가 할 일은 아직 남았어."
    else:
        move = "한 걸음 옆으로 비켜서며 시선을 맞춘다."
        words = "…저부터 말씀드리죠." if polite else "…이번엔 내가 먼저 말하지."
    if _key(move) in _key(r.recent):
        move = "방금 내준 공간으로 한발 되돌아가 상대의 길목을 선점한다."
        words = "이번엔 여기까지입니다." if polite else "여기서 더 밀릴 순 없지."
    if dialogue_hash(name, words) in {
        h for group in r.story.get("said", []) for h in group
    }:
        words = ""
    return move, words if can_speak(e, name, r.recent) else ""
