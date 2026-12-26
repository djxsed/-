"""사건 전체를 읽는 비공개 연출과 참가자가 볼 수 있는 한 장면을 분리한다."""

from __future__ import annotations

import re

from ai import Notice, obj

from .event_format import actor_name
from .event_routes import key, scene_place

SCENE_REV = "S12-R2"

_TEXT = {"type": "string"}
LOCATION = obj(place=_TEXT)
BEAT = obj(focus=_TEXT, support=_TEXT, trigger=_TEXT, beat=_TEXT, voice=_TEXT)
LOCATION_RULE = """현재 장면을 진행할 포스트의 실제 장소명 하나만 place에 쓴다.
직전 공개 장면의 현장 > 원고 첫 장면 > 모집 소개 순으로 판단한다. 포럼은 이미 정해져 있다.
예시 '하람고등학교 운동장'. 제목·인물·사건·미래 목적지·채널명·생성 지시·번호는 제외한다."""

PLAN_BEAT = """실시간 역극의 비공개 연출을 맡는다. 참가자들이 전개를 대신 떠밀 필요 없이 원고와 현장의 원인으로 사건을 직접 진행한다.
먼저 이번 지문 전체를 읽고 동시 행동의 순서와 결과, 지금 충족된 등장 조건, 아직 못 푼 질문을 고른다.
beat에는 배역 ID나 해설 없이 짧은 문장으로 이번 턴에 실제로 공개할 대답·행동의 결과와 그로 인해 벌어지는 다음 사건까지 구체적으로 쓴다.
도입도 즉시 움직인다. 부상자를 여럿이 구호하고 원인을 물었다면 처치 효과, 아는 범위의 추격자 단서와 방향을 함께 밝히고,
추격이 이미 따라붙었다면 현장에 도착한 추격자가 실제로 끼어든다. 한 단서씩 끊거나 개입 직전에서 멈추지 않는다.
거듭된 질문에는 목적·제안·증거·대립 중 원고상 지금 가능한 내용을 내놓는다. 정체가 이어지거나 시간이 부족할수록 다음 분기를 앞당긴다.
참가자의 선택, 승패, 피해와 결말을 확정하지 않는다. 단계가 오지 않은 인물, 반전과 비밀은 남긴다. 이동은 실제 출발 때만 허용한다.
focus에 이 장소에서 이번에 주도하는 인물의 정확한 이름을 쓴다. 필요하면 직전과 바꾼다. 주연이 없다면 빈 문자열.
support에는 인과가 이어지는 다른 주연들의 정확한 이름을 쉼표로 구분한다. 첫 장면부터 함께 행동하는 두 주연도 focus와 support로 나눈다. 이때 trigger에 등장 원인을 쓰고 각자가 실제로 한 일을 beat에 적는다. 아직 등장하지 않는 인물은 제외한다.
trigger에는 계기가 된 지문이나 직전 공개 대목을 그대로 인용한다. 원고상 지금 등장할 때는 '등장: 구체적 현장 원인'으로 적고 beat에서 그 인물의 행동을 지시한다.
공격을 받으면 합공 전체의 충돌·방어·대가부터 즉각적인 반격까지 지정한다. 사진이 있으면 충격에 강약을 준다.
voice에는 이번 배역별 말버릇, 감정, 사용 가능한 기술과 공개 가능한 정확한 수치만 쓴다.
beat와 voice는 작가에게 전달될 공개 가능한 장면 소재다. 미공개 설정이나 이후 계획, 등장하지 않는 인물의 이름, 운영 지시는 넣지 않는다.
장소_진입이 있으면 앞선 움직임을 이어간다. 회차 마감이면 현재 선택의 결과를 보여 주고 다음 사건을 억지로 열지 않는다."""

