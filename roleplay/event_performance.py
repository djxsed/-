"""게시된 장면에서만 전투 이력을 남기고, 발행 직전 중복 연기를 정리한다."""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from .event_style import COUNTER, MARKER, QUOTED, STAT, is_attack, take_order

_CONDITION = re.compile(
    r"팔이 처|약점|가드가 무너|상처|출혈|피가|피를|핏물|멍이|부상|다친|다쳤|금이|균열|부러|깨졌|파손|손상|"
    r"경련|떨리는 (?:팔|다리|손)|(?:팔|다리|손목)이.{0,8}늦|절뚝|저려|마비|꺾[이였인]|찢[어겼기긴]|골절|긁힌|탈진|소진|통증|기절|적중|"
    r"힘이 풀|충격.{0,14}(?:남|늦|휘청)|회복|완치|낫는다|아물|치유|지혈|수리|재생"
)
_TECHNIQUE = re.compile(
    r"발동|반격|위력|휘두|찌른|발사|후려|내지른|주먹|어깨로|주력기|해방|변신|재사용|소모|시전"
)
_LABEL = re.compile(r"[\x60ˋ][^\x60ˋ\n]*[\x60ˋ]")


def past_actions(text):
    # 앞선 대사는 연기 견본이 아니다. 사건·소품·행동과 그 결과는 남긴다.
    return re.sub(r"(?m)^[\s#>*-]*$", "", QUOTED.sub("", text)).strip()


def _records(body, pattern):
    for line in past_actions(body).splitlines():
        line = line.strip(" -#*\u3000")
        for sentence in re.split(r"(?<=[.?!])\s+", line):
            if pattern.search(sentence) and not re.search(
                r"만약|것 같|다면|할 수도|직전이다", sentence
            ):
                yield sentence[:180]


def remember_battle(e, messages):
    """전달을 완료한 턴에만 호출한다. 사건 순서를 유지하며 회복·수리도 함께 남긴다."""
    actors = {}
    for name, body in messages:
        if name and name in e.cast:
            actors.setdefault(name, []).append(body)
        elif not name:
            # 배경 해설의 손상은 당사자가 한 명으로 특정될 때만 기록한다.
            for sentence in _records(body, _CONDITION):
                names = [n for n in e.cast if n in sentence]
                if len(names) == 1:
                    actors.setdefault(names[0], []).append(sentence)
    for name, bodies in actors.items():
        text = "\n".join(bodies)
        state = e.battle.get(name, {})
        history = list(state.get("상태변화", []))
        for record in _records(_LABEL.sub("", text), _CONDITION):
            if record not in history[-3:]:
                history.append(record)
        moves = list(state.get("최근기술", []))
        attacks = list(_records(text, _TECHNIQUE))
        if attacks and any(
            not x.startswith(chr(96)) or "위력 —" not in x for x in attacks
        ):
            moves.append(" ".join(attacks[-2:])[-230:])
        if history or moves:
            e.battle[name] = {"상태변화": history[-8:], "최근기술": moves[-3:]}


def battle_context(e, room, names):
    result = {n: e.battle[n] for n in names if n in e.battle}
    # 구버전은 화자별 전투 이력이 없다. 공개된 장면만 장소 단위로 복원한다.
    if not result:
        older = room.public_log.removesuffix(room.recent)
        records = list(_records(older, _CONDITION))
        if records:
            result["이전_장면"] = records[-4:]
    return result


def recent_location(room):
    """포스트를 옮기지 않고 극중에서만 장소가 바뀐 경우 마지막 실제 도착 묘사를 유지한다."""
    if room.entry:
        return room.entry
    for line in reversed(past_actions(room.public_log or room.recent).splitlines()):
        match = re.search(
            r"([\w가-힣·]{1,28}(?:집|실|당|장|관|역|소|점|원|동|길|거리|광장|공터|계단|복도|옥상|골목|학교|상가|카페|공원|건물))"
            r"(?:\s*(?:안|앞|밖|내부|입구|문턱))?(?:에|으로|로|을|를)\s*(?:들어[서섰간갔온왔]|도착[했한하]|닿[았자으는]|다다[라른])",
            line,
        )
        if match and not re.search("상상|기억|회상|다면|예정|싶다|않았다", line):
            return line.strip("-# 　")[:180] if match[1] != room.place else ""
    return ""


