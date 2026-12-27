"""발행 가능한 주연만 골라 한 장면을 연기한다. 별도의 해설 메시지는 만들지 않는다."""

from __future__ import annotations

import re

from .event_performance import distinct_scene
from .event_scene import available_now, performance_profiles, safe_fragment
from .event_style import DISABLED, MARKER, PAUSE, has_sound, take_order

ACTOR_RULE = """중심 인물의 입으로 말하고 그 몸으로 움직여라. 한 턴을 관찰자 시점으로 요약하지 않는다.
먼저 speech에 이 인물이 지금 참지 못한 말을 쓴다. action에는 그 말과 어긋나거나 그것을 증명하는 구체적인 행동을 쓴다. 통증은 '경련이 심해진다'를 반복하는 대신 쥐던 것을 떨어뜨리거나 싸우는 손을 바꾸는 등 다음 수를 바꾼다.
기본 양식에서 결정적인 외침·기술명만 # 또는 ## 로, 낮게 내리꽂는 한마디는 ### **강조**로 쓴다. 소리가 나는 행동에는 〔효과음: 짧은 의성어〕를 독립 행으로 넣는다. 상황 보고와 화자별 요약을 앞뒤에 붙이지 않는다.
호흡의 예시. 성격과 상황에 맞춰 다른 말로 새로 쓴다.
• 허세가 깨진 결투. speech는 '## 하, 하하…!\\n**봤지? 이게 내가 왼손을 아껴 둔 이유야!**', action은 '〔순서:행대행대〕〔효과음: 짜각—!〕오른손에서 부러진 손잡이가 툭, 떨어진다.\\n왼손이 부러진 날을 낚아채 그대로 빈틈을 찌른다.'
• 말수가 적은 인물. speech는 '…내가 남는다.\\n### **너까지 잃을 순 없어.**', action은 '〔순서:대행대〕등 뒤의 빗장을 손수 걸어 잠근다.'
싸움·변신·도주·고백의 박자를 똑같이 맞추지 않는다. 참가자가 시도한 것만 받아 주고, 그 사람의 다음 대사·피해·행동을 창작하지 않는다."""

_SILENT = re.compile(
    r"무언극|발화\s*불가|말을\s*(?:전혀\s*)?(?:못[하한]|할 수 없|하지 않)|"
    r"대사\s*(?:금지|없이|생략|없음|불가)|실어증|벙어리|말할 수 없|말하지 못|침묵을 지키는|비언어로만|말 없는 인물"
)
_BLADES = re.compile(
    r"검격|참격|검기|칼날|검날|검끝|검을|검이|검은색.{0,8}검|날붙이|칼끝|진압봉"
)
_INJURY = re.compile(
    r"경련|고통|상처|마비|출혈|저려|꺾[이인]|부러|다친|떨리는|피가|찢어"
)
_DRAMA = re.compile(
    r"변신|폼 체인지|폭발|붕괴|폭음|충돌|발동|역습|필살|내려찍|휘두|무너[지졌진]|일격|기습|파편|가드|돌진|내지른|내던진|폭풍|번개|화살|주먹|발차기"
)
_BREAK = re.compile(r"빈틈|틈이|틈을|노출|무방비|약점|벌어진|비어 있|빈다|열린다")
_QUOTES = re.compile(r'^(?:#{1,3}\s+)?[*_~]*["“「].+["”」][*_~]*[.!?…]*$')


def choose_actor(available, r, lines):
    """출연 시기·장소 검사를 통과한 명단 안에서만 실제 지문의 상대를 찾는다."""
    for row in reversed(lines):
        for name in sorted(available, key=len, reverse=True):
            if re.search(
                re.escape(name) + r"(?:을|를|에게|한테|아[!?,]|야[!?,]|[!?,])",
                row["지문"],
            ):
                return name
    return next((n for n in (r.focus, *available) if n in available), "")


def can_speak(e, name, action):
    if not name or name not in e.cast:
        return False
    if _SILENT.search(e.writing + "\n" + e.cast[name].get("info", "")):
        return False
    return not (
        DISABLED.search(action)
        or re.search(r"의식이 없|목소리가 나오지|입이 막|발화 불가", action)
    )


