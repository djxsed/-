"""확정된 공개 장면의 제약과 이번 접수의 출처를 분리한다. 모델·DB 호출은 하지 않는다."""

from __future__ import annotations

import re

from .event_acting import can_speak
from .event_performance import _key
from .event_style import DISABLED, MARKER, action_only, sound_only, take_order

SCENE_REV = "RP-R13"

# 관찰한 대상에게 붙은 수식어를 제외하고 주연 본인의 동작만 상태로 환산한다.
_OTHER_KNEE = re.compile(
    r"무릎(?:을|이)?\s*(?:꿇은|꿇는|꺾인|꿇고 있는)\s+"
    r"(?!(?:자리|상태|자세|순간|채|것|뒤|다음|탓|바닥|곳|틈|쪽|이유|모습|나머지|바람에))"
    r"(?P<who>[가-힣a-zA-Z0-9]+(?: [가-힣a-zA-Z0-9]+)??)"
    r"(?:에게|을|를|한테|쪽|의|가|이)(?=\s|[,.!?]|$)"
)

_PINNED = re.compile(
    r"(?:칼날|검날|검끝|검(?=[이가을과에\s]|은\s*(?:검|칼|[0-9]))|칼).{0,24}(?:바닥|땅|지면|벽|돌틈).{0,12}(?:박[혀힌혔히]|꽂[혀힌혔히]|끼었|끼어)|"
    r"(?:바닥|땅|지면|벽|돌틈).{0,10}(?:박힌|꽂힌|끼인)\s*(?:검|칼|날)|"
    r"(?:검(?:이|을|날|끝)|칼날).{0,18}(?:들리지 않|들 수 없|뽑히지 않|뽑지 못)"
)
_RELEASE = re.compile(
    r"(?:검(?=[이가을과끝날자에\s]|은\s*(?:검|칼|[0-9]))|칼|자루|칼날|검날|검끝|박힌 날).{0,32}(?:뽑아\s*[낸내들빼]|뽑[고았는]|빼[내낸]|빠져나|뽑[힌혔]|빠[진졌]|부러[진졌]|놓아버|놓고|놓는|놓았|버린다|손에서 놓)|"
    r"뽑아낸 (?:검|칼)|쥐고 있던 (?:검|칼)을 놓|(?:바닥|지면|땅).{0,16}(?:부수|깨뜨|박살|쪼개|갈라).{0,18}(?:뽑|빼|풀|빠져)"
)
_RAISE = re.compile(
    r"(?:검[을이끝날자]|검날이|칼[을이끝날]|검 끝|칼 끝|검으로|검날로).{0,36}(?:들어\s*올[리린려렸]|치켜[들든]|들어\s*휘|휘두|휘둘|쳐내|쳐낸|쳐올|공중에|바닥에서.{0,12}뜨|다시.{0,8}떨어|높이 든|치솟)|"
    r"(?:검|칼) 끝.{0,20}(?:바닥|지면).{0,14}(?:뜬|뜨|떠오)"
)
_UNCERTAIN = re.compile(
    r"지\s*않|지\s*못|진\s*않|려(?:다|고|는)|려\s*(?:한|했|하)|시도|실패|기\s*직전|아직|듯이?|다면|뽑는\s*(?:대신|척|시늉|데 실패)|뽑아\s*보|빼내\s*보|가정|척하|기억|않는|못한"
)
_INJURY = re.compile(
    r"꺾[이인여였]|부러|골절|찢[기겨어]|뼈소리|피가 쏟|화상|타오르|출혈"
)
_CAUSE = re.compile(
    r"대가로|무리해서|무리한|억지로|힘을 (?:줘|주자|주다)|맞아|꿰뚫|충격으로|폭발에|때문에|스치며|스쳐|박히며|찔려|베여|내리친"
)
_ARM = re.compile(r"(?:오른|왼)\s*팔")
_PATH = re.compile(r"통로|퇴로|길목|출구|출입구|진입로")
_PATH_OPEN = re.compile(
    r"열[리린렸]|트[였인]|비어|비켜|막[지아을].{0,6}못|막지 않|내준|내주|가로막지|뚫[리린렸]"
)
_PATH_BLOCK = re.compile(r"가로막[는았]|막아[선섰]|닫[힌혔]|봉쇄[된했한]|막혔")
_SIGHT = re.compile(
    r"시야.{0,12}(?:차단|가리|가린|막|닫)|앞이 보이지 않|눈앞.{0,8}가려"
)
_CLEAR = re.compile(
    r"(?:시야|시계).{0,8}(?:돌아[오왔온]|트[였인]|열[렸리린]|확보[했된한]|밝아[진지])|(?:안개|연기|장막|먼지).{0,8}(?:걷힌다|걷혔다|걷히며|사라진다)"
)
_SOUND_CLUE = re.compile(r"발소리|발걸음.{0,10}소리|달려가.{0,16}(?:소음|소리)|타다닥")
_HEARD = re.compile(
    r"발소리|발걸음|발구름|소음|뛰는 소리|달리.{0,8}소리|(?:멀리|저쪽|저편|너머).{0,10}소리|소리.{0,6}쪽|기척|귀를 기울|귀를 세|들려오|귀에 (?:걸|닿|꽂)|타다닥"
)
_DIRECT_VIEW = re.compile(
    r"(?:똑똑히|선명히|정확히|또렷이).{0,12}(?:보[인았]|본다|포착|바라|확인|꿰뚫어 본)"
)
_ECHO = re.compile(
    r"(?:지\s*마|하라고|달라고|말라고|다니|라니|란 말이냐|라고 했[나지]|이라는 거냐|네가 한 말|(?:그게 |[,，]\s*)네 .{0,24}이냐)[?？]\s*[*_”\"!]*$"
)
_QUOTES = re.compile(r'“([^”]*)”|"([^"]*)"|「([^」]*)」')