def _key(value):
    value = MARKER.sub("", value)
    value = re.sub(r"〔[^〕]*〕", "", value)
    return re.sub(r"[\W_]", "", value)


def _overlap(key, previous):
    if not key:
        return False
    for other in previous:
        if key == other:
            return True
        if min(len(key), len(other)) < 11 or max(len(key), len(other)) > 400:
            continue
        if re.findall(r"\d+|않|못|없|아니|왼|오른|다시|두번째", key) != re.findall(
            r"\d+|않|못|없|아니|왼|오른|다시|두번째", other
        ):
            continue
        matcher = SequenceMatcher(None, key, other, autojunk=False)
        if matcher.ratio() >= 0.83:
            return True
        # 긴 피격 문장 앞에 무기나 주어만 덧붙여 반복하는 경우. 문장 끝에 새 행동이 붙었다면 살린다.
        common = matcher.find_longest_match()
        if (
            common.size >= 14
            and common.size >= 0.71 * min(len(key), len(other))
            and len(key) - common.a - common.size <= 3
            and len(other) - common.b - common.size <= 3
        ):
            return True
    return False


def _previous_actions(recent, names):
    """직전 메시지에서 실제로 공개된 같은 화자의 행동만 모은다."""
    result = {}
    speaker = ""
    names = sorted(set(names), key=len, reverse=True)
    for row in recent.splitlines():
        for name in names:
            if name and row.startswith(name + " "):
                speaker = name
                row = row[len(name) :].strip()
                break
        if not speaker or not row.strip().startswith("-# "):
            continue
        for sentence in re.split(r"(?<=[.?!。])\s+", row.strip()[3:]):
            key = _key(sentence)
            if len(key) >= 17:
                result.setdefault(speaker, set()).add(key)
    return result


_IMPACT_NOTE = re.compile(
    r"[\[【〔]\s*(?:충돌|피격 결과|충돌 결과|전투 결과|충돌 묘사)\s*[·:：]\s*([^\]】〕\n]+)[\]】〕]"
)


def clean_annotations(text):
    """버려야 할 표지만 따로 온 경우, 유일한 사건 본문은 살린다."""
    if not _IMPACT_NOTE.search(text):
        return text
    prose = _IMPACT_NOTE.sub("", text).strip()
    if not _key(prose):
        return _IMPACT_NOTE.sub(r"\1", text)
    return prose


def _impact_facts(text):
    facts = set()
    if re.search(r"어깨|팔뚝|손목|가슴|옆구리|허벅지", text) and re.search(
        "불길|불꽃|화염|그을|태우|타오|덮친", text
    ):
        for part in re.findall(
            r"(?:왼|오른)?(?:어깨|팔뚝|손목|가슴|옆구리|허벅지)", text
        ):
            facts.add(part + "화상")
    if re.search(r"무릎.{0,12}꺾", text):
        facts.add("무릎")
    if re.search(r"(?:검날|칼날|검끝|칼끝).{0,16}바닥.{0,8}(?:박|파고|꽂)", text):
        facts.add("검박힘")
    if re.search(r"참격.{0,16}(?:갈라|쪼개)|갈라진참격", text):
        facts.add("참격분리")
    return facts


def _retold_hit(key, previous):
    # 별도 impact와 roles가 한 번의 피격을 다른 시제로 두 번 서술하는 경우만.
    if re.search(
        r"\d|않|아니|못|없|반격|다음|재차|두번째|연이어|일어|탈출|되돌|기습|회복|휘둘|휘두|치유|치료|도약|도망|내지|발사|출혈|부러|놓친|떨어|구하|달려",
        key,
    ):
        return False
    facts = _impact_facts(key)
    if not facts:
        return False
    # 한 단어에 기대어 다른 사건을 없애지 않는다.
    shared = set(
        re.findall(
            r"검날|어깨|검끝|칼날|화염|불길|참격|무릎|돌바닥|충격|갈라|꺾|태우|파편|박히",
            key,
        )
    )
    return (
        len(shared) >= 3
        and facts.issubset(_impact_facts(previous))
        and all(x in previous for x in shared)
    )


