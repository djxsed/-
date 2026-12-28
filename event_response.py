"""이번에 들어온 지문을 먼저 처리하고, 근거 없는 배역 간 전투를 차단한다."""

from __future__ import annotations

import re

from .event_acting import can_speak, expressive
from .event_memory import terms
from .event_style import DISABLED, action_only, take_order

RESPONSE_RULE = """이번_반응의 사건은 접수 순서대로 함께 읽어라. 가장 큰 변화가 주연의 첫 판단이나 행동을 바꾼 모습을 보여라. 직전 공격으로 날아간 사람, 변신이 풀린 사람, 시도하다 멈춘 사람을 새 공격자로 바꾸지 않는다. 이미 끝난 기술 이름을 반격 표적으로 삼지 않는다.
다른 주연이 개입한다면 참가자의 행동 때문에 지금 도울 일·저지할 일·대답할 일이 있어야 한다. 관계가 나쁜 동료도 불만과 실제 공격은 별개다. 관계 충돌에 대한 허가가 없는 상태에서 주연끼리 격돌시키지 않는다. 직전의 엉뚱한 대립을 되풀이하지 않는다. 등장 자체가 참가자의 질문이나 행동에 대한 답이 될 수 없다."""

_FALLOUT = {"공격 시도 중단", "피격 여파", "힘·변신 해제", "무릎 꿇음·쓰러짐"}
_ENEMY = re.compile(
    r"숙적|원수|적대\s*(?:관계|한다|하는|중)|서로 적|적군|적대 세력|(?<![가-힣])적이다|적대한다|적대하는|교전 중|결투 중|싸우는 사이|서로를 죽|살해하라는 명령"
)
_FIGHT = re.compile(
    r"베어|베려|벤다|내려찍|찌르|찔러|내리치|휘두|휘둘|후려|쳐낸|맞부딪|맞붙|맞대|맞선다|격돌|충돌|공격[하한했]|베기|강타|밀어[낸내]|내려친|베어낸|검을 겨|칼을 겨|참격을 날|쏘아|쏜다|반격[한하]|습격|급습|덤벼|공격을 가|등을 찌|등을 노|겨누|겨눈|죽이려|죽인|살해|배신[했한하]|싸운다"
)
_COVER = re.compile(
    r"등을 맡|어깨를 나란히|도우려|도와|감싸|엄호|대신 (?:맞|받|막)|지키기 위해|구하려|구해|앞을 대신|향한 (?:일격|참격|공격|탄환)|노린 (?:일격|참격|공격)|어깨를 받쳐"
)
_NEG = re.compile(
    r"금지|불가|절대|말아|하지 않|하지 못|는 척|인 척|가장하|이전에는|싸우지|아니다|하면|다면|하기 전|될 때|할 때|이후에만|예정|나중에|마지막에|후반에|카더라"
)
_ACTED = re.compile(
    r"상쇄|겨눴|휘둘렀|공격했다|빗나갔|막아냈|쓰러졌|당했다|피했다|끝났다"
)
_GAP = re.compile(
    r"빈틈|힘이 빠|쓰러|꺼져|꺼지|꺼진|주저앉|풀린|풀리|피를|피가|각혈|벽 너머|날아간|무너진|끊기|끊긴|무릎을 꿇|꿇은|꿇자|멎은|멎자|멈춘|중단|변신|부축|일어서|일어나|움직일 수|더 싸울|부상자|데려가|구해|기력이|한계|일으켜|팔을 내리|거두|거둔|거뒀|손을 내민|숨을 골|일격이 오지|더는 오지|버틸 수|포기"
)
_TARGET = re.compile(
    r"([가-힣A-Za-z0-9]{2,18})(?:\s*쪽)?(?:을|를|에게|한테|에|으로|로)\s*(?:향해|향한|향하|노리|겨누|겨눈|향하|크게 휘두|휘두|찌른|쏜다|반격)"
)
_OLD = re.compile(
    r"〔반격|반격[을한하]|되받아|맞받아|되쏘|맞부딪|쳐낸다|다시.{0,10}막아"
)
_FORMAT = re.compile(r'^[\s#*“”"~_>\x60-]+$')


