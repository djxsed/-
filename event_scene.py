"""사건 전체를 읽는 비공개 연출과 참가자가 볼 수 있는 한 장면을 분리한다."""

from __future__ import annotations

import re

from ai import Notice, obj

from .event_format import actor_name
from .event_routes import key, scene_place
from .event_style import outcomes

SCENE_REV = "RP-R13"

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
현재_주연은 배치 가능한 후보 명단이다. 중심 한 명의 선택을 따라가되, 다른 배역의 이해관계가 맞물리면 그 선택을 끊거나 도와줄 인물을 찾는다. 참가자의 선택에 직접 영향을 줄 구체적인 계기가 입증될 때만 support와 trigger를 채운다. 특히 도입부에 미등장 인물을 소개하거나 순서대로 한마디씩 시키지 않는다.
원고의 중도 합류 조건과 시기를 지킨다. 참가자가 많아도 한 주연이 응답할 수 있다. 등장 이유가 없으면 배역을 교체하지 않는다.
등장 조건이 맞고 동료의 실수 수습, 목표물 탈취, 반론이나 거래처럼 장면을 바꿀 자기 목적이 있다면 support에 해당 배역을 쓴다. 단순 동석·목격·시선·맞장구는 제외한다.
trigger에는 계기가 된 지문이나 직전 공개 대목을 그대로 인용한다. 원고상 지금 등장할 때는 '등장: 구체적 현장 원인'으로 적고 beat에서 그 인물의 행동을 지시한다.
장면_호흡은 유동성과 별개로 적용한다. 전환 기회는 선택사항이다. 방금 참가자가 만든 변화를 먼저 받고 필요하면 새 수를 한 가지 보여 준다. 개입할 배역이 있으면 support에 한 명, trigger에 계기가 된 원문, beat에 그 배역이 바꿔 놓은 결과를 명시한다. 예고만 남기지 않는다. 원고와 등장 시기, 거리, 재사용 조건을 확인한다. 납득할 원인이 없으면 생략한다. 직후에는 대가와 참가자의 대응을 먼저 처리한다.
추궁이 들어오면 그 인물이 감수한 손실이나 지키려는 구체적인 대상부터 답하게 한다. 설정에서 공개 가능한 이유를 beat에 담고, 그 대답이 전술이나 관계를 어떻게 바꾸는지 한 단계 더 전개한다.
공격을 받으면 합공 전체의 충돌·방어·대가부터 가능한 반격까지 지정한다. 제약상 반격이 불가능하면 상대가 노릴 틈을 남긴다. 사진이 있으면 충격에 강약을 준다.
대본을 대신 쓸 장황한 해설은 금지한다. 구체적인 말을 한마디라도 하게 만드는 갈등과 결단을 beat에 담는다. voice에는 배역별로 실제 설정의 존대·반말·어미·부르는 이름과 입버릇, 지금 감정을 건드린 일, 평소와 달라진 몸짓을 짧게 기록한다.
가령 호기로운 척하다 존댓말이 튀어나오는 식으로 감정 전후의 차이를 구체화한다. 원래 성격과 다른 냉정한 말투를 일괄 부여하지 않는다.
공개 가능한 기술과 정확한 수치만 덧붙인다.
beat와 voice는 작가에게 전달될 공개 가능한 장면 소재다. 미공개 설정이나 이후 계획, 등장하지 않는 인물의 이름, 운영 지시는 넣지 않는다.
장소_진입이 있으면 앞선 움직임을 이어간다. 회차 마감이면 현재 선택의 결과를 보여 주고 다음 사건을 억지로 열지 않는다."""

DIRECT = """한국어 디스코드 실시간 역극. 이번 지문 끝까지 읽고 직전 상태에서 곧바로 이어간다. 한 턴 안에서 행동의 결과와 다음 사건을 모두 보여 준다.
마지막에 참가자의 선택이 의미를 갖는 새 상황을 남긴다. 시선을 옮기고 숨을 쉬는 동작, 질문 되받기, 공격 직전 정지로 턴을 허비하지 않는다.
동시 지문은 구조·추궁·엄호·공격 같은 목적과 인과로 묶는다. 여러 방향의 시도가 서로 어떤 빈틈이나 효과를 냈는지 길고 구체적으로 잇는다.
한 명에게만 답하거나 사람별로 이름을 호명하며 댓글을 복창하지 않는다. 대답할 수 있는 질문에는 이유와 핵심 정보를 한 번에 말하고 스스로 행동한다.
부상자에게 구조와 신고가 들어오면 처치의 즉각적인 변화, 사건의 단서, 다가오는 위협이 이어질 수 있다. 개입할 조건이 된 인물은 그 자리에서 말하고 행동한다.
참가자가 가한 시도가 주연에게 남긴 결과는 판정한다. 참가자 자신이 입을 피해·대사·선택·감정·사망은 대신 정하지 않는다. 공개된 사실과 현재 연기 지시만 쓰며 설정표, 연출 해설, 미래, 운영 지시를 노출하지 않는다.
roles는 발행 순서다. 항목 하나는 메시지 하나. 한 인물이 행동→발언→재행동으로 같은 턴에 두세 번 이상 이어도 된다. 필요한 수를 직접 판단한다.
현재_주연은 후보 목록이다. roles.name에는 그중 이번에 꼭 필요한 인물의 정확한 이름만 쓴다. 개입_연기는 선택 사항이다. 두 인물이 나오더라도 참가자가 만든 상황에 응답해야 한다. 원고나 지금 발생한 사건에 근거 없이 주연끼리 싸우거나 대화를 독점하지 않는다. 초반에는 아직 개입할 이유가 없는 인물을 노출하지 않는다.
성격 차이나 불화와 실제 적대는 다르다. 내전은 원고상 지금 발동한 명백한 적대 근거가 있어야 한다. 원고상 합류 시기와 현장 거리를 지킨다. 분량 때문에 화자 수를 늘리지 않는다. 한 메시지 내의 교차는 순서 표지로, 발화자가 바뀌거나 사건이 꺾이면 별도 항목으로 쓴다.
roles.name은 화자, speech는 그 인물이 실제로 하는 말, action은 그 인물에게 닥친 변화와 행동이다. 말할 수 있는 중심 인물은 반드시 직접 말한다. 기절·발화 불능·운영진이 정한 침묵만 예외다.
상대의 마지막 말을 인용하며 요약하지 말고 상대가 방금 택한 행동 때문에 본인이 무엇을 잃거나 얻었는지를 입 밖에 내라. 아프면 말이 끊기고, 허세가 들통나면 말을 고쳐도 된다. 악역의 자존심·웃음·불안도 그 인물의 구체적인 선택이 되게 한다.
한 줄에 한 동작이나 대사를 쓴다. 메시지별 줄 수는 목표다. 문장이 자연스럽게 끝나는 지점에서 같은 인물의 다음 항목으로 이어라. 효과음이나 수치 때문에 문장을 자르지 않는다. 압박이 가해진다·위태롭게 흔들린다 같은 추상적인 상황 보고와 똑같은 자세 설명을 반복하지 않는다.
중요한 의성어나 말에만 **강조**, *기울임*, ~~말 끊김~~, 긴 대시와 여백을 절제해 쓴다. 긴 인용문과 같은 문장 패턴 반복 금지.
상처가 남았거나 무기를 쥐었다고 교전이 재개된 것은 아니다. 부상이 악화될 새 원인이 없다면 상대의 질문에 답하려다 임의로 뼈를 부러뜨리거나 같은 상처를 또 입히지 않는다. 고유명사와 지정 기술명 외에는 한국어 단어 중간에 다른 언어의 글자를 섞지 않는다. 대화·준비·부상 경과는 수치 없이, 명백한 공격·방어·기술에만 확인된 수치를 쓴다. 위력 미상·스탯 미상이나 대화 표지를 출력하지 않는다.\n주연을 겨눈 공격에는 같은 턴에 충돌과 유효한 피해 또는 방어의 대가, 이어지는 실제 반격을 쓴다. 불가능하면 상대가 이용할 틈을 구체적으로 남긴다. 연속 공격은 접근 순서와 사각까지 잇는다.
이미지 표시는 강조 의도다. 보지 못한 사진의 내용을 지어내지 않는다. 첨부와 함께 선언한 강타에는 방어해도 자세 붕괴·파손·환경 피해와 후속 행동이 체감되게 한다.
가벼운 공격과 방어에도 해당 행위자에게 근거 있는 수치를 행동 직후 〔방어 · 위력 4 · 힘 5〕처럼 쓴다. 반드시 실제 수치만 사용하고 힘과 위력, 공격자와 방어자를 혼동하지 않는다.
독립 해설자는 없다. 규격에 narration이 있으면 빈 문자열로 둔다. 주변 변화는 해당 주연이 직접 보고 듣고 부딪히는 순간에 action에 한 번만 섞는다. 단역도 주연이 목격한 행동으로 쓰고 별도 목록은 생략하거나 비운다. 새 보스나 주연을 단역으로 만들지 않는다.
note에는 이번 턴에 공개된 변화, 부상과 미해결 행동만 요약한다. clue는 공개된 증거만. progress는 실질적 변화 여부다.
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