def _distinct(text, seen, name="", previous=(), impact=""):
    order, body = take_order(clean_annotations(text))
    keep = []
    for line in body.splitlines():
        parts = []
        for sentence in re.split(r'(?<=[.?!。])\s+(?![^“"]*”)', line.strip()):
            sentence = re.sub(
                r"^(?:이 이|그 그)(?=를 |가 |는 )", lambda m: m[0][-1], sentence
            )
            key = _key(sentence)
            if key in previous and not MARKER.search(sentence):
                continue
            if name and key.startswith(_key(name)):
                key = key[len(_key(name)) :]
                key = re.sub(r"^[는은이가의]", "", key)
            key = re.sub(r"^(그는|그녀는)|(?<=[며고])그(?:녀)?는", "", key)
            key = re.sub(r"(?:졌다|진다)$", "지다", key)
            key = re.sub(r"(?:했다|한다|하였다)$", "하다", key)
            key = re.sub(r"(?:접힌다|접혔다)$", "접히다", key)
            key = re.sub(r"(?:쏜다|쐈다|발사하다)$", "발사", key)
            if impact and "지만," in sentence:
                start, _, tail = sentence.partition("지만,")
                if (
                    _retold_hit(_key(tail), impact)
                    and start.endswith(("흘리", "비키", "밀어내", "받아내", "가로막"))
                    and not MARKER.search(tail)
                ):
                    sentence = (
                        start[:-1]
                        + {
                            "리": "린다.",
                            "키": "킨다.",
                            "내": "낸다.",
                            "막": "막는다.",
                        }[start[-1]]
                    )
                    key = _key(sentence)
            if _overlap(key, seen[-40:]) or (impact and _retold_hit(key, impact)):
                if tags := MARKER.findall(sentence):
                    parts.extend("〔" + k + v + "〕" for k, v in tags)
                continue
            if key:
                seen.append(key)
            parts.append(sentence)
        if kept := " ".join(parts).strip():
            keep.append(kept)
    return (f"〔순서:{order}〕" if order and keep else "") + "\n".join(keep)


def distinct_scene(out, recent=""):
    """배역이 한 말을 같은 배역의 행동·보강 지문과 배경에서 다시 말하지 않는다."""
    roles = [dict(p) for p in out["roles"]]
    quotes, actions = {}, {}
    previous = _previous_actions(recent, [p["name"] for p in roles])
    for part in roles:
        if out.get("answer_due"):
            # 답이 함께 있으면 단순 복창형 반문만 제거한다. 답 없이 대사를 통째로 없애지 않는다.
            part["speech"] = re.sub(
                r'^[“"]?[^.?!\n]{1,52}(?:[라다자]는 말이지|[라다자]는 말이냐|이란 말인가|라는 거냐|이유로 말인가|이라는 뜻이냐)[?？][”"]?\s+(?=.+[.!。！])',
                "",
                part["speech"],
                flags=re.DOTALL,
            )
        seen = quotes.setdefault(part["name"], set())
        words = []
        for line in clean_annotations(part["speech"]).splitlines():
            key = _key(line)
            if key and key in seen:
                continue
            if key:
                seen.add(key)
            words.append(line)
        part["speech"] = "\n".join(words)
    impacts = {}
    for part in roles:
        name = part["name"]
        action = "\n".join(
            line
            for line in part["action"].splitlines()
            if _key(line) not in quotes[name]
        )
        part["action"] = _distinct(
            action,
            actions.setdefault(name, []),
            name,
            previous.get(name, ()),
            impacts.get(name, "") if not part.get("kind") else "",
        )
        if part.get("kind") in ("방어", "피격"):
            impacts[name] = _key(part["action"])
    roles = [
        part
        for part in roles
        if part["speech"].strip()
        or re.sub(
            r"〔효과음[^〕]*〕", "", MARKER.sub("", take_order(part["action"])[1])
        ).strip()
        or len(roles) == 1
    ]
    all_text = [a for values in (*actions.values(), *quotes.values()) for a in values]
    intro = _distinct(
        out["narration"],
        all_text,
        previous={row for lines in previous.values() for row in lines},
    )
    return (
        (intro, roles) if intro.strip() or roles else (out["narration"], out["roles"])
    )


