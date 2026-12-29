"""하나의 자료 갱신 주기. 기존 분 단위 설정도 그대로 읽는다."""
import asyncio
import logging
import re
import time

from ai import Notice

UNITS = {"초": 1, "분": 60, "시간": 3600, "일": 86400, "주": 604800}


def seconds(cfg):
    # 이전 설정의 null·문자열·음수가 갱신 루프를 중단하거나 폭주시킬 수 있다.
    value = cfg.get("refresh_seconds")
    try:
        span = int(value) if value is not None else int(cfg.get("refresh") or 0) * 60
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(0, span)


def parse(raw):
    value = re.sub(r"\s+", "", raw)
    if value in ("수동", "끔", "해제"):
        return 0
    if value.isdecimal():
        return int(value) * 60
    parts = re.findall(r"([0-9]+)(시간|초|분|일|주)", value)
    if not parts or "".join(n + unit for n, unit in parts) != value:
        raise Notice("주기는 30초, 90분, 2시간 30분, 3일처럼 적어 주세요. 0은 수동이에요.")
    return sum(int(n) * UNITS[unit] for n, unit in parts)


def display(cfg):
    span = seconds(cfg)
    if not span:
        return "수동"
    parts = []
    for unit, size in reversed(UNITS.items()):
        count, span = divmod(span, size)
        if count:
            parts.append(f"{count}{unit}")
    return " ".join(parts)


async def run(o):
    while True:
        o.interval_changed.clear()
        span = seconds(o.cfg)
        if not span:
            await o.interval_changed.wait()
            continue
        started = time.monotonic()
        # 매우 긴 주기도 OS 타이머 범위에 맞춰 나누되 설정값은 바꾸지 않는다.
        while not o.interval_changed.is_set():
            remaining = span - int(time.monotonic() - started)
            if remaining <= 0:
                break
            try:
                await asyncio.wait_for(o.interval_changed.wait(), min(remaining, 86400))
            except TimeoutError:
                pass
        if o.interval_changed.is_set():
            continue
        if (not o.pool or not o.bot.is_ready() or not o.cfg.get("sources")
                or o.bot.traffic.paused() or o.kb.lock.locked()):
            continue
        try:
            await o.kb.refresh(scheduled=True)
        except Exception as exc:
            logging.getLogger("academy").warning("자료 자동 갱신 보류 · %s", type(exc).__name__)