_COLLAB = re.compile(
    r"(?:함께|협공|나란히|동시에|합세|동료를 도와|힘을 합|합을 맞|옆에 서|등을 맞대|힘을 모)"
)
_CROSS = re.compile(
    r"서로.{0,9}(?:겨누|적대|맞붙|공격|싸우|베어|찔러)|둘이.{0,6}(?:맞붙|싸운)|내분|결투를 벌"
)
_DUEL = re.compile(r"격돌|맞부딪|맞붙|충돌|검을 맞대|검을 섞|싸운|결투|교전")
_STOP = re.compile(
    r"(?:반격|일격|공격|맞받아|쳐내).{0,22}(?:멈|거두|거둬|접어|포기|삼킨|못|불가|않|관두|대신|아니|없|실패)"
)


def _context_pair(e, a, b):
    for speaker, text in [
        (a, e.cast[a].get("info", "")),
        (b, e.cast[b].get("info", "")),
        ("", e.plot),
        ("", e.extra),
    ]:
        for clause in re.split(r"[.!?。\n]", text):
            if not all(n == speaker or n in clause for n in (a, b)) or _NEG.search(
                clause
            ):
                continue
            if re.search(r"\d+\s*화", clause) and not re.search(
                rf"(?<!\d){e.episode}\s*화", clause
            ):
                continue
            if (
                _ENEMY.search(clause)
                or _CROSS.search(clause)
                or _explicit(clause, a, b)
                or speaker
                and _directed(clause, b if speaker == a else a)
            ):
                return True
    return False


def _directed(text, target):
    """호출·구조·엄호와 직접 겨눈 행동을 구별한다."""
    t = re.escape(target)
    for clause in re.split(r"[.!?。\n]", action_only(text)):
        if (
            target not in clause
            or _NEG.search(clause)
            or _COVER.search(clause)
            or not _FIGHT.search(clause)
        ):
            continue
        if re.search(
            t
            + r"(?:을|를|에게|한테|\s*쪽|\s*방향|의 (?:검|칼|몸|목|배|가슴|등|팔|머리|어깨|무기|방패))",
            clause,
        ):
            if re.search(
                t
                + r"(?:에게|을|를).{0,18}(?:날아오는|향하는|노리는|덮치는|날아든|노린).{0,10}(?:공격|화살|칼|검|탄|참격|일격)",
                clause,
            ):
                continue
            if re.search(
                t + r"(?:을|를)\s*향해 (?:날아|오는|쏟아).{0,15}(?:막|쳐내|쳐낸|비껴)",
                clause,
            ):
                continue
            return True
        if (
            _DUEL.search(clause)
            and re.search(t + r"(?:과|와)", clause)
            and not _COLLAB.search(clause)
        ):
            return True
    return False


def _explicit(text, a, b):
    """같은 문장에 이름 두 개가 있다는 이유만으로 동료 간 적대를 허용하지 않는다."""
    if _NEG.search(text) or _COVER.search(text) or a not in text or b not in text:
        return False
    return bool(
        _CROSS.search(text)
        or any(
            re.search(re.escape(subject) + r"(?:[은는이가]|쪽이)(?:\s|$)", text)
            and _directed(text, target)
            for subject, target in ((a, b), (b, a))
        )
    )


def _published_note(parts):
    facts = [
        p["name"] + " · " + body
        for p in parts
        if (body := action_only(take_order(p["action"])[1]).strip())
    ]
    return " ".join(facts)[:500].strip() or "주연이 참가자에게 답했다."


