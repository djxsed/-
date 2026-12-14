"""Cerebras Chat Completions를 기존 캐검과 역극이 검증하는 응답 형식으로 연결한다."""

from __future__ import annotations

import logging

import aiohttp

from ai import AI, Notice

log = logging.getLogger("academy")
CEREBRAS_URL = "https://api.cerebras.ai/v1/chat/completions"
QWEN = "qwen-3.8-27b"


def compatible(schema):
    """원본을 변경하지 않는다. 배열 길이는 최종 렌더러에서도 검사한다."""
    if isinstance(schema, list):
        return [compatible(item) for item in schema]
    if not isinstance(schema, dict):
        return schema
    if isinstance(schema.get("type"), list):
        return {"anyOf": [{"type": kind} for kind in schema["type"]]}
    result = {k: compatible(v) for k, v in schema.items() if k not in ("minItems", "maxItems")}
    if "minItems" in schema:
        count = schema["minItems"]
        result["description"] = f"문자열을 정확히 {count}개 넣는다." if count else "빈 배열 []"
    return result


def chat_request(payload):
    if payload["model"] != QWEN:
        raise Notice("무료 모델 설정을 확인해 주세요.")
    fmt = payload["text"]["format"]
    return {
        "model": QWEN,
        "messages": [
            {"role": "system" if m["role"] == "developer" else m["role"], "content": m["content"]}
            for m in payload["input"]
        ],
        "max_completion_tokens": payload["max_output_tokens"],
        "reasoning_effort": "none",
        "temperature": 0.8 if fmt["name"] == "npc_scene" else 0.1,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": fmt["name"],
                "strict": True,
                "schema": compatible(fmt["schema"]),
            },
        },
    }


def normalize(data):
    options = data["choices"]
    if (
        not isinstance(options, list)
        or len(options) != 1
        or options[0].get("finish_reason") != "stop"
    ):
        raise Notice("Qwen 응답이 완성되지 않았어요. 지문 길이를 줄여 다시 시도해 주세요.")
    msg = options[0]["message"]
    text = msg.get("content")
    if msg.get("refusal") or not isinstance(text, str) or not text.strip():
        raise Notice("Qwen이 답변을 만들지 못했어요. 내용을 확인해 주세요.")
    usage = data.get("usage") or {}
    return {
        "status": "completed",
        "output": [{"type": "message", "content": [{"type": "output_text", "text": text}]}],
        "usage": {
            "input_tokens": usage.get("prompt_tokens"),
            "output_tokens": usage.get("completion_tokens"),
        },
    }


class Cerebras(AI):
    def __init__(self, session, key, rules):
        super().__init__(session, key, QWEN, rules)

    async def _request(self, payload):
        if not self.key:
            raise Notice("무료 모델은 아직 준비 중이에요.")
        async with self.session.post(
            CEREBRAS_URL,
            json=chat_request(payload),
            headers={"Authorization": "Bearer " + self.key},
            timeout=aiohttp.ClientTimeout(total=55),
            allow_redirects=False,
        ) as response:
            if response.status != 200:
                log.warning("Cerebras HTTP %d · 키, 체험 크레딧 및 Limits 확인", response.status)
                if response.status in (402, 429):
                    raise Notice(
                        "Cerebras 한도에 도달했어요. 유료 모델로 전환하지 않았어요. 잠시 후 다시 시도해 주세요."
                    )
                if response.status in (401, 403, 404):
                    raise Notice("운영진이 Cerebras API 키, 모델 권한과 체험 상태를 확인해야 해요.")
                if response.status in (400, 413, 422):
                    raise Notice(
                        "Qwen 요청을 처리하지 못했어요. 입력 길이 및 모델 설정을 확인해 주세요."
                    )
                raise Notice("Cerebras 연결이 불안정해요. 나중에 다시 시도해 주세요.")
            return normalize(await response.json())
