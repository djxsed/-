"""한국 날짜 기준 자율운영 비용. 개인 요청과 지갑은 이 컨텍스트 밖에서 처리한다."""
from contextvars import ContextVar
from contextlib import contextmanager
from datetime import datetime
import json
from ai import Notice
from roleplay.event_ai import KST

current = ContextVar("autonomous_request", default=None)
LIMITS = {"free": ("auto_free", 24), "tokens": ("auto_tokens", 0), "actions": ("auto_changes", 12)}
DDL = """
CREATE TABLE IF NOT EXISTS academy_events.control_usage (
 guild bigint NOT NULL, day date NOT NULL, kind text NOT NULL, spent bigint NOT NULL,
 PRIMARY KEY(guild,day,kind));
ALTER TABLE academy_events.control_usage ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON academy_events.control_usage FROM PUBLIC;
"""


class Exhausted(Notice):
    pass


@contextmanager
def scope(o, enabled=True):
    t = current.set(o if enabled and o and o.cfg.get("autonomy") else None)
    try:
        yield
    finally:
        current.reset(t)


def limit(o, kind):
    key, default = LIMITS[kind]
    return max(0, int(o.cfg.get(key, default)))


def today():
    return datetime.now(KST).date()


async def usage(o):
    rows = await o.pool.fetch(
        "SELECT kind,spent FROM academy_events.control_usage WHERE guild=$1 AND day=$2", o.gid, today())
    return {r["kind"]: r["spent"] for r in rows}


async def reserve(kind, amount=1):
    o = current.get()
    if o is None:
        return
    if not o.cfg.get("autonomy") or amount < 1:
        raise Exhausted("자율운영이 중지됐어요.")
    day = today()
    total = await o.pool.fetchval(
        """INSERT INTO academy_events.control_usage(guild,day,kind,spent)
        SELECT $1::bigint,$2::date,$3::text,$4::bigint WHERE $4::bigint <= $5::bigint
        ON CONFLICT(guild,day,kind) DO UPDATE SET spent=control_usage.spent+excluded.spent
        WHERE control_usage.spent+excluded.spent <= $5 RETURNING spent""",
        o.gid, day, kind, amount, limit(o,kind))
    if total is None:
        raise Exhausted("자율운영의 오늘 한도가 부족해요.")
    return o, day, amount


async def paid(wire):
    if not current.get():
        return
    # 서버 운영에 쓰는 텍스트 전용 요청. 토크나이저가 달라도 보수적으로 선점한다.
    output = int(wire.get("max_output_tokens", 0))
    raw = json.dumps(wire, ensure_ascii=False)
    if not output or "input_image" in raw or "input_file" in raw or wire.get("tools"):
        raise Exhausted("자율운영은 상한이 있는 텍스트 요청만 지원해요.")
    return await reserve("tokens", len(raw.encode("utf-8")) + 1024 + output)


async def settle(ticket, data):
    if not ticket or not isinstance(data, dict):
        return
    usage = data.get("usage")
    actual = usage.get("total_tokens") if isinstance(usage, dict) else None
    if type(actual) is not int or actual <= 0:
        return  # 연결 오류·사용량 미표시 때는 예약분을 유지한다.
    o, day, amount = ticket
    await o.pool.execute(
        "UPDATE academy_events.control_usage SET spent=spent+$3 WHERE guild=$1 AND day=$2 AND kind='tokens'",
        o.gid, day, actual-amount)