def _sentences(text):
    return [s.strip() for s in re.split(r"(?<=[!?。！.？])\s+|\n+", text) if s.strip()]


def _released(text):
    return any(
        _RELEASE.search(s) and not _UNCERTAIN.search(s)
        for s in _sentences(action_only(text))
    )


def _reduce(state, body):
    """상태를 덮어쓸 때는 시도와 부정을 구분한다. 발언과 효과음은 물리적 사실이 아니다."""
    for s in _sentences(action_only(body)):
        if "발언 요지" in s or "주연 본인 발언" in s or sound_only(s):
            continue
        if _PINNED.search(s) and not re.search(
            "박히지|꽂히지|가정|척하|다면|박히기 전|박히려", s
        ):
            state["무기"] = (
                "검이 고정됨. 뽑거나 놓기 전에는 자유롭게 들거나 휘두를 수 없음"
            )
        if _released(s):
            state.pop("무기", None)
        # 크기를 바꾼 뒤 매 턴 설정상의 원래 길이로 되돌아가지 않도록 한다.
        if not _UNCERTAIN.search(s) and re.search(
            r"(?:검|칼|도끼|무기|창)(?:날|신|의|을|이|에|과|끝|자루|\s)", s
        ):
            change = re.search(
                r"(?:크기|사이즈|길이|검신|칼날|검날|검을|칼을).{0,20}(줄[여이인]|축소|작아|키[워운우]|늘[여린리]|확대|커[진지])",
                s,
            )
            if change:
                size = re.search(
                    r"\d+(?:\.\d+)?\s*(?:m|미터|cm|센티미터)(?=로|까지|가량으로| 정도로)",
                    s,
                )
                state["무기 크기"] = (
                    size[0]
                    if size
                    else "축소됨"
                    if change[1].startswith(("줄", "축소", "작"))
                    else "확대됨"
                ) + ". 다시 조절하기 전까지 유지"
            elif re.search(
                r"(?:원래|본래|원상).{0,12}(?:길이|크기|사이즈|모습).{0,12}(?:되돌|돌아|복원|회복)",
                s,
            ):
                state.pop("무기 크기", None)
        if _PATH.search(s) and not re.search(
            "열리지 않|열리지 못|열려 있지 않|뚫리지 않|막으려|막으려고|열려면|열리면|열렸다면",
            s,
        ):
            if _PATH_OPEN.search(s):
                state["경로"] = "통과 가능"
            elif _PATH_BLOCK.search(s) and not _UNCERTAIN.search(s):
                state["경로"] = "막힘"
        if not re.search(
            "일어서지|무릎을 꿇지|일으키지|꿇으려|꿇을 듯|꿇는 척|일어서려|일어서기 전|일어설 듯",
            s,
        ):
            if re.search(r"무릎.{0,10}(꿇|꺾여.{0,10}바닥|바닥.{0,10}꺾)", s):
                state["자세"] = "한쪽 또는 양쪽 무릎을 댐"
            if re.search(
                "일어[선섰서]|몸을 일으[킨켰키]|무릎을 펴", s
            ) and not _UNCERTAIN.search(s):
                state.pop("자세", None)
        for m in _ARM.finditer(s):
            side = m[0].replace(" ", "")
            # 두 팔을 한 문장에 썼을 때 반대쪽 손을 쓰는 동작까지 부상으로 읽지 않는다.
            left = re.split(
                r"[,，]|지만|대신|(?:오른|왼)\s*팔.{0,8}(?:고|며|채|로)", s[: m.start()]
            )[-1]
            right = re.split(r"[,，]|지만|(?:오른|왼)\s*팔", s[m.end() :], 1)[0]
            link = left[-12:] + side + right[:18]
            if not re.search("다치지|꺾이지|다쳤다면|가정", link) and re.search(
                "화상|불에 탄|화염에 덴|다친|저린|부러진|부상|경련|골절|꺾인|꺾인다|꺾였다|뼈소리",
                link,
            ):
                damage = []
                previous = state.get(side, "")
                if re.search("화상|불에 탄|화염에 덴", link + previous):
                    damage.append("화상")
                if re.search("부러진|골절", link + previous):
                    damage.append("골절")
                elif re.search("꺾인|꺾였|꺾임", link + previous):
                    damage.append("꺾임")
                state[side] = (
                    "·".join(damage) or "이미 다침"
                ) + " 상태. 새 피해로 재연하지 않음"
            if re.search(
                r"완치|완전히 (?:나았|회복|치유)|말끔히 낫|상처가 사라", link
            ) and not _UNCERTAIN.search(link):
                state.pop(side, None)