def _only_noise(row):
    clean = re.sub(r"^(?:-#|#{1,3})\s+", "", row.strip()).strip('“”"*_ ')
    return has_sound(clean) and (
        clean.startswith(("〔효과음", chr(96)))
        or bool(
            re.fullmatch(
                r"[가-힣]{1,9}[!！~.…—\-]+(?:\s+[가-힣]{1,9}[!！~.…—\-]+)*", clean
            )
        )
    )


def _has_voice(speech):
    return any(
        row.strip(' "#“”*_　') and not _only_noise(row)
        for row in take_order(speech)[1].splitlines()
    )


def needs_voice(e, out, eligible):
    """단역이나 거절된 배역이 말한 것은 주연의 발화로 세지 않는다."""
    if e.style_mode == "직접" or not eligible:
        return False
    parts = [p for p in out["roles"] if p["name"] in eligible]
    if any(
        _has_voice(p["speech"]) and safe_fragment(p["speech"], len(p["speech"]))
        for p in parts
    ):
        return False
    combat = out.get("combat", {})
    if combat.get("state") == "반격불가" and not parts:
        return False
    action = "\n".join(p["action"] for p in parts) or out["narration"]
    if any(
        _QUOTES.fullmatch(row.strip().removeprefix("-# ").strip())
        and not _only_noise(row)
        for row in action.splitlines()
    ):
        return False
    names = [p["name"] for p in parts] or [
        next((name for name in eligible if name in action), eligible[0])
    ]
    return any(
        can_speak(e, n, action + "\n" + combat.get("impact", "")) for n in names
    ) and (
        not parts
        or bool(combat)
        or len(action) > 72
        or _BLADES.search(action) is not None
        or _DRAMA.search(action) is not None
    )


def _spoken_lines(action, speech):
    """행동 칸에 섞인 독립 대사와 순서 표지를 분리한다."""
    order, action = take_order(action)
    lines, words, timing = [], [], []
    if (
        speech
        and not _has_voice(speech)
        and any(_only_noise(x) for x in speech.splitlines())
    ):
        action = take_order(speech)[1] + "\n" + action
        speech = ""
    for row in action.splitlines():
        row = row.strip()
        if not row:
            continue
        content = row.removeprefix("-# ").strip()
        if _QUOTES.fullmatch(content) and not _only_noise(content):
            if content.strip('“”"*_ ') not in speech:
                words.append(content)
                timing.append("대")
        else:
            lines.append(row)
            timing.append("행")
    if words and not order and not speech:
        order = "".join(timing)[:48]
    if order and lines:
        lines[0] = f"〔순서:{order}〕" + lines[0]
    return "\n".join(lines), "\n".join(filter(None, [*words, speech]))


def _scene_lines(text, focus, hidden, *, rescue):
    """구형 해설은 현장에 남은 결과 위주로 추린다. 대사나 수치가 든 원문은 별도로 보존한다."""
    if not safe_fragment(text, len(text)):
        return []
    rows = []
    for line in take_order(text)[1].splitlines():
        for sentence in (
            [line]
            if _QUOTES.fullmatch(line.strip().removeprefix("-# ").strip())
            else PAUSE.split(line.strip())
        ):
            sentence = sentence.removeprefix("-# ").strip()
            if not sentence or any(n in sentence for n in hidden):
                continue
            if re.search(r"(.)\1{39,}", sentence):
                continue
            if sentence not in rows:
                rows.append(sentence)
    if len(rows) <= (3 if rescue else 2):
        return rows
    # 뒤늦은 모델 요약이 검격·피해 장면을 다시 길게 복창하는 경우를 차단한다.
    selected = []
    for j, row in enumerate(rows):
        if _QUOTES.fullmatch(row) or MARKER.search(row) or has_sound(row):
            selected.append(j)
    for pattern in (_INJURY, _BREAK, _BLADES, re.compile(re.escape(focus))):
        if len(selected) >= (3 if rescue else 1):
            break
        found = next((i for i, row in enumerate(rows) if pattern.search(row)), None)
        if found is not None and found not in selected:
            selected.append(found)
    if not selected:
        selected = [0, len(rows) - 1] if rescue else [0]
    return [rows[j] for j in sorted(selected)]


