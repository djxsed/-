"""이벤트 응답에서 본문과 독립적인 선택 정보를 분리해 복원한다."""

import re

SCENE_REV = "RP-R13"


def actor_name(text, allowed):
    """공백만 다른 배역은 후보가 정확히 하나일 때만 등록명으로 맞춘다."""
    text = text.strip()
    if text in allowed or not text:
        return text
    compact = "".join(text.split())
    matches = [name for name in allowed if "".join(name.split()) == compact]
    return matches[0] if len(matches) == 1 else text


def align_actors(out, allowed):
    for part in out["roles"]:
        part["name"] = actor_name(part["name"], allowed)
    if "combat" in out:
        out["combat"]["actor"] = actor_name(out["combat"]["actor"], allowed)
    for move in out["branches"]:
        move["leads"] = [actor_name(n, allowed) for n in move["leads"]]


class EventFormatError(ValueError):
    """내용이나 사용자 입력을 포함하지 않는 오류 분류."""


def mismatch(data, schema, path=""):
    """이름은 요청 스키마에서만 가져온다."""
    from .providers import _matches

    if _matches(data, schema):
        return ""
    if isinstance(data, dict) and schema["type"] == "object":
        props = schema["properties"]
        for name, sub in props.items():
            child = f"{path}.{name}" if path else name
            if name not in data:
                return child + " 누락"
            if problem := mismatch(data[name], sub, child):
                return problem
        return (path or "최상위") + " 추가 필드"
    if isinstance(data, list) and schema["type"] == "array":
        for item in data:
            if problem := mismatch(item, schema["items"], path + "[]"):
                return problem
    return (path or "최상위") + " 값·형식"


def _text(value):
    if isinstance(value, list):
        return "\n".join(x.strip() for x in value if isinstance(x, str))
    return value.strip() if isinstance(value, str) else ""


def _rows(value):
    if isinstance(value, dict):
        return [value]
    return value if isinstance(value, list) else []


def _forum(branch, codes, request):
    place = _text(branch.get("place"))
    fixed = request.get("지정_장소", {}).get(place)
    if fixed in codes:
        return fixed
    code = _text(branch.get("forum"))
    if code in codes:
        return code
    matches = [
        k
        for k, v in request.get("포럼_목록", {}).items()
        if k in codes and code and v == code
    ]
    if len(matches) == 1:
        return matches[0]
    if not code:
        current = request.get("현재_포럼")
        if current in codes:
            return current
        if len(codes) == 1:
            return codes[0]
    return None


