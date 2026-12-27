"""공개 지문을 위한 장면 단서, 대화 조판과 전투 처리. 모델에 참가자 파일은 넘기지 않는다."""

from __future__ import annotations

import re
from difflib import SequenceMatcher

# 따옴표 속 협박, 준비와 선언만으로 공격을 확정하지 않는다.
ATTACK = re.compile(
    r"후려(?:치|친|차|찬)|찌른|찌르며|찔러|내리(?:치|친|꽂)|내려찍|찍어누르|"
    r"휘두(?:르|른)|베어|베었|베다|베며|쏘아|쏜다|발사(?:한|하|했|된|되)|"
    r"가격(?:한|하|했)|강타(?:한|하|했)|타격(?:한|하|했)|들이받|날려|"
    r"(?:공격|반격)(?:한|하|했|을\s*(?:날|가|퍼붓|시도))|"
    r"(?:주먹|펀치|발차기|검기|일격|창|칼|총알|화살|광선|충격파).{0,24}(?:날[리린아]|뻗|꽂|겨눠\s*쏘|덮친)|"
    r"차올린|걷어찬|후려갈|내지(?:른|르)|폭발시|터뜨[리린]|때린|가격했|베어낸|"
    r"내던[지진]|난사(?:하|한)|총을\s*쏘|덮치|때리며|내려친|쳐올린|쳐박|걷어차|휘갈[기긴]|"
    r"두들겨|던진다|후려갈긴|휘둘렀|주먹을.{0,10}지른|들이민다"
)
PREP = re.compile(
    r"공격한\s*(?:이유|사실|거|게|건|자)|준비|연습|하지\s*않|하지\s*못|공격할\s*까|않기로|(?:하|르|리)려다\s*멈|(?:말|소리)만"
)
COUNTER = re.compile(
    r"반격(?:을\s*가|한|하|했)|되받아|맞받아|되쏘|되돌려|역습|되던[지진]|되친"
)
DEFLECT = re.compile(
    r"방어|가드|막(?:아|는|고|았|는다)|받아내|받아낸|피하|피한|흘려|쳐낸|비껴|튕겨|버틴|밀려|내몰|얻어맞|꺾[이인]|찢[기긴어]|휘청|처박"
)
DISABLED = re.compile(
    r"기절|전투\s*불능|행동\s*불능|반격\s*불가|의식[을이]?\s*(?:잃|끊|없)|혼절|사망|숨이 끊|쓰러져\s*움직이지|완전히\s*구속"
)
QUOTED = re.compile(r'“[^”\n]*”|"[^"\n]*"')
STAT = re.compile(
    r"(위력|힘|이동속도|속도|민첩|민첩성|지능|냉철|내구도?|방어력|체력|스탯)\s*[:：=]?\s*(\d+(?:\.\d+)?)(?!\d)"
)
MARKER = re.compile(r"〔(공격|방어|반격|회피|피격)([^〕\n]*)〕")
PAUSE = re.compile(r"(?<=[.!?。！？])\s+(?=[^\s])")
STILL = re.compile(
    r"시작한다|하려 한다|멎는다|멈춘다|기다린다|틈이 남는다|떨어지기 시작|살핀다|바라본다|대답을 기다"
)
MICRO = re.compile(r"턱|눈길|시선|무게|팔꿈치|장화|숨을|입술|손가락|한 박자|고개를")


def is_attack(text):
    return any(
        ATTACK.search(s) and not PREP.search(s)
        for s in re.split(r"[\n.!?。]", QUOTED.sub("", text))
    )


def signals(lines):
    attacks, art = [], []
    for index, row in enumerate(lines, 1):
        if is_attack(row["지문"]):
            attacks.append(index)
        if row.get("이미지"):
            art.append(index)
    return {
        "화자수": len({row.get("화자") for row in lines}),
        "공격후보_행번호": attacks,
        "이미지첨부_행번호": art,
        "질문수": sum("?" in row["지문"] for row in lines),
    }


def stats(text):
    return list(dict.fromkeys(f"{k} {v}" for k, v in STAT.findall(text)))


def stat_text(kind, raw):
    values = stats(raw)
    if not values:
        return ""
    return "  " + chr(96) + " · ".join([kind, *values]) + chr(96)