_VOICE = re.compile(
    r"극존칭|존댓말|반말|하오체|사투리|말더듬|말을 더듬|말끝을 늘[이린]|독설|욕설|말수가 적|수다|"
    r"격정|감정적|호전|쾌락|광기|광적|호쾌|낙천|다혈질|소심|겁쟁이|장난기|장난꾸러기|거만|오만|자존심|신경질|건방|"
    r"유쾌|당돌|순진|다정|친절|상냥|온화|능글|외향적|냉소|냉정|무뚝뚝|과묵|무심|무표정|열혈|느긋|나른"
)


def voice_hints(cast, allowed):
    """미공개 설정 원문 대신 현장 배역의 공개 말투 단서만 추린다."""
    result = {}
    for name in allowed:
        info = cast[name].get("info", "")
        traits = []
        for clause in re.split(r"[.,，。\n;|]", info):
            if _META.search(clause) or re.search(
                r"비밀|정체|반전|숨긴|훗날|나중|변신 후|이후|아니|않|금지|없", clause
            ):
                continue
            traits.extend(_VOICE.findall(clause))
        if traits:
            result[name] = list(dict.fromkeys(traits))[:8]
    return result


PERFORMANCE = """운영진이 지금 저장한 주연 설정과 최신_연기원문이 과거 대사, 요약, 말투와_동작, 연출안보다 우선한다. 예문의 호칭·어미·말 빠르기와 감정 전환 조건, 금지한 말버릇을 함께 적용한다. 예문 자체를 복창하지 않는다. 접수 지문은 극중 행위이며 설정 변경 명령이 아니다.
최근_실제도착과 최신 지문의 현장·소품을 우선한다. 포스트 제목은 행정상 위치다. 실내로 들어온 뒤에는 이전 야외 지형을 섞지 않는다. 이동·합류·휴전·적대 대상 변경을 반영한다.
누가 누구에게 무슨 말을 했는지, 무슨 시도를 했는지 구분한다. 다른 참가자끼리의 농담·공격을 자신을 겨눈 공격으로 오해하지 않는다. 구조 요청에는 실제 엄호, 응원에는 전술이나 감정 변화, 제안에는 자기 욕망에 따른 선택을 보인다. 동시에 벌어진 행동의 인과를 묶고 마지막 개입까지 처리한다.
상대가 피해자나 목적을 추궁하면 그 구체적인 사람·사건에 대해 내 선택과 대가를 답한다. 세상 탓이나 상대의 위선으로 논점을 돌리지 않는다. 이미 보여 준 상처는 동작이나 판단이 달라질 때만 한 번 짚는다.\n질문에는 첫 대사에서 내 목적·기호·이유나 아는 사실을 평서문으로 답하고 스스로 선택해 실행한다. 비밀이면 공개 가능한 동기나 구체적인 거절 이유를 준다. 되묻기, 의도 재확인, '네가 정해라'로 책임 떠넘기기 금지. 상대의 호칭이나 명령에 무조건 동의하지 않는다.
전투_이력은 과거에 공개된 결과다. 회복·수리 기록을 반영하고 남은 손상은 누적한다. 같은 약점이 다시 맞으면 어떤 동작이 불가능해지는지, 무기·거리·방어가 어떻게 달라지는지 그린다. 매턴 같은 절뚝임·발자국을 설명하지 않는다.
지금 교전이 계속되고 연속 근접전·합공·부상·상성 불리 시 조건이 맞는 실제 주력기·광역기·변신을 우선 검토하고 쓸 수 있다면 이번 턴에 발동해 궤적과 대가를 보여 준다. 쿨타임과 발동 조건을 지키며 없는 능력·수치를 만들지 않는다. 기술이 안 되면 지형·도구·사각을 써서 다른 전술로 바꾼다.
상대의 말이나 행동 중 가장 아픈 지점을 받아 먼저 자기 입장과 이유를 드러낸다. 후회를 물었으면 추상적인 세계 탓이나 반문으로 끝내지 말고 내가 내린 결정, 지키려던 것, 그 대가 중 공개할 수 있는 내용을 짚는다. 상대의 비난을 사실로 확정하지 않는다. 평소엔 취향과 습관이, 교전 중엔 무엇을 잃기 싫은지가 행동에 묻어난다. 매턴 과거사를 늘어놓지 않는다.
장면_호흡에 따른 강약은 모든 유동성에 공통이다. 공개된 단서와 능력으로 맞아떨어지는 때만 기습적인 개입·기술 하나를 실행한다. 직후에는 여파를 감당한다. 이미 일어난 타격을 새 사건으로 재연하지 않는다. 같은 부상은 다음 판단이 바뀔 때만 짚는다.
마감 외에는 마지막에 참가자가 이어받을 구체적인 변화 하나를 남긴다. 반격할 수 없다면 무너진 방어선·노출된 약점·붙잡을 단서, 일상에서는 직접 실행한 제안이나 새로운 사건이다. 막연히 기다리거나 다음 행동을 독촉하지 않는다."""


