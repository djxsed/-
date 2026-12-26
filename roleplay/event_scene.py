"""사건 전체를 읽는 비공개 연출과 참가자가 볼 수 있는 한 장면을 분리한다."""

from __future__ import annotations

import re

from ai import Notice, obj

from .event_routes import key, scene_place

_TEXT = {"type": "string"}
LOCATION = obj(place=_TEXT)
BEAT = obj(focus=_TEXT, support=_TEXT, trigger=_TEXT, beat=_TEXT, voice=_TEXT)
LOCATION_RULE = """현재 장면을 진행할 포스트의 실제 장소명 하나만 place에 쓴다.
직전 공개 장면의 현장 > 원고 첫 장면 > 모집 소개 순으로 판단한다. 포럼은 이미 정해져 있다.
예시 '하람고등학교 운동장'. 제목·인물·사건·미래 목적지·채널명·생성 지시·번호는 제외한다."""

PLAN_BEAT = """비공개 연출 담당이다. 원고 전체를 이번 턴에 소화하지 않는다. 이번에 카메라 앞에서
관찰 가능한 변화 하나와 대답할 여백만 고른다. 아무리 시간이 촉박해도 남은 줄거리를 요약하지 않는다.
첫 장면은 사건의 첫 징후 하나만 보여 준다. 예를 들어 부상자가 뛰어오면 그가 한 마디를 겨우 꺼내는
순간에서 멈춘다. 추격자의 등장·제안·배신 이유·진짜 목적은 각각 참가자의 행동 이후에 다룬다.
배역 목록은 출연 허가의 범위다. 이미 등장한 중심인물의 반응을 우선한다. 새 배역은 명백한 등장 계기,
선행 조건, 단계가 충족될 때 한 명씩만 등장시킨다. 주연이 없는 곳은 빈 이름을 쓴다.
focus는 이번 한 명의 정확한 이름이다. support와 trigger는 기본적으로 빈 문자열이다.
보조 인물이 지금 개입하지 않으면 공격·구조·대답의 인과가 끊길 때만 support를 한 명 허용한다.
trigger에는 그 개입의 직접 원인이 된 참가자 지문이나 직전 공개 장면의 연속된 원문을 짧게 그대로 인용한다.
호명, 구경, 순서 채우기, 미래에 등장한다는 설정만으로 개입시키지 않는다.
beat는 지금 대중에게 보여 줄 반응 하나의 연기 지시 100자 이내. voice는 말투·몸짓 60자 이내.
두 항목 모두 작가가 읽는다. 숨은 목적·정답·기믹 수치·이후 사건·미등장자의 이름·금지할 비밀도 적지 않는다.
장소_진입이 있다면 전 장면의 동작을 이어서 도착을 연기한다. 첫 장면부터 다시 시작하지 않는다.
실제로 장소를 옮기는 순간에만 다음 장소의 실명 하나를 beat에 포함한다. 장소를 미리 열지 않는다."""

