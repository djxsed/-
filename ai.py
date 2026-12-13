"""Responses API 호출, 응답 검증, 동일 요청의 단기 메모리 캐시."""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

import aiohttp

from rules import TIERS, Rules, compact_form, user_json

log = logging.getLogger("academy")
URL = "https://api.openai.com/v1/responses"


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
SCHEMAS = {
    "review": obj(
        passed={"type": "boolean"},
        issues={"type": "array", "items": obj(field=_STRING, reason=_STRING, change=_STRING)},
    ),
    "qa": obj(answer=_STRING),
}


def validated(kind: str, response: dict) -> Verdict | str:
    """완료되었고 모순이 없는 응답만 반환한다. 오류·거절은 불통과와 다르다."""
    if not isinstance(response, dict) or response.get("status") != "completed":
        raise ValueError("incomplete")
    parts = [
        part for msg in response["output"] if msg["type"] == "message" for part in msg["content"]
    ]
    if len(parts) != 1 or parts[0]["type"] != "output_text":
        raise ValueError("unexpected response")
    data = json.loads(parts[0]["text"])
    if not isinstance(data, dict):
        raise TypeError("not an object")
    if kind == "qa":
        answer = data["answer"]
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("invalid answer")
        return answer.strip()
    passed, rows = data["passed"], data["issues"]
    if type(passed) is not bool or not isinstance(rows, list) or passed == bool(rows):
        raise ValueError("contradictory verdict")
    result = []
    for row in rows:
        fields = tuple(row[key] for key in ("field", "reason", "change"))
        if any(not isinstance(v, str) or not v.strip() for v in fields):
            raise ValueError("empty issue")
        result.append(tuple(v.strip() for v in fields))
    return Verdict(passed, tuple(result))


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
        self.session, self.key, self.model = session, key, model
        self.rules, self.clock = rules, clock
        self.cache: OrderedDict[str, tuple[float, Verdict | str]] = OrderedDict()
        self.pending = 0

    async def review(self, thread_id: int, tier: str, body: str) -> Verdict:
        if tier not in TIERS[:3]:
            raise Notice("오리진은 운영진이 직접 검토해요.")
        content = compact_form(body)
        if not content:
            raise Notice("게시글의 첫 메시지에 캐릭터 신청서를 적고 다시 시도해 주세요.")
        data = user_json(selected_tier=tier, application=content)
        # 생략한 선택 항목까지 원문이 달라지면 새로운 요청으로 분리한다.
        return await self._run("review", digest(str(thread_id), body), data)

    async def answer(self, user_id: int, question: str) -> str:
        if not self.rules.qa:
            raise Notice("질문 기준표가 아직 준비 중이에요. 운영진에게 문의해 주세요.")
        return await self._run("qa", str(user_id), user_json(question=question.strip()))

    async def _run(self, kind: str, scope: str, data: str) -> Verdict | str:
        prefix = self.rules.instructions(kind)
        fingerprint = digest(self.model, kind, prefix)
        key = digest(fingerprint, scope, data)
        now = self.clock()
        while self.cache and next(iter(self.cache.values()))[0] <= now:
            self.cache.popitem(last=False)
        if key in self.cache:
            log.info("%s · 동일 요청 메모리 캐시 사용 (API 호출 없음)", kind)
            return self.cache[key][1]
        if self.pending >= 3:
            raise Notice("지금 다른 요청을 처리 중이에요. 잠시 후 다시 시도해 주세요.")
        # 고정 지시는 앞에, 매 요청 달라지는 값은 마지막 사용자 메시지에만 둔다.
        payload = {
            "model": self.model,
            "store": False,
            "prompt_cache_key": f"academy-{kind}-{fingerprint[:32]}",
            "input": [{"role": "developer", "content": prefix}, {"role": "user", "content": data}],
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "academy_" + kind,
                    "strict": True,
                    "schema": SCHEMAS[kind],
                }
            },
            "max_output_tokens": 1600,
        }
        self.pending += 1
        try:
            raw = await self._request(payload)
            result = validated(kind, raw)
        except (aiohttp.ClientError, TimeoutError, KeyError, ValueError, TypeError) as exc:
            log.warning("OpenAI 응답 처리 실패 (%s)", type(exc).__name__)
            raise Notice(
                "AI 응답을 확인할 수 없어요. 판정하지 않았으니 잠시 후 다시 시도해 주세요."
            ) from None
        finally:
            self.pending -= 1
        usage = raw.get("usage") or {}
        log.info(
            "%s · 입력 %s, 캐시 입력 %s, 출력 %s 토큰",
            kind,
            usage.get("input_tokens"),
            (usage.get("input_tokens_details") or {}).get("cached_tokens", 0),
            usage.get("output_tokens"),
        )
        self.cache[key] = (self.clock() + 3600, result)
        while len(self.cache) > 512:
            self.cache.popitem(last=False)
        return result

    async def _request(self, payload: dict) -> dict:
        headers = {"Authorization": f"Bearer {self.key}"}
        async with self.session.post(
            URL,
            json=payload,
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=55),
            allow_redirects=False,
        ) as res:
            if res.status != 200:
                log.warning(
                    "OpenAI HTTP %d · 키, 결제, 모델 사용 권한, 요청 한도를 확인하세요.", res.status
                )
                if res.status == 429:
                    raise Notice(
                        "AI 사용 한도에 도달했어요. 잠시 후 다시 시도하거나 운영진에게 알려 주세요."
                    )
                if res.status in (400, 401, 403, 404):
                    raise Notice("AI 설정을 확인해야 해요. 운영진에게 알려 주세요.")
                raise Notice("AI 서비스에 연결할 수 없어요. 잠시 후 다시 시도해 주세요.")
            return await res.json()
