"""1캐시 = 1원. DB 단위는 0.000001캐시, 단가는 USD / 100만 토큰."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal

from ai import Notice

UNIT = 1_000_000
MARKUP = Decimal("1.1")
# 표시 이름만 바꾼다. 요청과 지갑 정산은 기존 ID를 사용한다.
MODELS = {
    "gpt-6-luna": "하위 모델",
    "gpt-6.1-terra": "중위 모델",
    "gpt-6.2-sol": "상위 모델",
    "gpt-6.3-astra": "최상위 모델",
}
# Standard, short context. 일반 입력, 캐시 읽기, 30분 쓰기, 12시간 쓰기, 출력.
PRICES = {
    mid: tuple(map(Decimal, values.split()))
    for mid, values in {
        "gpt-6.3-astra": "8 0.40 10 20 40",
        "gpt-6.2-sol": "2 0.10 2.50 5 10",
        "gpt-6.1-terra": "1 0.05 1.25 2.50 5",
        "gpt-6-luna": "0.10 0.01 0.125 0.25 0.50",
    }.items()
}


def cash(n: int) -> str:
    return f"{Decimal(n) / UNIT:,.6f}".rstrip("0").rstrip(".") + " 캐시"


def usd(n):
    return "$" + format(n.normalize(), "f")


def rate_text(model: str) -> str:
    a, b, c, d, e = (usd(x * MARKUP) for x in PRICES[model])
    writes = f" · 쓰기(30분/12시간) {c}/{d}"
    return f"입력 {a} · 캐시 읽기 {b} · 출력 {e}{writes}"


@dataclass(frozen=True)
class Cost:
    base: int
    debit: int

    @property
    def support(self):
        return self.debit - self.base


def _cost(model: str, counts: tuple, fx: int) -> Cost:
    if model not in PRICES or any(type(x) is not int or x < 0 for x in counts):
        raise Notice("요금 자료를 확인할 수 없어 결제하지 않았어요.")
    raw = sum(n * p for n, p in zip(counts, PRICES[model], strict=True)) * fx
    return Cost(
        int(raw.to_integral_value(rounding=ROUND_CEILING)),
        int((raw * MARKUP).to_integral_value(rounding=ROUND_CEILING)),
    )


def calculate(model: str, usage: dict, fx: int) -> Cost:
    def num(d, k, default=None):
        n = d.get(k, default) if isinstance(d, dict) else None
        if type(n) is not int or n < 0:
            raise Notice("토큰 사용량을 검증하지 못해 차감하지 않았어요.")
        return n

    i = num(usage, "input_tokens")
    o = num(usage, "output_tokens")
    details = usage.get("input_tokens_details") or {}
    read = num(details, "cached_tokens", 0)
    writes = num(details, "cache_write_tokens", 0)
    breakdown = details.get("cache_write_tokens_details") or {}
    long = num(breakdown, "ttl_12h_tokens", 0)
    short = num(breakdown, "ttl_30m_tokens", writes - long)
    if not i or not o or short + long != writes or read + writes > i:
        raise Notice("토큰 사용량이 맞지 않아 차감하지 않았어요.")
    return _cost(model, (i - read - writes, read, short, long, o), fx)


def upper(model: str, n: int, out: int, fx: int) -> int:
    # 요청은 12시간 보관을 지정하지 않는다. 기본 30분 쓰기 단가로 상한을 확보한다.
    return _cost(model, (0, 0, n + 64, 0, out), fx).debit
