"""공개 지문을 위한 장면 단서, 대화 조판과 전투 처리. 모델에 참가자 파일은 넘기지 않는다."""

from __future__ import annotations

import re
from difflib import SequenceMatcher

# 따옴표 속 협박, 준비와 선언만으로 공격을 확정하지 않는다.
ATTACK = re.compile(
    r"(?:참격|검격|검기|일격|화살|탄환|포탄|화염구|광선|검풍|충격파|불덩이)(?:이|가|은|는|들이)?\s*(?:연이어|연달아|곧장|다시금|빠르게|잇따라|계속해서|정면으로)?\s*(?:날아[가간오온들든]|쇄도|쏟아[져진지]|밀려[오온든]|시야를?\s*(?:가[리린]|차단))|"
    r"(?:참격|검격|연격|일섬|베기|난타|타격|일격|연타|검기|공격)(?:을|를)?\s*(?:시도|가하|가한|날[리린]|퍼붓|쏟|이어|잇는|잇고|내리|휘두|꽂|뻗|발동|전개|시전|쏘|쏜)|"
    r"(?:향해|노리며|에게|한테).{0,28}(?:참격|검격|연격|연타|베기|난타)\s*$|"
    r"(?:참격|검격|검기|화살|주먹|칼날|불길|일격|화염).{0,35}(?:강타|가르려|베려|향해.{0,10}(?:나아|쇄도|쏟아|날아|뻗)|덮친|내리꽂|강습|가른다)|"
    r"찌르려|찌르기|절단(?:시|한|하)|내리꽂|내려찍|쳐내려|쏘려|베려|"
    r"(?:공격|참격|타격|연격|검격|난타)[을를]?\s*(?:연달아|연속으로|반복(?:하여|해|한|하|했)|거듭(?:하|한))\s*(?:시도|가[하한]|퍼붓|이어|$)|"
    r"(?:등|복부|옆구리|정면|다리|안면|머리|턱|목|발목)[을를]?\s*(?:노려\s*)?(?:걷어[찬차]|차올[리린]|후려[찬차]|쓸어\s*[찬차]|내려[친치]|찌른|강타)|"
    r"(?:킥|펀치|어퍼컷|발차기|옆차기|돌려차기|앞차기|뒤차기|내려차기|무릎차기|몸통박치기)(?:\s*$|[을를]?\s*(?:날|가|시|때|먹|꽂|해|한|하))|"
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
    r"(?:휘두르|찌르|내리치|베|공격하|반격하|차|쏘|때리)는\s*대신|시도(?:했으나|하려다|하기 전|하려 했|하려고)|(?:날리|날아가|휘두르|때리|공격하|반격하|쏘|베|차|찌르)지\s*(?:않|못)|시도하지|시도할까|시도를 멈|하려다 포기|공격한\s*(?:이유|사실|거|게|건|자)|준비|연습|하지\s*않|하지\s*못|공격할\s*까|않기로|(?:하|르|리)려다\s*멈|(?:말|소리)만"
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


_DIALOGUE = re.compile(r'“[^”]*”|"[^"]*"|「[^」]*」')
_PAST_ATTACK = re.compile(
    r"날아[가오]던|날아[간온] 적|날아[가오]는 (?:듯|척|줄|모습을 회상)|날아[가오]지\s*(?:않|못)|날아[가오](?:면|려다)|이미.{0,12}(?:막아낸|피한|사라진|끝난)|회상한다|기억을 떠올"
)


def action_only(text):
    return _DIALOGUE.sub("", text)


# 접수 한 건 안에서도 이미 쏜 공격과 그 뒤 실패한 시도를 따로 판단한다.
_WINDUP = re.compile(
    r"(?:옆차기|앞차기|돌려차기|발차기|공격|반격|참격)[을를]?\s*(?:시도하(?:지만|려다|려\s*하나)|시도했(?:으나|지만))|(?:휘두르|베|찌르|쏘|치|던지|발사하|공격하|날리|내리찍|반격하|내지르)려\s*(?:하[나였]|했으나|했지만|다[가]?|는 순간|하지만|는데|던)|(?:참격|공격|반격|일격|시전).{0,14}(?:직전|하려[고다]|시도했으나)"
)
_STOPPED = re.compile(
    r"무릎.{0,6}(?:꿇|꺾|접)|주저앉|쓰러|멈[춰춘췄]|기절|실패|불발|중단|포기|못하|못했|놓치|거둬|거두|힘이 풀|의식을 잃|휘두르지 못|막혔|시전을 취소|취소[했한하]|저지[돼되됐]|중지|멈추|빗나가기도 전"
)
_HIT = re.compile(
    r"피\s*(?:한\s*웅큼|한\s*움큼|를\s*(?:토|뱉|쏟)|가.{0,6}(?:흐르|흘러|터))|(?:맞|피격|충격|공격에|얻어맞|벽을 뚫).{0,30}(?:밀려|날아|튕겨|처박|쓰러|내동댕)|나가떨어|벽에.{0,7}(?:부딪|처박)"
)
_DOWN = re.compile(
    r"무릎.{0,6}(?:꿇[는었고은으]|꺾[인여였])|주저앉[는았고]|쓰러[진져졌]|기절[했한]|의식을 잃[는었]"
)
_FADES = re.compile(
    r"(?:변신|폼|갑주|보호막|기운|능력|화염|불꽃|마력|전신의\s*[\w]+).{0,14}(?:풀[리렸린]|꺼[지졌진]|해제[된됐]|사라[진졌])"
)
_FAILED = re.compile(r"(?:않|못|실패|척|것처럼|수도|만약|다면|기 직전|려다|가정)")
_RELEASED = re.compile(
    r"날아[가간오온]|쏘아|발사[됐된했한]|내리꽂[힌혔]|방출[했된한]|강타[했한]|휘둘렀|휘두른다"
)


def _aborted(text):
    for match in _WINDUP.finditer(text):
        end = min(len(text), match.end() + 200)
        stop = next(
            (
                m
                for m in _STOPPED.finditer(text, match.end(), end)
                if not re.match(r"지\s*않|는 척|을 듯", text[m.end() :])
            ),
            None,
        )
        if stop and not _RELEASED.search(text, match.end(), stop.start()):
            yield match.span()


def outcomes(text):
    """지문 작성자의 진술만 색인하고, 행동의 성공이나 사망을 대신 판정하지 않는다."""
    raw = action_only(text)
    facts = []
    if any(_aborted(raw)):
        facts.append("공격 시도 중단")
    for tag, pattern in (
        ("피격 여파", _HIT),
        ("힘·변신 해제", _FADES),
        ("무릎 꿇음·쓰러짐", _DOWN),
    ):
        if any(
            not _FAILED.search(raw[m.start() : m.end() + 6].split("\n")[0])
            for m in pattern.finditer(raw)
        ):
            facts.append(tag)
    return facts


# ‘화살이 날아온다’와 ‘화살에 맞아 내가 날아간다’를 구분한다.
_KNOCKED = re.compile(
    r"(?:주먹|검기|일격|칼|참격|화살|충격파|광선|발차기|공격|타격)(?:에|을|를)\s*(?:(?:정통으로|그대로|세게)\s*)?(?:얻어)?(?:맞|당|밀려|튕겨).{0,25}?날아[가간갔]"
)


def is_attack(text):
    raw = _KNOCKED.sub("", MARKER.sub("", action_only(text)))
    for start, end in reversed(list(_aborted(raw))):
        raw = raw[:start] + "\n" + raw[end:]
    return any(
        ATTACK.search(s)
        and not PREP.search(s)
        and not _PAST_ATTACK.search(s)
        and not re.search(
            r"(?:옆차기|발차기|펀치|일격|주먹|참격)[이가].{0,28}(?:때리자|내리꽂히자|강타하자|적중하자).{0,28}(?:밀려|날아가|꺾|쓰러|무너|휘청)",
            s,
        )
        and not re.search(
            r"(?:차기|공격|참격|펀치)[을를]?\s*(?:시도하다가|시도하던|시도한 적|시도한 기억|시도했다면)",
            s,
        )
        for s in re.split(r"[\n.!?。]", raw)
    )


def signals(lines, leads=()):
    attacks, art, others = [], [], []
    # 참가자 사이의 행동을 주연에게 날아온 공격으로 오인하지 않는다.
    guests = {
        m[1]
        for row in lines
        if (m := re.fullmatch(r"배역[a-f0-9]{10}\((.+)\)", row.get("화자", "")))
    }
    guests.update(
        who
        for row in lines
        if (who := row.get("화자", ""))
        and re.fullmatch(r"[가-힣A-Za-z][가-힣A-Za-z 0-9]{0,35}", who)
        and not who.startswith(("참여자", "배역", "시간순 묶음"))
    )
    guests.difference_update(leads)
    for index, row in enumerate(lines, 1):
        if is_attack(row["지문"]):
            text = action_only(row["지문"])
            if any(
                re.search(re.escape(n) + r"(?:에게|한테|을 향해|를 향해)", text)
                for n in guests
            ) and not any(n in text for n in leads):
                others.append(index)
            else:
                attacks.append(index)
        if row.get("이미지"):
            art.append(index)
    return {
        "화자수": len({row.get("화자") for row in lines}),
        "공격후보_행번호": attacks,
        "명시된_공격대상": [
            name
            for name in leads
            if any(
                re.search(
                    re.escape(name)
                    + r"(?:에게|한테|[을를]\s*향해|의\s*(?:등|복부|옆구리)|\s*방향)",
                    action_only(lines[i - 1]["지문"]),
                )
                for i in attacks
            )
        ],
        "참가자간_행동": others,
        "이미지첨부_행번호": art,
        "질문수": sum(
            bool(
                re.search(r"[?？]|무엇|무슨|왜 |어때|뭐 먹|어디서|어디로", row["지문"])
            )
            for row in lines
        ),
        "개인질문_행번호": [
            i
            for i, row in enumerate(lines, 1)
            if re.search(
                r"후회|왜 |어째서|누구를 위해|무엇을 위해|원하는 게|무슨 목적|너는 뭐|넌 뭐|좋아하|어떤 마음|이유가",
                row["지문"],
            )
        ],
        "답할_행번호": [
            i
            for i, row in enumerate(lines, 1)
            if re.search(
                r"[?？]|무엇|왜 |어때|무슨|뭐 먹|어디로|도와|도움|살려|휴전|제안|동료|응원|합류|같이|어디서",
                row["지문"],
            )
        ],
    }


def stats(text):
    return list(dict.fromkeys(f"{k} {v}" for k, v in STAT.findall(text)))


def stat_text(kind, raw):
    values = stats(raw)
    if not values:
        return ""
    label = STAT.split(raw, maxsplit=1)[0].strip(" ·:-,")
    if label and re.fullmatch(r"[가-힣A-Za-z0-9 _-]{1,32}", label):
        values.insert(0, label)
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
            and not custom
            and len(line) > 34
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
현재 설정의 호칭·예문·감정 변화 조건이 이전 글의 말투보다 우선한다. 물음에는 자기 목적과 이유부터 밝힌다. 되묻거나 선택을 떠넘기지 않는다.
전투는 실제 입은 피해의 누적과 그에 따른 전술 변화를 보여 준다. 유효한 기술이 필요하면 사용하고, 반격할 수 없어도 상대가 이어갈 구체적인 빈틈을 남긴다.
기본·자동 양식에서는 사건의 원인부터 시작한다. 급한 경고·명령·웃음은 대사가 먼저, 기습은 충격음이 먼저, 말이 끊기면 그 사이에 행동을 끼운다.
한 메시지 안에서 말과 행동을 교차할 수 있다. 행동 첫머리에 〔순서:대행대행〕처럼 표기한다. 대=대사 묶음, 행=행동 묶음이다.
대행, 행대행, 대행대, 대행대행 등 필요한 순서만 쓴다. 대사와 행동은 각각 해당 칸에 등장 순서대로 줄바꿈해 넣고 같은 종류를 두 번 배치할 때는 두 줄 이상 쓴다.
줄 수는 목표다. 분량을 채우는 복창이나 어색한 절단을 피하고, 한두 줄 차이가 나도 같은 호흡은 함께 둔다. 직전 장면과 똑같은 시작·마무리가 반복되면 다른 호흡을 택한다. 한 배역의 대사를 2~3개의 짧은 호흡으로 나눌 수 있다. 한 턴을 무언의 해설로 끝내지 않는다. 효과음 앞에서 줄을 바꾼다.
기본 양식의 행동은 시스템이 작은 글씨로 조판한다. 일상 대화와 설명에는 제목을 달지 않는다.
상대가 건넨 구체적 말이나 시도에 답하면서 내가 원하거나 숨기고 싶은 것, 취향, 두려움, 양보할 수 없는 이유 중 지금 관련된 하나를 드러낸다. 조용한 식사에선 좋아하는 맛과 이유로 내가 먼저 주문하듯, 전투에서도 그 이유가 표적·기술·희생을 바꾸게 한다. 상대가 바로 받아칠 제안·행동·빈틈을 남긴다. 설정에 없는 과거 사건은 만들지 않는다.
실제 소리가 나는 큰 충돌·붕괴·변신은 재질에 맞는 독립된 〔효과음: 카가각—!〕과 물리적 여파를 보여 준다. 기술명과 수치는 확인된 것만 〔기술명 · 위력 6〕처럼 쓴다.
자동은 장면에 따라 인용문·본문·제목을 직접 섞는다. 직접 양식에서는 사용자가 지정한 서식과 순서를 우선하며 순서 표지를 쓰지 않는다. 예시 복사, 링크, 이미지 번호, 코드 블록 금지."""

_SOUND = re.compile(
    r"^(?:후우|후웅|후욱|후두둑|휘이잉|타다닥|타닥|다다닥|타타탁|차악|화르|화아|촤아|촤라|퍼어|콰르|카아|쩌저|쩌적|빠지|쿠과|와장|찌걱|터덕|챙|짜각|파지직|파지지|콰직|쿵|쿵쾅|쩌엉|찰칵|철컹|쐐|쇄액|휘익|터엉|달그락|쿠르르|콰|쾅|쿵|쿠웅|탕|퍽|치직|치지|지직|쨍|파직|펑|쾌|카앙|철컥|카가|퍼억|퍽|빠각|콰직|우지|파앙|휙|슉|슈욱|끼익|탁|쿨럭|두근|바삭|쨍그랑)[가-힣!！.…~—\-]{0,14}[!！…—\-]$"
)
_TICK = chr(96)


_ORDER = re.compile(r"[〔【\[]\s*순서\s*[:：]\s*([대사행동\s→,>/·\-]{1,64})[〕】\]]")
_NOISE = re.compile(r"〔효과음\s*[:：·]?\s*[^〕\n]+〕")
_IMPACTS = (
    (
        r"(?:변신|폼 체인지|해방)(?:한다|을|하는|하며|이)|(?:에너지|광채|빛).{0,16}(?:감싸|뿜어|뒤덮|터지|일렁)",
        "치지직—!",
    ),
    (
        r"(?:검끝|검 끝|검날|칼끝|칼날|칼등|쇠붙이).{0,32}(?:긁|끌려|갈리|쓸고)",
        "카가가각—!",
    ),
    (
        r"(?:참격|검격|검기|칼날|진압봉|검[을이과에]|검은\s*(?:맞|부딪|막아|쳐|받아)).{0,36}(?:막|받|부딪|맞닿|쳐내|쳐낸|걷어|교차|충돌|튕)",
        "카앙—!",
    ),
    (r"(?:연이은|연속|수차례|쏟아).{0,16}(?:참격|검격|베기)|연격", "쇄액—! 쐐액!"),
    (
        r"(?:참격|검격|검기|칼날|검끝).{0,22}(?:파고|가르|가른|베어|내려|날아|휘갈|스치|스친)",
        "쐐애액—!",
    ),
    (r"(?:뿔|쇠|철판|칼날|손톱).{0,22}(?:긁|마찰|갈리|갈아)", "카가각—!"),
    (
        r"(?:탁자|테이블|나무|뼈|뿔|방패|기둥).{0,22}(?:부러|부서|금이|갈라|패이|깨지|쪼개)",
        "우지끈!",
    ),
    (r"폭발(?:하|한|했|이|음)|폭음|폭파|터져 나", "콰아앙—!"),
    (r"유리.{0,12}(?:깨|산산|부서|터지)", "쨍그랑!"),
    (r"무너져|무너진다|붕괴|지면이 갈라", "쿠르르릉—!"),
    (r"전류.{0,12}(?:튄|튀|흐른|감)|번개가 내리|스파크가 튄", "파지지직!"),
    (
        r"(?:검날|칼날|검(?:[이가을과에으로]|(?=\s|$))|낫|창끝).{0,20}(?:맞부딪|부딪|맞물|쳐낸|받아낸)",
        "카앙—!",
    ),
    (r"(?:기술|필살기|포격|광선|폭풍).{0,18}(?:발동|시전|발사|쏘아)", "쿠우웅—!"),
    (r"(?:칼날|주먹|공격|일격).{0,18}(?:막아|맞받|받아|쳐낸|튕겨)", "콰앙—!"),
    (r"화살.{0,18}(?:박히|박혔|꽂)", "터엉!"),
    (r"(?:그릇|잔).{0,12}(?:소리|부딪|맞)", "달그락!"),
    (
        r"부딪|부딛|내리찍|내려찍|내리꽂|들이받|충돌|적중|피격|후려[치친차찬]|때린|꽂[히혔힌]|얻어맞|강타",
        "퍼억—!",
    ),
    (
        r"(?:검(?:[이가을과에으로]|(?=\s|$))|창|칼|낫|발|주먹|팔|손톱).{0,30}(?:휘두|휘둘|뻗|내지|파고|가른|비껴|찌른)|화살.{0,18}발사",
        "휘익—!",
    ),
    (r"활시위.{0,12}(?:놓|튕|풀)|활을 쏜", "파앙—!"),
    (r"바닥.{0,12}(?:울린|울리|찍)|발을 박차|발을 구른", "쿠웅—!"),
    (r"문.{0,6}(?:닫아|닫힌|닫았|닫는다)", "탁!"),
)


def take_order(text):
    match = _ORDER.search(text)
    if not match:
        return "", text
    return re.sub("[^대행]", "", match[1]), _ORDER.sub("", text).strip()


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
        elif re.search(r"[?？]$", first) or re.search(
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


def has_sound(text):
    text = MARKER.sub("", text)
    return bool(
        any(sound_only(row) for row in text.splitlines())
        or _NOISE.search(text)
        or re.search(
            r"(?:쐐애*액|쇄액|콰아*앙|쾅|카가+각|빠각|퍼억|쿠웅|파지직|쨍그랑|휘익|우지끈|카앙|퍽|쿵)[!！…—\-]",
            text,
        )
    )


def direct_template(writing):
    """직접 모드의 예시에서는 문장을 복제하지 않고 줄의 마크다운 표지만 사용한다."""
    labels, order = {}, []
    for line in writing.splitlines():
        match = re.match(
            r"^\s*(?:[\[【]?(대사|행동|지문|묘사|나레이션|상황)[\]】]?\s*[:：]?\s*)?(#{1,3}|-#|>)\s*(.*)",
            line,
        )
        if match:
            kind, prefix, sample = match.groups()
            talk = (
                kind == "대사"
                if kind
                else prefix != "-#" and not re.search(r"행동|상황 묘사", sample)
            )
            labels.setdefault(talk, prefix)
            order.append("대" if talk else "행")
    return labels, "".join(order)


# 모델이 따옴표, 강조, 인라인 코드 안쪽에 다시 제목을 쓰기도 한다.
_NESTED = re.compile(
    r'^([*~_"“「\x60]*\s*)(?:\\?(-?\#(?:\\?\#){0,2}|>))(?=\s|[#＃]|-#|[“”"「」*_\x60가-힣A-Za-z]|$)\s*'
)
_LOUD = re.compile(
    r"비켜|피해|도망|멈춰|안 돼|살려|위험|덤벼|죽어|소리쳐|외친|절규|울부짖|고함|흐아|으아|꺄하|아하하|[!！]{2,}|FORM CHANGE|해방|변신|필살",
    re.IGNORECASE,
)
_CLASH = re.compile(
    r"발동|시전|참격|검격|검.{0,12}(?:휘둘|막아|쳐내|내리)|베어|돌진|폭발|번개|충돌|부딪|발사|기절|휘둘|내리찍|무너|변신|해방|포효|외친|고함|비명|오열|울부짖|절규|울음을 터뜨|경악|격분|웃음을 터뜨|힘\s*\d|위력\s*\d"
)


def split_heading(text):
    text = text.strip().replace("ˋ", _TICK).replace("＃", "#")
    heading = ""
    while match := _NESTED.match(text):
        token = match[2].replace("\\", "")
        if not heading or heading == "-#":
            heading = token
        text = (match[1].strip() + text[match.end() :]).strip()
    return heading, text


def sound_only(row):
    _, raw = split_heading(row)
    clean = raw.strip('“”"「」*_~\x60 ')
    if _NOISE.fullmatch(clean):
        return True
    return bool(clean and all(_SOUND.fullmatch(word) for word in clean.split()))


def _balanced_emphasis(text):
    # Discord의 강조는 각 행에서 닫아야 한다. 다른 행까지 이어진 외곽 표지만 보정한다.
    for mark in ("***", "**", "*", "~~", "__", "_"):
        if not (text.startswith(mark) or text.endswith(mark)):
            continue
        if text.startswith(mark) and text.endswith(mark) and len(text) > len(mark) * 2:
            break
        if text.count(mark) == 1:
            if text.startswith(mark) and not text.endswith(mark[0]):
                text += mark
            elif text.endswith(mark) and not text.startswith(mark[0]):
                text = mark + text
            break
    return text


def stage_line(
    text, *, speech=False, mode="기본", indent=1, template="", intense=False
):
    pad = "\u3000" * indent
    text = _ORDER.sub("", text).strip()
    text = re.sub(r"[\x60ˋ]{2,}", "", text)
    token, text = split_heading(text)
    if not text or re.fullmatch(r'[\s#*~_>“”"「」\x60-]+', text):
        return ""
    heading = token + " " if token else ""
    if mode != "직접" and (QUOTED.fullmatch(text) or re.match(r'^[*_]+["“]', text)):
        speech = True
    if sound_only(text):
        raw = text.strip('“”"「」*_~\x60 ')
        if _NOISE.fullmatch(raw):
            raw = re.sub(r"^효과음\s*[:：·]?\s*", "", raw[1:-1]).strip()
            raw = split_heading(raw)[1].strip('“”"*_~\x60 ')
        return pad + _TICK + raw + _TICK if raw else ""
    if (
        text.startswith(_TICK)
        and text.endswith(_TICK)
        and text.count(_TICK) == 2
        and (mode == "직접" or STAT.search(text))
    ):
        return pad + text
    text = text.replace(_TICK, "").strip()
    if not text:
        return ""
    if mode != "직접" and token.startswith("#") and not (intense or _LOUD.search(text)):
        heading = ""
    if mode != "직접" and token.startswith("#") and not speech and _LOUD.search(text):
        speech = True
    if text.startswith("〔") and text.endswith("〕"):
        inner = re.sub(r"^효과음\s*[:：·]?\s*", "", text[1:-1]).strip()
        if inner and (inner != text[1:-1] or STAT.search(inner)):
            return pad + _TICK + inner + _TICK
    if mode == "직접":
        heading = (template + " ") if template else heading
        return heading + text if heading else pad + text
    if speech:
        if heading == "-# ":
            heading = ""
        text = text.strip(' "“”「」')
        if mode != "직접":
            text = _balanced_emphasis(text)
        if not text:
            return ""
        if not heading and len(text) < 75 and (intense or _LOUD.search(text)):
            if re.search(r"[!！]{3,}$", text) or re.match(
                r"^(?:으아아|흐아아|꺄하하).*[!！]$", text
            ):
                heading = "# "
            elif re.search(
                r"[!！]{2,}$|(?:죽어|비켜|멈춰|피해|안 돼|도망쳐|덤벼라|살려 줘)[!！]$",
                text,
            ):
                heading = "## "
        # 이미 강조 안에 따옴표가 있는 경우, 두 번째 따옴표를 덧씌우지 않는다.
        if not re.match(r'^[*_~]+[“"「]', text) and not re.search(
            r'[”"」][*_~]+$', text
        ):
            if heading and (emph := re.fullmatch(r"([*_~]{1,3})(.+?)\1", text)):
                text = emph[1] + '"' + emph[2] + '"' + emph[1]
            else:
                text = '"' + text + '"'
    elif not heading:
        heading = "" if mode == "자동" and len(text) >= 34 else "-# "
    return heading + pad + text


def format_parts(e, move, speech, *, previous="", sound=True, impact_sound=""):
    """줄 제한에 닿은 시점에만 다음 메시지로 이어서 보낸다."""
    order, move = take_order(move)
    other_order, speech = take_order(speech)
    order = order or other_order
    custom = e.style_mode == "직접"
    template, manual_order = direct_template(e.writing) if custom else ({}, "")
    if custom and manual_order:
        order = manual_order
        if not speech.strip() and set(template) == {True} and move.strip() in e.writing:
            template[False] = template[True]
    move = MARKER.sub(lambda m: "\n" + m[0] + "\n", move)
    if move:
        move = _NOISE.sub(lambda m: "\n" + m[0] + "\n", move)
    moves = readable(move, custom=custom)
    words = readable(speech, speech=True, custom=custom)
    if (
        sound
        and (
            not custom or is_attack(move) or DEFLECT.search(move) or MARKER.search(move)
        )
        and not has_sound(move + "\n" + speech)
    ):
        for i, row in enumerate(moves):
            effect = next((v for k, v in _IMPACTS if re.search(k, row)), "")
            if effect and effect in previous:
                effect = {"퍼억—!": "빠각!", "휘익—!": "슉!", "콰아앙—!": "쿠웅—!"}.get(
                    effect, effect
                )
            if effect and not re.search(
                r"지\s*않|지\s*못|진\s*않|직전|다면|예정|가정|기억", row
            ):
                moves[i] = "〔효과음: " + effect + "〕\n" + row
                break
        else:
            if impact_sound:
                marker = "〔효과음: " + impact_sound + "〕"
                if moves:
                    moves[0] = marker + "\n" + moves[0]
                elif words:
                    moves.append(marker)
    intense = bool(impact_sound or _CLASH.search(move))
    limits = {False: e.action_lines, True: e.speech_lines}
    counts = {False: 0, True: 0}
    blocks, rows = [], []
    last = None
    entries = layout(moves, words, order, previous=previous, custom=custom)
    prior = ""
    for i, (talk, raw) in enumerate(entries):
        line = "\n".join(
            filter(
                None,
                (
                    stage_line(
                        x,
                        speech=talk,
                        mode=e.style_mode,
                        indent=e.indent,
                        template=template.get(talk, ""),
                        intense=intense,
                    )
                    for x in raw.splitlines()
                ),
            )
        )
        if not line:
            continue
        # 효과음·수치 행이 본문을 밀어내지 않게 한다. 인접 대구나 한 문장의 꼬리는 한 줄까지 함께 둔다.
        attachment = not custom and (
            sound_only(raw) or bool(MARKER.fullmatch(raw.strip()))
        )
        limit = limits[talk]
        connected = (
            not custom
            and last == talk
            and (
                re.search(r"(?:[,，…—-]|며|고|지만|는데|다가|채로)[“”\"*_]*$", prior)
                or re.match(
                    r"^(?:그러나|그런데|그 순간|그래서|때문에|그러니|그대로|다만|하지만|대신|그러자|결국)\s",
                    raw,
                )
                or (
                    i + 1 == len(entries)
                    and len(raw) < 52
                    and re.search(r"[.!?。！？][”\"*_]*$", raw)
                )
            )
        )
        if (
            limit
            and counts[talk] >= limit
            and not attachment
            and not sound_only(prior)
            and not (connected and counts[talk] == limit)
        ):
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
        if not attachment:
            counts[talk] += 1
        last, prior = talk, raw
    if rows:
        blocks.append("\n".join(rows))
    return blocks


_FAILED_COUNTER = re.compile(
    r"(?:잡히지 않|잡지 못|못 잡|휘두르지 못|반격.{0,8}(?:못|불가)|힘이 풀|움직일 수 없|들어 올리려.{0,22}(?:떨|휘청|실패)|놓쳐 버|놓친다|준비한다|시작한다|멈춘다|대기한다|요동친다|주저앉는다|떨릴 뿐|기다린다|버티고 있다|반격할 수 없다)"
)


_OUTGOING = re.compile(
    r"쓸어[가-힣 ]{0,4}[찬차]|쳐올[리린]|밀어[넣낸내]|후려|내지[르른]|질러|뿜어|"
    r"찔러|내려[치친]|찍어|걷어|파고[든들]|휘둘|찔[러렀]|휩[쓸쓴]|쏟아|쏘아|던[져진]|"
    r"붙잡|낚아채|쥐어[짜잡]|묶어|기폭|덮[친쳐]|폭발시|갈겨|꿰뚫|갈라놓|휘감아|"
    r"발동[하한]|시전[하한]|발사|내리[찍꽂]|쳐박|베[어었]|벤다|날[리린]|방출|터뜨[리린]"
)


def real_counter(text):
    """‘반격’ 표지, 후퇴, 방어 자세와 실제로 실행한 수를 분리한다."""
    body = MARKER.sub("", action_only(take_order(text)[1]))
    for row in re.split(r"[.!?。\n]", body):
        row = re.sub(r"^.*(?:지 않고|지 못하고|대신|지만,)\s*", "", row)
        if not row or PREP.search(row) or _PAST_ATTACK.search(row):
            continue
        if re.search(
            r"지\s*(?:않|못)|하려다|직전|기다[리린]|준비|다짐|반격할|반격이 불가|반격을? 포기|실패|하려는 듯|려\s*한다",
            row,
        ):
            continue
        if re.search(
            r"(?:공격|일격|참격|발차기|주먹|옆차기|검격|화살|일격)[이가에].{0,26}(?:때리자|밀려|맞아|꺾|피격|무너|막아|받아|쳐낸)",
            row,
        ):
            continue
        if re.search(r"(?:휘두[르른]|휘둘러).{0,18}(?:막|쳐내|받아내|방어|흘려)", row):
            continue
        # 표지나 '반격한다' 한마디로는 실제 궤적을 대신할 수 없다.
        row = re.sub(
            r"(?:반격|공격|역습)(?:[을를]\s*시도)?(?:했|하|한)[가-힣]*", "", row
        )
        row = re.sub(
            r"(?:자루|칼자루|손잡이|검|칼|무기|손)[을를]?\s*(?:붙잡|쥐어잡)", "", row
        )
        if is_attack(row) or _OUTGOING.search(row) or COUNTER.search(row):
            return True
    return False


def failed_counter(text):
    text = MARKER.sub("", take_order(text)[1]).strip()
    if not text or not real_counter(text):
        return True
    last = PAUSE.split(text)[-1]
    return bool(
        _FAILED_COUNTER.search(last)
        and not (is_attack(last) or COUNTER.search(last) and "못" not in last)
    )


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
            if not (not failed_counter(counter) or real_counter(acted)):
                return "공격의 충돌 결과와 같은 턴의 실제 반격이 빠졌다."
            if not impact and not DEFLECT.search(acted):
                return "선행 공격에 대한 방어나 피격 묘사가 빠졌다."
            if profile["이미지첨부_행번호"] and ("반 발" in impact or len(impact) < 12):
                return "사진을 동반한 강타의 운동량과 실제 대가를 반영한다."
            if len(profile["공격후보_행번호"]) >= 3 and len(impact + acted) < 36:
                return "합공의 순서와 사각에서 이어진 공격까지 한 장면에서 처리한다."
    if profile.get("답할_행번호") and not said and STILL.search(acted) and not combat:
        return "이번 지문의 질문·제안·구조 요청을 행동이나 직접적인 답변으로 해결하고 구체적인 다음 선택을 남긴다."
    if (
        profile.get("개인질문_행번호")
        and said
        and re.search("세상|세계|필연|운명|알 바|무슨 상관|네가 먼저", said)
        and not re.search(
            "나는|난 |나도|나에겐|내가|내겐|내 |저는|제가|우리|잃|지키|살리|구하|위해|때문|싶어|약속|좋아하",
            said,
        )
    ):
        return "상대가 이유를 물었다. 추상적인 구호로 넘기지 말고 내 결정·취향·대가 중 하나로 답한다. 그 답이 바꾸는 행동을 지금 실행한다."
    if profile["질문수"] and said:
        plain = re.sub(r'["“”*#\s]+$', "", said)
        if (
            plain.endswith(("?", "？")) and not re.search(r"[.!。！]", plain)
        ) or re.search(
            r"먼저.{0,15}(?:말해|밝혀|정해)|네가.{0,12}(?:고르|골라|정해)|무엇을 바라는",
            said,
        ):
            return "반문으로 결정을 미뤘다. 질문의 답과 내가 원하는 것을 평서문으로 먼저 밝히고 행동한다."
    if not acted and not said and out.get("narration"):
        return "해설만 남았다. 중심 주연이 직접 말하고 행동하는 roles로 다시 구성한다."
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


def combat_parts(out, allowed, profile, lines, *, closing, safe, previous=""):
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
        if name not in profile.get("명시된_공격대상", []):
            return
        combat["state"] = "반격"
    out["combat_actor"] = name
    explicit = bool(combat.get("actor", "").strip()) and combat.get("state") == "반격"
    last = action_only(attacks[-1]["지문"])
    close = bool(
        re.search(
            r"근접|옆차기|돌려차기|발차기|앞차기|뒤차기|주먹|팔꿈치|잡아채|[123]\s*m\s*이내",
            last,
        )
    )
    disabled = combat.get("state") == "반격불가" or DISABLED.search(action + impact)
    if close and not (
        disabled or closing or out.get("finished") or out.get("limited_guard")
    ):
        # 반격 필드를 통째로 누락한 경우에도 실제 접촉이 확인된 근접 응수는 유지한다.
        explicit = explicit or bool(
            actor and re.search(r"옆차기|발차기|주먹|팔꿈치|돌려차기", last)
        )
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
        roles.insert(
            0,
            {
                "name": name,
                "action": impact,
                "speech": "",
                "kind": "방어" if DEFLECT.search(impact) else "피격",
            },
        )
    if disabled:
        out["short_window"] = True
        if (
            not closing
            and not out.get("finished")
            and not re.search(
                "틈|약점|기회|노출|무방비|사망|숨이 끊|죽었", impact + action
            )
        ):
            last = next((x for x in reversed(roles) if x["name"] == name), None)
            if last:
                last["action"] += (
                    "\n방어가 끊긴 자리로, 방금 그 공격이 한 번 더 파고들 틈이 열린다."
                )
        return
    if counter and not failed_counter(counter):
        clean_counter = re.sub(r"[\W_]", "", MARKER.sub("", counter))
        same = any(
            real_counter(line)
            and SequenceMatcher(
                None, clean_counter, re.sub(r"[\W_]", "", MARKER.sub("", line))
            ).ratio()
            > 0.76
            for line in action.splitlines()
        )
        if counter not in action and not same:
            roles.append(
                {"name": name, "action": counter, "speech": "", "kind": "반격"}
            )
        return
    if real_counter(action):
        return
    if closing or out.get("finished"):
        return
    if (
        counter
        and failed_counter(counter)
        and re.search("잡히지 않|못|경련|휘청|무너|쓰러|꺾|놓친|놓쳐", counter)
    ):
        out["short_window"] = True
        last_part = next((p for p in reversed(roles) if p["name"] == name), None)
        if last_part and not re.search(
            "약점|빈틈|틈이|빈다|노출|틈을", action + impact
        ):
            last_part["action"] += "\n" + (
                "검을 쥔 손이 미끄러진다. 칼날이 돌아오기 전에 손목을 노릴 틈이 열린다."
                if re.search("검을|검날|검끝|칼날", counter + impact)
                else "버티던 힘이 풀린 순간, 방어가 늦은 쪽이 무방비로 열린다."
            )
        return
    if out.get("limited_guard"):
        # 시야·무기 제한 중에는 접촉 거리나 쓸 수 있는 팔을 임의로 가정하지 않는다.
        out["short_window"] = True
        return
    if not impact and not DEFLECT.search(action):
        # 표적이 불확실하면 강제 전투를 만들지 않는다.
        out["short_window"] = True
        return
    # 연출과 본문 모두 반격을 생략한 경우에만 짧은 후속 동작을 보완한다.
    if re.search(
        r"공격하지 않|반격하지 않|싸우지 않|공격을 멈|공격하지 못|칼을 거[둔두]|공격을 포기|검을 거[둔두]",
        action,
    ):
        return
    if re.search(
        "휴전|항복|전투를 멈|동료가 되|공격을 거두",
        action + "\n".join(x["지문"] for x in lines),
    ):
        return
    displaced = re.search(
        r"날아[가간갔]|벽을 뚫|멀리|쓰러|부러|기절|거리[가를] 벌", impact + action
    )
    if displaced or (
        not close
        and re.search(
            r"광선|화살|검기|쏘|발사|총알|사격|원거리|휘청|밀려|내몰|부러|꺾이|날아[오가들든온간]|시야.{0,8}(?:가리|가린|차단)|원격|사각",
            last + impact,
        )
    ):
        out["short_window"] = True
        if not re.search("틈|빈 곳|약점|기회|노출", impact + action):
            detail = "방금 충격이 파고든 쪽만큼은 방어가 뒤늦게 따라붙는다. 같은 선을 노릴 틈이 한 번 더 열린다."
            roles.append({"name": name, "action": detail, "speech": "", "kind": "방어"})
        return
    if not close and not re.search(
        "검|낫|칼|참격|검격|팔|주먹|킥|발차기|펀치|무릎|손톱|어퍼컷|몸통", last
    ):
        out["short_window"] = True
        return
    if re.search("옆차기|돌려차기|발차기|앞차기|뒤차기", last):
        follow = (
            "발이 거둬지기 전, 밀린 쪽으로 몸을 틀어 상대의 옆구리를 향해 어깨를 들이민다."
            if "어깨를 들이민다" not in previous
            else "발끝이 빠져나가는 쪽을 따라 반 바퀴 돌며, 상대의 디딤발을 낮게 쓸어 찬다."
        )
    elif re.search("낫|검|칼|참격", last):
        follow = (
            "날이 지나간 안쪽으로 몸을 접어 들어가 무기를 쥔 손목을 아래에서 쳐올린다."
        )
    elif "발목을" not in previous and not re.search(
        "다친 다리|무릎이 꺾|절뚝", previous + action
    ):
        follow = (
            "공격을 따라 들어온 무게가 앞발에 쏠리는 순간을 노려 발목을 낮게 쓸어 찬다."
        )
    else:
        follow = "공격이 거둬질 길을 팔로 가로지르며 팔꿈치 끝을 상대의 옆구리로 찔러 넣는다."
    roles.append({"name": name, "action": follow, "speech": "", "kind": "반격"})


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