# 공격자가 쓴 수치와 피격자의 수치를 분리한다. 상대의 원문은 수치 보충에 쓰지 않는다.
_BADGE = re.compile(
    r"[\x60ˋ]([^\x60ˋ\n]*(?:위력|힘|속도|스탯|내구|체력|방어력)\s*[:：=]?\s*(?:\d|미상|불명|—)[^\x60ˋ\n]*)[\x60ˋ]"
)
_KIND = re.compile(r"^(공격|방어|반격|회피|피격|기술)")
_HIT = re.compile(
    r"직격|강타|적중|얻어맞|피격|충격에|꽂혔|타격에|가드가 무너|금이 간|금이 갔|상처가 벌"
)
# 검기·상처·자세는 상태일 수 있다. 실제 발동이나 교전 동작에 한해 수치를 표시한다.
_CONTACT = re.compile(
    r"참격|검격|일격|화살|탄환|폭발|발차기|주먹|칼날|공격|검기|타격|돌진|충격파|펀치|강타|직격|피격|(?:적|상대)의?\s*(?:검|칼|창)|방패로"
)
_GUARD = re.compile(
    r"막아[내낸]|받아[내낸]|쳐낸|튕겨[내낸]|방어(?:한|하)|가드[를을]?\s*세|막(?:는|고|았|는다)|흘려[내낸]|피(?:해|한|하)"
)
_SKILL_USE = re.compile(
    r"발동(?:한|하|시|된|되)|시전(?:한|하|된|되)|해방(?:한|하|시)|소환(?:한|하)|변신(?:한|하)|전개한다|내뿜는다|폭발시[키킨]"
)
_STRIKE = re.compile(
    r"베어|휘둘러|후려[친치]|쓸어\s*찬|내려[친치찍]|공격을\s*날|찔러|내지른|쏘아|던져|내던진|찌른|쏜다|휘두[르른]|뻗어\s*친"
)
_PASSIVE = re.compile(
    r"기억|회상|앞서|직전에|아까|당시|(?:했|았|었|받|맞)던|지\s*(?:못|않)|하려다|준비|할\s*(?:뿐|수도|생각)|만약|하려는\s*듯|것처럼"
)


def scene_kind(description, combat=False):
    """한 페이지 안의 행동만 판정한다. 한 전투 턴에도 대화 페이지가 있을 수 있다."""
    for clause in reversed(re.split(r"[.!?。！？\n]", description)):
        if _PASSIVE.search(clause):
            continue
        if COUNTER.search(clause):
            return "반격"
        if _SKILL_USE.search(clause):
            return "기술"
        if is_attack(clause) or _STRIKE.search(clause):
            return "공격"
        if _CONTACT.search(clause) or combat:
            if _HIT.search(clause):
                return "피격"
            if _GUARD.search(clause):
                return "회피" if re.search("피해|피한|회피", clause) else "방어"
    return "대화"


_SKILL = re.compile(
    r"^\s*(?:(?:필살기|주력기|기술명?|스킬|능력)\s*\d*\s*[:：·-]\s*)?[\[【「]?(?P<name>[^:：·()\[\]】」\n]{2,30}?)[\]】」]?\s*[:：·(\- ]+\s*위력\s*[:：=]?\s*(?P<power>\d+(?:\.\d+)?)"
)


