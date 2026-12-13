"""Responses API 호출, 수치 검증, 정상 응답의 단기 메모리 캐시."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

import aiohttp

from rules import TIERS, Rules, user_json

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
    return hashlib.sha256(
        json.dumps(parts, ensure_ascii=False).encode()
    ).hexdigest()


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

_STATS = obj(
    **{name: _NUMBER for name in STAT_NAMES}
)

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
    special={"type": "boolean"},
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
비수치 위반이 없으면 semantic_issues는 빈 배열
stats에는 신청서의 기본 스탯 5개를 그대로 추출하고 각성으로 증가한 값은 포함하지 않음
skills에는 실제로 기재된 각 기술과 소환수의 기술을 하나씩 추출
소환수의 동일 공유 기술이 하나의 기술로 기재된 경우 한 번만 기록
기술 없음으로 명시했거나 실제 기술이 없으면 빈 배열
name은 기술명, kind는 일반 normal, 각성 awakening, 생물 소환 summon
power는 표기 위력, actual_power는 별도로 명시된 실제 위력
special은 비공격형 특수 기술일 경우 true
cooldown과 duration은 지문 수, increase는 명시된 각성 종합 스탯 증가량
개별 스탯 증가량만 명시됐다면 increases에 각각의 증가량을 추출하고 increase는 null
개별 증가량이 없으면 increases는 빈 배열
summons는 동일한 스탯을 가진 소환수별 묶음이며 count는 동시 소환 수, stats는 개체당 완전히 기재된 스탯 수치 목록, total은 별도로 기재된 개체당 종합 스탯
소환 기술이 아니면 summons는 빈 배열
문맥상 단일 소환수로 확실하면 count는 1, 가변 수량이면 최대 동시 소환 수를 추출
범위로 명시된 쿨타임은 최소값, 지속시간과 각성 증가량은 최대값을 추출
해당되지 않거나 명시되지 않은 숫자는 null, 누락된 소환수 스탯 목록은 빈 배열
기술 위력과 쿨타임, 표기 위력과 실제 위력을 서로 바꾸지 않음
규칙표의 숫자를 신청서의 숫자로 옮기지 않음
수치를 임의로 보완하거나 계산 결과로 바꾸지 말고 실제 기재된 값만 추출
"""


def issue_rows(rows) -> list[tuple[str, str, str]]:
    if not isinstance(rows, list):
        raise ValueError("invalid issues")

    result = []

    for row in rows:
        fields = tuple(
            row[key]
            for key in ("field", "reason", "change")
        )

        if any(
            not isinstance(v, str) or not v.strip()
            for v in fields
        ):
            raise ValueError("empty issue")

        result.append(
            tuple(v.strip() for v in fields)
        )

    return result


def number(value):
    if value is None:
        return None

    if (
        type(value) not in (int, float)
        or not math.isfinite(value)
    ):
        raise ValueError("invalid number")

    return value