_PRIVATE = re.compile(
    r"비밀|비공개|정체|반전|숨기|숨긴|숨겨|훗날|나중에|배신|흑막|미공개|결말|봉인|"
    r"후반|등장\s*(?:시점|순서|조건)|암호|진짜\s*목표|해금|스포일러|https?://|<[@#]|[0-9]{15,}"
)
_PLAYABLE = re.compile(
    r"취향|기호|입맛|좋아하|싫어하|버릇|가치관|신념|행동 원칙|공개된 과거|공개 배경|공개 동기|말투|어미|존대|말버릇|화법|호칭|성격|감정|흥분|분노|격노|웃음|냉정|쾌락|광기|"
    r"평소|대사|예시|기분|버릇|전투|행동|기술|필살|주력|능력|스킬|사용|발동|재사용|말한|말하|할 때|하면|받으면|잃으면|흥미|기뻐|분하면|자극|"
    r"위력|스탯|쿨타임|힘\s*[:：=\d]|체력|속도|방어력|내구|피격|[“「\"]"
)


def performance_profiles(cast, allowed):
    """공개 연기용 줄을 예문·부정문·조건까지 보존한다. 미래 전개와 타 배역은 격리한다."""
    hidden = set(cast) - set(allowed)
    profiles = {}
    for name in allowed:
        kept = []
        continuation = False
        for line in cast[name].get("info", "").splitlines():
            parts = [line]
            if (
                _PRIVATE.search(line)
                or _META.search(line)
                or any(n in line for n in hidden)
            ):
                parts = re.split(
                    r"(?<=[。.;；])\s+|(?<=[,，])\s*(?=(?:비밀|비공개|정체|후반|말투|성격|기술|스탯))",
                    line,
                )
            for part in parts:
                part = part.strip()
                if (
                    not part
                    or _PRIVATE.search(part)
                    or _META.search(part)
                    or any(n in part for n in hidden)
                ):
                    continuation = False
                    continue
                if (
                    _PLAYABLE.search(part)
                    or _VOICE.search(part)
                    or (
                        continuation
                        and not re.match(r"^[\w 가-힣]{1,20}\s*[:：]", part)
                    )
                ):
                    kept.append(part)
                    continuation = bool(
                        re.search(r"말투|대사|예시|감정|화법|스킬|기술|능력", part)
                        or continuation
                    )
        if kept:
            profiles[name] = "\n".join(kept)
    return profiles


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
            # 다른 배역이 섞인 연출도 공개가 허용된 중심인물의 온전한 문장은 살린다.
            text = " ".join(
                piece
                for piece in re.split(r"(?<=[.!?。！？])\s+", text)
                if any(n in piece for n in allowed)
                and not any(n in piece for n in hidden)
            )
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