def skill_powers(info):
    result = {}
    for row in re.split(r"[\n;；]|(?<=\d)[,，]\s*", info):
        match = _SKILL.match(row.strip("* "))
        if match and not STAT.search(match["name"]):
            result[match["name"].strip("* ")] = match["power"]
    return result


def tactics(profiles, memory, count):
    """지금 가능한 기술의 판단은 조건·재사용 제한을 함께 읽는 모델에 맡긴다."""
    if not count or (count < 2 and not memory):
        return {}
    plans = {}
    for name, profile in profiles.items():
        state = memory.get(name, {})
        if count == 1 and not state:
            continue
        powers = skill_powers(profile)
        if not powers:
            continue
        recent = " ".join(state.get("최근기술", []))
        by_power = sorted(powers, key=lambda s: (s in recent, -float(powers[s])))
        plans[name] = by_power[:4]
    return plans


def battle_page(body, info, kind="", combat=False, indent=1):
    """각 전투 메시지에 행위자의 확인 가능한 수치만 한 번 표기한다."""
    body = re.sub(
        r"(?m)^[ \t　]*(?:-#\s*)?[\x60〔]?(?:전황|공격|방어|반격|회피|피격|기술|대화)\s*·\s*위력\s*(?:미상|불명|—)(?:\s*·\s*스탯\s*(?:미상|불명|—))?[\x60〕]?[ \t　]*$",
        "",
        body,
    )
    labels = [text for text in _BADGE.findall(body) if not re.search(r"→|->", text)]
    base = _BADGE.sub(lambda m: "" if m[1] in labels else m[0], body).strip("\n")
    description = past_actions(_LABEL.sub("", base))
    label = _KIND.match(labels[0]) if labels else None
    if kind and not re.search(r"[가-힣a-zA-Z0-9]", description):
        return base.rstrip()
    if not kind:
        kind = scene_kind(description, combat)
        if kind == "대화":
            # 무대 동작이나 대사에 모델이 덧붙인 전투 표기도 걷어 낸다.
            if not (
                labels
                and not label
                and any(skill in labels[0] for skill in skill_powers(info))
            ):
                return base.rstrip()
            kind = "기술"
        elif label and (kind == label[1] or (kind == "공격" and label[1] == "반격")):
            kind = label[1]
    if kind == "대화" or not base.strip():
        return base.rstrip()
    if kind == "방어" and _HIT.search(description):
        kind = "피격"
    known = {}
    skills = skill_powers(info)
    for key, value in STAT.findall(info):
        known.setdefault(key, set()).add(value)
    actor = {k: next(iter(v)) for k, v in known.items() if len(v) == 1}
    relevant = [
        k for k in skills if k in body and k not in ("방어", "공격", "반격", "기본")
    ]
    skill = max(relevant, key=len, default="")
    explicit = dict(STAT.findall(" ".join(labels)))
    # 기술명이 다르거나 위력이 여러 가지일 때 임의의 숫자를 선택하지 않는다.
    power = skills.get(skill) or skills.get(kind)
    if kind in ("공격", "반격", "기술") and not skills and actor.get("위력"):
        power = actor["위력"]
    power = power or explicit.get("위력")
    if kind in ("방어", "회피", "피격"):
        keys = ("방어력", "내구도", "내구", "체력", "속도", "힘")
    else:
        if kind != "전황":
            power = power or skills.get("기본")
        keys = (
            "힘",
            "이동속도",
            "속도",
            "민첩",
            "민첩성",
            "체력",
            "지능",
            "냉철",
            "스탯",
        )
    values = [f"{k} {actor.get(k, v)}" for k, v in explicit.items() if k != "위력"]
    if not values:
        values = [f"{k} {actor[k]}" for k in keys if k in actor][:2]
    entries = [kind]
    if skill:
        entries.append(skill)
    if not power and not values:
        return base.rstrip()
    if power:
        entries.append("위력 " + power)
    entries.extend(values)
    return (
        base.rstrip()
        + "\n"
        + "\u3000" * indent
        + chr(96)
        + " · ".join(entries)
        + chr(96)
    )