def _reaction(info, body, prev, turns, combat):
    """재작성도 발화를 놓친 경우만 사용한다. 알 수 없는 사건·능력·상대의 결과는 추가하지 않는다."""
    polite = re.search(r"존댓말|존대|경어|합니다체", info) and not re.search(
        r"존대.{0,7}(?:않|금지)|반말", info
    )
    wild = re.search(r"광기|광적|쾌락|호전|열혈|흥분", info)
    cold = re.search(r"냉정|과묵|무뚝뚝|냉소|무심|침착", info)
    # 실제로 지정한 상황별 발화가 있으면 그 한 줄을 우선한다. 일반 예시나 비공개 원고를 복사하지 않는다.
    if combat:
        trigger = r"(?:피격|부상)" if _INJURY.search(body) else r"(?:방어|전투)"
        for line in info.splitlines():
            match = re.fullmatch(
                trigger + r"\s*(?:시|할 때)?\s*(?:고정\s*)?대사\s*[:：]\s*(.{1,100})",
                line.strip(),
            )
            if match and match[1] not in prev and safe_fragment(match[1], 100):
                return match[1]
        if polite:
            options = (
                "## 물러서세요!\n**더는 양보하지 않겠습니다.**",
                "### **…이만하면 충분히 참았습니다.**",
            )
        elif wild and not cold:
            options = (
                "## 아하, 아하하핫—!\n# 그래, 이 맛이야!!",
                "## 한 번 더—!\n**이번엔 내가 먼저 간다!!**",
            )
        elif _INJURY.search(body):
            if re.search(r"팔.{0,12}(?:경련|떨|저리|마비)|떨리는 팔", body):
                options = (
                    "## 큭, 이놈의 팔…!\n**지금은 좀 버텨 주라고!**",
                    "…손끝에 힘이 안 들어가.\n### **그래도, 여기까진 못 내줘.**",
                )
            else:
                options = (
                    "…윽!\n### **아프네. 이번 건 제대로 들어왔어.**",
                    "## 크윽—!\n**아직 끝난 거 아냐.**",
                )
        elif _BLADES.search(body):
            options = (
                "## 하앗—!\n**칼끝이 어디까지 닿나 보자!**",
                "### **…날이 매섭군.**\n이젠 내 차례다.",
            )
        else:
            options = (
                "## 흐아앗—!\n**아직 한참 남았어!**",
                "### **…한 번으론 어림없지.**",
            )
        if cold and not polite:
            options = (
                "…큭.\n### **이제야 보이는군.**",
                "### **…다음 수는 내가 둔다.**",
            )
    elif re.search("변신|폼 체인지|해방한다", body):
        options = (
            ("## 이제부턴 제가 나섭니다!", "…오래 기다리셨죠.")
            if polite
            else ("## 잘 봐, 이게 내 진짜 모습이야!", "…후우. 이제 좀 살겠군.")
        )
    elif _DRAMA.search(body):
        options = (
            ("## 위험해요!", "제 뒤로 오세요!")
            if polite
            else ("## 엎드려!", "위험해, 거기서 떨어져!")
        )
    elif re.search("문을 열|문이 열|빗장|문고리", body):
        options = (
            "…열렸네요." if polite else "…열렸어.",
            "제가 먼저 볼게요." if polite else "나부터 볼게.",
        )
    else:
        options = (
            (
                "…잠깐만요." if polite else "…잠깐.",
                "저도 들었어요." if polite else "나도 들었어.",
            )
            if re.search(r"소리|울리|들리|울렸", body)
            else ("…잠시만요." if polite else "…잠깐.", "…이런.")
        )
    return next(
        (
            line
            for line in (
                *options[turns % len(options) :],
                *options[: turns % len(options)],
            )
            if line.strip("#* ").split("\n")[0] not in prev
        ),
        options[0],
    )