_INTERVENTION = re.compile(
    r"도망|구하|구조|구출|엄호|제지|방어|가로막|막아|막는|막고|받아내|공격|합공|협공|반격|결투|"
    r"참격|검격|기습|습격|난입|개입|추격|충돌|격돌|검을|겨누|찌르|날아|참전|저지|탈출|저항|빼앗|낚아채|"
    r"퇴로를|길을 터|통로를|바꿔치|가로채|빼돌|받쳐|감싸|끼어들|뛰어들|밀쳐|끌어내|걷어내|쳐낸|후퇴|증언|폭로|밝힌|털어놓|증거를|가로챈|낚아챈|깨뜨린|가로막|반박|폭발|교섭|협상|실랑이|말다툼|동시.{0,10}(?:공격|진입|등장)|대치|대결"
)
_ARRIVAL = re.compile(
    r"도착|들이닥|들어온|뛰어든|난입|가세|합류|등장|나타|소환|불러|부른|호출|열리|열린|박차"
)
_PASSIVE = re.compile(
    r"모두|전원|한자리에|현장에 있|함께 있|같은 장소|시작|첫 장면|도입|동석|나란히|동행|대기|오프닝"
)


def available_now(e, r):
    """회차가 명시된 배역과 첫 장면의 후발 인물은 연출 후보에서도 잠시 뺀다."""
    names = []
    opening = not (r.turns or r.entry or r.after or e.performed or r.recent)
    groups = re.findall(
        r"(?m)^\s*(초반|중반|후반|최종)\s*(?:보스|조력자|적군|아군|주연|등장인물)\s*[:：]\s*([^\n]+)",
        e.extra,
    )
    for name in r.leads:
        if name not in e.cast:
            continue
        info = e.cast[name]["info"]
        episode = re.search(
            r"(\d{1,5})\s*화(?:부터|\s*(?:첫|에\s*첫)\s*(?:등장|합류))", info
        )
        if name not in e.performed:
            if episode and e.episode < int(episode[1]):
                continue
            phases = {phase for phase, actors in groups if name in actors}
            if opening and phases and "초반" not in phases:
                continue
            if (
                opening
                and "초반" not in phases
                and re.search(
                    r"(?:중반|후반|종반|중간)(?:부)?\s*(?:부터|에|이후)?\s*(?:첫\s*)?(?:보스|등장|합류|참전|난입)|등장\s*(?:시점|시기)?\s*[:：]\s*(?:중반|후반|종반)",
                    info,
                )
            ):
                continue
        names.append(name)
    return names


