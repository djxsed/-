"""공개 지문을 위한 장면 단서, 대화 조판과 전투 처리. 모델에 참가자 파일은 넘기지 않는다."""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from ai import Notice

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


STYLE_RULE = """지문_양식 기본은 디스코드 극본체다. 무대 동작은 한 줄 한 호흡으로, 말과 행동 사이에 여백을 둔다. 따옴표와 행동의 -# 표시는 시스템이 붙인다.
차분한 대사에는 핵심 어구만 *기울임* 또는 **강조**한다. 감정이 폭발할 때는 대사 줄 맨 앞에 ## 또는 절정의 # 을 붙인다.
기술 선언도 ## 로, 효과음은 독립된 줄에 〔효과음: 치지직—!〕처럼 쓴다. 기술명과 위력이 이미 확인되면 〔나비의 품격 · 위력 6〕처럼 표기한다.
변신은 동작과 변화를 이어 쓰고 실제 변화한 수치만 적는다. 모든 발언을 외치지 말고 캐릭터의 고유한 리듬을 살린다. 예시 문구와 기술은 복사하지 않는다.
자동은 장면에 따라 문단, 강조와 제목의 사용을 스스로 조절한다. 직접은 지정한 양식으로 인용부호와 줄머리까지 직접 작성한다. 링크, 이미지 번호, 코드 블록은 쓰지 않는다."""

_PREFIX = re.compile(r"^(#{1,3}|-#|>)\s+")
_SOUND = re.compile(
    r"^(?:콰|쾅|쿵|쿠웅|탕|퍽|치직|치지|지직|쨍|파직|펑|쾌|카앙|철컥)[가-힣!！.…~—\- ]{0,20}[!！…—\-]$"
)
_TICK = chr(96)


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
        if not heading and len(text) < 75 and re.search(r"[!！]{2,}$", text):
            heading = "## "
        if heading != "-# ":
            text = '"' + text + '"'
    elif not heading:
        heading = "-# "
    return heading + pad + text


def format_parts(e, move, speech):
    """줄 수는 메시지별 상한이다. 초과분도 원문 순서대로 이어서 발행한다."""
    move = MARKER.sub(lambda m: "\n" + m[0] + "\n", move)

    def styled(text, talk):
        result = []
        for line in readable(
            text, speech=talk or e.style_mode == "직접", custom=e.style_mode == "직접"
        ):
            value = "\n".join(
                filter(
                    None,
                    (
                        stage_line(x, speech=talk, mode=e.style_mode, indent=e.indent)
                        for x in line.splitlines()
                    ),
                )
            )
            if value:
                result.append(value)
        return result

    moves, spoken = styled(move, False), styled(speech, True)
    a, b = e.action_lines or len(moves) or 1, e.speech_lines or len(spoken) or 1
    blocks = []
    for i in range(0, len(moves), a):
        group = moves[i : i + a]
        rows = []
        for j, line in enumerate(group):
            isolated = line.lstrip().startswith((_TICK, "#"))
            if (
                j
                and (
                    isolated
                    or group[j - 1].lstrip().startswith((_TICK, "#"))
                    or j % 2 == 0
                )
                and e.style_mode != "직접"
            ):
                rows.append("")
            rows.append(line)
        blocks.append("\n".join(rows))
    for i in range(0, len(spoken), b):
        paragraph = "\n".join(spoken[i : i + b])
        if i == 0 and blocks:
            blocks[-1] += "\n\n" + paragraph
        else:
            blocks.append(paragraph)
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
        raise Notice("전투를 수행할 인물이 이 장소의 허용 명단에 없어요.")
    if not name:
        name = next(
            (n for n in allowed if any(n in x["지문"] for x in attacks)), allowed[0]
        )
    actor = [part for part in roles if part["name"].strip() == name]
    action = "\n".join(x["action"] for x in actor)
    impact, counter = (combat.get(k, "").strip() for k in ("impact", "counter"))
    if any(text and not safe(text, len(text)) for text in (impact, counter)):
        raise Notice("전투 지문에 비공개 해설이 있어 게시를 보류했어요.")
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