def _record(states, name, text, names):
    if not name or name not in names:
        return
    # 다른 인물이 명시된 동작을 화자의 부상으로 저장하지 않는다.
    for sentence in _sentences(action_only(text)):
        if re.search(
            r"(?:상대|적|다른 사람|[가-힣a-zA-Z]{2,})의 (?:검|칼|팔|오른|왼)",
            sentence.replace(name + "의 ", "")
            .replace("자신의 ", "")
            .replace("자기의 ", ""),
        ):
            continue
        if any(
            other != name
            and re.search(re.escape(other) + r"(?:의|가|이|는|은)\s", sentence)
            for other in names
        ):
            continue
        sentence = _OTHER_KNEE.sub(lambda m: m[0] if m["who"] == name else "", sentence)
        _reduce(states.setdefault(name, {}), sentence)


def snapshot(e, r, messages=()):
    """구버전은 해당 장소의 실제 발행 결과만으로 복원. 초안 작성 중에는 저장본 수정 금지."""
    names = set(e.cast) & set(r.leads)
    saved = r.story.get("physical")
    if saved is not None:
        states = {n: dict(v) for n, v in saved.items() if n in names}
    else:
        states = {}
        for n in names:
            for line in e.battle.get(n, {}).get("상태변화", []):
                _record(states, n, line, names)
        for note in r.story.get("timeline", []):
            for row in note.get("결과", []):
                n, _, content = row.partition(" · ")
                for bit in content.split(" / "):
                    if not bit.startswith("미확정"):
                        _record(states, n, bit, names)
        actor = ""
        for line in r.recent.splitlines():
            for n in sorted(e.cast, key=len, reverse=True):
                if line.startswith((n + " ", n + "　")):
                    actor = n
                    line = line[len(n) :].strip()
                    break
            if actor:
                _record(states, actor, line, names)
    for name, body in messages:
        _record(states, name, body, names)
    return {n: v for n, v in states.items() if v}