class Response:
    def __init__(self, e, r, lines, available, profile, continuity, changes):
        self.e, self.r, self.available = e, r, available
        self.players = tuple(
            dict.fromkeys(
                x
                for x in continuity.speakers
                if x not in available and not x.startswith("참가자")
            )
        )
        self.source = "\n".join(x["지문"] for x in lines)
        self.attack = bool(profile["공격후보_행번호"])
        self.request = bool(profile["답할_행번호"])
        self.topics = terms(self.source) - terms(" ".join(available))
        self.mentioned = [n for n in available if n in self.source]
        self.events = [
            {
                "행": item["행"],
                "화자": continuity.speakers[item["행"] - 1],
                "결과": facts,
            }
            for item in changes
            if (facts := [t for t in item["변화"] if t in _FALLOUT])
        ]
        self.aftermath = bool(self.events) and not self.attack
        self.tags = continuity.tags
        self.focus = r.focus if r.focus in available else next(iter(available), "")
        self.context = {}
        fragments = []
        for note in r.story.get("timeline", [])[-4:]:
            fragments.extend(note.get("결과", []))
        prev = r.recent + "\n" + "\n".join(fragments)
        self.existing = {}
        if self.source:
            self.context["반응_우선"] = (
                "참가자가 만든 변화나 물음에 주연이 먼저 직접 답한다. 배역끼리만 주고받는 대사로 턴을 소모하지 않는다. 같은 편끼리의 반목은 필요한 경우에도 말투나 협력 방식에 드러낸다."
            )
        self.targets = set()
        for m in _TARGET.finditer(prev):
            if (
                m[1] not in self.source
                and m[1] not in (*available, *self.players)
                and not re.search(
                    "상대|바닥|적군|하늘|앞쪽|뒤쪽|옆쪽|지면|허공|정면|통로|출구", m[1]
                )
            ):
                self.targets.add(m[1])
        if self.events:
            self.context["이번_반응"] = {
                "참가자_상태": self.events,
                "처리": "현재 발사된 별도 공격만 대응하고 중단된 동작은 제외"
                if self.attack
                else "이전 공격의 결과다. 참가자들의 상태가 주연의 다음 선택을 바꾸게 한다. 반격·새 난입을 강제하지 않는다.",
            }
        if len(available) > 1:
            self.context["배역_관계"] = (
                "원고에 명시된 적대·대결은 유지한다. 사이가 나쁘다는 이유로 동료에게 칼을 돌리지 않는다. 이번 지문에서 누가 실제로 누구를 공격했는지 확인한다."
            )

    def _allowed(self, a, b):
        pair = tuple(sorted((a, b)))
        if pair not in self.existing:
            self.existing[pair] = _context_pair(self.e, a, b) or any(
                _explicit(row, a, b)
                for row in re.split(r"[.!?。\n]", action_only(self.source))
            )
        return self.existing[pair]

    def conflict(self, actor, text):
        for other in self.available:
            if actor == other or other not in text:
                continue
            if actor not in self.available:
                continue
            if self._allowed(actor, other):
                continue
            if _directed(text, other) or any(
                _explicit(x, actor, other)
                for x in re.split(r"[.!?。\n]", action_only(text))
            ):
                return True
        return False

    def plan(self, cue):
        """불법적인 전개를 작가에게 재전달하지 않는다. 근거 있는 합류는 그대로 남긴다."""
        beat = cue.get("beat", "")
        focus = cue.get("focus")
        actor = focus if focus in self.available else self.focus
        participants = [
            n
            for n in self.available
            if n in beat or n in cue.get("support", "") or n == actor
        ]
        clash = any(
            self.conflict(n, s)
            for s in re.split(r"[.!?。\n]", beat)
            for n in participants
            if n in s or n == actor
        )
        if clash or (self.aftermath and not self.related(beat)):
            return dict(
                cue,
                focus=self.focus,
                support="",
                trigger="",
                voice="",
                beat="이번 접수 마지막에 드러난 참가자들의 상태와 행동에 중심 인물이 먼저 반응한다. 끝난 동작을 반복하지 않는다.",
            )
        return cue

    def related(self, text):
        if not self.source:
            return True
        return bool(_GAP.search(text) or self.names_guest(text))

    def names_guest(self, text):
        return any(
            n in text or (len(n.split()[0]) > 1 and n.split()[0] in text)
            for n in self.players
        )

    def sidelined(self, cast, text):
        # 참가자가 두 사람을 함께 부른 경우나 주연 사이의 대화를 요청한 장면은 보존한다.
        if (
            not self.source
            or len(set(cast)) < 2
            or len(self.mentioned) > 1
            or self.names_guest(text)
        ):
            return False
        if self.topics.intersection(terms(text)) or (self.events and _GAP.search(text)):
            return False
        if not any(n in text for n in cast):
            return False
        # 제삼자를 가리켜 참가자에게 알려 주는 답변과, 배역끼리만 주고받는 말을 구분한다.
        if not (
            self.events
            or _CROSS.search(text)
            or re.search(r"서로|둘이서|우리끼리|둘만", text)
            or any(
                re.search(
                    re.escape(n)
                    + r"(?:[아야,，!！]|에게|한테|을 보며|를 보며|와 대화|과 대화)",
                    text,
                )
                for n in cast
            )
        ):
            return False
        # 질문이나 구원 요청, 직접 공격 등 답해야 할 사건이 있는데 서로만 상대한다.
        return bool(
            self.request
            or self.attack
            or self.events
            or {"구조·받침", "등장·지원", "내려놓음"} & self.tags
        ) and not re.search(
            "돕겠|살리|구해|구하|막아낸|대신 맞|가로막|답한다|대답|동의|거절|제안|받아들|받아내|이유|때문",
            text,
        )

    def _stale(self, text):
        if self.attack or not self.source:
            return False
        for line in re.split(r"[.!?。\n]", action_only(text)):
            if _ACTED.search(line) or _STOP.search(line) or _COVER.search(line):
                continue
            if self.aftermath and _OLD.search(line):
                return True
            if _FIGHT.search(line) and any(
                m[1] in self.targets for m in _TARGET.finditer(line)
            ):
                return True
        return False

    def inspect(self, out, *, apply=False):
        """연출안, 모델 초안, 추가 묘사가 합쳐진 최종안에 같은 판단을 적용한다."""
        if not self.available:
            return ""
        parts = out["roles"]
        combat = out.get("combat", {})
        main = out.get("performer") or self.focus
        if main not in self.available:
            main = self.focus
        reasons = set()
        kept = []
        bad_cast = False
        for p in parts:
            n = p["name"]
            if n not in self.available:
                continue
            if self.conflict(n, p["action"]):
                reasons.add(
                    "주연 사이의 공격 근거가 없다. 참가자의 행동에 반응하고 동료를 공격하지 않는다."
                )
                bad_cast = True
                continue
            if self._stale(p["action"]):
                reasons.add(
                    "끝난 기술을 다시 막거나 반격하지 않는다. 피격과 중단 이후의 선택으로 이어간다."
                )
                continue
            speech = "\n".join(
                x for x in p["speech"].splitlines() if not _FORMAT.fullmatch(x)
            )
            action = "\n".join(
                x for x in p["action"].splitlines() if not _FORMAT.fullmatch(x)
            )
            if (speech != p["speech"] or action != p["action"]) and apply:
                p = dict(p, speech=speech, action=action)
            if p["action"].strip() or speech.strip():
                kept.append(p)
        extra = "\n".join(x.get("body", "") for x in out.get("extras", []))
        for n, body in [
            (
                combat.get("actor") or main,
                combat.get("impact", "") + "\n" + combat.get("counter", ""),
            ),
            (main, out.get("narration", "")),
            (main, extra),
            (main, out.get("clue", "")),
        ]:
            if self.conflict(n, body) or self._stale(body):
                bad_cast = True
                reasons.add(
                    "충돌의 주체와 상대가 뒤바뀌었다. 이번 접수에서 실제로 일어난 행동만 이어 쓴다."
                )
        text = "\n".join(p["speech"] + "\n" + p["action"] for p in kept)
        off_topic = self.sidelined([p["name"] for p in kept], text)
        if off_topic:
            reasons.add(
                "주연끼리만 대화했다. 방금 들어온 참가자의 지문에 먼저 답하고 답변과 무관한 주연 간 대화를 뺀다."
            )
        if self.aftermath and not self.related(text):
            reasons.add(
                "이번_반응을 무시했다. 참가자의 마지막 행동이 내 판단·행동을 어떻게 바꿨는지 먼저 보여 준다."
            )
        if not apply:
            return " ".join(sorted(reasons))
        out["roles"] = kept
        if self.aftermath:
            out["aftermath"] = True
        if not reasons:
            # 내부 기억의 오류만으로 무료 모델을 재호출하지 않는다.
            note = out.get("note", "")
            if self.conflict(main, note) or self._stale(note):
                out["discard_note"] = True
                out["note"] = _published_note(kept)
            return ""
        if bad_cast:
            kept[:] = [
                p
                for p in kept
                if p["name"] == main
                and not any(
                    n in p["action"] + p["speech"] for n in self.available if n != main
                )
            ]
        replace_all = (
            off_topic
            or not kept
            or self.aftermath
            and not self.related("\n".join(p["speech"] + p["action"] for p in kept))
        )
        # 다른 주연의 잘못된 개입 때문에 이미 쓴 피격과 반격까지 대기 동작으로 바뀌지 않게 한다.
        if replace_all and self.attack:
            response = [
                p
                for p in kept
                if p["name"] == out.get("combat_actor", main)
                and p.get("kind") in ("피격", "방어", "반격")
                and not any(n != p["name"] and n in p["action"] for n in self.available)
            ]
            if response:
                kept[:] = response
                replace_all = False
                bad_cast = True
        if replace_all:
            # 강제로 일으켜 세우지 않는다. 의식을 잃은 연기자의 현재 상태가 먼저다.
            down = next(
                (p for p in kept if p["name"] == main and DISABLED.search(p["action"])),
                None,
            )
            kept[:] = [down or self.reaction(main)]
        out.update(
            narration="",
            extras=[],
            clue="",
            picture="없음",
            discard_note=True,
            note=_published_note(kept),
            progress=True,
        )
        if bad_cast or replace_all:
            out.update(branches=[], finished=False)
        return ""

    def reaction(self, name):
        """재작성에도 대응이 없을 때만 사용한다. 새 부상·관계·승패를 확정하지 않는다."""
        info = self.e.cast[name].get("info", "")
        polite = bool(
            re.search("존댓말|존대|경어", info)
            and not re.search("존대하지 않|반말", info)
        )
        wild = expressive(info)
        if self.attack:
            act = "다가오는 일격을 비껴내려 몸을 틀자 중심이 흔들린다. 자세를 추스르는 찰나 옆구리가 빈다."
            words = "큭…!" if not polite else "…이런!"
        elif "공격 시도 중단" in self.tags:
            act = "끝내 이어지지 않은 일격. 맞받아치려던 힘을 풀고, 무너진 자세가 남긴 틈에도 거리를 좁히지 않는다."
            if (
                "힘·변신 해제" in self.tags
                and len({item["화자"] for item in self.events}) > 1
            ):
                act = "한쪽의 기운이 꺼진다. 뒤이어 날아올 줄 알았던 일격마저 뚝 끊긴다. 둘을 번갈아 보던 눈이 가늘어진다."
            if "무릎 꿇음·쓰러짐" in self.tags:
                act += (
                    " 주저앉은 상대를 향해 기울던 몸이, 한 걸음 나서기 직전에 멈춘다."
                )
            words = (
                "…저도 조금 전까지는, 그걸 다 받아낼 자신이 없었는데요."
                if polite
                else "…방금 그거, 끝까지 왔으면 나도 위험했어."
            )
        elif "피격 여파" in self.tags or "무릎 꿇음·쓰러짐" in self.tags:
            act = "상대의 자세가 무너진 쪽으로 한 발 내딛는다. 급히 내딛은 발끝에 체중이 쏠린다."
            words = "…아직 제 말 들리세요?" if polite else "…야, 내 말 들려?"
        elif "힘·변신 해제" in self.tags:
            act = "기운이 사그라지는 순간을 놓치지 않고 자세를 낮춘다. 방금까지 기운이 맺혀 있던 자리를 살핀다."
            words = "…이제야 보이는군요." if polite else "…그게 네 한계였나."
        else:
            act = "일행에게 향하던 시선을 거둔다. 먼저 입을 열려다 한 박자 늦게 털어놓는다."
            words = "제 판단이 너무 빨랐네요." if polite else "내가 너무 앞서갔군."
        if wild and self.aftermath:
            if "공격 시도 중단" in self.tags:
                act = "맞부딪칠 줄 알았던 일격이 끊겼다. 앞으로 기울던 몸을 황급히 멈추다 웃음이 터진다."
                if "힘·변신 해제" in self.tags:
                    act += " 웃다 말고 기운이 꺼진 쪽으로 홱 고개를 돌린다."
                words = (
                    "하, 하하…! 잠깐만요, 딱 거기서 끊으시면 어떡해요!!"
                    if polite
                    else "푸핫…! 야, 잠깐! 거기서 끊는 게 어딨어!!"
                )
            elif "피격 여파" in self.tags:
                words = (
                    "하하핫! 설마 벌써 끝이에요?!"
                    if polite
                    else "아하핫! 설마 이걸로 끝이야?!"
                )
        return {
            "name": name,
            "action": act,
            "speech": words if can_speak(self.e, name, self.r.recent) else "",
        }