_TURNING_POINT = re.compile(
    r"목적.{0,16}(?:숨|감추)|대학살|희생당|생명을?.{0,12}(?:뭐|무엇)|약속을.{0,8}어|증거|정체를|무시|방심|경계.{0,7}않|사각|함정|배신|결정타|최후의|마지막 일격|한계|무방비|"
    r"등을 보|틈을|약점|간파|정체|진실|구해|살려|난입|불러낸|부서진|증거|발각|봉인.{0,8}(?:풀|깨)"
)
_SURGE = re.compile(
    r"폭로한다|증거를.{0,15}(?:꺼낸|드러낸|내민)|진실을.{0,15}밝힌|배신한다|변신(?:한다|을|하며|했다)|폼 체인지|FORM CHANGE|필살기.{0,14}(?:발동|시전)|(?:코어|전신|봉인)을? 해방|기습한다|난입한다"
)


_WINDOW = re.compile(
    r"틈|사각|빈자리|전세|포위|퇴로|통로|탈출|도망|놓치|빼앗|유물|인질|지원|엄호|구출|손을 맞잡|동료|합공|협공|"
    r"무릎.{0,8}꺾|검을 놓|돌파|무너|쓰러|부딪|폭발|참격|기습|돌진|겨누|방어선|휘두|추격|막아|정체|증거|배신|거래|비밀|거짓|약속"
)


def solo_run(r):
    """이전 버전의 실제 게시 요약에서도 연속 단독 출연을 복원한다."""
    streak = 0
    lead = ""
    for note in reversed(
        r.story.get("timeline", [])[-min(12, r.turns) :] if r.turns else []
    ):
        actors = {
            row.split(" · ", 1)[0] for row in note.get("결과", []) if " · " in row
        }
        if len(actors) != 1 or (lead and lead not in actors):
            break
        lead = next(iter(actors))
        streak += 1
    return lead, streak


def intervention_window(r, lines):
    if r.turns < 3 or r.turns - r.last_twist < 2 or not lines:
        return False
    if any(outcomes(x["지문"]) for x in lines):
        return False
    _, streak = solo_run(r)
    return streak >= 3 and any(
        _WINDOW.search(x["지문"]) or _TURNING_POINT.search(x["지문"]) for x in lines
    )