def frame(e, r, lines, names, states, speakers):
    """원문은 그대로 한 번만 보낸다. 분류표는 시간순 행 번호를 이용한다."""
    people = []
    # 긴 접수는 원문 색인에서 최근 32행만 상세하게 표시한다.
    start = max(0, len(lines) - 32)
    for i, (row, who) in enumerate(
        zip(lines[start:], speakers[start:], strict=True), start + 1
    ):
        text = row["지문"]
        fx = [j for j, x in enumerate(text.splitlines(), 1) if sound_only(x)]
        part = {"행": i, "참가자": who or "참가자"}
        if fx:
            part["효과음_줄"] = fx
        spoken = [
            j
            for j, x in enumerate(text.splitlines(), 1)
            if j not in fx and _QUOTES.search(x)
        ]
        if spoken:
            # 명시적인 호명만 표시한다. 문장에 언급된 모든 인물이 수신자는 아니다.
            addressed = [
                n
                for n in dict.fromkeys([*speakers, *names])
                if n
                and n != who
                and re.search(
                    r'(?m)^[\s\x60*#“"「]*'
                    + re.escape(n)
                    + r"(?:님|씨|아|야)?\s*[,，!！?？]",
                    text,
                )
            ]
            if addressed:
                part["직접_호명"] = addressed[:4]
                if not set(addressed).intersection(e.cast):
                    part["대화_상대"] = "참가자 사이의 호명. 주연이 대신 답하지 않는다."
            elif any(
                n
                and n != who
                and re.search(
                    re.escape(n) + r"(?:에게|한테|[을를] 보며|의 옆모습을 바라보며)",
                    action_only(text),
                )
                for n in speakers
            ) and not any(n in text for n in names):
                part["대화_상대"] = (
                    "동료에게 한 말인지 확인. 주연에게 한 질문으로 단정하지 않는다."
                )
            part["대사_줄"] = spoken
            part["발화"] = "이 참가자의 인용·발화"
        elif _SIGHT.search(text) or _SOUND_CLUE.search(text):
            part["발화"] = "관찰·행동 중심. 새로 들은 대사로 취급하지 않음"
        visible = action_only(text)
        if re.search(r"(?:단\s*)?한\s*명만\s*보|혼자만\s*보", visible):
            part["시야"] = "지금 보이는 인원만 확인. 나머지의 이탈이나 위치는 미확정"
        if _SOUND_CLUE.search(visible):
            part["청각"] = "소리가 난 것과 누가 냈는지는 구별"
        people.append(part)
    status = (
        "현재 접수만 새 입력"
        if lines
        else "새 참가자 발화·공격 없음. 일어나지 않은 말에 답하지 않는다."
    )
    if not lines and not r.turns and not r.entry and e.episode > 1:
        status += " 회차 재개. 지난 회차 마지막 동작 직후부터 주연이 스스로 다음 선택을 한다. 이전 타격을 다시 맞거나 조건 없이 회복하지 않는다."
    return {
        "화자_구분": {
            "지금": status,
            "직전_연기": "과거에 봇이 연기한 주연별 기록. 참가자가 지금 한 말이 아님",
            "봇이_연기할_수_있는_배역": list(names),
            "접수_순서": people,
        },
        "확정_제약": {n: states[n] for n in names if n in states},
    }


def _utterances(text):
    for row in text.splitlines():
        for q in _QUOTES.finditer(row):
            yield q[0][1:-1]


def _borrowed(text, source):
    key = _key(text)
    return len(key) >= 6 and key in source


def _echoed(text, old):
    key = _key(text)
    if len(key) < 7:
        return False
    if key in old:
        return True
    # 짧은 서두만 바꾼 되묻기. 긍정·부정 전환이나 새 답변은 유지한다.
    return bool(
        re.search("[?？]", text)
        and len(key) >= 9
        and any(
            item.endswith(key[-9:])
            and re.findall("아니(?!면)|없|못|않", item)
            == re.findall("아니(?!면)|없|못|않", key)
            for item in old
        )
    )


