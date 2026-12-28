"""발행 가능한 주연만 골라 한 장면을 연기한다. 별도의 해설 메시지는 만들지 않는다."""

from __future__ import annotations

import re

from .event_performance import distinct_scene, techniques, used_skills
from .event_scene import available_now, performance_profiles, safe_fragment
from .event_style import (
    DISABLED,
    MARKER,
    PAUSE,
    has_sound,
    sound_only,
    split_heading,
    take_order,
)

SCENE_REV = "RP-R13"

ACTOR_RULE = """중심 인물의 입으로 말하고 그 몸으로 움직여라. 한 턴을 관찰자 시점으로 요약하지 않는다.
지금 상대가 내게 말을 걸었으면 speech에 자기 입장을 쓴다. 말 없이 공격했다면 그 순간 주연이 직접 내뱉을 말을 쓴다. 일상에서는 취향과 이해관계가 묻어나는 짧은 이야기를 건넨다. action에는 그 말과 어긋나거나 그것을 증명하는 구체적인 행동을 쓴다. 통증은 '경련이 심해진다'를 반복하는 대신 쥐던 것을 떨어뜨리거나 싸우는 손을 바꾸는 등 다음 수를 바꾼다.
말투는 최신 설정이 먼저다. 극도로 냉정하거나 과묵하다는 설정이 없으면 감정을 논평으로 정리하지 마라. 허세를 부리다 말이 꼬이거나, 아파서 욕을 삼키거나, 기뻐 자기 말에 웃는 등 상대의 구체적 한 수에 목소리와 다음 선택이 함께 달라져야 한다. 신념이나 세계관을 매번 설교하지 않는다.
격한 순간엔 행동에 물체가 내는 소리, speech에 피격의 신음·튀어나온 외침을 구별해 쓴다. 비명은 맞은 순간에, 기술명은 발동 순간에 놓는다. 같은 효과음과 감탄사를 연속으로 복제하지 않는다.
기본 양식에서는 평상시 제목 없이 대화한다. 기술 선언과 외침을 분리하고 절정에서는 효과음과 결정적 대사를 각각 강조한다. 소리가 나는 행동에는 〔효과음: 짧은 의성어〕를 독립 행으로 넣는다. 상황 보고와 화자별 요약을 앞뒤에 붙이지 않는다.
상대의 마지막 동작이 실패하거나 중단되면 그게 내 다음 판단을 어떻게 바꿨는지 쓴다. 남의 부상·자세를 내 것으로 옮기지 않는다. 설정 속 예문은 말투만 참고한다.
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


def choose_actor(available, r, lines, *, preferred=""):
    """출연 시기·장소 검사를 통과한 명단 안에서만 실제 지문의 상대를 찾는다."""
    for row in reversed(lines):
        for name in sorted(available, key=len, reverse=True):
            if re.search(
                re.escape(name) + r"(?:을|를|에게|한테|아[!?,]|야[!?,]|[!?,])",
                row["지문"],
            ):
                return name
    return next((n for n in (preferred, r.focus, *available) if n in available), "")


def can_speak(e, name, action):
    if not name or name not in e.cast:
        return False
    if _SILENT.search(e.writing + "\n" + e.cast[name].get("info", "")):
        return False
    return not (
        DISABLED.search(action)
        or re.search(r"의식이 없|목소리가 나오지|입이 막|발화 불가", action)
    )


def _has_voice(speech):
    return any(
        row.strip(' "#“”*_　') and not sound_only(row)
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
        and not sound_only(row)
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
        and any(sound_only(x) for x in speech.splitlines())
    ):
        action = take_order(speech)[1] + "\n" + action
        speech = ""
    for row in action.splitlines():
        row = row.strip()
        if not row:
            continue
        content = re.sub(r"^-#\s*", "", row).strip()
        _, unmarked = split_heading(content)
        fragment = re.fullmatch(
            r'(?:[*_~]*["“「][^"”」]+|[^"“「]+["”」][*_~]*)', unmarked
        )
        if (_QUOTES.fullmatch(content) or fragment) and not sound_only(content):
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
    wild = expressive(info)
    cold = _STOIC.search(_cadence(info))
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
        if polite and _INJURY.search(body) and not cold:
            options = (
                "아, 아파라…!\n**잠깐만요. 저 아직 안 끝났어요!**",
                "큭…!\n이런, 저도 모르게 소리가 나왔네요.",
            )
        elif polite:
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


_HURT = re.compile(
    r"피를 (?:토|뱉|쏟)|비명|고통에|무릎.{0,12}꺾|갈비뼈.{0,10}(?:금|부러)|"
    r"(?:어깨|가슴|팔뚝|옆구리|복부|허벅지|손등|등판|몸통).{0,14}(?:관통|파고|찢|꿰뚫|태우|타오|직격|베이|찍혀|얻어맞)|숨이 턱 막"
)
_VOCAL = re.compile(
    r"(?:^|[\s“\x22*_])(?:끄|크|그|으|흐|커|컥|큭|꺽|하|윽|악|억|꺄|아|헉|읏|칫|칵)[으아어하악흐윽웃르읏억헉극컥흑큭앗]*[!！…—\-]|신음을 내|비명을 (?:지|내)"
)
_STOIC = re.compile(
    r"극도(?:로|의)?\s*(?:냉[철정]|차갑)|철저히\s*냉|무감[정각]|감정.{0,12}(?:결여|없|드러내지|표현하지|숨기|억제)|무표정|과묵|극냉|완전히 냉철|무통|고통을 느끼지|냉정[하한]|비명.{0,8}(?:금지|없|않)"
)


def announce_setting(e, name):
    """비공개 원고는 참/거짓 판단에만 쓴다. 선언할 문자열은 공개 프로필에서만 찾는다."""
    for source in (
        e.cast.get(name, {}).get("info", ""),
        e.writing,
        e.extra,
        e.plot,
        e.world,
    ):
        for row in re.split(r"[.!?。\n;；]", source):
            if not re.search(
                r"(?:기술|스킬|필살기)(?:\s*(?:명|이름)|.{0,18}(?:외[치친쳐]|호명|선언|말[하한해]))",
                row,
            ):
                continue
            if (
                any(other != name and other in row for other in e.cast)
                and name not in row
            ):
                continue
            if re.search(
                r"금지|생략|무언|비공개|말하지|외치지|말하면 안|없이|하지 않|필요 없|말하지 않|발언 불가|언급하지|말하지 말|말하지마",
                row,
            ):
                return False
            if re.search(
                r"외[치친쳐]|호명|영창|선언|발화|말[하한해]|발음|읊|대사|소리|부른|부르|필수",
                row,
            ):
                return True
    return None


def announce_skills(e, parts, profiles):
    custom = e.style_mode == "직접"
    for name, info in profiles.items():
        rule = announce_setting(e, name)
        if rule is False or (custom and not rule):
            continue
        own = [p for p in parts if p["name"] == name]
        spoken = "\n".join(x["speech"] for x in own)
        if not can_speak(e, name, "\n".join(x["action"] for x in own)):
            continue
        for part in own:
            action = part["action"]
            if not can_speak(e, name, action) or re.search(
                r"무언|소리 없이|침묵|영창 없이|무영창|입을 다문", action
            ):
                continue
            for skill in used_skills(action, info, part.get("kind", "")):
                if skill in spoken:
                    continue
                # 발동 이전의 서술이 길어도 선언은 발동 바로 앞에 붙인다.
                _, body = take_order(part["action"])
                row = next(
                    (
                        line
                        for line in body.splitlines()
                        if skill in line and not line.startswith("〔")
                    ),
                    "",
                )
                call = ("" if custom else "## ") + skill + "!"
                if not custom and row and "\n" in body and body.index(row) > 0:
                    # 동일한 행동 문자열 안에서도 발동 지점에만 별도 대사를 끼운다.
                    part["action"] = part["action"].replace(
                        row, '## "' + skill + '!"\n' + row, 1
                    )
                else:
                    part["speech"] = "\n".join(filter(None, [part["speech"], call]))
                    part["action"] = "〔순서:대행〕" + body
                spoken += "\n" + call


def _cadence(info):
    return re.sub(
        r"(?:냉정|냉철|차분)(?:함|감|한 성격)?(?:을|를|은|이)?\s*(?:잃|놓|아니|하지 않|하지 못|하지도 않|과는 거리가|깨)",
        "",
        info,
    )


def expressive(info):
    # 냉철 5 같은 수치와 말투 지시를 혼동하지 않는다.
    info = _cadence(info)
    info = re.sub(
        r"(?:흥분|격정|감정적|격앙|폭소|광기|호전적)(?:을|이|이지|하[지진]|을 보이지)?\s*(?:않|없|아니|안 함)",
        "",
        info,
    )
    return bool(
        re.search(
            r"광기|광적|쾌락|호전|열혈|흥분|격정|다혈질|감정적|격앙|폭소|호쾌|조증|잔혹을 즐|미쳐",
            info,
        )
        and not _STOIC.search(info)
    )


def accent_pages(e, r, out, messages, profiles):
    """턴 전체에서 큰 글씨 후보를 고른다. 페이지 개수와 무관하게 한 번만 편집한다."""
    if e.style_mode == "직접":
        return
    off = re.search(
        r"(?:큰\s*글(?:씨|자)|제목|헤더|마크다운|#).{0,12}(?:쓰지|금지|생략|사용하지|없이)",
        e.writing,
    )
    action = "\n".join(p["action"] for p in out["roles"])
    voice = "\n".join(p["speech"] for p in out["roles"])
    emotional = bool(re.search(r"[!！]{2,}|하하|흐흐|푸핫|으아|오열|절규", voice))
    active = bool(
        emotional
        or out.get("combat_actor")
        or out.get("peak")
        or re.search(
            "발동|시전|휘둘|휘두|폭발|변신|격돌|충돌|돌진|발사|내지[르른]|내리[친찍]|절규|포효|고함|오열|폭소|웃음을 터뜨|외치며|기습|무너[진지져]",
            action,
        )
    )
    if not active and not off:
        return
    peak = active and (
        out.get("peak")
        or out.get("pace") == "대형"
        or (
            r.turns >= 6
            and (out.get("combat_actor") or emotional or _DRAMA.search(action))
        )
        or re.search(r"최후|필살|각성|해방|폭주|위력\s*[6-9]|일제히|결정타", action)
    )
    limit = 0 if off else 3 if peak else 1
    candidates = []
    pages = []
    for page, (name, text) in enumerate(messages):
        rows = text.splitlines()
        pages.append(rows)
        if not name:
            continue
        skills = techniques(profiles.get(name, ""))
        for i, row in enumerate(rows):
            title, text = split_heading(row)
            if not text or title in ("-#", ">"):
                continue
            said = text.strip('*~_"“”「」　 ')
            sound = sound_only(text)
            if not sound and not re.search('["“「]', text):
                continue
            if title.startswith("#") and (off or title != "###"):
                rows[i] = "\u3000" * e.indent + text
            if off or len(said) > 96 or not said:
                continue
            call = any(k in said for k in skills)
            weight = (12 if call else 0) + (4 if title in ("#", "##") else 0)
            weight += (
                3
                if re.search(r"[!！]{2,}|하하|으아|흐아|죽어|덤벼|비켜|끝이다", said)
                else 1
                if "!" in said
                else 0
            )
            if sound:
                if not peak:
                    continue
                weight = 2
            elif _STOIC.search(_cadence(profiles.get(name, ""))) and not (
                call or weight
            ):
                continue
            if weight or (peak and title != "###"):
                candidates.append((weight, page, i, title, text))
    for rank, (_, page, i, title, text) in enumerate(
        sorted(candidates, reverse=True)[:limit]
    ):
        mark = "#" if (peak and rank == 0) or title == "#" else "##"
        pages[page][i] = mark + " " + "\u3000" * e.indent + text
    for pair, rows in zip(messages, pages):
        pair[1] = "\n".join(rows)


def accent_hit(e, r, parts, out):
    """실제 피격이 명시된 경우만. 기존 발화와 개인 양식을 우선한다."""
    name = out.get("combat_actor")
    if not name or e.style_mode == "직접" or name not in e.cast:
        return
    own = [p for p in parts if p["name"] == name]
    action = "\n".join(p["action"] for p in own)
    voice = "\n".join(p["speech"] for p in own)
    hit = next((p for p in own if p.get("kind") in ("피격", "방어")), None)
    if not hit:
        hit = next(
            (p for p in own if not p.get("kind") and _HURT.search(p["action"])), None
        )
    if not hit:
        return
    impact = hit["action"]
    injury = next(
        (
            s
            for s in re.split(r"[.!?。\n]", impact)
            if _HURT.search(s)
            and not re.search(
                r"지 않|지 못|한다면|가정|아니|상대의|적의|상대가|억눌|기색도|가까스로 피|참아|참는|[가-힣]{2,}의 (?:어깨|팔뚝|허벅지|무릎)",
                s,
            )
        ),
        "",
    )
    if not injury:
        return
    if not any(has_sound(p["action"] + "\n" + p["speech"]) for p in parts):
        sounds = (
            ("화르르륵—!!", "콰르르릉—!")
            if re.search("불길|화염|불꽃", impact)
            else ("파지지직—!!", "빠지직—!")
            if re.search("전류|벼락|번개|전격", impact)
            else ("카아앙—!!", "카가가각—!")
            if _BLADES.search(impact)
            else ("퍼어억—!!", "콰직—!")
        )
        sound = next((x for x in sounds if x not in r.recent), sounds[-1])
        hit["action"] = "〔효과음: " + sound + "〕\n" + impact
    if (
        not can_speak(e, name, action)
        or _STOIC.search(_cadence(e.writing + "\n" + e.cast[name].get("info", "")))
        or _VOCAL.search(voice + "\n" + action)
        or re.search(
            r"하하|아하|큭|크윽|으악|흐읍|으아|하앗|윽|커헉|크흑|끄악|으윽|끅|끄윽|아악",
            voice,
        )
        or re.search(
            "숨을 참|이를 악물|입을 다물|소리를 삼|비명을 삼|참아낸|신음을 삼|침묵",
            action,
        )
        or re.search(r"크아악|으윽|커헉|끄윽|으아악|큭, 아", r.recent)
    ):
        return
    cries = (
        ("커헉—!", "크흑…!")
        if re.search("복부|숨이|가슴|피를", injury)
        else ("으윽…!", "크아악—!!", "끄윽—!")
    )
    cry = cries[r.turns % len(cries)]
    # 대사는 충격 직후, 기존 대답이나 반격보다 앞에 둔다.
    if not hit["speech"]:
        hit["speech"] = cry
        if not take_order(hit["action"])[0]:
            hit["action"] = "〔순서:행행대〕" + hit["action"]
    else:
        hit["speech"] = cry + "\n" + hit["speech"]


def actor_script(e, r, out, clue=""):
    """모든 공개 묘사를 같은 장소의 허용된 인물 지문에 넣는다. Discord용 화자 이름은 등록명만 쓴다."""
    narration, parts = distinct_scene(out, r.recent)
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
    announce_skills(e, parts, performance_profiles(e.cast, {p["name"] for p in parts}))
    if e.style_mode != "직접" and not any(_has_voice(p["speech"]) for p in parts):
        body = "\n".join(p["action"] for p in parts if p["name"] == focus)
        battle = bool(
            out.get("combat_actor") or out.get("impact_sound") or _BLADES.search(body)
        )
        # 상대가 쓰러진 뒤 무기만 언급했다면 피격 비명·전투 도발을 임의로 추가하지 않는다.
        aftermath = out.get("aftermath") and not out.get("combat_actor")
        if (
            not aftermath
            and can_speak(e, focus, body)
            and (battle or rescue or len(body) > 72 or _DRAMA.search(body))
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
    accent_hit(e, r, parts, out)
    return [p for p in parts if p["action"].strip() or p["speech"].strip()]
