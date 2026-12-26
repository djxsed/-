"""장소별 접수 시계. 저장된 시각과 Discord 표시에 같은 초 단위를 쓴다."""

from __future__ import annotations

import re
from decimal import ROUND_CEILING, Decimal, InvalidOperation

from ai import Notice

PACE = ["휴식", "일반", "대형"]
MODES = ("시간", "지문", "혼합")
PREPARE_SECONDS = 30
# 게이트웨이가 끊긴 동안 도착한 댓글도 다시 찾는다.
RESCAN = 45


def ranges(text):
    """기존의 분 단위 인터페이스를 유지한다. 단일 값은 세 종류에 공통 적용한다."""
    items = re.sub(r"\s", "", text).replace("~", "-").split(",")
    if len(items) == 1:
        items *= 3
    if len(items) != 3:
        raise Notice(
            "접수시간은 30초 또는 휴식, 일반, 대형 순으로 3-7,5-9,10-15처럼 적어 주세요."
        )
    out = []
    for item in items:
        if not re.fullmatch(r"\d+(?:\.\d+)?[초분]?(?:-\d+(?:\.\d+)?[초분]?)?", item):
            raise Notice(
                "접수시간 예시 · 15-30초,0.5-2,10분 또는 5 · 0은 지문 도착 시 진행"
            )
        bounds = []
        for part in item.split("-"):
            unit = part[-1] if part[-1] in "초분" else item[-1]
            try:
                seconds = Decimal(part.rstrip("초분")) * (1 if unit == "초" else 60)
                seconds = int(seconds.to_integral_value(rounding=ROUND_CEILING))
                bounds.append(seconds // 60 if seconds % 60 == 0 else seconds / 60)
            except (OverflowError, ValueError, InvalidOperation):
                raise Notice("시간을 초 또는 분 단위의 숫자로 적어 주세요.") from None
        if bounds[0] > bounds[-1]:
            raise Notice("접수시간은 작은 값부터 적어 주세요.")
        out.append((bounds[0], bounds[-1]))
    return out


def minutes(timers, pace, suggestion):
    low, high = ranges(timers)[PACE.index(pace)]
    return min(max(suggestion, low), high)


def seconds(value):
    return max(0, round(value * 60))


def line_limit(value):
    try:
        n = int(value)
        if n >= 0 and str(value).strip().isdecimal():
            return n
    except (ValueError, TypeError):
        pass
    raise Notice("줄 수는 0(자동) 또는 양의 정수로 적어 주세요.")


def mode_name(value):
    if value not in MODES:
        raise Notice("턴방식은 시간, 지문, 혼합 중 하나로 선택해 주세요.")
    return value


def reactive(e, r):
    return e.turn_mode != "시간" or r.instant


def threshold(e, r):
    if e.turn_mode == "혼합" and not r.instant:
        return e.batch_size
    return 1


def room_alarm(e, r):
    if r.retry:
        return r.retry
    if r.pending or not r.after:
        return 0
    end = min(r.deadline, e.end)
    if e.closing or r.source:
        return end
    wake = end
    if e.prewrite and e.turn_mode != "지문" and not r.instant and not r.preview:
        wake = max(0, end - PREPARE_SECONDS)
    if reactive(e, r):
        wake = min(wake, r.check_at)
    return wake


def configure_window(e, r, t, length, *, pace=None, catch_up=False):
    """입력 경계는 유지하고 종료 시각만 바꾼다. 0초 빈 턴은 반복 생성하지 않는다."""
    if pace:
        r.pace = pace
    r.instant = length == 0
    r.span = length
    r.deadline = e.end if e.turn_mode == "지문" or r.instant else min(e.end, t + length)
    r.check_at = t if catch_up else t + RESCAN
    r.preview = {}


def retime(e, t):
    for r in e.rooms:
        r.preview = {}
        if (
            not r.linked
            or not r.after
            or r.done
            or r.pending
            or r.source
            or r.failures
            or r.deadline <= t
            or e.closing
        ):
            continue
        low, high = ranges(e.timers)[PACE.index(r.pace)]
        length = seconds(min(high, max(low, (r.span or r.deadline - t) / 60)))
        configure_window(e, r, t, length, catch_up=True)


def window_text(e, r, *, resume=False):
    title = "진행 재개" if resume else "지문 접수"
    if e.turn_mode == "지문" or r.instant:
        detail = "지문이 오면 진행"
        return f"**{title}** · {detail} · 회차 종료 <t:{e.end}:T>"
    if e.turn_mode == "혼합":
        return f"**{title}** · {e.batch_size}개 접수 또는 <t:{r.deadline}:T> 마감"
    return f"**{title}** · {r.pace} · <t:{r.deadline}:T> 마감 (<t:{r.deadline}:R>)"