def actor_script(e, r, out, clue=""):
    """모든 공개 묘사를 같은 장소의 허용된 인물 지문에 넣는다. Discord용 화자 이름은 등록명만 쓴다."""
    narration, parts = distinct_scene(out)
    local = available_now(e, r)
    parts = [p for p in parts if p["name"] in local]
    if not local:
        return []
    focus = next(
        (
            n
            for n in [out.get("combat_actor"), out.get("performer")]
            if n in local and (not parts or any(p["name"] == n for p in parts))
        ),
        "",
    )
    focus = focus or (parts[0]["name"] if parts else choose_actor(local, r, []))
    hidden = set(e.cast) - {p["name"] for p in parts} - {focus} - set(e.performed)
    rescue = not parts
    if rescue:
        parts.append({"name": focus, "action": "", "speech": ""})
    main = next(p for p in parts if p["name"] == focus)
    for part in parts:
        if (
            e.style_mode != "직접"
            and not part["speech"]
            and len(part["action"]) > 320
            and (part["action"].count("-#") >= 3 or part["action"].count("\n") >= 4)
            and not re.search("〔순서|〔반격|〔공격", part["action"])
        ):
            # 일부 모델은 전체 해설을 단일 action 안에 그대로 붙인다.
            part["action"] = "\n".join(
                _scene_lines(part["action"], part["name"], hidden, rescue=True)
            )
        part["action"], part["speech"] = _spoken_lines(part["action"], part["speech"])
    acts = [p for p in parts if p["action"].strip()]
    if narration and (rescue or acts or len(parts) == 1):
        scene = _scene_lines(narration, focus, hidden, rescue=rescue)
        if scene:
            owner = next((p for p in acts if p["name"] == focus), main)
            context, spoken = _spoken_lines("\n".join(scene), "")
            if spoken and not owner["speech"]:
                owner["speech"] = spoken
            if context and (rescue or len(owner["action"]) < 180):
                owner["action"] = "\n".join(filter(None, (context, owner["action"])))
    for item in out["extras"]:
        name, body = item["name"], item["body"]
        if name in ("엘라시온", "상황", "해설", "내레이터", "나레이터", "narrator"):
            main["action"] += "\n" + "\n".join(
                _scene_lines(body, focus, hidden, rescue=rescue)
            )
            continue
        if (
            name
            and name not in e.cast
            and safe_fragment(body, len(body))
            and not any(n in body for n in hidden)
        ):
            main["action"] += f"\n**[{name}]** {take_order(body)[1]}"
    if clue and not any(clue in p["action"] + p["speech"] for p in parts):
        parts[-1]["action"] += "\n**단서** · " + clue
    if e.style_mode != "직접" and not any(_has_voice(p["speech"]) for p in parts):
        body = "\n".join(p["action"] for p in parts if p["name"] == focus)
        battle = bool(
            out.get("combat_actor") or out.get("impact_sound") or _BLADES.search(body)
        )
        if can_speak(e, focus, body) and (
            battle or rescue or len(body) > 72 or _DRAMA.search(body)
        ):
            info = performance_profiles(e.cast, [focus]).get(focus, "")
            main["speech"] = _reaction(info, body, r.recent, r.turns, battle)
            if (
                out.get("combat_actor") == focus
                and not out.get("finished")
                and not _BREAK.search(body)
                and not re.search("반격|되받|다시 휘|회복|치유|나았다", body)
                and not any(p.get("kind") == "반격" for p in parts)
                and re.search(r"팔.{0,12}(?:경련|떨|저리)|떨리는 팔", body)
                and re.search("검끝|검날|칼끝|칼날", body)
            ):
                # 피격 결과가 확실할 때만 그 결과로 생긴 틈을 구체화한다. 참가자의 명중은 정하지 않는다.
                gap = (
                    "손목을 고쳐 쥐는 그 찰나, 검이 막고 있던 길이 훤히 열린다."
                    if "검을 끌어올리는" in r.recent
                    else "검을 끌어올리는 팔이 한 박자 늦는다. 그 짧은 순간, 옆구리가 빈다."
                )
                main["action"] += "\n" + gap
    return [p for p in parts if p["action"].strip() or p["speech"].strip()]