DIRECT = """한국어 디스코드 실시간 역극. 이번 지문 끝까지 읽고 직전 상태에서 곧바로 이어간다. 한 턴 안에서 행동의 결과와 다음 사건을 모두 보여 준다.
마지막에 참가자의 선택이 의미를 갖는 새 상황을 남긴다. 시선을 옮기고 숨을 쉬는 동작, 질문 되받기, 공격 직전 정지로 턴을 허비하지 않는다.
동시 지문은 구조·추궁·엄호·공격 같은 목적과 인과로 묶는다. 여러 방향의 시도가 서로 어떤 빈틈이나 효과를 냈는지 길고 구체적으로 잇는다.
한 명에게만 답하거나 사람별로 이름을 호명하며 댓글을 복창하지 않는다. 대답할 수 있는 질문에는 이유와 핵심 정보를 한 번에 말하고 스스로 행동한다.
부상자에게 구조와 신고가 들어오면 처치의 즉각적인 변화, 사건의 단서, 다가오는 위협이 이어질 수 있다. 개입할 조건이 된 인물은 그 자리에서 말하고 행동한다.
참가자의 대사·선택·감정·명중·사망은 대신 정하지 않는다. 공개된 사실과 현재 연기 지시만 쓰며 설정표, 연출 해설, 미래, 운영 지시를 노출하지 않는다.
roles는 발행 순서다. 항목 하나는 메시지 하나. 한 인물이 행동→발언→재행동으로 같은 턴에 두세 번 이상 이어도 된다. 필요한 수를 직접 판단한다.
현재_주연의 정확한 이름만 roles.name에 쓴다. 연속 행동이나 대화의 인과로 자연스럽게 교차하고, 조용한 장면은 혼자 해도 된다.
action은 동작과 결과를 짧은 문단으로, speech는 인물만의 어휘·말투·긴장·농담·분노가 담긴 실제 대사로 적는다. 말이 필요하면 완결된 여러 문장으로 충분히 말한다.
각 줄은 줄바꿈으로 분리한다. 메시지별 분량 설정을 지키고 길면 같은 배역의 다음 항목으로 이어라. 대사와 행동이 번갈아도 된다. 침묵은 빈 문자열.
중요한 의성어나 말에만 **강조**, *기울임*, ~~말 끊김~~, 긴 대시와 여백을 절제해 쓴다. 긴 인용문과 같은 문장 패턴 반복 금지.
공격에는 같은 턴에 반드시 충돌과 유효한 피해 또는 방어의 대가, 즉각적인 반격 시도까지 쓴다. 회피로 끝내지 않는다. 연속 공격은 접근 순서와 사각까지 잇는다.
이미지 표시는 강조 의도다. 보지 못한 사진의 내용을 지어내지 않는다. 첨부와 함께 선언한 강타에는 방어해도 자세 붕괴·파손·환경 피해와 후속 행동이 체감되게 한다.
가벼운 공격과 방어에도 해당 행위자에게 근거 있는 수치를 행동 직후 〔방어 · 위력 4 · 힘 5〕처럼 쓴다. 반드시 실제 수치만 사용하고 힘과 위력, 공격자와 방어자를 혼동하지 않는다.
narration은 현장에서 독립적으로 바뀐 것만 간결하게 쓴다. 행동과 중복되면 비운다. extras는 실제 필요한 현장 단역만 쓴다. 새 보스나 주연을 단역으로 만들지 않는다.
note에는 이미 드러난 변화, 부상과 미해결 행동을 누적한다. clue는 공개된 증거만. progress는 실질적 변화 여부다.
pace는 대화 휴식, 일반 기술 일반, 큰 기술 대형. minutes는 제안할 분 단위 정수다. picture는 장면에 맞는 효과나 배경으로 고른다.
실제 이동·추격·분산이 시작되면 branches에 구체적 지명과 이동하는 주연만 넣는다. 언급만으론 이동하지 않는다. 같은 주연의 중복 이동은 금지한다.
finished는 장소의 사건이 해결되거나 전원 이동한 때만 true. 마감이면 접수한 행동을 끝까지 처리하되 강제 결말·추가 이동·재응답 요구를 만들지 않는다."""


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


def scene_brief(cue, allowed, cast, *, closing, reasons=None):
    """연출 메모를 공개 작가에게 보낼 부분만 남긴다. 원고나 내부 기억을 대체문에 넣지 않는다."""
    reasons = [] if reasons is None else reasons
    hidden = set(cast) - set(allowed)

    def visible(value, limit, field):
        # 모델이 참가자 표지를 인용해도 내부 식별자를 그대로 넘기지 않는다.
        text = re.sub(r"(?:배역|참여자)[a-f0-9]{10}(?![a-f0-9])", "현장 인물", value)
        text = " ".join(text.split())
        # 비공개 표시 뒤에 여러 문장으로 설명이 이어질 수 있어 해당 필드 전체를 버린다.
        if _META.search(text):
            reasons.append(field + "-해설제외")
            return ""
        if any(len(n) > 1 and n in text for n in hidden):
            reasons.append(field + "-미등장제외")
            return ""
        if len(text) <= limit:
            return text
        reasons.append(field + "-길이조정")
        sentences = re.split(r"(?<=[.!?。！？])\s+", text)
        if len(sentences) == 1:
            return ""
        # 마지막 결과와 첫 동작을 우선 보존하고, 완전한 문장만 사용한다.
        keep = {}
        for index in [len(sentences) - 1, *range(len(sentences) - 1)]:
            piece = sentences[index]
            if len(piece) <= limit:
                keep[index] = piece
                limit -= len(piece) + 1
        return " ".join(keep[i] for i in sorted(keep))

    beat = visible(cue["beat"], 1400, "연출")
    if not beat:
        reasons.append("공개장면으로계속")
        beat = (
            "공개된 직전 장면과 지금 들어온 행동의 결과를 보여 주며 회차를 마무리한다."
            if closing
            else "직전 공개 장면과 현재 장소에서 이어간다. 접수한 행동을 함께 처리하고 눈앞에서 달라진 상황을 보여 준다. "
            "도입이라면 현장에 있는 인물의 구체적 행동부터 시작한다. 미공개 인물·사건과 목적지를 추측하지 않는다."
        )
    return beat, visible(cue["voice"], 600, "말투")