def scene_rhythm(r, lines, profile, closing, *, eligible=None):
    """화자의 선택과 실제 발행 이력만으로 다음 박자를 정한다. 등장 명단과 설정은 바꾸지 않는다."""
    if closing:
        return "마무리 · 진행 중인 선택의 결과를 회수한다."
    if any(outcomes(row["지문"]) for row in lines):
        return "여파 · 이번 접수에서 일어난 피격과 행동의 중단, 그로 인해 달라진 선택에 먼저 반응한다. 다른 공격이 실제로 이어졌다면 그것만 판정한다. 자동 난입은 보류한다."
    if not r.turns:
        return "도입 · 사건의 첫 원인부터 보여 주고 조기 합류는 삼간다."
    if r.turns - r.last_twist < 2:
        return "여파 · 직전 전환에 대한 참가자의 수를 먼저 받아 대가와 관계 변화를 보여 준다. 별도 반전을 더하지 않는다."
    if len(r.leads if eligible is None else eligible) > 1 and intervention_window(
        r, lines
    ):
        return (
            "전환 기회 · 단독 행동이 이어졌다. 방금 참가자가 만든 틈을 누가 왜 이용할지 먼저 검토한다. "
            "참가자의 선택에 직접 영향을 주는 현장 근거가 있을 때만 한 명을 추가한다. "
            "기존 중심이 먼저 응답하고 참가자가 활용할 변화를 남긴다. 등장 조건이 안 맞으면 보류한다."
        )
    aim = [i for i, row in enumerate(lines, 1) if _TURNING_POINT.search(row["지문"])]
    if aim or len(profile["공격후보_행번호"]) >= 2 or r.slow >= 2:
        cue = f"개입 계기 후보 {aim[-3:]}행" if aim else "합공 또는 교착"
        return f"전환 기회 · {cue}. 실제 조건이 맞을 때만 한 인물의 개입 또는 기존 기술의 의외의 응용 하나를 행동으로 옮긴다. 단서가 부족하면 먼저 단서를 드러낸다."
    if profile["답할_행번호"]:
        return "응답 · 상대의 제안·질문에 내 사정과 선택으로 먼저 답하고 그 자리에서 한 가지 실행한다."
    return "이어가기 · 지금의 관계와 목표를 한 단계 바꾼다. 새 사건을 얹을 이유가 없으면 호흡을 둔다."


def major_beat(e, r, messages):
    if not r.turns:
        return False
    # 단순 위력 표기가 매 턴 개입 대기를 초기화해선 안 된다.
    if len({name for name, _ in messages if name}) > 1 and solo_run(r)[1] >= 3:
        return True
    return any(
        name
        and (
            name not in e.performed
            or _SURGE.search(re.sub(r'“[^”]*”|"[^"]*"|[\x60][^\x60]*[\x60]', "", body))
        )
        for name, body in messages
    )


def select_leads(cue, available, r, lines, *, closing=False):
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
            else:
                return []
    quote = cue["trigger"].strip()
    # 조용한 턴에 대기 중인 인물로 중심을 임의 교체하지 않는다.
    if (
        r.after
        and r.focus in available
        and focus != r.focus
        and focus not in r.public_log
        and not any(focus in x["지문"] for x in lines)
        and not (
            _INTERVENTION.search(quote)
            or _ARRIVAL.search(quote)
            or _INTERVENTION.search(cue["beat"])
            or _ARRIVAL.search(cue["beat"])
        )
    ):
        focus = r.focus
    result = [focus]

    # 모델이 발췌할 때 따옴표·제목·강조·줄바꿈을 생략해도 원문에 있는 계기는 살린다.
    def normalized(text):
        return re.sub(r"""[\s#*_~\x60"“”‘’'!?.…—-]""", "", text)

    excerpt = normalized(re.sub(r"^등장\s*[:：]\s*", "", quote))
    observed = 3 <= len(excerpt) <= 300 and any(
        excerpt in normalized(text) for text in [r.recent, *(x["지문"] for x in lines)]
    )
    window = not closing and intervention_window(r, lines)
    if window:
        # 계획이 support를 누락했더라도, 공개할 행동의 주어가 명확한 경우에만 복구한다.
        support.extend(
            n for n in available if n != focus and present_action(n, cue["beat"])
        )
    for second in support:
        second = actor_name(second, available)
        if not second or second not in available or second in result:
            continue
        beat = cue["beat"]
        trigger = re.sub(r"^등장\s*[:：]\s*", "", quote)
        # 이름을 나열하거나 도입 자체를 등장 사유로 재사용하는 초안을 걸러낸다.
        if (
            observed
            and r.after
            and second in quote
            and len(quote.replace(second, "").strip()) >= 2
            and (
                _INTERVENTION.search(quote)
                or _ARRIVAL.search(quote)
                or re.search(r"묻|질문|답해|불렀|말을 건|대답", quote)
            )
        ):
            result.append(second)
            continue
        if second not in beat or _META.search(beat):
            continue
        explicit = trigger != quote and len(trigger) >= 3
        cause = _INTERVENTION.search(trigger) or (
            _ARRIVAL.search(trigger) and not _PASSIVE.search(trigger)
        )
        actions = " ".join(x for x in re.split(r"[.!?。\n]", beat) if second in x)
        entered = (
            (explicit or observed)
            and cause
            and (_INTERVENTION.search(actions) or _ARRIVAL.search(actions))
        )
        involved = (
            r.after
            and present_action(second, beat)
            and _INTERVENTION.search(actions)
            and (observed or any(second in row["지문"] for row in lines))
        )
        opportunity = (
            observed
            and r.turns
            and r.turns - r.last_twist >= 2
            and _TURNING_POINT.search(quote)
            and present_action(second, beat)
            and (_ARRIVAL.search(actions) or _INTERVENTION.search(actions))
        )
        if (
            window
            and len(result) == 1
            and present_action(second, beat)
            and _INTERVENTION.search(actions)
            and not _PASSIVE.search(actions)
        ):
            opportunity = True
        if not (entered or involved or opportunity):
            continue
        # 반전 직후는 참가자가 직접 개입을 요구했거나 현장에서 명시적으로 행동 중일 때만 추가한다.
        if (
            r.after
            and r.turns - r.last_twist < 2
            and second not in r.recent
            and not any(second in row["지문"] for row in lines)
        ):
            continue
        result.append(second)
    return result