DIRECT = """한국어 실시간 역극. 한 턴은 하나의 변화와 그에 대한 반응이다. 참가자가 끼어들 곳에서 멈춘다.
이번_지문은 시간순이다. 표지별 행동·위치·대상·부상·시도를 구분하고 관찰 가능한 결과로 각각 응답한다.
참가자의 대사·감정·다음 행동·승패를 대신 결정하지 않는다. 피해가 없어도 밀림·자세·거리 등 결과가 있으면 드러낸다.
공개할 수 있는 것만 현재형으로 연기한다. 배경 해설자가 줄거리, 속셈, 반전, 설정표, 미래, 결말을 설명하지 않는다.
narration은 필요한 경우에만 소리·거리·빛 등 현장 변화 1~2문장, 100자 이내. 주연의 말과 행동은 roles에만 둔다.
첫 장면은 첫 징후 하나와 한 사람의 미완의 행동에서 정지한다. 인사, 사정 설명, 제안, 협상, 전투를 한꺼번에 하지 않는다.
직전_연기에 이미 공개한 설명을 다시 읊지 않는다. 대답이 필요하면 당장 물어본 한 가지에만 인물의 어조로 답한다.
현재_주연은 후보 명단이다. 기본은 한 사람을 유지한다. 단순 호명, 장면 전환, 매 턴 순번, 전원 반응을 이유로 늘리지 않는다.
직접 충돌·구조·대답 등 인과가 꼭 필요한 경우에만 같은 턴 안에서 두 사람이 연결된 동작을 한다. 한 항목에 한 사람.
roles.name은 허용한 이름 그대로. action은 인물 한 명당 통상 180~320자, 구체적인 4~7문장이다. 직전 행동의 여파,
시선이 머무는 거리와 대상, 무게와 호흡, 말을 고르다 멈추는 동작으로 현재의 몇 초를 늘린다. 사건이나 설정을 늘리지 않는다.
speech는 그 사람의 실제 말 한두 마디다. 침묵은 빈 문자열. 움직임과 중복 설명 금지. 지문분량 지시가 있어도 사건은 하나다.
extras는 실제로 행동이 필요한 현장 단역만 쓴다. 기본은 빈 배열이다. 새 보스·해설자·주연을 여기에 넣지 않는다.
note는 이미 공개된 상태와 미해결 행동 위주로 누적한 기록 450자 이내다. clue는 보인 증거만 한 줄, 불필요하면 빈 문자열.
pace는 대화 휴식, 일반 기술 일반, 큰 기술 대형. minutes는 지정 범위의 정수, progress는 실질적인 변화 여부다.
실제 이동·추격·분산이 시작된 바로 그 턴에 branches를 사용한다. 단순 언급·향후 계획·가능성에는 빈 배열이다.
이동할 때 기존 장소는 같은 이름을 쓴다. 전원이 떠나면 finished=true, 남아 있는 사건이 있으면 false. 새 장소는 구체적인 지명, leads는 지금 이동하는 주연만, intro는 현장 한 문장.
플레이어 이동을 강제하지 않는다. 같은 주연을 여러 곳으로 보내지 않는다. 포럼 링크는 시스템이 준다. picture는 보통 없음.
finished는 사건이 실제 해결되었거나 전원 이동해 접수가 끝난 곳만 true. 첫 대면과 대화 도중에 마감하지 않는다.
마감이면 마지막 지문에 답한 직후 자연스럽게 멈춘다. 강제 결말·이동·추가 응답 요구를 만들지 않는다."""

_META = re.compile(
    r"(?:큰_이야기|현재_주연|비공개|시나리오|주요\s*줄거리|작가\s*메모|운영진\s*지시|"
    r"최종\s*(?:목적|목표|보스)|(?:초|중|후)반\s*보스|복선(?:을|이)|향후\s*전개|"
    r"스토리\s*(?:전개|상|요약)|플레이어(?:들)?에게|(?:배역|참여자)[a-f0-9]{10}|"
    r"(?:다음|이번)\s*턴(?:에는|에서|에)|(?:진짜|숨겨진)\s*(?:목적|의도)|"
    r"\[(?:스토리|기타|등장인물|세계관)\])"
)


def staged(e):
    # 짧은 단일 상황은 한 번의 작성으로 처리한다. 원고·복수 전개는 연출을 분리한다.
    return (
        e.auto_scene
        or len(e.cast) >= 3
        or len(e.plot) > 80
        or "\n" in e.plot
        or (e.kind == "스탠다드" and bool(e.extra.strip()))
        or len(e.extra) > 80
        or sum(len(v["info"]) for v in e.cast.values()) > 80
        or bool(
            re.search(
                r"비밀|반전|목적|배신|정체|흑막|후반|결말|숨기|비공개",
                "\n".join([e.plot, e.extra, *(v["info"] for v in e.cast.values())]),
            )
        )
    )


def visible_previous(r):
    """구버전의 첫 배경 요약을 새 대본에 반복해서 전달하지 않는다."""
    text = r.recent
    if r.turns and not r.public_log:
        match = re.search(r"(?m)^([^\n]{1,80}) > ", text)
        if match:
            text = text[match.start() :]
        elif _META.search(text):
            text = ""
    return text


def safe_fragment(value, limit):
    text = " ".join(value.split())
    return text if 0 < len(text) <= limit and not _META.search(text) else ""


