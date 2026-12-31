"""Responses API 호출, 수치 검증, 정상 응답의 단기 메모리 캐시."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

import aiohttp

from request_budget import gpt_request, lower_limit
from rules import TIERS, Rules, backstory_evidence, form_lines, user_json

log = logging.getLogger("academy")
URL = "https://api.openai.com/v1/responses"

# 현재 서버의 수치 규칙
# 변경 시 prompts/review.txt와 함께 수정

LIMITS = {
    # 종합 스탯, 개별 스탯, 위력, 기술 개수
    "하위": (18, 5, 5, 5),
    "중위": (20, 6, 6, 6),
    "상위": (23, 6, 6, 6),
}

COOLDOWNS = {
    4: 10,
    5: 20,
    6: 30,
}

# 상대 공격 위력 절감은 별도의 한계 위력으로 검사한다.
POWER_EFFECTS = {
    "attack": "공격",
    "defense": "방어",
    "regeneration": "재생",
    "healing": "회복",
    "debuff": "디버프",
}
EFFECT_TYPES = ["utility", *POWER_EFFECTS, "attack_reduction"]

AWAKEN_COOLDOWNS = {
    1: 10,
    2: 20,
}

AWAKEN_MAX_DURATION = 100
SUMMON_COOLDOWN = 15

SUMMON_LIMITS = (
    (2, 15),
    (4, 12),
    (9, 10),
    (15, 8),
    (30, 5),
)

STAT_NAMES = (
    "체력",
    "지능",
    "이동속도",
    "힘",
    "냉철",
)


class Notice(Exception):
    """디스코드 이용자에게 그대로 보여 줘도 되는 고정 문구."""


@dataclass(frozen=True)
class Verdict:
    passed: bool
    issues: tuple[tuple[str, str, str], ...]


def digest(*parts: str) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()


def obj(**properties):
    return {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
        "required": list(properties),
    }


_STRING = {"type": "string"}

_NUMBER = {"type": ["number", "null"]}

_ISSUES = {
    "type": "array",
    "items": obj(
        field=_STRING,
        reason=_STRING,
        change=_STRING,
    ),
}

_STATS = obj(**{name: _NUMBER for name in STAT_NAMES})

_SUMMON_GROUP = obj(
    count={"type": ["integer", "null"]},
    stats={
        "type": "array",
        "items": {"type": "number"},
    },
    total=_NUMBER,
)

_SKILL = obj(
    name=_STRING,
    kind={
        "type": "string",
        "enum": ["normal", "awakening", "summon"],
    },
    power=_NUMBER,
    actual_power=_NUMBER,
    effects={
        "type": "array",
        "items": {
            "type": "string",
            "enum": EFFECT_TYPES,
        },
    },
    reduction_limit=_NUMBER,
    cooldown=_NUMBER,
    increase=_NUMBER,
    increases={
        "type": "array",
        "items": {"type": "number"},
    },
    duration=_NUMBER,
    summons={
        "type": "array",
        "items": _SUMMON_GROUP,
    },
)

SCHEMAS = {
    "review": obj(
        passed={"type": "boolean"},
        issues=_ISSUES,
    ),
    "review_numeric": obj(
        semantic_issues=_ISSUES,
        stats=_STATS,
        skills={
            "type": "array",
            "items": _SKILL,
        },
    ),
    "qa": obj(answer=_STRING),
}


EXTRACT = """
(수치 검사 분리 — 최종 출력 지시)
이번 요청에서는 기존 passed 및 issues 출력 지시 대신 지정된 JSON 스키마를 사용
semantic_issues에는 실제 비수치 규칙 위반과 기본 정보 누락만 기록
수치의 누락·상한·합계·개수·쿨타임·지속시간·스탯 증가량·소환수 수치 및 스탯은 Python이 검사하므로 semantic_issues에 넣지 않음
기술 이름 및 효과 누락, 종족·소속·과거사 등 비수치 규칙은 기존 기준으로 검사
정상 항목, 한마디, 본문 등급, 양식 안내, 선택 항목, 형식 문제는 기록 금지
적용된 규칙을 충족했거나 수정할 필요가 없다면 그 항목 전체를 생략
로봇은 기계로 분류해 소속 규칙을 적용. 과거사 링크와 뒤에 이어 쓴 과거사도 기재로 인정
비수치 위반이 없으면 semantic_issues는 빈 배열
stats에는 신청서의 기본 스탯 5개를 그대로 추출하고 각성으로 증가한 값은 포함하지 않음
속도=이동속도. 별도 기본표가 없으면 각성표의 변경 전 수치와 변동 없는 단독 수치를 기본값으로 사용
skills에는 실제로 기재된 각 기술과 소환수의 기술을 하나씩 추출
소환수의 동일 공유 기술이 하나의 기술로 기재된 경우 한 번만 기록
기술 없음으로 명시했거나 실제 기술이 없으면 빈 배열
name은 기술명, kind는 일반(패시브·액티브·엑티브 포함) normal, 각성 awakening, 생물 소환 summon
power는 기술 자체의 표기 위력. actual_power는 설명에 명시된 실제·실질 위력으로, 없으면 null. 표기 위력을 복사하지 않음
effects에는 같은 기술이 실제로 일으키는 모든 효과를 한 번씩 기록. 발동·해제 조건, 부정문, 다른 기술의 효과는 제외
효과 자체가 미기재된 기술은 effects=[]로 두고 효과 누락을 semantic_issues에 기록
여러 실질 위력이 명시되면 가장 큰 값을 사용. 효과의 위력이 문맥상 명확하면 '실질 위력'이라는 문구가 없어도 인정
시야 확장·은신 등 보조는 utility, 공격·피해는 attack, 방어는 defense, 재생은 regeneration, 회복·힐은 healing, 약화는 debuff
‘공격하면 은신이 풀린다’는 ["utility"], ‘은신하며 아군을 회복한다’는 ["utility","healing"]. 사거리·시야·지속시간은 실질 위력이 아님
상대 공격의 위력 절감·감소·차감은 attack_reduction 하나로 분류. 이 효과를 공격·방어·디버프로 중복 분류하지 않음
reduction_limit은 절감이 적용되는 상대 공격의 절감 전 최대 위력. 적용 한계가 없거나 불명확하면 null. 절감량·잔여 위력·자신의 위력과 구별
‘상대 공격 위력 1 절감’과 ‘최대 1만큼 감소’는 절감량만 있으므로 attack_reduction, reduction_limit=null
‘위력 6 이하의 공격을 1 약화’ 또는 ‘상대 공격 위력 1 절감(최대 6)’은 reduction_limit=6. 절감량과 한계 위력은 actual_power에 넣지 않음
절감과 별개로 반격·힐 같은 효과도 있으면 effects에 함께 넣고 그 효과의 실질 위력을 actual_power로 추출
실질 위력·한계 위력·쿨타임의 유무와 적정성은 Python이 판정하므로 semantic_issues에는 기록하지 않음
cooldown과 duration은 지문 수, increase는 명시된 각성 종합 스탯 증가량
각성 전후 표는 하나의 awakening 기술의 효과다. 각 행을 기술이나 위력으로 분리하지 않음
개별 변화만 명시됐다면 increases에는 각 행의 변경 후−변경 전 차이만 부호까지 넣고 increase는 null
감소는 음수, 변경 없는 단독 수치는 0. 예를 들어 힘 5→6, 냉철 5->4, 체력 2는 [1,-1,0]
스탯 변화로 효과가 명시된 각성기는 별도 위력이 없으면 power와 actual_power를 null로 둠
개별 증가량이 없으면 increases는 빈 배열
summons는 동일한 스탯을 가진 소환수별 묶음이며 count는 동시 소환 수, stats는 개체당 완전히 기재된 스탯 수치 목록, total은 별도로 기재된 개체당 종합 스탯
소환 기술이 아니면 summons는 빈 배열
문맥상 단일 소환수로 확실하면 count는 1, 가변 수량이면 최대 동시 소환 수를 추출
범위로 명시된 쿨타임은 최소값, 지속시간과 각성 증가량은 최대값을 추출
해당되지 않거나 명시되지 않은 숫자는 null, 누락된 소환수 스탯 목록은 빈 배열
기술 위력과 쿨타임, 표기 위력과 실제 위력을 서로 바꾸지 않음
규칙표의 숫자를 신청서의 숫자로 옮기지 않음
increases의 차이 외에는 수치를 임의로 보완하거나 계산하지 말고 실제 기재된 값만 추출
"""


def _key(text: str) -> str:
    return re.sub(r"[\W_]+", "", text).casefold()


# 단어 하나가 아니라 문장의 결론을 확인한다. '허용 범위 초과', '필수 정보가
# 확인되지 않음', '정상 범위가 아님' 등 실제 위반을 정상으로 바꾸지 않는다.
_NO_ACTION = re.compile(
    r"(?:수정|보완|변경|정정|시정|조치|추가|고칠|고치|수정요청|개선|재작성|재검사)"
    r"(?:할|해야할|해야하는|하실|하실필요가|이|가|은|는|할부분|할사항|사항|요구|을|를)?"
    r"(?:이|가|은|는)?(?:불필요|필요(?:가|는)?없|필요(?:하지|치)않|"
    r"(?:할)?필요성이없|없|하지않아도(?:됨|됩니다|돼요))"
    r"(?:음|습니다|어요|다|함|합니다|해요|입니다)?$"
)
_COMPLIANT = re.compile(
    r"(?:문제(?:점)?|위반(?:사항|요소)?|금지(?:사항|요소)?|이상)(?:이|가|은|는)?"
    r"(?:없(?:음|습니다|어요|다)|(?:확인|발견|해당)되지않(?:음|습니다|아요|았다|았습니다))$"
    r"|(?:허용범위(?:내|이내|안)?|허용대상|(?<!비)정상(?:범위|처리)?|통과가능|수정불필요)"
    r"(?:입니다|이에요|임|이다|에해당합니다)?$"
    r"|(?:기준|조건|요건)(?:을|를)?충족(?:함|합니다|해요|됩니다|됨|했습니다)?$"
    r"|(?<!불)허용(?:됩니다|돼요|됨|가능합니다)$"
)
_KEEP_AS_IS = {
    "없음",
    "해당없음",
    "필요없음",
    "불필요",
    "없습니다",
    "유지",
    "그대로유지",
    "현행유지",
    "현재대로유지",
    "그대로두세요",
    "그대로두셔도됩니다",
    "통과",
    "na",
    "none",
    "불필요합니다",
    "불필요함",
    "필요없습니다",
    "필요하지않습니다",
    "그대로두어도됩니다",
}
_STORY_MISSING = re.compile(
    r"후술|링크|외부문서|누락|미기재|미작성|미제출|공란|비어|빠져|빠졌|"
    r"(?:내용|서술|본문|과거사|설명|기재|정보|문장)(?:이|가|은|는|도)?없|"
    r"(?:기재|서술|작성|확인|제시|제공|보이|읽|파악|볼|찾|열람|접근).{0,12}(?:않|없|어렵|불가|못|안되|안됨)|"
    r"분량|구체성|구체적|상세|불충분|부족|짧|한줄|한문장|적혀있지|적지않"
)
_SKILL_NUMBER = re.compile(
    r"(?:실제|실질(?:적인)?|한계|최대|상한|절감가능)위력|위력(?:의)?(?:한계|상한|최댓값)|"
    r"쿨타임|재사용대기시간"
)


def _story_omission(field: str, reason: str) -> bool:
    if not re.search(r"과거사|배경스토리|백스토리", field + reason):
        return False
    # 실제 적힌 내용에 대한 금지 설정 판정이나 복수 항목의 위반은 유지한다.
    if re.search(
        r"국가급|먼치킨|신적존재|세계관(?:을|과|상)?(?:명백히)?(?:위반|충돌|모순)(?!여부)",
        reason,
    ):
        return False
    if re.search(r"이름|성별|키와|몸무게|나이|종족|소속|학년|성격|기술", field):
        return False
    return bool(_STORY_MISSING.search(reason))


def issue_rows(
    rows,
    *,
    backstory: str | None = None,
    awakenings: tuple[str, ...] = (),
    normal_skills: tuple[str, ...] = (),
) -> list[tuple[str, str, str]]:
    if not isinstance(rows, list):
        raise ValueError("invalid issues")

    result = []

    for row in rows:
        fields = tuple(row[key] for key in ("field", "reason", "change"))

        if any(not isinstance(v, str) or not v.strip() for v in fields):
            raise ValueError("empty issue")

        field, reason, change = (_key(v) for v in fields)
        if (
            change in _KEEP_AS_IS
            or _NO_ACTION.search(change)
            or _COMPLIANT.fullmatch(change)
        ):
            continue
        if _COMPLIANT.search(reason) or _NO_ACTION.search(reason):
            continue
        if backstory and _story_omission(field, reason):
            continue
        # 모델이 비수치 사유에 잘못 적은 위력·쿨타임 요구를 중복 적용하지 않는다.
        # 기술명이나 효과 자체의 누락은 보존한다.
        if normal_skills and _SKILL_NUMBER.search(field + reason):
            skill_field = any(
                name and name in field for name in normal_skills
            ) or re.search(r"기술|스킬|위력|쿨타임|패시브|[액엑]티브", field)
            number_change = re.search(
                r"위력|쿨타임|재사용대기시간|\d+지문", change
            ) or re.fullmatch(
                r"(?:수치|숫자)?(?:기재|명시|작성|표기|보완|추가)(?:해(?:주세요)?|필요)?",
                change,
            )
            if (
                skill_field
                and number_change
                and not re.search(
                    r"기술명|스킬명|이름|세계관|(?:효과|설명)(?:이|가|은|는|을|를)?"
                    r"(?:누락|미기재|미작성|없|불명|빠져|적어|작성|기재해|추가해)",
                    reason + change,
                )
            ):
                continue
        # 추출된 각성기의 수치 판정은 아래에서 원문과 대조한 Python 결과만 사용한다.
        if (
            awakenings
            and ("각성" in field + reason or field in awakenings)
            and not re.search(r"기술명|이름", reason)
        ):
            if re.search(
                r"스탯(?:의)?(?:증감|증가|증분|변화|변동|합계|총합)|증가량|쿨타임|지속시간|위력",
                reason,
            ):
                continue
        result.append(tuple(v.strip() for v in fields))

    return result


def number(value):
    if value is None:
        return None

    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("invalid number")

    return value


_VALUE = r"\d+(?:\.\d+)?"
_STAT = re.compile(
    r"(?<![가-힣a-zA-Z])(?P<stat>체\s*력|지\s*능|(?:이\s*동\s*)?속\s*도|힘|냉\s*철)"
    r"\s*[:=]?\s*(?P<first>[+\-−]?\s*" + _VALUE + r")"
    r"(?:\s*(?:[-=]+\s*>|[→⇒⟶➜➔➝➞⟹⇢➡↦]|에서)\ufe0f?\s*"
    r"(?P<last>[+\-−]?\s*" + _VALUE + r"))?"
)


def _stat_blocks(application: str):
    """먼저 전후 수치를 짝짓는다. 화살표 중간에 댓글 경계가 있어도 한 행으로 읽는다."""
    text = "\n".join(form_lines(application))
    end = 0
    header = ""
    rows = {}
    for match in _STAT.finditer(text):
        name = _key(match["stat"])
        if name == "속도":
            name = "이동속도"
        between = text[end : match.start()]
        # 괄호 안 증감 설명은 같은 표에 속한다.
        separator = re.sub(r"증가|감소|상승|하락|유지|동일|변동\s*없음", "", between)
        if rows and (name in rows or re.search(r"[가-힣a-zA-Z]", separator)):
            yield header, rows
            rows = {}
        if not rows:
            header = _key(between)
        rows[name] = (match["first"], match["last"])
        end = match.end()
    if rows:
        yield header, rows


def _awakening_changes(application: str, skills: list, stats: dict) -> dict:
    """확실히 대응되는 전후 표만 사용하고, 여러 기술 간의 수치를 섞지 않는다."""
    targets = [i for i, skill in enumerate(skills) if skill["kind"] == "awakening"]
    if not targets or not application:
        return {}
    tables = {}
    standalone = set()
    names = [(_key(skill["name"]), i) for i, skill in enumerate(skills)]
    for header, rows in _stat_blocks(application):
        if not any(last is not None for _, last in rows.values()):
            standalone.update(rows)
            continue
        # 소환수, 과거사나 다른 기술에 들어 있는 숫자 표는 각성기에 합산하지 않는다.
        last_section = max(
            header.rfind(k) for k in ("과거사", "관계", "외모", "소환수", "특징")
        )
        found = [(header.rfind(key), i) for key, i in names if key and key in header]
        position, index = max(found, default=(-1, None))
        marker = header.rfind("각성")
        if last_section >= 0 and last_section > max(position, marker):
            continue
        if index is None or (index not in targets and marker > position):
            index = targets[0] if len(targets) == 1 else None
        if index not in targets:
            continue
        # 같은 기술에 여러 개의 전후 표가 있는 경우 임의로 한 표를 선택하지 않는다.
        tables[index] = rows if index not in tables else None
    return {
        i: _net_change(table, stats, standalone) for i, table in tables.items() if table
    }


def _read_stat(value: str):
    value = re.sub(r"\s+", "", value).replace("−", "-")
    return number(float(value) if "." in value else int(value))


def _net_change(table: dict, stats: dict, standalone: set[str]):
    """감소도 부호 그대로 합산한다. '체력 2'는 +2가 아니라 변화가 없는 값이다."""
    total = 0
    for name, (first, last) in table.items():
        before = _read_stat(first)
        if last is None and first.startswith(("+", "-", "−")):
            total += before
            continue
        after = _read_stat(last) if last is not None else before
        # 별도 기본값이 있으면 변경 후 수치와 우연히 같아도 덮어쓰지 않는다.
        if stats[name] is None or (name not in standalone and stats[name] == after):
            stats[name] = before
        total += after - before
    return total


def numeric_issues(
    tier: str,
    data: dict,
    application: str = "",
) -> list[tuple[str, str, str]]:

    total_max, stat_max, power_max, skill_max = LIMITS[tier]

    issues = []

    def add(field, reason, change):
        issues.append((field, reason, change))

    # 기본 스탯 검사

    stats = {name: number(data["stats"][name]) for name in STAT_NAMES}

    skills = data["skills"]
    if not isinstance(skills, list):
        raise ValueError("invalid skills")
    changes = _awakening_changes(application, skills, stats)

    for name, value in stats.items():
        if value is None:
            add(
                name,
                "스탯 수치가 확인되지 않아요",
                "해당 스탯 수치를 적어 주세요",
            )

        elif value > stat_max:
            add(
                name,
                f"{value}로 개별 상한 {stat_max} 초과",
                f"{stat_max} 이하로 수정",
            )

    # 종합 스탯 검사
    # 최대치와 같거나 낮으면 정상

    if all(v is not None for v in stats.values()):
        total = sum(stats.values())

        if total > total_max:
            add(
                "종합 스탯",
                f"{total}로 상한 {total_max} 초과",
                f"합계를 {total_max} 이하로 수정",
            )

    # 기술 개수 검사

    if len(skills) > skill_max:
        add(
            "기술 개수",
            f"{len(skills)}개로 최대 {skill_max}개 초과",
            f"{skill_max}개 이하로 수정",
        )

    # 쿨타임 비교
    # 기준과 동일한 수치는 정상

    def check_cooldown(name, cooldown, minimum, basis=""):
        if cooldown is None:
            add(
                name,
                f"{basis}최소 {minimum}지문 쿨타임 미기재",
                f"쿨타임 {minimum}지문 이상 기재",
            )

        elif cooldown < minimum:
            add(
                name,
                f"{basis}쿨타임 {cooldown}지문은 최소 {minimum}지문 미달",
                f"{minimum}지문 이상으로 수정",
            )

    # 개별 기술 검사

    for index, skill in enumerate(skills):
        name = skill["name"].strip() or "사용 기술"

        kind = skill["kind"]
        power = number(skill["power"])
        actual = number(skill["actual_power"])
        cooldown = number(skill["cooldown"])
        increase = number(skill["increase"])
        duration = number(skill["duration"])

        if index in changes:
            # 원문에 전후 수치가 있으면 모델이 합산했거나 양수만 추출한 값을 쓰지 않는다.
            increase = changes[index]
        elif increase is None and skill.get("increases"):
            increase = sum(number(v) for v in skill["increases"])

        # 위력 기재 확인

        stat_awakening = kind == "awakening" and increase is not None
        if power is None and not stat_awakening:
            add(
                name,
                "표기 위력이 확인되지 않아요",
                "기술 위력을 적어 주세요",
            )

        # 등급별 위력 상한 검사

        for label, value in (
            ("표기", power),
            ("실제", actual),
        ):
            if value is not None and value > power_max:
                add(
                    name,
                    f"{label} 위력 {value}로 상한 {power_max} 초과",
                    f"위력 {power_max} 이하로 수정",
                )

        # 각성기 검사

        if kind == "awakening":
            if duration is None:
                add(
                    name,
                    "각성 지속시간 미기재",
                    "지속시간을 적어 주세요",
                )

            elif duration > AWAKEN_MAX_DURATION:
                add(
                    name,
                    f"지속시간 {duration}지문은 최대 {AWAKEN_MAX_DURATION}지문 초과",
                    f"{AWAKEN_MAX_DURATION}지문 이하로 수정",
                )

            if increase is None:
                add(
                    name,
                    "각성 종합 스탯 증가량 미기재",
                    "스탯별 변경 전후 수치나 종합 스탯 증가량을 적어 주세요",
                )

            elif increase > max(AWAKEN_COOLDOWNS):
                add(
                    name,
                    f"종합 스탯 증가량 +{increase}로 최대 +2 초과",
                    "증가량을 +2 이하로 수정",
                )

            elif increase in AWAKEN_COOLDOWNS:
                check_cooldown(
                    name,
                    cooldown,
                    AWAKEN_COOLDOWNS[increase],
                )

        # 소환수 검사

        elif kind == "summon":
            check_cooldown(
                name,
                cooldown,
                SUMMON_COOLDOWN,
            )

            groups = skill["summons"]

            if not isinstance(groups, list):
                raise ValueError("invalid summons")

            if not groups:
                add(
                    name,
                    "소환수 수량과 신체 스탯 미기재",
                    "소환 수량과 개체별 스탯을 적어 주세요",
                )
                continue

            counts = [number(g["count"]) for g in groups]

            if any(c is None for c in counts):
                add(
                    name,
                    "소환 수량이 확인되지 않아요",
                    "동시 소환 수량을 적어 주세요",
                )

                maximum = None

            else:
                count = sum(counts)

                maximum = next(
                    (limit for upper, limit in SUMMON_LIMITS if count <= upper),
                    None,
                )

                if maximum is None:
                    add(
                        name,
                        f"소환 수량 {count}마리로 최대 30마리 초과",
                        "30마리 이하로 수정",
                    )

            for group in groups:
                values = group["stats"]

                if not isinstance(values, list):
                    raise ValueError("invalid summon stats")

                total = (
                    sum(number(v) for v in values) if values else number(group["total"])
                )

                if total is None:
                    add(
                        name,
                        "소환수의 개체별 신체 스탯 미기재",
                        "개체별 신체 스탯을 적어 주세요",
                    )

                elif maximum is not None and total > maximum:
                    add(
                        name,
                        f"소환수 개체당 종합 {total}로 상한 {maximum} 초과",
                        f"개체당 종합 {maximum} 이하로 수정",
                    )

        # 일반 기술 검사

        elif kind == "normal":
            effects = skill["effects"]
            if not isinstance(effects, list) or any(
                e not in EFFECT_TYPES for e in effects
            ):
                raise ValueError("invalid effects")
            limit = number(skill["reduction_limit"])
            reduces_attack = "attack_reduction" in effects or limit is not None
            powered = [label for key, label in POWER_EFFECTS.items() if key in effects]

            # 순수 보조는 표기 1로 충분하다. 별도 전투 효과가 있으면 그 위력을 확인한다.
            if power == 1 and powered and actual is None:
                add(
                    name,
                    f"{'·'.join(powered)} 효과의 실질 위력 미기재",
                    "설명에 해당 효과의 실질 위력을 적어 주세요",
                )

            # 절감량과 무관하게, 어떤 공격까지 절감 가능한지 알아야 한다.
            if reduces_attack and limit is None:
                add(
                    name,
                    "절감 가능한 상대 공격의 한계 위력 미기재",
                    "위력을 줄일 수 있는 상대 공격의 최대 위력을 적어 주세요",
                )

            # 절감 효과 자체에는 한계 위력을 쓴다. 복합 기술은 긴 쪽만 한 번 안내한다.
            effective = actual if actual is not None else power
            minimum = (
                COOLDOWNS.get(effective, 0) if powered or not reduces_attack else 0
            )
            basis = ""
            if limit is not None:
                reduction_min = max(
                    (delay for value, delay in COOLDOWNS.items() if value <= limit),
                    default=0,
                )
                if reduction_min and reduction_min >= minimum:
                    minimum = reduction_min
                    basis = f"절감 한계 위력 {limit} 기준, "
            if minimum:
                check_cooldown(name, cooldown, minimum, basis)

        else:
            raise ValueError("invalid skill kind")

    return issues


def validated(
    kind: str,
    response: dict,
    tier: str | None = None,
    *,
    application: str = "",
    backstory: str | None = None,
) -> Verdict | str:
    """완료된 응답만 검사하며 최종 판정은 실제 위반 목록을 기준으로 결정한다."""

    if not isinstance(response, dict) or response.get("status") != "completed":
        raise ValueError("incomplete")

    parts = [
        part
        for msg in response["output"]
        if msg["type"] == "message"
        for part in msg["content"]
    ]

    if len(parts) != 1 or parts[0]["type"] != "output_text":
        raise ValueError("unexpected response")

    data = json.loads(parts[0]["text"])

    if not isinstance(data, dict):
        raise TypeError("not an object")

    # 질의응답 처리

    if kind == "qa":
        answer = data["answer"]

        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("invalid answer")

        return answer.strip()

    # Python 수치 검사 및 AI 비수치 검사 통합

    if tier is not None:
        awakenings = tuple(
            _key(skill["name"])
            for skill in data["skills"]
            if skill["kind"] == "awakening"
        )
        normal_skills = tuple(
            _key(skill["name"]) for skill in data["skills"] if skill["kind"] == "normal"
        )
        rows = issue_rows(
            data["semantic_issues"],
            backstory=backstory,
            awakenings=awakenings,
            normal_skills=normal_skills,
        ) + numeric_issues(tier, data, application)

        # 중복 사유 제거 및 최대 6건 제한

        issues = tuple(dict.fromkeys(rows))[:6]

        # 위반 목록이 비어 있으면 무조건 통과
        # 실제 위반이 있을 때만 불통과

        return Verdict(
            not issues,
            issues,
        )

    # 별도 심사 기준이 없는 기본 양식 검사

    passed = data["passed"]
    rows = data["issues"]

    if type(passed) is not bool or not isinstance(rows, list) or passed == bool(rows):
        raise ValueError("contradictory verdict")

    issues = tuple(dict.fromkeys(issue_rows(rows, backstory=backstory)))[:6]
    return Verdict(not issues, issues)


# 세션의 기본 제한도 상속하지 않는다. 사용자 취소와 실제 연결 오류는 그대로 전달한다.
GENERATION_TIMEOUT = aiohttp.ClientTimeout(
    total=None, connect=None, sock_connect=None, sock_read=None
)


class AI:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        key: str,
        model: str,
        rules: Rules,
        *,
        clock: Callable = time.monotonic,
    ):

        self.session = session
        self.key = key
        self.model = model
        self.rules = rules
        self.clock = clock

        self.cache: OrderedDict[
            str,
            tuple[float, Verdict | str],
        ] = OrderedDict()

        self.pending = 0

    async def review(
        self,
        thread_id: int,
        tier: str,
        body: str | list[str],
        *,
        bill=None,
    ) -> Verdict:

        if tier not in TIERS[:3]:
            raise Notice("오리진은 운영진이 직접 검토해요.")

        messages = [body] if isinstance(body, str) else body
        application = "\n\n".join(messages)
        if not application.strip():
            raise Notice("캐릭터 신청서 본문을 확인할 수 없어요.")

        # 수치 및 자유 양식의 문맥 손실을 방지하기 위해
        # 신청서 본문을 압축하지 않고 그대로 전달한다.

        data = {"selected_tier": tier, "application": application}
        story = backstory_evidence(messages)
        if story:
            data["backstory"] = story

        return await self._run(
            "review",
            str(thread_id),
            data,
            tier=tier,
            bill=bill,
        )

    async def answer(
        self,
        user_id: int,
        question: str,
        *,
        bill=None, photo=None,
    ) -> str:

        if not self.rules.qa:
            raise Notice("질문 기준표가 아직 준비 중이에요. 운영진에게 문의해 주세요.")

        return await self._run(
            "qa",
            str(user_id),
            {"question": question.strip()},
            bill=bill, photo=photo,
        )

    async def _run(
        self,
        kind: str,
        scope: str,
        data: dict[str, str],
        *,
        tier: str | None = None,
        bill=None, photo=None,
    ) -> Verdict | str:

        prefix = self.rules.instructions(kind)
        if kind == "qa":
            from operations.topics import FRIENDLY, select
            from rules import QA

            prefix = (
                QA
                + FRIENDLY
                + "\n[관련 공개 자료]\n"
                + select(self.rules.qa, data.get("question", ""))
            )
        if hasattr(self, "enrich"):
            data = await self.enrich(kind, data)

        numeric_tier = tier if kind == "review" and self.rules.review else None

        schema_kind = "review_numeric" if numeric_tier else kind

        if numeric_tier:
            prefix += "\n" + EXTRACT

        # 모델 또는 검사 기준이 변경되면
        # 기존 캐시를 재사용하지 않는다.

        fingerprint = digest(
            self.model,
            schema_kind,
            prefix,
        )

        content = user_json(**data)
        key = digest(
            fingerprint,
            scope,
            content,
        )

        now = self.clock()

        # 만료된 캐시 제거

        while self.cache and next(iter(self.cache.values()))[0] <= now:
            self.cache.popitem(last=False)

        # 유효한 동일 요청 캐시 확인

        if not photo and key in self.cache:
            log.info(
                "%s · 동일 요청 메모리 캐시 사용 (API 호출 없음)",
                kind,
            )

            return self.cache[key][1]

        # 동시 API 요청 제한

        if self.pending >= 3:
            raise Notice("지금 다른 요청을 처리 중이에요. 잠시 후 다시 시도해 주세요.")

        # 고정 지시는 앞에 배치하고
        # 매 요청 변경되는 신청서는 마지막에 배치한다.

        payload = {
            "model": self.model,
            "service_tier": "default",
            "reasoning": {"effort": "low"},
            "store": False,
            "prompt_cache_key": (f"academy-{kind}-{fingerprint[:32]}"),
            "input": [
                {
                    "role": "developer",
                    "content": prefix,
                },
                {
                    "role": "user",
                    "content": content,
                },
            ],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "academy_" + schema_kind,
                    "strict": True,
                    "schema": SCHEMAS[schema_kind],
                },
            },
            # 캐릭터 검사 3500토큰
            # 기본 검사 및 질문 응답 1600토큰
            "max_output_tokens": (3500 if numeric_tier else 1600),
        }

        if photo:
            from operations.photos import multimodal
            payload = multimodal(payload, photo)
        self.pending += 1

        try:
            if bill is not None:
                await bill.before(payload)
            raw = await self._request(payload)
            if raw.get("service_tier") not in (None, "default", "standard"):
                raise ValueError("unexpected service tier")

            result = validated(
                kind,
                raw,
                numeric_tier,
                application=data.get("application", ""),
                backstory=data.get("backstory"),
            )

        except (
            aiohttp.ClientError,
            TimeoutError,
            KeyError,
            ValueError,
            TypeError,
            AttributeError,
            OverflowError,
        ) as exc:
            log.warning(
                "AI 응답 처리 실패 (%s)",
                type(exc).__name__,
            )

            raise Notice(
                "AI 응답을 확인할 수 없어요. 판정하지 않았으니 다시 시도해 주세요."
            ) from None

        finally:
            self.pending -= 1

        # API 사용량 기록

        usage = raw.get("usage") or {}
        if bill is not None:
            await bill.record(usage)

        log.info(
            "%s · %s · 입력 %s, 캐시 입력 %s, 출력 %s 토큰",
            self.model,
            kind,
            usage.get("input_tokens"),
            (usage.get("input_tokens_details") or {}).get("cached_tokens", 0),
            usage.get("output_tokens"),
        )

        # 통과 결과 및 질문 응답만 1시간 캐싱
        # 불통과 결과는 절대 캐싱하지 않는다.
        # 동일한 신청서를 수정하지 않고 재검사할 수 있다.
        # OpenAI API 프롬프트 캐싱은 별도로 유지한다.

        if (kind == "qa" and not photo) or (isinstance(result, Verdict) and result.passed):

            def save():
                self.cache[key] = (self.clock() + 3600, result)
                self.cache.move_to_end(key)
                while len(self.cache) > 512:
                    self.cache.popitem(last=False)

            if bill is None:
                save()
            else:
                bill.cache_write = save

        return result

    async def _request(self, payload: dict) -> dict:

        headers = {"Authorization": f"Bearer {self.key}"}

        # 원본 요청과 정산 상한을 변경하지 않는다. 진단에는 HTTP 상태와 공개 오류 분류만 노출한다.
        cache, reduced = True, False
        while True:
            wire = gpt_request(payload, cache=cache)
            from operations.budget import paid, settle
            reservation = await paid(wire)
            try:
                async with self.session.post(
                    URL,
                    json=wire,
                    headers=headers,
                    timeout=GENERATION_TIMEOUT,
                    allow_redirects=False,
                ) as res:
                    status = res.status
                    try:
                        data = await res.json(content_type=None)
                    except (ValueError, RecursionError):
                        data = {}
            except (aiohttp.ClientError, TimeoutError, OSError) as exc:
                raise Notice("OpenAI 연결이 끊겼어요.") from exc
            await settle(reservation, data)
            if status not in (400, 422) or not isinstance(data, dict):
                break
            error = data.get("error")
            if not isinstance(error, dict):
                break
            if not reduced and (
                cap := lower_limit(error, wire.get("max_output_tokens", 0))
            ):
                payload = dict(payload, max_output_tokens=cap)
                payload.pop("_event_max", None)
                reduced = True
                log.info("OpenAI 출력 한도 조정 · %s · %d", payload["model"], cap)
                continue
            if (
                cache
                and "prompt_cache_options" in wire
                and "prompt_cache" in str(error)
            ):
                payload = dict(payload)
                payload.pop("prompt_cache_key", None)
                cache = False
                log.info("OpenAI 명시적 캐시 미지원 · 기본 전송으로 재시도")
                continue
            break
        if not isinstance(data, dict):
            raise Notice("OpenAI 응답 형식 오류")
        if status != 200 or data.get("error"):
            err = data.get("error")
            code = err.get("code") if isinstance(err, dict) else ""
            param = err.get("param") if isinstance(err, dict) else ""
            reason = {
                400: "요청 형식 또는 입력 길이",
                401: "API 키 인증",
                403: "프로젝트 사용 권한",
                404: "모델 접근 또는 모델명",
                429: "사용 한도 또는 API 잔액",
            }.get(status, "서비스 장애")
            if code == "insufficient_quota":
                reason = "프로젝트 API 잔액 또는 사용 한도"
            if isinstance(param, str) and re.fullmatch(r"[a-z_.]{1,64}", param):
                reason += " · " + param
            log.warning("OpenAI %s HTTP %d · %s", payload["model"], status, reason)
            raise Notice(f"OpenAI HTTP {status} · {reason} 확인이 필요해요.")
        if "prompt_cache_options" in wire:
            usage = data.get("usage") or {}
            details = usage.get("input_tokens_details") or {}
            log.info(
                "이벤트 GPT · %s · 입력 %s · 캐시 읽기 %s · 쓰기 %s",
                wire["model"],
                usage.get("input_tokens", 0),
                details.get("cached_tokens", 0),
                details.get("cache_write_tokens", 0),
            )
        if data.get("status") == "incomplete":
            raise Notice(
                "OpenAI 응답 미완료 · 출력 토큰 한도 또는 콘텐츠 필터를 확인하세요."
            )
        # 추론 항목을 건너뛰고 여러 조각으로 분리된 단일 JSON을 재조립한다. 거절 응답은 거부한다.
        blocks = [
            p
            for item in data.get("output", [])
            if item.get("type") == "message"
            for p in item.get("content", [])
        ]
        if blocks and all(
            p.get("type") == "output_text" and isinstance(p.get("text"), str)
            for p in blocks
        ):
            data["output"] = [
                {
                    "type": "message",
                    "content": [
                        {
                            "type": "output_text",
                            "text": "".join(p["text"] for p in blocks),
                        }
                    ],
                }
            ]
        return data