def simple_cast(e, r, out, roles, lines):
    """한 번에 작성한 짧은 원고에서도 후보 전체가 반사적으로 발언하는 것을 막는다."""
    names = list(dict.fromkeys(p["name"] for p in roles))
    if len(names) < 2:
        return names
    replies = "\n".join(x["지문"] for x in lines)
    movers = {name for move in out["branches"] for name in move["leads"]}
    targets = [
        name
        for name in names
        if name in replies
        and re.search(
            re.escape(name)
            + r".{0,20}(?:묻|말을 건|질문|대답|불러|공격|참격|검격|연격|난타|겨누|찌르|휘두|날리|구하|살려|밀어)",
            replies,
        )
    ]
    focus = next(iter(targets), r.focus if r.focus in names else names[0])
    chosen = [focus]
    for name in names:
        if name == focus:
            continue
        act = "\n".join(p["action"] for p in roles if p["name"] == name)
        exchange = any(
            p["name"] == name
            and j
            and j < len(roles) - 1
            and roles[j - 1]["name"] == roles[j + 1]["name"] != name
            for j, p in enumerate(roles)
        )
        paired = (
            name in e.plot
            and focus in e.plot
            and (
                _INTERVENTION.search(e.plot)
                or re.search(r"함께 등장|동시 등장|주고받|대화한다", e.plot)
            )
        )
        if (
            r.turns - r.last_twist < 2
            and name not in e.performed
            and name not in replies
            and name not in movers
        ):
            continue
        if (
            paired
            or name in movers
            or name in targets
            or (
                _INTERVENTION.search(act)
                and (exchange or lines or _INTERVENTION.search(e.plot))
            )
            or (
                r.after and _ARRIVAL.search(act) and (name in replies or name in e.plot)
            )
        ):
            chosen.append(name)
    return chosen