def present_action(name, beat):
    """등장 인물로 지명된 배역의 현장 행동을 확인한다. 단순 언급·예고는 제외한다."""
    if _META.search(beat):
        return False
    pattern = (
        r"(?<!\w)"
        + r"\s*".join(map(re.escape, name.split()))
        + r"(?:은|는|이|가|도)\s*"
    )
    for sentence in re.split(r"[.!?。！？\n]", beat):
        subject = re.search(pattern, sentence)
        if not subject or re.search(
            r"추후|훗날|나중|이후|다음|후반|아직|예정|예고|암시|등장하지|아니|없[는다]|않[는다]|것이다|하게 된다|언급|회상|정체|비밀|숨겨",
            sentence,
        ):
            continue
        if re.search(
            r"(?:다|한다|했다|였다|낸다|등장|개입|대답|발언|공격|행동)\s*$",
            sentence[subject.end() :],
        ):
            return True
    return False


def select_leads(cue, available, r, lines):
    if not available:
        return []
    # 일부 모델은 두 명을 focus 한 칸에 넣거나 등장 사유를 비운다.
    focus = actor_name(cue["focus"], available)
    support = re.split(r"[,，|·/;\n]", cue["support"])
    if focus not in available:
        group = [actor_name(n, available) for n in re.split(r"[,，|/;\n]", focus)]
        if len(group) > 1 and all(n in available for n in group):
            focus = group[0]
            support.extend(group[1:])
    if focus not in available:
        if r.focus in available:
            focus = r.focus
        elif len(available) == 1:
            focus = available[0]
        else:
            # 이름이 틀려도 엉뚱한 미등장 배역을 꺼내지 않는다.
            known = [n for n in available if n in r.recent or n in r.public_log]
            matched = [n for n in available if present_action(n, cue["beat"])]
            if known:
                focus = known[0]
            elif matched:
                focus = matched[0]
                support.extend(matched[1:])
            else:
                return []
    if not r.after and not any(x.strip() for x in support):
        # 첫 장면의 support 칸 자체가 비어도 행동 주체가 명확한 경우만 보충한다.
        support.extend(
            n for n in available if n != focus and present_action(n, cue["beat"])
        )
    result = [focus]
    quote = cue["trigger"].strip()
    observed = 3 <= len(quote) <= 300 and any(
        quote in text for text in [r.recent, *(x["지문"] for x in lines)]
    )
    for second in support:
        second = actor_name(second, available)
        if not second or second not in available or second in result:
            continue
        entry = (
            quote.startswith(("등장:", "등장："))
            and len(quote) >= 7
            and second in cue["beat"]
        )
        # 명시적 보조 배역이 지금 행동했다면 trigger의 문구 형식에 의존하지 않는다.
        active = present_action(second, cue["beat"])
        if (
            entry
            or active
            or (r.after and observed and len(quote.replace(second, "").strip()) >= 2)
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
        # 해설이 섞인 필드만 제외하고 다른 대사·행동은 그대로 살린다.
        normalized = dict(part, name=name)
        for key_name in ("action", "speech"):
            if _META.search(normalized[key_name]):
                normalized[key_name] = ""
        if not (normalized["action"].strip() or normalized["speech"].strip(' "“”\n')):
            continue
        if not roles or roles[-1] != normalized:
            roles.append(normalized)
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
    if closing or (e.kind != "스탠다드" and e.cap == 1):
        out["branches"] = []
    if r.alternative:
        # 물리 포럼이 달라도 이미 개설한 대체 장소에 같은 지명으로 다시 이동하지 않는다.
        moves = [m for m in out["branches"] if key(m["place"]) != key(r.place)]
        if len(moves) != len(out["branches"]):
            out.update(branches=moves, finished=False)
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
    if directed and r.turns < 2 and not out["branches"]:
        out["finished"] = False
    if directed and len(out["branches"]) > 1 and out["finished"]:
        # 미등장 후보가 남은 경우, 닫히는 장소에 영구적으로 고립시키지 않는다.
        for name in r.leads:
            if name not in claimed and name not in e.performed and name not in allowed:
                out["branches"][0]["leads"].append(name)
        if any(name not in claimed and name in allowed for name in r.leads):
            out["finished"] = False
    if directed and len(out["branches"]) == 1 and out["finished"]:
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