def readable(text, *, speech=False, custom=False):
    """보호된 마크다운은 통째로 두고 긴 문단을 문장 경계에서 나눈다."""
    result = []
    for line in text.splitlines():
        line = line.strip() if custom else line.strip().lstrip("> ").strip()
        if not line:
            continue
        if line.startswith("〔") and MARKER.fullmatch(line):
            tag = MARKER.fullmatch(line)
            if label := stat_text(tag[1], tag[2]):
                if result:
                    result[-1] += "\n" + label
                else:
                    result.append(label)
            continue
        if (
            not speech
            and len(line) > 60
            and not re.search(r"[*_~][^*_~]*[.!?]\s+[^*_~]*[*_~]", line)
        ):
            result.extend(PAUSE.split(line))
        else:
            result.append(line)
    return result


STYLE_RULE = """한국어 실시간 극본이다. 인물마다 평소 호칭·어휘·문장 끝·말의 속도·금기를 설정에서 찾아 지킨다.
같은 도발에도 겁을 감추려 떠드는 아이, 웃다가 한 단어에서 목이 막히는 광인, 대꾸 대신 손부터 나가는 인물은 다르다.
방금 전 상대의 구체적인 말이나 선택이 그 인물의 욕구를 어떻게 건드렸는지 잡는다. 그 감정이 무너뜨린 버릇과 바로 내린 결정을 대사와 행동으로 보여 준다.
누구에게나 냉소적 반문, 차분한 경고, 짧은 감탄을 주지 않는다. 냉정한 인물은 냉정을 지키되 무엇을 잃을까 두려운지 선택과 말실수에 묻힌다.
시선·호흡을 차례로 중계하거나 감정의 이름을 나열하지 않는다. 무게가 실린 동작 → 맞닿은 곳의 소리와 변화 → 주변에 연쇄되는 결과를 한 장면으로 그린다.
기본·자동 양식에서는 사건의 원인부터 시작한다. 급한 경고·명령·웃음은 대사가 먼저, 기습은 충격음이 먼저, 말이 끊기면 그 사이에 행동을 끼운다.
한 메시지 안에서 말과 행동을 교차할 수 있다. 행동 첫머리에 〔순서:대행대행〕처럼 표기한다. 대=대사 묶음, 행=행동 묶음이다.
대행, 행대행, 대행대, 대행대행 등 필요한 순서만 쓴다. 대사와 행동은 각각 해당 칸에 등장 순서대로 줄바꿈해 넣고 같은 종류를 두 번 배치할 때는 두 줄 이상 쓴다.
직전 장면과 똑같은 시작·마무리가 반복되면 다른 호흡을 택한다. 대사만, 행동만으로 끝내도 된다. 효과음 앞에서 줄을 바꾼다.
기본에서 따옴표와 행동의 -# 표시는 시스템이 붙인다. 속삭임은 *기울임*, 외침과 기술 선언은 ## , 절정의 한 줄은 # 을 맨 앞에 붙인다.
실제 소리가 나는 큰 충돌·붕괴·변신은 재질에 맞는 독립된 〔효과음: 카가각—!〕과 물리적 여파를 보여 준다. 기술명과 수치는 확인된 것만 〔기술명 · 위력 6〕처럼 쓴다.
자동은 장면에 따라 인용문·본문·제목을 직접 섞는다. 직접 양식에서는 사용자가 지정한 서식과 순서를 우선하며 순서 표지를 쓰지 않는다. 예시 복사, 링크, 이미지 번호, 코드 블록 금지."""

_PREFIX = re.compile(r"^(#{1,3}|-#|>)\s+")
_SOUND = re.compile(
    r"^(?:콰|쾅|쿵|쿠웅|탕|퍽|치직|치지|지직|쨍|파직|펑|쾌|카앙|철컥)[가-힣!！.…~—\- ]{0,20}[!！…—\-]$"
)
_TICK = chr(96)


_ORDER = re.compile(r"^\s*〔\s*순서\s*[:：]\s*([대사행동\s→,>\-]{1,64})〕\s*")
_NOISE = re.compile(r"〔효과음\s*[:：·]?\s*[^〕\n]+〕")
_IMPACTS = (
    (r"폭발(?:하|한|했|이|음)|폭음|폭파|터져 나", "콰아앙—!"),
    (r"유리.{0,12}(?:깨|산산|부서|터지)", "쨍그랑!"),
    (r"무너져|무너진다|붕괴|지면이 갈라", "쿠르르릉—!"),
    (r"전류.{0,12}(?:튄|튀|흐른|감)|번개가 내리|스파크가 튄", "파지지직!"),
    (r"검날.{0,14}(?:맞부딪|부딪)|칼날.{0,14}맞물", "카앙—!"),
)


def take_order(text):
    match = _ORDER.match(text)
    if not match:
        return "", text
    return re.sub("[^대행]", "", match[1]), text[match.end() :]