class Continuity:
    """지금 접수한 원문을 이번 요청의 생명주기 안에서만 대조한다."""

    def __init__(self, e, r, lines, names, speakers, changes):
        self.e = e
        self.r = r
        self.lines = lines
        self.names = names
        self.speakers = speakers
        self.states = snapshot(e, r)
        self.source = set()
        self.fx = set()
        self.tags = {tag for x in changes for tag in x["변화"]}
        self.no_talk = True
        latest_sight = None
        for row in lines:
            # 앞이 막힌 다음 다시 보이게 된 경우에는 뒤의 관찰을 우선한다.
            for clause in re.split(r"[,.，。\n]", action_only(row["지문"])):
                if not _UNCERTAIN.search(clause):
                    if _SIGHT.search(clause):
                        latest_sight = False
                    elif _CLEAR.search(clause):
                        latest_sight = True
            for bit in row["지문"].splitlines():
                if sound_only(bit):
                    self.fx.add(_key(bit))
                    continue
                if _QUOTES.search(bit) or re.search(
                    r"[?？]|[!！]$|[요죠까네야지어오자군][.…。]*$|^(?:나[는도]|내가|제가|저는|너[는도]|네가)\s",
                    bit.strip(" *\x60　"),
                ):
                    self.no_talk = False
                self.source.add(_key(bit))
                self.source.update(
                    _key(s) for q in _utterances(bit) for s in _sentences(q)
                )
        if latest_sight:
            self.tags.discard("시야 제한")
        self.old = {}
        self.observed = set()
        actor = ""
        for line in r.recent.splitlines():
            for n in sorted(e.cast, key=len, reverse=True):
                if line.startswith((n + " ", n + "　")):
                    actor = n if n in names else ""
                    if actor:
                        self.observed.add(n)
                    break
            if actor:
                self.old.setdefault(actor, set()).update(
                    _key(s) for q in _utterances(line) for s in _sentences(q)
                )
        for note in r.story.get("timeline", [])[-4:]:
            for row in note.get("결과", []):
                who, _, content = row.partition(" · ")
                if who in names:
                    self.observed.add(who)
                for bit in content.split(" / "):
                    if bit.startswith(("발언 요지 ", "주연 본인 발언 · ")):
                        self.old.setdefault(who, set()).update(
                            _key(q)
                            for q in _sentences(
                                re.sub(r"^(?:발언 요지 |주연 본인 발언 · )", "", bit)
                            )
                        )

    def context(self, names):
        data = frame(self.e, self.r, self.lines, names, self.states, self.speakers)
        if "시야 제한" in self.tags:
            data["화자_구분"]["현재_시야"] = (
                "차단됨. 보였던 인물과 지금 들리는 소리를 구분한다."
            )
        return data

    def _wrong_voice(self, name, row):
        key = _key(row)
        if not key:
            return False
        if (
            key in self.fx
            or _borrowed(row, self.source)
            or (
                key in self.source
                and key.startswith(("내가", "나는", "저는", "제가", "내게"))
                and len(key) >= 4
            )
        ):
            return True
        # 이 배역의 과거 질문은 새 참가자의 말이 아니다.
        past = self.old.get(name, ())
        first = re.match(r"^[^?？]{4,90}[?？]", row)
        if _echoed(row, past) or (first and self.no_talk and _echoed(first[0], past)):
            return True
        return bool(
            self.no_talk
            and (_ECHO.search(row.strip()) or (first and _ECHO.search(first[0])))
            and key not in self.source
        )

    def _speech(self, name, text):
        """복창을 제거하되 같은 줄에 든 새 답변과 원래의 빈 줄·양식은 살린다."""

        def clean(line):
            if self._wrong_voice(name, line):
                return ""
            chunks = _sentences(line)
            kept = [x for x in chunks if not self._wrong_voice(name, x)]
            return line if len(kept) == len(chunks) else " ".join(kept)

        def quoted(match):
            kept = clean(match[0][1:-1])
            return match[0][0] + kept + match[0][-1] if kept else ""

        result = []
        for row in text.splitlines():
            order, line = take_order(row)
            if _QUOTES.search(line):
                kept = _QUOTES.sub(quoted, line)
            else:
                kept = clean(line)
            if kept == line:
                result.append(row)
            elif _key(kept):
                result.append((f"〔순서:{order}〕" if order else "") + kept)
        return "\n".join(result)

    def inspect(self, out, *, apply=False):
        """처음엔 재작성할 이유만 판정하고, 발행 직전에는 문제가 있는 부분만 걸러낸다."""
        reasons = set()
        states = {n: dict(v) for n, v in self.states.items()}
        combat = out.get("combat", {})
        owner = combat.get("actor", "") or out.get("combat_actor", "")
        parts = out["roles"]

        def action(name, body):
            state = states.setdefault(name, {})
            order, raw = take_order(body)
            kept = []
            changed = False
            for row in raw.splitlines():
                fx = re.fullmatch("〔효과음[:：] *([^〕]+)〕", row.strip())
                if _key(fx[1] if fx else row) in self.fx or _borrowed(row, self.source):
                    changed = True
                    reasons.add("참가자의 행동·효과음을 그대로 복사하지 않는다.")
                    continue
                if _QUOTES.search(row):
                    line = self._speech(name, row)
                    if line != row:
                        reasons.add(
                            "참가자의 대사나 과거의 내 질문을 내 대사로 옮기지 않는다."
                        )
                        changed = True
                        row = line
                pieces = []
                for s in _sentences(row):
                    plain = action_only(s)
                    if (
                        self.no_talk
                        and re.search(
                            r"(?:네|너의|상대의|방금 들은|방금 한|방금 던진) (?:질문|말에|말을 듣|대답|외침|제안|부탁|반문)",
                            plain,
                        )
                        and not re.search("없|않|기억|아까|지난", plain)
                    ):
                        reasons.add(
                            "이번 접수에서 실제 들은 말만 인용한다. 소리와 움직임은 발언이 아니다."
                        )
                        changed = True
                        continue
                    if (
                        "무기" in state
                        and _RAISE.search(plain)
                        and not _UNCERTAIN.search(plain)
                        and not _released(plain)
                        and not re.search(
                            "다른 검|두 번째 검|새 검|보조 무기|반대편 검", plain
                        )
                    ):
                        reasons.add(
                            "검은 고정돼 있다. 그 자리에서 대응하거나 뽑는 과정을 먼저 쓴다."
                        )
                        changed = True
                        continue
                    if (
                        (
                            not self.lines
                            or re.search("꺾인 .{0,6}팔에서 뼈소리|다시 뼈소리", plain)
                        )
                        and _INJURY.search(plain)
                        and not _CAUSE.search(plain)
                        and any(
                            side in state and side in plain
                            for side in ("왼팔", "오른팔")
                        )
                        and not re.search("남은|이미 꺾인|통증|여전히|채로|치료", plain)
                    ):
                        reasons.add("새 원인 없이 같은 팔을 다시 다치게 하지 않는다.")
                        changed = True
                        continue
                    if (
                        "시야 제한" in self.tags
                        and _DIRECT_VIEW.search(plain)
                        and not re.search("걷히|뚫고|틈으로|개이|걷어|사라지", plain)
                    ):
                        reasons.add(
                            "시야가 가려진 동안 보이지 않는 대상의 위치를 확정하지 않는다."
                        )
                        changed = True
                        continue
                    if plain:
                        _reduce(state, plain)
                    pieces.append(s)
                if pieces:
                    kept.append(" ".join(pieces))
            if not changed:
                return body
            return (f"〔순서:{order}〕" if order and kept else "") + "\n".join(kept)

        if combat:
            impact = action(owner, combat.get("impact", ""))
            if apply:
                combat["impact"] = impact
        for part in parts:
            name = part["name"]
            speech = self._speech(name, part["speech"])
            if speech.strip() != part["speech"].strip():
                reasons.add(
                    "각 화자의 대사를 분리한다. 다른 이의 효과음과 내 과거 대사를 인용하거나 되묻지 않는다."
                )
            act = action(name, part["action"])
            if apply:
                part.update(action=act, speech=speech)
        if combat:
            counter = action(owner, combat.get("counter", ""))
            if apply:
                combat["counter"] = counter
        if out.get("narration"):
            text = action(
                owner or out.get("performer") or self.r.focus, out["narration"]
            )
            if apply:
                out["narration"] = text
        for extra in out.get("extras", []):
            text = action(extra["name"], extra["body"])
            if apply:
                extra["body"] = text
        if out.get("clue"):
            hint = action(owner or out.get("performer") or self.r.focus, out["clue"])
            if apply:
                out["clue"] = hint
        if (
            not apply
            and {"시야 제한", "소리 단서"} <= self.tags
            and owner
            and combat.get("state") != "대상아님"
        ):
            body = "\n".join(
                [
                    out.get("narration", ""),
                    combat.get("impact", ""),
                    combat.get("counter", ""),
                    *(p["action"] + "\n" + p["speech"] for p in parts),
                ]
            )
            if not _HEARD.search(body) and not DISABLED.search(body):
                reasons.add(
                    "가려진 시야 너머에서 들린 소리에도 반응한다. 누가 냈는지 단정하지 않는다."
                )
        if apply and reasons:
            out["extras"] = [x for x in out.get("extras", []) if x["body"].strip()]
            out["roles"] = [
                p
                for p in parts
                if _key(MARKER.sub("", p["action"])) or _key(p["speech"])
            ]
            out["discard_note"] = True
            out["note"] = (
                " ".join(action_only(p["action"]) for p in out["roles"]).strip()[:500]
                or self.r.note
            )
        return " ".join(sorted(reasons))

    def finish(self, out, performer):
        """보정에서도 답을 얻지 못한 경우만 현장에 남은 사실로 이어간다."""
        reasons = self.inspect(out, apply=True)
        name = out.get("combat_actor") or performer
        if not name or name not in self.names:
            return
        parts = out["roles"]
        own = [p for p in parts if p["name"] == name]
        body = "\n".join(p["action"] + "\n" + p["speech"] for p in own)
        if DISABLED.search(body) or out.get("finished") or out.get("branches"):
            return
        unseen = "시야 제한" in self.tags
        clue = "소리 단서" in self.tags
        pinned = "무기" in self.states.get(name, {}) and not _released(body)
        if not own and parts:
            return
        missing_clue = (
            unseen
            and clue
            and not _HEARD.search(body)
            and not _HEARD.search(out.get("narration", ""))
        )
        if not reasons and not (
            missing_clue and own and out.get("combat_actor") == name
        ):
            return
        polite = bool(re.search("존댓말|존대|경어", self.e.cast[name].get("info", "")))
        action = speech = ""
        voiced = any(p["speech"].strip() or _QUOTES.search(p["action"]) for p in own)
        if (
            out.get("combat_actor") == name
            and pinned
            and not re.search(
                "받아|막아|어긋|피해|숙이|비켜|스친|파고든|버티|흘[린려]|가로막|휘청|충돌|반격|떨쳐",
                body,
            )
        ):
            attack = " ".join(action_only(line["지문"]) for line in self.lines)
            if re.search("참격|검격", attack):
                action = "박힌 검 뒤로 몸을 접어 참격의 궤도에서 비켜선다. 칼날이 가려 주지 못하는 옆구리가 훤히 빈다."
                out["short_window"] = True
        if missing_clue:
            action += "\n시야가 끊긴 틈에 저 너머에서 들려온 소리. 그쪽으로 귀를 기울이다 고개를 반쯤 돌린다."
            speech = (
                "…잠깐만요. 저 소리가 더 신경 쓰이는군요."
                if polite
                else "…저 소리. 눈을 가린 게 이 때문인가."
            )
        elif not self.lines and pinned and not voiced:
            action = "자루에 주던 힘을 늦추고, 박힌 검 뒤로 몸을 낮춘다."
            speech = (
                "…뽑는 건 포기하죠. 이대로도 쓸 데가 있으니까요."
                if polite
                else "…좋아. 뽑을 수 없다면, 이대로 써먹지."
            )
        elif not own and not out.get("narration"):
            action = "한동안 입을 다문 채 주변을 살핀다."
            speech = "…잠깐만요." if polite else "…잠깐."
        if action:
            if (
                voiced
                or not can_speak(self.e, name, body)
                or self.e.style_mode == "직접"
                or self._wrong_voice(name, speech)
            ):
                speech = ""
            if own and not own[-1].get("kind"):
                own[-1]["action"] = (own[-1]["action"] + "\n" + action).strip()
                if speech:
                    own[-1]["speech"] = speech
            else:
                parts.append({"name": name, "action": action.strip(), "speech": speech})
            out["discard_note"] = True
            out["note"] = " ".join(action_only(p["action"]) for p in parts).strip()[
                :500
            ]