def numeric_issues(
    tier: str,
    data: dict,
) -> list[tuple[str, str, str]]:

    total_max, stat_max, power_max, skill_max = LIMITS[tier]

    issues = []

    def add(field, reason, change):
        issues.append((field, reason, change))

    # 기본 스탯 검사

    stats = {
        name: number(data["stats"][name])
        for name in STAT_NAMES
    }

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

    skills = data["skills"]

    if not isinstance(skills, list):
        raise ValueError("invalid skills")

    if len(skills) > skill_max:
        add(
            "기술 개수",
            f"{len(skills)}개로 최대 {skill_max}개 초과",
            f"{skill_max}개 이하로 수정",
        )

    # 쿨타임 비교
    # 기준과 동일한 수치는 정상

    def check_cooldown(name, cooldown, minimum):
        if cooldown is None:
            add(
                name,
                f"최소 {minimum}지문 쿨타임 미기재",
                f"쿨타임 {minimum}지문 이상 기재",
            )

        elif cooldown < minimum:
            add(
                name,
                f"쿨타임 {cooldown}지문은 최소 {minimum}지문 미달",
                f"{minimum}지문 이상으로 수정",
            )

    # 개별 기술 검사

    for skill in skills:
        name = skill["name"].strip() or "사용 기술"

        kind = skill["kind"]
        power = number(skill["power"])
        actual = number(skill["actual_power"])
        cooldown = number(skill["cooldown"])
        increase = number(skill["increase"])
        duration = number(skill["duration"])

        if increase is None and skill.get("increases"):
            increase = sum(
                number(v)
                for v in skill["increases"]
            )

        # 위력 기재 확인

        if power is None:
            add(
                name,
                "표기 위력이 확인되지 않아요",
                "기술 위력을 적어 주세요",
            )

        # 비공격형 특수 기술의 실제 위력 확인

        if (
            skill["special"]
            and power == 1
            and actual is None
        ):
            add(
                name,
                "비공격형 특수 기술의 실제 위력 미기재",
                "설명에 실제 위력을 적어 주세요",
            )

        # 실제 위력이 별도로 기재됐다면 실제 위력 적용

        effective = (
            actual
            if actual is not None
            else power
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
                    "종합 스탯 증가량을 적어 주세요",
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

            counts = [
                number(g["count"])
                for g in groups
            ]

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
                    (
                        limit
                        for upper, limit in SUMMON_LIMITS
                        if count <= upper
                    ),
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
                    sum(number(v) for v in values)
                    if values
                    else number(group["total"])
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

            # 위력 1~3은 쿨타임 검사 대상이 아니다.
            # 위력 4는 10지문
            # 위력 5는 20지문
            # 위력 6은 30지문

            if effective in COOLDOWNS:
                check_cooldown(
                    name,
                    cooldown,
                    COOLDOWNS[effective],
                )

        else:
            raise ValueError("invalid skill kind")

    return issues


def validated(
    kind: str,
    response: dict,
    tier: str | None = None,
) -> Verdict | str:

    """완료된 응답만 검사하며 최종 판정은 실제 위반 목록을 기준으로 결정한다."""

    if (
        not isinstance(response, dict)
        or response.get("status") != "completed"
    ):
        raise ValueError("incomplete")

    parts = [
        part
        for msg in response["output"]
        if msg["type"] == "message"
        for part in msg["content"]
    ]

    if (
        len(parts) != 1
        or parts[0]["type"] != "output_text"
    ):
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
        rows = (
            issue_rows(data["semantic_issues"])
            + numeric_issues(tier, data)
        )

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

    if (
        type(passed) is not bool
        or not isinstance(rows, list)
        or passed == bool(rows)
    ):
        raise ValueError("contradictory verdict")

    return Verdict(
        passed,
        tuple(issue_rows(rows))[:6],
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
        body: str,
    ) -> Verdict:

        if tier not in TIERS[:3]:
            raise Notice(
                "오리진은 운영진이 직접 검토해요."
            )

        if not body.strip():
            raise Notice(
                "캐릭터 신청서 본문을 확인할 수 없어요."
            )

        # 수치 및 자유 양식의 문맥 손실을 방지하기 위해
        # 신청서 본문을 압축하지 않고 그대로 전달한다.

        data = user_json(
            selected_tier=tier,
            application=body,
        )

        return await self._run(
            "review",
            digest(str(thread_id), body),
            data,
            tier=tier,
        )

    async def answer(
        self,
        user_id: int,
        question: str,
    ) -> str:

        if not self.rules.qa:
            raise Notice(
                "질문 기준표가 아직 준비 중이에요. 운영진에게 문의해 주세요."
            )

        return await self._run(
            "qa",
            str(user_id),
            user_json(question=question.strip()),
        )

    async def _run(
        self,
        kind: str,
        scope: str,
        data: str,
        *,
        tier: str | None = None,
    ) -> Verdict | str:

        prefix = self.rules.instructions(kind)

        numeric_tier = (
            tier
            if kind == "review" and self.rules.review
            else None
        )

        schema_kind = (
            "review_numeric"
            if numeric_tier
            else kind
        )

        if numeric_tier:
            prefix += "\n" + EXTRACT

        # 모델 또는 검사 기준이 변경되면
        # 기존 캐시를 재사용하지 않는다.

        fingerprint = digest(
            self.model,
            schema_kind,
            prefix,
        )

        key = digest(
            fingerprint,
            scope,
            data,
        )

        now = self.clock()

        # 만료된 캐시 제거

        while (
            self.cache
            and next(iter(self.cache.values()))[0] <= now
        ):
            self.cache.popitem(last=False)

        # 유효한 동일 요청 캐시 확인

        if key in self.cache:
            log.info(
                "%s · 동일 요청 메모리 캐시 사용 (API 호출 없음)",
                kind,
            )

            return self.cache[key][1]

        # 동시 API 요청 제한

        if self.pending >= 3:
            raise Notice(
                "지금 다른 요청을 처리 중이에요. 잠시 후 다시 시도해 주세요."
            )

        # 고정 지시는 앞에 배치하고
        # 매 요청 변경되는 신청서는 마지막에 배치한다.

        payload = {
            "model": self.model,
            "store": False,
            "prompt_cache_key": (
                f"academy-{kind}-{fingerprint[:32]}"
            ),
            "input": [
                {
                    "role": "developer",
                    "content": prefix,
                },
                {
                    "role": "user",
                    "content": data,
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

            "max_output_tokens": (
                3500 if numeric_tier else 1600
            ),
        }

        self.pending += 1

        try:
            raw = await self._request(payload)

            result = validated(
                kind,
                raw,
                numeric_tier,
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
                "OpenAI 응답 처리 실패 (%s)",
                type(exc).__name__,
            )

            raise Notice(
                "AI 응답을 확인할 수 없어요. "
                "판정하지 않았으니 다시 시도해 주세요."
            ) from None

        finally:
            self.pending -= 1

        # API 사용량 기록

        usage = raw.get("usage") or {}

        log.info(
            "%s · 입력 %s, 캐시 입력 %s, 출력 %s 토큰",
            kind,
            usage.get("input_tokens"),
            (
                usage.get("input_tokens_details") or {}
            ).get("cached_tokens", 0),
            usage.get("output_tokens"),
        )

        # 통과 결과 및 질문 응답만 1시간 캐싱
        # 불통과 결과는 절대 캐싱하지 않는다.
        # 동일한 신청서를 수정하지 않고 재검사할 수 있다.
        # OpenAI API 프롬프트 캐싱은 별도로 유지한다.

        if (
            kind == "qa"
            or (
                isinstance(result, Verdict)
                and result.passed
            )
        ):

            self.cache[key] = (
                self.clock() + 3600,
                result,
            )

            while len(self.cache) > 512:
                self.cache.popitem(last=False)

        return result

    async def _request(self, payload: dict) -> dict:

        headers = {
            "Authorization": f"Bearer {self.key}"
        }

        async with self.session.post(
            URL,
            json=payload,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=55),
            allow_redirects=False,
        ) as res:

            if res.status != 200:

                log.warning(
                    "OpenAI HTTP %d · 키, 결제, 모델 사용 권한, 요청 한도를 확인하세요.",
                    res.status,
                )

                if res.status == 429:
                    raise Notice(
                        "AI 사용 한도에 도달했어요. "
                        "잠시 후 다시 시도하거나 운영진에게 알려 주세요."
                    )

                if res.status in (400, 401, 403, 404):
                    raise Notice(
                        "AI 설정을 확인해야 해요. 운영진에게 알려 주세요."
                    )

                raise Notice(
                    "AI 서비스에 연결할 수 없어요. "
                    "잠시 후 다시 시도해 주세요."
                )

            return await res.json()