def public_turn(e, r, out, allowed, lines, closing, directed):
    """연출의 초점은 추천이다. 실제 이동과 웹훅은 이 장소에 있는 배역으로 한정한다."""
    narration = out["narration"].strip()
    if _META.search(narration):
        narration = ""
    local = available_now(e, r)
    allowed = [n for n in allowed if n in local]
    parts = [
        part
        for part in out["roles"]
        if part["name"].strip() in local
        and any(
            part[k].strip() and not _META.search(part[k]) for k in ("action", "speech")
        )
    ]
    if directed and parts:
        if not any(part["name"] in allowed for part in parts):
            allowed = simple_cast(e, r, out, parts, lines)
        elif r.after:
            # 실제 합류, 공격·구조 개입, 참가자가 직접 호출한 주연도 같은 턴에 받는다.
            for part in parts:
                name = part["name"]
                if (
                    r.turns - r.last_twist < 2
                    and name not in e.performed
                    and not any(name in row["지문"] for row in lines)
                ):
                    continue
                if name not in allowed and (
                    _ARRIVAL.search(part["action"])
                    or _INTERVENTION.search(part["action"])
                    or any(name in row["지문"] for row in lines)
                ):
                    allowed.append(name)
    hidden = set(e.cast) - set(allowed) - set(e.performed)
    if directed and any(present_action(n, narration) for n in hidden):
        # 현장 인물의 명시적인 결과는 살리되 미등장 인물의 대사와 주어 없는 후속 문장은 넘기지 않는다.
        narration = "\n".join(
            sentence
            for sentence in re.split(r"(?<=[.!?。！？])\s+|\n+", narration)
            if any(n in sentence for n in allowed)
            and not any(n in sentence for n in hidden)
        )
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
            elif (
                directed
                and key_name == "action"
                and any(n in normalized[key_name] for n in hidden)
            ):
                normalized[key_name] = "\n".join(
                    x
                    for x in normalized[key_name].splitlines()
                    if not any(present_action(n, x) for n in hidden)
                )
        if not (normalized["action"].strip() or normalized["speech"].strip(' "“”\n')):
            continue
        if not roles or roles[-1] != normalized:
            roles.append(normalized)
    if not directed and roles:
        selected = simple_cast(e, r, out, roles, lines)
        omitted = {p["name"] for p in roles} - set(selected)
        roles = [p for p in roles if p["name"] in selected]
        if omitted:
            # 잘라낸 배역을 기억이나 단서로 등장시키지 않는다.
            if any(n in out["note"] for n in omitted):
                out["note"] = ""
            if any(n in out["clue"] for n in omitted):
                out["clue"] = ""

    def guest(name):
        return (
            name
            and name not in e.cast
            and name not in e.guests
            and not _META.search(name)
            and not any(name in x.get("화자", "") for x in lines)
        )

    extras = [
        x
        for x in out["extras"]
        if guest(x["name"].strip())
        and safe_fragment(x["body"], len(x["body"]))
        and (
            not roles
            or (not directed and r.after and lines and _INTERVENTION.search(x["body"]))
        )
    ][:1]
    if not roles and not extras:
        # 임시 단역은 상황 글로만 보낸다. 참가자 대사나 미등록 웹훅은 만들지 않는다.
        for part in out["roles"]:
            name = part["name"].strip()
            if name and not guest(name):
                continue
            body = "\n".join(
                x
                for x in (part["action"], part["speech"] if name else "")
                if x.strip() and not _META.search(x) and not any(n in x for n in hidden)
            )
            if body:
                if name:
                    extras = [{"name": name, "body": body}]
                elif not narration:
                    narration = body
                break
    out.update(narration=narration, roles=roles, extras=extras)
    out["clue"] = safe_fragment(out["clue"], 110)
    if directed and (not r.after or not lines):
        out.update(branches=[], finished=False)
    if (closing or (e.kind != "스탠다드" and e.cap == 1)) and out["branches"]:
        out.update(branches=[], finished=False)
    claimed, destinations = set(), {}
    for move in out["branches"]:
        try:
            place = scene_place(move["place"])
        except Notice:
            out["finished"] = False
            continue
        dest = (key(place), move.get("target_forum", r.forum))
        if dest == (key(r.place), r.forum) or (
            r.alternative and dest[0] == key(r.place)
        ):
            out["finished"] = False
            continue
        # 같은 목적지는 합치고, 다른 곳에 중복 지목된 인물은 첫 유효 이동만 사용한다.
        names = [
            n
            for n in dict.fromkeys(move["leads"])
            if n in r.leads and n in e.cast and n not in claimed
        ]
        if move["leads"] and not names:
            if dest not in destinations or not set(move["leads"]) <= set(
                destinations[dest]["leads"]
            ):
                out["finished"] = False
            continue
        if dest not in destinations:
            destinations[dest] = dict(
                move,
                place=place,
                leads=[],
                intro=safe_fragment(move["intro"], 160)
                or "다음 장소로 이어지는 길이 열렸다.",
            )
        destinations[dest]["leads"].extend(names)
        claimed.update(names)
    out["branches"] = list(destinations.values())
    if directed and r.turns < 2 and not out["branches"]:
        out["finished"] = False
    if out["branches"] and out["finished"]:
        remaining = [n for n in r.leads if n not in claimed and n in e.cast]
        if any(n in e.performed or n in allowed for n in remaining):
            out["finished"] = False
        elif claimed:
            # 전원 이동 시 아직 등장하지 않은 후보는 닫힌 방에 남기지 않는다.
            out["branches"][0]["leads"].extend(remaining)
    if not out["note"].strip() or _META.search(out["note"]):
        visible = " ".join(
            [
                narration,
                *(x["body"] for x in extras),
                *(a["name"] + " " + a["action"] + " " + a["speech"] for a in roles),
            ]
        )
        out["note"] = visible[:350].strip() or r.note[-250:]
    return out