def repair_turn(data, schema, request=None):
    """명시된 공개 필드만 복구한다. 모델이 보낸 ID나 임의의 전송 옵션은 받지 않는다."""
    if not isinstance(data, dict):
        return
    props = schema["properties"]
    request = request or {}
    out = {k: _text(data.get(k)) for k in ("narration", "clue", "note")}
    for k in ("pace", "picture"):
        val = _text(data.get(k))
        out[k] = val if val in props[k]["enum"] else ("일반" if k == "pace" else "없음")
    for k in ("progress", "finished"):
        out[k] = data.get(k) is True or _text(data.get(k)).lower() == "true"
    minutes = data.get("minutes")
    if match := re.fullmatch(r"([0-9]{1,12})\s*분?", _text(minutes)):
        minutes = int(match[1])
    out["minutes"] = minutes if type(minutes) is int and minutes >= 0 else 6
    # 무료 응답에서 흔한 필드명만 복원한다. 임의의 키나 운영자 메모는 본문으로 옮기지 않는다.
    raw_roles = data.get("roles") or data.get("배역") or data.get("주연")
    if not raw_roles and any(data.get(k) for k in ("name", "speaker", "이름", "화자")):
        raw_roles = [data]
    if isinstance(raw_roles, dict) and not any(
        k in raw_roles
        for k in (
            "name",
            "speaker",
            "action",
            "speech",
            "dialogue",
            "이름",
            "화자",
            "행동",
            "대사",
        )
    ):
        raw_roles = [
            dict(value, name=key)
            for key, value in raw_roles.items()
            if isinstance(value, dict) and key in (request.get("현재_주연") or [])
        ]

    def public(row, *keys):
        return next((val for key in keys if (val := _text(row.get(key)))), "")

    def with_skill(row, name, action):
        # 별도 필드에 담긴 이름은 해당 주연의 공개 목록과 실제 동작이 모두 일치해야 복구한다.
        skill = public(row, "skill", "skill_name", "기술명", "스킬명")
        if not skill or skill in action or not action:
            return action
        known = request.get("배역별_연기", {}).get(name, {}).get("공개_기술명", [])
        if skill not in known:
            return action
        from .event_style import real_counter

        if real_counter(action) and not re.search(
            r"봉인|회상|불발|실패|취소|사용 불가|준비|못하|상대의", action
        ):
            return action + "〔공격 · " + skill + "〕"
        return action

    out["roles"] = []
    for row in _rows(raw_roles):
        if not isinstance(row, dict):
            continue
        action = public(row, "action", "actions", "act", "행동")
        sound = public(row, "sfx", "효과음")
        if sound and len(sound) <= 42 and "\n" not in sound and sound not in action:
            action = ("〔효과음: " + sound.strip("〔〕\x60 ") + "〕\n" + action).strip()
        name = public(row, "name", "speaker", "character", "이름", "화자")
        out["roles"].append(
            {
                "name": name,
                "speech": public(row, "speech", "dialogue", "say", "대사"),
                "action": with_skill(row, name, action),
            }
        )
    out["extras"] = [
        {"name": _text(row.get("name")), "body": _text(row.get("body"))}
        for row in _rows(data.get("extras"))
        if isinstance(row, dict)
    ]
    if "combat" in props:
        combat = data.get("combat") or data.get("전투")
        if not isinstance(combat, dict):
            combat = {}
        out["combat"] = {
            "actor": public(combat, "actor", "name", "배역", "이름", "주연"),
            "impact": public(combat, "impact", "충돌", "피격", "방어", "피격결과"),
            "counter": public(combat, "counter", "반격", "counterattack"),
        }
        c = out["combat"]
        c["counter"] = with_skill(combat, c["actor"], c["counter"])
        state = public(combat, "state", "상태")
        out["combat"]["state"] = (
            state
            if state
            in props["combat"]["properties"]["state"].get(
                "enum", ("반격", "반격불가", "대상아님")
            )
            else "반격"
        )

    spec = props["branches"]["items"]["properties"]
    codes = spec.get("forum", {}).get("enum", [])
    out["branches"] = []
    moves = _rows(data.get("branches"))
    if data.get("branches") and not moves:
        out["finished"] = False
    for move in moves:
        if not isinstance(move, dict) or not _text(move.get("place")):
            out["finished"] = False
            continue
        branch = {k: _text(move.get(k)) for k in ("place", "intro", "picture")}
        if branch["picture"] not in spec["picture"]["enum"]:
            branch["picture"] = "없음"
        leads = move.get("leads")
        if isinstance(leads, str):
            leads = re.split(r"[,，|/;\n]", leads)
        if not isinstance(leads, list):
            out["finished"] = False
            continue
        branch["leads"] = [n.strip() for n in leads if isinstance(n, str) and n.strip()]
        if leads and not branch["leads"]:
            out["finished"] = False
            continue
        if codes:
            code = _forum(move, codes, request)
            if not code:
                out["finished"] = False
                continue
            branch["forum"] = code
        out["branches"].append(branch)
    if (
        not out["roles"]
        and data.get("roles")
        and not (
            out["narration"] or out["extras"] or out.get("combat", {}).get("impact")
        )
    ):
        raise EventFormatError("roles 형식")
    data.clear()
    data.update(out)


def validate_event(data, fmt, request=None):
    schema = fmt["schema"]
    kind = fmt["name"]
    if kind == "event_turn":
        repair_turn(data, schema, request)
    if kind == "event_beat" and isinstance(data, dict):
        if isinstance(data.get("support"), list) and all(
            isinstance(name, str) for name in data["support"]
        ):
            data["support"] = ", ".join(data["support"])
        for name in list(data):
            if name not in schema["properties"]:
                del data[name]
        for name in schema["properties"]:
            data[name] = _text(data.get(name))
    if problem := mismatch(data, schema):
        raise EventFormatError(problem)
    if kind == "event_turn" and not (
        data["narration"].strip()
        or any(x["action"].strip() or x["speech"].strip() for x in data["roles"])
        or any(x["body"].strip() for x in data["extras"])
        or (
            "combat" in schema["properties"]
            and data["combat"]["actor"].strip()
            and data["combat"]["impact"].strip()
        )
    ):
        raise EventFormatError("공개 지문 없음")
    if kind == "event_location" and not data["place"].strip():
        raise EventFormatError("장소 누락")
    if kind == "event_beat" and not data["beat"].strip():
        raise EventFormatError("장면 누락")