def layout(moves, words, order="", *, previous="", npc=False, custom=False):
    """각 종류 안에서 원래 순서를 보존한다. 묶을 줄이 부족해도 내용을 버리지 않는다."""
    if not moves or not words:
        return [(bool(words), x) for x in (words or moves)]
    if not order:
        first = words[0].lstrip(' "“')
        if custom:
            order = "대행" if npc else "행대"
        elif re.search(
            r"^(?:#|멈춰|잠깐|비켜|도망|피해|안 돼|이봐|야[!,]|하하|꺄|흐아)|[!！]{2,}",
            first,
        ):
            order = (
                "대행대행"
                if len(words) > 1 and len(moves) > 1
                else "대행대"
                if len(words) > 1
                else "대행"
            )
        elif re.search(
            "효과음|쳐들|부딪|무너|폭발|날아들|깨지|가로막|받아내", moves[0]
        ):
            order = "행대행" if len(moves) > 1 else "행대"
        elif re.search(r"[?？]$", first):
            order = "대행대" if len(words) > 1 else "대행"
        elif re.search(
            "말을 (?:마치|끊)|말끝|외치며|소리치며|내뱉|말과 동시에|대답 대신", moves[0]
        ):
            order = "대행대" if len(words) > 1 else "대행"
        elif len(moves) > 1 and re.search(
            "고개|뒷걸음|달려|돌아서|돌아선|뻗|움켜|내민|뛰어|사라|내리", moves[-1]
        ):
            order = "행대행"
        else:
            # 뚜렷한 계기가 없는 일상 대화는 직전 글의 시작 방식을 그대로 되풀이하지 않는다.
            opener = re.search(r'-# |["“]|〔효과음', previous)
            talk_first = opener[0] == "-# " if opener else npc
            if talk_first:
                order = "대행대" if len(words) > 1 and previous else "대행"
            else:
                order = "행대행" if len(moves) > 1 and previous else "행대"
    groups = {True: words, False: moves}
    at = {True: 0, False: 0}
    result = []
    for kind in "대행":
        if kind not in order:
            order += kind
    for index, k in enumerate(order):
        talk = k == "대"
        rows = groups[talk]
        remaining = order[index:].count(k)
        # 경고 한 마디 뒤의 본 대사나 충돌 뒤의 여운은 끝 묶음에 남긴다.
        count = len(rows) - at[talk]
        n = count if remaining == 1 else 1
        if remaining == 2 and not talk and count > 2:
            # 충돌음과 파손 묘사는 붙이고 움직임의 여운만 다음 대사 뒤에 둔다.
            n = count - 1
        batch = rows[at[talk] : at[talk] + n]
        result.extend((talk, row) for row in batch)
        at[talk] += len(batch)
    return result


def stage_line(text, *, speech=False, mode="기본", indent=1):
    # 제목·작은 글씨 표시는 반드시 첫 열에 둔다. 일반 공백은 디스코드가 잘라낸다.
    pad = "\u3000" * indent
    text = text.strip().replace("ˋ", _TICK)
    text = re.sub(_TICK + r"{2,}", "", text).strip()
    if not text:
        return ""
    heading = ""
    if match := _PREFIX.match(text):
        heading, text = match[1] + " ", text[match.end() :].strip()
    if text.startswith(_TICK) and text.endswith(_TICK) and text.count(_TICK) == 2:
        return pad + text
    text = text.replace(_TICK, "")
    if not text:
        return ""
    if text.startswith("〔") and text.endswith("〕"):
        inner = re.sub(r"^효과음\s*[:：·]?\s*", "", text[1:-1]).strip()
        if inner and (inner != text[1:-1] or STAT.search(inner)):
            return pad + _TICK + inner + _TICK
    if mode == "직접":
        return heading + pad + text
    if not speech and _SOUND.fullmatch(text.strip("*")):
        return pad + _TICK + text.strip("*") + _TICK
    if speech:
        text = text.strip(' "“”')
        if not text:
            return ""
        if not heading and len(text) < 75:
            if re.search(r"[!！]{3,}$", text) or re.match(
                r"^(?:으아아|흐아아|꺄하하).*[!！]$", text
            ):
                heading = "# "
            elif re.search(
                r"[!！]{2,}$|(?:죽어|비켜|멈춰|피해|안 돼|도망쳐|덤벼라|살려 줘)[!！]$",
                text,
            ):
                heading = "## "
        if heading != "-# ":
            text = '"' + text + '"'
    elif not heading:
        heading = "" if mode == "자동" and len(text) >= 34 else "-# "
    return heading + pad + text