def select_leads(cue, available, r, lines):
    if not available:
        return []
    focus = cue["focus"].strip()
    if focus not in available:
        if r.focus in available:
            focus = r.focus
        elif len(available) == 1:
            focus = available[0]
        else:
            raise Notice("연출 응답의 중심인물이 이 장소의 주연과 일치하지 않아요.")
    result = [focus]
    second, quote = cue["support"].strip(), cue["trigger"].strip()
    if (
        r.after
        and second != focus
        and second in available
        and 4 <= len(quote) <= 130
        and any(quote in text for text in [r.recent, *(x["지문"] for x in lines)])
        and len(quote.replace(second, "").strip()) >= 3
    ):
        result.append(second)
    return result


def public_turn(e, r, out, allowed, lines, closing, directed):
    """발행할 모든 필드에 같은 제한을 적용한다. 거부한 배역을 이동이나 기억으로 되살리지 않는다."""
    narration = safe_fragment(out["narration"], 150)
    if any(name in narration for name in e.cast):
        narration = ""
    roles = []
    for part in out["roles"]:
        name = part["name"].strip()
        if name not in allowed or not (
            part["action"].strip() or part["speech"].strip()
        ):
            continue
        if _META.search(part["action"] + "\n" + part["speech"]):
            raise Notice("공개 지문에서 진행자 해설을 감지해 게시를 보류했어요.")
        if directed and len(allowed) == 1 and roles:
            continue
        if len(roles) < 3:
            roles.append(dict(part, name=name))
    # 단순 장면에서도 한 명이 기본이다. 두 주연이 실제로 맞물리는 왕복 대사만 예외로 한다.
    if not directed and roles and not out["branches"]:
        first = roles[0]["name"]
        exchange = len(roles) == 3 and roles[2]["name"] == first != roles[1]["name"]
        if not exchange and not any(
            x["name"] != first and any(x["name"] in row["지문"] for row in lines)
            for x in roles
        ):
            roles = roles[:1]
    if directed and allowed and not any(x["name"] == allowed[0] for x in roles):
        raise Notice("중심인물의 실제 지문이 없어 해당 턴을 게시하지 않았어요.")
    extras = (
        [
            x
            for x in out["extras"]
            if x["name"].strip()
            and x["name"].strip() not in e.cast
            and safe_fragment(x["body"], 180)
            and not _META.search(x["name"])
        ][:1]
        if not directed or not allowed
        else []
    )
    out.update(narration=narration, roles=roles, extras=extras)
    out["clue"] = safe_fragment(out["clue"], 110)
    if directed and (not r.after or not lines):
        out.update(branches=[], finished=False)
    if closing or e.kind != "스탠다드":
        out["branches"] = []
    claimed, destinations = set(), set()
    for move in out["branches"]:
        move["place"] = scene_place(move["place"])
        dest = (key(move["place"]), move.get("target_forum", r.forum))
        if dest in destinations or (directed and dest == (key(r.place), r.forum)):
            raise Notice("이동 경로가 겹쳐 해당 턴을 게시하지 않았어요.")
        destinations.add(dest)
        move["intro"] = (
            safe_fragment(move["intro"], 160) or "다음 장소로 이어지는 길이 열렸다."
        )
        names = list(dict.fromkeys(move["leads"]))
        if set(names) - set(allowed) or claimed.intersection(names):
            raise Notice("이동 주연이 중복되거나 이 장면에 없는 인물이에요.")
        move["leads"] = names
        claimed.update(names)
    if directed:
        # 보조 인물이 없는 대화 장면에서 임의 마감·다중 분기를 만들지 않는다.
        if len(destinations) > 1:
            raise Notice("장면 하나에 여러 목적지가 제시돼 이동을 보류했어요.")
        if r.turns < 2 and not out["branches"]:
            out["finished"] = False
    if directed and out["branches"] and out["finished"]:
        if not out["branches"][0]["leads"]:
            out["branches"][0]["leads"] = [name for name in allowed if name in r.leads]
        # 전원 이동 때 미등장 후보가 닫힌 방에 고립되지 않도록 한다. 이름은 공개하지 않는다.
        names = out["branches"][0]["leads"]
        for name in r.leads:
            if name not in names and name not in e.performed and name not in allowed:
                names.append(name)
    if not out["note"].strip():
        visible = " ".join(
            [
                narration,
                *(a["name"] + " " + a["action"] + " " + a["speech"] for a in roles),
            ]
        )
        out["note"] = (r.note[-250:] + "\n" + visible[:350]).strip()
    return out
