"""무료 이벤트 응답에만 적용한다. 본문·이동·완결 같은 의사결정을 추측하지 않는다."""

import re

SCENE_REV = "S12-R2"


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


def repair_turn(data, schema):
    if not isinstance(data, dict):
        return
    for name, default in (
        ("narration", ""),
        ("roles", []),
        ("extras", []),
        ("clue", ""),
        ("branches", []),
        ("picture", "없음"),
        ("finished", False),
        ("pace", "일반"),
        ("minutes", 6),
        ("progress", False),
    ):
        if data.get(name) is None:
            data[name] = default
    if "combat" in schema["properties"]:
        if data.get("combat") is None:
            data["combat"] = {}
        combat = data["combat"]
        if isinstance(combat, dict):
            for field in ("actor", "impact", "counter"):
                if combat.get(field) is None:
                    combat[field] = ""
            if combat.get("state") is None:
                combat["state"] = "반격"
    for k in ("progress", "finished"):
        val = data[k]
        if isinstance(val, str) and val.strip().lower() in ("true", "false"):
            data[k] = val.strip().lower() == "true"
    if isinstance(data["minutes"], str):
        found = re.fullmatch(r"([0-9]+)\s*분?", data["minutes"].strip())
        if found:
            data["minutes"] = int(found[1])
    roles = data["roles"]
    if isinstance(roles, list):
        for role in roles:
            if isinstance(role, dict):
                for k in ("action", "speech"):
                    if role.get(k) is None:
                        role[k] = ""
    branches = data["branches"]
    if isinstance(branches, list):
        for branch in branches:
            if isinstance(branch, dict):
                branch.setdefault("picture", "없음")
                # 포럼이 하나뿐일 때에만 누락을 복원한다. 잘못된 코드는 거부한다.
                codes = (
                    schema["properties"]["branches"]["items"]["properties"]
                    .get("forum", {})
                    .get("enum", [])
                )
                if len(codes) == 1:
                    branch.setdefault("forum", codes[0])
    # 사라진 기억은 가공하거나 추측하지 않는다. 게시 검증 후 실제 공개문에서 따로 만들게 한다.
    if data.get("note") is None:
        data["note"] = ""


def validate_event(data, fmt, request=None):
    schema = fmt["schema"]
    kind = fmt["name"]
    if kind == "event_turn":
        repair_turn(data, schema)
    if kind == "event_beat" and isinstance(data, dict):
        if isinstance(data.get("support"), list) and all(
            isinstance(name, str) for name in data["support"]
        ):
            data["support"] = ", ".join(data["support"])
        for name in ("support", "trigger", "voice"):
            if data.get(name) is None:
                data[name] = ""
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
    if (
        kind == "event_turn"
        and request
        and ("이번_장면의_진행" in request or "지금_연기할_한_순간" in request)
    ):
        allowed = request.get("현재_주연") or []
        align_actors(data, allowed)
        combat = data.get("combat", {})
        if (
            allowed
            and combat.get("actor") == allowed[0]
            and combat.get("impact", "").strip()
        ):
            return
        if allowed and not any(
            role["name"].strip() == allowed[0]
            and (role["action"].strip() or role["speech"].strip())
            for role in data["roles"]
        ):
            raise EventFormatError("roles 중심인물 누락")
    if kind == "event_location" and not data["place"].strip():
        raise EventFormatError("장소 누락")
    if kind == "event_beat" and not data["beat"].strip():
        raise EventFormatError("장면 누락")
