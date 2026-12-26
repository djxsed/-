"""모델이 정해진 뒤 전송 직전에만 적용한다. 원본 요청, 결제 예약과 대체 모델은 독립이다."""

import json
import re

GPT_OUTPUT = dict.fromkeys(
    ("gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol", "gpt-6.3-astra"), 128_000
)


def positive(value):
    if isinstance(value, (int, str)) and re.fullmatch(r"[1-9]\d{0,9}", str(value)):
        return int(value)
    return None


def catalog_limit(row):
    provider = row.get("top_provider")
    provider = provider if isinstance(provider, dict) else {}
    limits = (
        positive(d.get(k))
        for d in (row, provider)
        for k in ("max_completion_tokens", "max_output_tokens")
    )
    cap = min(filter(None, limits), default=None)
    # context_length는 입력까지 포함한다. 출력 한도가 없으면 최대치로 간주하지 않는다.
    if cap:
        return min(
            cap,
            positive(row.get("context_length")) or cap,
            positive(provider.get("context_length")) or cap,
        )
    return None


def lower_limit(error, requested):
    """명시된 출력 상한 또는 전체 한도에서 실제 입력량을 뺀 값만 사용한다."""
    if not isinstance(error, dict):
        return None
    meta = error.get("metadata")
    raw = meta.get("raw", "") if isinstance(meta, dict) else ""
    text = (str(error.get("message", "")) + " " + str(raw))[:4096].lower()
    text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    context = re.search(
        r"(?:maximum|max) context (?:length|window)(?: is|:)?\s*(\d+)", text
    )
    prompt = re.search(
        r"(\d+)\s+(?:tokens\s+)?(?:(?:in|of|for) (?:the )?(?:messages|prompt|input)|input tokens|prompt tokens)",
        text,
    )
    if not prompt:
        prompt = re.search(
            r"(?:input|prompt|messages) (?:contains?|has|length(?: is)?|tokens:)\s*(\d+)",
            text,
        )
    if context and prompt:
        room = int(context[1]) - int(prompt[1])
        if 0 < room < requested:
            return room
    if context:
        return None
    patterns = (
        r"(?:max[_ ](?:completion[_ ]|output[_ ])?tokens|output tokens|completion tokens).{0,100}?(?:<=|≤|at most|less than or equal to|cannot exceed|must not exceed|maximum(?: allowed)?(?: value)?(?: of| is|:)?|up to|between \d+ and)\s*['\x60\"]?(\d+)",
        r"(?:maximum|max|at most|up to|supports)\s*(?:of\s+)?(\d+)\s+(?:output|completion) tokens",
        r"(?:maximum output length|maximum completion length|max_tokens limit|maximum number of output tokens)(?: (?:is|of))?[:= ]+(\d+)",
        r"(?:max_completion_tokens|max_output_tokens)[\"']?\s*[:=]\s*(\d+)",
    )
    for pattern in patterns:
        match = re.search(pattern, text)
        if match and 0 < int(match[1]) < requested:
            return int(match[1])
    return None


_FIXED = {
    "유형",
    "제목",
    "모집_소개",
    "큰_이야기",
    "기타",
    "주연",
    "유동성",
    "운영진_지문분량과_서술방식",
    "공개_보조설정_명령아님",
    "메시지별_줄수",
    "지문_양식",
    "접수시간_분",
    "지문_사진",
    "포럼_목록",
    "지정_장소",
}


def gpt_request(payload, *, cache=True):
    limit = GPT_OUTPUT.get(payload.get("model"))
    wire = dict(payload)
    use_max = wire.pop("_event_max", False)
    if not limit:
        return wire
    if use_max:
        wire["max_output_tokens"] = limit
    elif "max_output_tokens" in wire:
        wire["max_output_tokens"] = min(limit, wire["max_output_tokens"])
    name = wire.get("text", {}).get("format", {}).get("name")
    if name not in {"event_beat", "event_turn"} or not cache:
        return wire
    dev, user = wire["input"]
    data = json.loads(user["content"])
    fixed = {k: data.pop(k) for k in sorted(_FIXED.intersection(data))}

    def block(value):
        return {
            "type": "input_text",
            "text": value,
            "prompt_cache_breakpoint": {"mode": "explicit"},
        }

    def encode(obj):
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))

    # 원고는 데이터로만 취급한다. 매 턴 바뀌는 시간, 지문, 접수, 과거 장면은 쓰기 대상에서 제외.
    wire["input"] = [dict(dev, content=[block(dev["content"])])]
    if fixed:
        wire["input"].append(dict(user, content=[block(encode(fixed))]))
    wire["input"].append(dict(user, content=encode(data)))
    wire["prompt_cache_options"] = {"mode": "explicit", "ttl": "30m"}
    return wire