def format_parts(e, move, speech, *, previous="", sound=True):
    """줄 제한에 닿은 시점에만 다음 메시지로 이어서 보낸다."""
    order, move = take_order(move)
    other_order, speech = take_order(speech)
    order = order or other_order
    custom = e.style_mode == "직접"
    move = MARKER.sub(lambda m: "\n" + m[0] + "\n", move)
    if not custom:
        move = _NOISE.sub(lambda m: "\n" + m[0] + "\n", move)
    moves = readable(move, custom=custom)
    words = readable(speech, speech=True, custom=custom)
    if (
        sound
        and not custom
        and not re.search(r"효과음|[ˋ]|콰|쾅|쿠웅|파직|카앙|쨍그랑", move)
    ):
        for i, row in enumerate(moves):
            effect = next((v for k, v in _IMPACTS if re.search(k, row)), "")
            if effect and not re.search("않|없|직전|처럼|다면|예정|듯|가정|기억", row):
                moves[i] = "〔효과음: " + effect + "〕\n" + row
                break
    limits = {False: e.action_lines, True: e.speech_lines}
    counts = {False: 0, True: 0}
    blocks, rows = [], []
    last = None
    for talk, raw in layout(moves, words, order, previous=previous, custom=custom):
        line = "\n".join(
            filter(
                None,
                (
                    stage_line(x, speech=talk, mode=e.style_mode, indent=e.indent)
                    for x in raw.splitlines()
                ),
            )
        )
        if not line:
            continue
        if limits[talk] and counts[talk] >= limits[talk]:
            blocks.append("\n".join(rows))
            rows, counts, last = [], {False: 0, True: 0}, None
        if rows and (
            last != talk
            or (
                not custom
                and (
                    line.lstrip().startswith((_TICK, "#"))
                    or rows[-1].lstrip().startswith((_TICK, "#"))
                    or (not talk and counts[talk] % 2 == 0)
                )
            )
        ):
            rows.append("")
        rows.append(line)
        counts[talk] += 1
        last = talk
    if rows:
        blocks.append("\n".join(rows))
    return blocks


def quality_issue(out, previous, profile):
    acted = " ".join(p["action"] for p in out["roles"])
    said = " ".join(p["speech"] for p in out["roles"]).strip()
    combat = out.get("combat", {})
    if profile["공격후보_행번호"] and combat.get("state") not in (
        "대상아님",
        "반격불가",
    ):
        counter = combat.get("counter", "").strip()
        impact = combat.get("impact", "").strip()
        if not DISABLED.search(acted + impact):
            if not (counter or is_attack(acted) or COUNTER.search(acted)):
                return "공격의 충돌 결과와 같은 턴의 실제 반격이 빠졌다."
            if not impact and not DEFLECT.search(acted):
                return "선행 공격에 대한 방어나 피격 묘사가 빠졌다."
            if profile["이미지첨부_행번호"] and ("반 발" in impact or len(impact) < 12):
                return "사진을 동반한 강타의 운동량과 실제 대가를 반영한다."
            if len(profile["공격후보_행번호"]) >= 3 and len(impact + acted) < 36:
                return "합공의 순서와 사각에서 이어진 공격까지 한 장면에서 처리한다."
    if not acted and not said:
        return ""
    if len(acted) > 30 and previous:
        old, new = [re.sub(r"[\W_]", "", text)[:1800] for text in (previous, acted)]
        if new and (new in old or SequenceMatcher(None, old, new).ratio() > 0.76):
            return "직전 행동이 반복됐다. 바로 다음 사건을 실행한다."
    if (
        (profile["질문수"] >= 2 and len(said) < 22 and len(acted) < 130)
        or (len(MICRO.findall(acted)) >= 3 and len(said) < 22 and STILL.search(acted))
        or (not out["progress"] and len(said) < 20 and STILL.search(acted))
    ):
        return (
            "몸짓과 한마디로 멈췄다. 질문들을 묶어 실제 답과 다음 사건까지 보여 준다."
        )
    return ""


def combat_parts(out, allowed, profile, lines, *, closing, safe):
    """전투를 공개 배역에만 연결한다. 옛 형식의 출력도 이 경로에서 수습한다."""
    combat = out.pop("combat", {})
    attacks = [lines[i - 1] for i in profile["공격후보_행번호"]]
    if not attacks or not allowed:
        return
    roles = out["roles"]
    name = combat.get("actor", "").strip()
    if name and name not in allowed:
        return
    if not name:
        name = next(
            (n for n in allowed if any(n in x["지문"] for x in attacks)), allowed[0]
        )
    actor = [part for part in roles if part["name"].strip() == name]
    action = "\n".join(x["action"] for x in actor)
    impact, counter = (
        text if safe(text, len(text)) else ""
        for text in (combat.get(k, "").strip() for k in ("impact", "counter"))
    )
    if combat.get("state") == "대상아님" and not impact and not counter:
        return
    explicit = bool(combat.get("actor", "").strip()) and combat.get("state") == "반격"
    disabled = combat.get("state") == "반격불가" or DISABLED.search(action + impact)
    # 충돌 칸이 비고 반격만 올 때도 공격의 순서를 지킨다.
    if (
        explicit
        and not disabled
        and not impact
        and not DEFLECT.search(action)
        and (actor or counter)
    ):
        impact = (
            "**콰앙—!** 타격에 방어가 뜯겨 나가듯 벌어진다. 충격이 몸을 통째로 밀어낸다."
            if any(row.get("이미지") for row in attacks)
            else "몸을 틀어 일격을 받아낸다. 충격이 옆으로 빠지며 중심이 흔들린다."
        )
    if not actor and not impact:
        if disabled:
            out["short_window"] = True
        return
    if impact and any(x.get("이미지") for x in attacks):
        weak = re.search(r"반\s*발|살짝|미동도|꿈쩍도|조금\s*밀", impact)
        if weak and not re.search(
            "파손|파편|부서|무너|피가|갈라|터져|균열|휘청|금이", impact
        ):
            # 캐릭터의 방어 판정은 유지하고, 바깥으로 빠지는 충격을 보여 준다.
            impact += "\n**콰앙—!** 막아 낸 지점을 축으로 압력이 터진다. 옷자락과 먼지가 한꺼번에 뒤집힐 만큼 거센 여파가 등 뒤로 쏟아진다."
    if impact and impact not in action:
        roles.insert(0, {"name": name, "action": impact, "speech": ""})
    if disabled:
        out["short_window"] = True
        return
    if counter and not re.search(
        r"(?:준비한다|시작한다|멈춘다|대기한다|반격할 수 없다)[.!…]?$",
        MARKER.sub("", counter).strip(),
    ):
        if counter not in action:
            roles.append({"name": name, "action": counter, "speech": ""})
        return
    if COUNTER.search(action) or is_attack(action):
        return
    if closing or out.get("finished"):
        return
    if not impact and not DEFLECT.search(action):
        # 표적이 불확실하면 강제 전투를 만들지 않는다.
        out["short_window"] = True
        return
    # 무장·능력 수치·명중을 임의로 덧붙이지 않는다. 원거리 대상에 근접 반격을 강제하지 않는다.
    last = attacks[-1]["지문"]
    if re.search(r"광선|화살|검기|쏘|발사|총알|사격|원거리", last):
        out["short_window"] = True
        return
    if re.search("밀려|내몰|휘청", impact + action):
        follow = "밀려나던 몸이 튕기듯 되돌아온다. 바로 앞까지 파고든 상대의 옆구리를 향해 몸통을 내지른다."
    elif re.search("낫|검|칼|창", last):
        follow = "날이 지나가는 순간, 그 안쪽으로 거리를 좁혀 무기를 쥔 쪽을 노리고 몸을 들이받는다."
    else:
        follow = "들어온 일격의 안쪽으로 바짝 파고든다. 상대의 중심을 무너뜨리려 낮게 몸을 부딪쳐 간다."
    roles.append({"name": name, "action": follow, "speech": ""})


def labeled_move(move, info):
    """표식을 생략한 모델에는 행동문 또는 명확한 단일 배역 수치만 보충한다."""
    if not move or MARKER.search(move) or re.search(r"〔[^〕]*위력[^〕]*〕", move):
        return move
    if COUNTER.search(move):
        kind = "반격"
    elif DEFLECT.search(move):
        kind = "방어"
    elif is_attack(move):
        kind = "공격"
    else:
        return move
    # 상대의 위력 표기를 방어자의 힘으로 재사용하지 않는다.
    values = [] if kind == "방어" else stats(move)
    if not values and not re.search(
        r"비밀|반전|봉인|비공개|숨겨|해방|각성|페이즈|단계|후반", info
    ):
        known = stats(info)
        # 기술별로 수치가 여럿인 경우 어떤 기술을 썼는지 추측하지 않는다.
        for prefix in (
            ("위력 ", "힘 ")
            if kind != "방어"
            else ("내구 ", "내구도 ", "방어력 ", "힘 ")
        ):
            candidates = [x for x in known if x.startswith(prefix)]
            if len(candidates) == 1:
                values += candidates
    return move + ("〔" + " · ".join([kind, *values]) + "〕" if values else "")
