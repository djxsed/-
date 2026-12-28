"""캐시 충전·예약·정산을 PostgreSQL 트랜잭션으로 처리한다. 지문과 노트는 DB로 보내지 않는다."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import secrets
import ssl
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import asyncpg

from ai import Notice

from .rates import UNIT, calculate, cash

log = logging.getLogger("academy")

# Supabase의 공개 루트 인증서. 배포 시 별도 파일을 설치하거나 외부에서 내려받지 않는다.
# https://supabase-downloads.s3-ap-southeast-1.amazonaws.com/prod/ssl/prod-ca-2021.crt
# SHA-256 (DER)  807025ad50d4ed219d2c9c7d299c004f824eb00cf7f65afef607d07b72e6cafa
_SUPABASE_ROOT_CA = """-----BEGIN CERTIFICATE-----
MIIDxDCCAqygAwIBAgIUbLxMod62P2ktCiAkxnKJwtE9VPYwDQYJKoZIhvcNAQEL
BQAwazELMAkGA1UEBhMCVVMxEDAOBgNVBAgMB0RlbHdhcmUxEzARBgNVBAcMCk5l
dyBDYXN0bGUxFTATBgNVBAoMDFN1cGFiYXNlIEluYzEeMBwGA1UEAwwVU3VwYWJh
c2UgUm9vdCAyMDIxIENBMB4XDTIxMDQyODEwNTY1M1oXDTMxMDQyNjEwNTY1M1ow
azELMAkGA1UEBhMCVVMxEDAOBgNVBAgMB0RlbHdhcmUxEzARBgNVBAcMCk5ldyBD
YXN0bGUxFTATBgNVBAoMDFN1cGFiYXNlIEluYzEeMBwGA1UEAwwVU3VwYWJhc2Ug
Um9vdCAyMDIxIENBMIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAqQXW
QyHOB+qR2GJobCq/CBmQ40G0oDmCC3mzVnn8sv4XNeWtE5XcEL0uVih7Jo4Dkx1Q
DmGHBH1zDfgs2qXiLb6xpw/CKQPypZW1JssOTMIfQppNQ87K75Ya0p25Y3ePS2t2
GtvHxNjUV6kjOZjEn2yWEcBdpOVCUYBVFBNMB4YBHkNRDa/+S4uywAoaTWnCJLUi
cvTlHmMw6xSQQn1UfRQHk50DMCEJ7Cy1RxrZJrkXXRP3LqQL2ijJ6F4yMfh+Gyb4
O4XajoVj/+R4GwywKYrrS8PrSNtwxr5StlQO8zIQUSMiq26wM8mgELFlS/32Uclt
NaQ1xBRizkzpZct9DwIDAQABo2AwXjALBgNVHQ8EBAMCAQYwHQYDVR0OBBYEFKjX
uXY32CztkhImng4yJNUtaUYsMB8GA1UdIwQYMBaAFKjXuXY32CztkhImng4yJNUt
aUYsMA8GA1UdEwEB/wQFMAMBAf8wDQYJKoZIhvcNAQELBQADggEBAB8spzNn+4VU
tVxbdMaX+39Z50sc7uATmus16jmmHjhIHz+l/9GlJ5KqAMOx26mPZgfzG7oneL2b
VW+WgYUkTT3XEPFWnTp2RJwQao8/tYPXWEJDc0WVQHrpmnWOFKU/d3MqBgBm5y+6
jB81TU/RG2rVerPDWP+1MMcNNy0491CTL5XQZ7JfDJJ9CCmXSdtTl4uUQnSuv/Qx
Cea13BX2ZgJc7Au30vihLhub52De4P/4gonKsNHYdbWjg7OWKwNv/zitGDVDB9Y2
CMTyZKG3XEu5Ghl1LEnI3QmEKsqaCLv12BnVjbkSeZsMnevJPs1Ye6TjjJwdik5P
o/bKiIz+Fq8=
-----END CERTIFICATE-----
"""


def _database_ssl(host: str) -> ssl.SSLContext | bool:
    if host in ("127.0.0.1", "localhost", "::1"):
        return False  # 기존 로컬 테스트 전용

    # 운영체제의 기존 신뢰 목록과 서버 이름 검증을 그대로 유지한다.
    context = ssl.create_default_context()
    if host.endswith(".pooler.supabase.com") or (
        host.startswith("db.") and host.endswith(".supabase.co")
    ):
        # 이 DB 연결에만 추가한다. Discord와 각 모델의 HTTPS 설정은 바꾸지 않는다.
        context.load_verify_locations(cadata=_SUPABASE_ROOT_CA)
    return context


def _ssl_hint(code: int | None) -> str:
    if code in (62, 64):
        return "서버 주소 불일치. Supabase Connect에서 Session pooler의 주소를 다시 확인하세요."
    if code in (9, 10):
        return "인증서 유효 기간 오류. 서버 시각과 Supabase의 인증서 상태를 확인하세요."
    if code in (2, 18, 19, 20, 21):
        return "인증서 발급 기관 확인 실패. Session pooler 주소와 Supabase 공식 CA를 확인하세요."
    return "Supabase의 Session pooler 주소와 SSL 인증서를 확인하세요."


def reference(value):
    return hashlib.sha256(value.encode()).hexdigest()


class WalletMismatch(Exception):
    """연결 대상이 지갑을 처음 만든 DB 및 서버와 다르다."""


class Store:
    def __init__(self, guild, pool, lock_id):
        self.lock_id = lock_id
        self.guild, self.pool = guild, pool

    @classmethod
    async def open(cls, guild, dsn, expected=""):
        host = urlsplit(dsn).hostname or ""
        try:
            pool = await asyncpg.create_pool(
                dsn,
                ssl=_database_ssl(host),
                min_size=1,
                max_size=4,
                timeout=12,
                command_timeout=18,
                statement_cache_size=0,
            )
        except ssl.SSLCertVerificationError as exc:
            # 연결 주소·비밀번호가 로그에 남지 않도록 숫자와 정해진 안내만 기록한다.
            code = getattr(exc, "verify_code", None)
            log.error("Supabase SSL 검증 실패 · 코드 %s · %s", code, _ssl_hint(code))
            raise
        try:
            async with pool.acquire() as c, c.transaction():
                await c.execute("SELECT pg_advisory_xact_lock(461323479)")
                await c.execute(Path(__file__).with_name("schema.sql").read_text(encoding="utf8"))
                lock_id = await c.fetchval(
                    "SELECT lock_id FROM rp_installation WHERE guild=$1", guild
                )
                if expected and lock_id != expected:
                    raise WalletMismatch()
                if lock_id is None:
                    lock_id = secrets.token_hex(10)
                    await c.execute(
                        "INSERT INTO rp_installation(guild,lock_id) VALUES($1,$2)", guild, lock_id
                    )
        except BaseException:
            await pool.close()
            raise
        return cls(guild, pool, lock_id)

    @asynccontextmanager
    async def tx(self):
        async with self.pool.acquire(timeout=12) as c, c.transaction():
            await c.execute("SET LOCAL search_path TO academy_private, pg_catalog")
            yield c

    async def lock(self, c, uid):
        await c.execute(
            "INSERT INTO rp_wallet(guild,uid) VALUES($1,$2) ON CONFLICT DO NOTHING", self.guild, uid
        )
        row = await c.fetchrow(
            "SELECT balance,held FROM rp_wallet WHERE guild=$1 AND uid=$2 FOR UPDATE",
            self.guild,
            uid,
        )
        expired = await c.fetchval(
            """WITH old AS (
          UPDATE rp_turns SET status='expired' WHERE guild=$1 AND uid=$2
          AND status='held' AND created<now()-interval '5 minutes' RETURNING reserved)
          SELECT coalesce(sum(reserved),0)::bigint FROM old""",
            self.guild,
            uid,
        )
        if expired:
            await c.execute(
                "UPDATE rp_wallet SET held=held-$3 WHERE guild=$1 AND uid=$2",
                self.guild,
                uid,
                expired,
            )
        return row["balance"], row["held"] - expired

    async def entry(self, c, uid, event, kind, amount, base=0, support=0, **data):
        await c.execute(
            """INSERT INTO rp_ledger(guild,uid,event,kind,delta,api_cost,support,data)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8::jsonb)""",
            self.guild,
            uid,
            event,
            kind,
            amount,
            base,
            support,
            json.dumps(data, ensure_ascii=False),
        )
        if amount:
            await c.execute(
                "UPDATE rp_wallet SET balance=balance+$3 WHERE guild=$1 AND uid=$2",
                self.guild,
                uid,
                amount,
            )

    async def balance(self, uid):
        async with self.tx() as c:
            b, h = await self.lock(c, uid)
            return b - h

    async def history(self, uid):
        async with self.tx() as c:
            b, h = await self.lock(c, uid)
            rows = await c.fetch(
                """SELECT * FROM rp_ledger WHERE guild=$1 AND uid=$2
                          ORDER BY created DESC LIMIT 7""",
                self.guild,
                uid,
            )
            orders = await c.fetch(
                """SELECT memo,won,channel FROM rp_orders WHERE guild=$1 AND uid=$2
                 AND status='pending' AND created>now()-CASE WHEN channel='bank' THEN interval '1 day'
                 ELSE interval '20 minutes' END ORDER BY created DESC LIMIT 3""",
                self.guild,
                uid,
            )
            return b, h, rows, orders

    async def order(self, uid, won, channel):
        if (
            type(won) is not int
            or not 1000 <= won <= 50000
            or channel not in ("test", "bank", "live")
        ):
            raise Notice("충전은 1,000원부터 50,000원까지 가능해요.")
        async with self.tx() as c:
            await self.lock(c, uid)
            order = await c.fetchrow(
                """SELECT * FROM rp_orders WHERE guild=$1 AND uid=$2 AND channel=$3
               AND status='pending' AND created>now()-CASE WHEN channel='bank' THEN interval '1 day'
               ELSE interval '20 minutes' END ORDER BY created DESC LIMIT 1""",
                self.guild,
                uid,
                channel,
            )
            if order:
                if order["won"] != won:
                    raise Notice(
                        f"진행 중인 {order['won']:,}원 주문이 있어요. 기존 금액으로 다시 열거나 운영진에게 문의해 주세요."
                    )
                return order, False
            order = await c.fetchrow(
                """INSERT INTO rp_orders(oid,guild,uid,channel,won,memo,customer)
                 VALUES($1,$2,$3,$4,$5,$6,$7) RETURNING *""",
                "npc_" + secrets.token_hex(18),
                self.guild,
                uid,
                channel,
                won,
                "N" + secrets.token_hex(4).upper(),
                secrets.token_hex(18),
            )
            return order, True

    async def get_order(self, oid):
        return await self.pool.fetchrow(
            """SELECT *,created>now()-interval '20 minutes' AS fresh
                                       FROM academy_private.rp_orders WHERE guild=$1 AND oid=$2""",
            self.guild,
            oid,
        )

    async def by_memo(self, memo):
        return await self.pool.fetchrow(
            "SELECT * FROM academy_private.rp_orders WHERE guild=$1 AND memo=$2",
            self.guild,
            memo.strip().upper(),
        )

    async def bank_approve(self, memo, won, manager):
        async with self.tx() as c:
            r = await c.fetchrow(
                """SELECT * FROM rp_orders WHERE guild=$1 AND memo=$2
                                AND channel='bank' FOR UPDATE""",
                self.guild,
                memo.strip().upper(),
            )
            if not r or r["won"] != won:
                raise Notice("주문번호와 실제 입금액을 확인해 주세요. 충전하지 않았어요.")
            if r["status"] != "pending":
                raise Notice("이미 처리한 주문이에요. 중복 충전하지 않았어요.")
            uid = r["uid"]
            await self.lock(c, uid)
            await self.entry(
                c, uid, r["oid"], "계좌입금", won * UNIT, memo=r["memo"], approved_by=manager
            )
            await c.execute(
                """UPDATE rp_orders SET credited=won,status='paid',approved_by=$2,
               updated=now() WHERE oid=$1""",
                r["oid"],
                manager,
            )
            return uid

    async def bank_reverse(self, memo, manager):
        # 운영자가 은행에서 직접 전액 반환한 뒤, 미사용 잔액이 충분한 경우에만 기록한다.
        async with self.tx() as c:
            r = await c.fetchrow(
                """SELECT * FROM rp_orders WHERE guild=$1 AND memo=$2
                AND channel='bank' FOR UPDATE""",
                self.guild,
                memo.strip().upper(),
            )
            if not r or r["status"] != "paid":
                raise Notice("이미 반환했거나 충전 완료된 계좌 주문이 아니에요.")
            uid = r["uid"]
            b, h = await self.lock(c, uid)
            if b - h < r["won"] * UNIT:
                raise Notice("사용 가능한 잔액이 부족해요. 사용 내역을 먼저 확인하세요.")
            await self.entry(
                c,
                uid,
                "back:" + r["oid"],
                "계좌반환",
                -r["won"] * UNIT,
                memo=r["memo"],
                approved_by=manager,
            )
            await c.execute(
                "UPDATE rp_orders SET credited=0,status='refunded',updated=now() WHERE oid=$1",
                r["oid"],
            )
            return uid

    async def apply_toss(self, oid, mode, payment):
        # 호출자는 인증된 결제사 API에서 직접 받은 결과만 넘긴다. 웹훅 payload는 사용하지 않는다.
        async with self.tx() as c:
            r = await c.fetchrow(
                "SELECT * FROM rp_orders WHERE guild=$1 AND oid=$2 FOR UPDATE", self.guild, oid
            )
            if (
                not r
                or mode not in ("live", "test")
                or r["channel"] != mode
                or not isinstance(payment, dict)
            ):
                raise Notice("결제 주문을 확인해 주세요.")
            status = payment.get("status")
            key = payment.get("paymentKey")
            remaining = payment.get("balanceAmount")
            if (
                not isinstance(key, str)
                or not key
                or payment.get("orderId") != oid
                or payment.get("currency") != "KRW"
                or type(payment.get("totalAmount")) is not int
                or payment.get("totalAmount") != r["won"]
                or type(remaining) is not int
                or (r["payment_ref"] and r["payment_ref"] != reference(key))
                or not (
                    (status == "DONE" and remaining == r["won"])
                    or (status == "CANCELED" and remaining == 0)
                    or (status == "PARTIAL_CANCELED" and 0 < remaining < r["won"])
                )
            ):
                raise Notice("결제사 승인 금액과 상태가 주문과 일치하지 않아요.")
            if r["status"] != "pending" and remaining >= r["credited"]:
                return r["credited"]  # 중복 응답과 취소 전의 오래된 응답은 무시한다.
            delta = remaining - r["credited"]
            if mode == "live" and delta:
                await self.lock(c, r["uid"])
                await self.entry(
                    c,
                    r["uid"],
                    f"{oid}:{remaining}",
                    "토스결제" if delta > 0 else "결제취소",
                    delta * UNIT,
                    memo=r["memo"],
                )
            await c.execute(
                """UPDATE rp_orders SET credited=$2,payment_ref=$3,status=$4,
                updated=now() WHERE oid=$1""",
                oid,
                remaining,
                reference(key),
                "paid" if remaining == r["won"] else "refunded" if remaining == 0 else "partial",
            )
            return remaining

    async def reserve(self, uid, msg, amount, model, fx):
        async with self.tx() as c:
            b, h = await self.lock(c, uid)
            if b - h < amount:
                raise Notice(
                    f"이번 응답에 최대 {cash(amount)}가 필요해요. /캐시 로 잔액을 확인해 주세요."
                )
            ok = await c.fetchval(
                """INSERT INTO rp_turns(guild,uid,message,reserved,model,fx)
                VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT DO NOTHING RETURNING message""",
                self.guild,
                uid,
                msg,
                amount,
                model,
                fx,
            )
            if not ok:
                raise Notice("이미 접수한 지문이에요.")
            await c.execute(
                "UPDATE rp_wallet SET held=held+$3 WHERE guild=$1 AND uid=$2",
                self.guild,
                uid,
                amount,
            )

    async def release(self, uid, msg):
        async with self.tx() as c:
            await self.lock(c, uid)
            n = await c.fetchval(
                """UPDATE rp_turns SET status='released' WHERE guild=$1 AND uid=$2
                AND message=$3 AND status='held' RETURNING reserved""",
                self.guild,
                uid,
                msg,
            )
            if n:
                await c.execute(
                    "UPDATE rp_wallet SET held=held-$3 WHERE guild=$1 AND uid=$2",
                    self.guild,
                    uid,
                    n,
                )

    async def finish(self, uid, msg, usage, deliver, kind="역극"):
        async with self.tx() as c:
            b, h = await self.lock(c, uid)
            r = await c.fetchrow(
                """SELECT * FROM rp_turns WHERE guild=$1 AND uid=$2 AND
                                   message=$3 AND status='held' FOR UPDATE""",
                self.guild,
                uid,
                msg,
            )
            if not r or b < h:
                raise Notice("예약이 만료됐거나 잔액이 바뀌어 차감하지 않았어요.")
            cost = calculate(r["model"], usage, r["fx"])
            if cost.debit > r["reserved"]:
                raise Notice("예약액을 넘어 응답을 취소했어요. 차감하지 않았어요.")
            await self.entry(
                c,
                uid,
                f"play:{msg}",
                kind,
                -cost.debit,
                cost.base,
                cost.support,
                model=r["model"],
                fx=r["fx"],
                usage=usage,
            )
            await c.execute(
                "UPDATE rp_wallet SET held=held-$3 WHERE guild=$1 AND uid=$2",
                self.guild,
                uid,
                r["reserved"],
            )
            await c.execute(
                "UPDATE rp_turns SET status='done' WHERE guild=$1 AND message=$2", self.guild, msg
            )
            # 보내지 못하면 트랜잭션이 롤백된다. 외부 GPT 요청 중에는 잠금을 잡지 않는다.
            async with asyncio.timeout(12):
                await deliver()
            return cost

    async def free_cost(self, kind, model, usage, fx):
        # 캐검/질문/이벤트 운영 원가만 기록한다. 이용자의 지갑을 변경하지 않는다.
        try:
            expense = calculate(model, usage, fx).base
        except Notice:
            expense = 0
        async with self.tx() as c:
            await self.entry(c, 0, secrets.token_hex(20), kind, 0, expense, model=model, fx=fx)

    async def totals(self):
        return await self.pool.fetchrow(
            """SELECT
             coalesce(sum(support),0)::bigint AS support,
             coalesce(sum(api_cost) FILTER(WHERE kind='역극'),0)::bigint AS npc,
             coalesce(sum(api_cost) FILTER(WHERE kind IN ('검사','질문')),0)::bigint AS paid_help,
             coalesce(sum(api_cost) FILTER(WHERE kind='review'),0)::bigint AS review,
             coalesce(sum(api_cost) FILTER(WHERE kind='qa'),0)::bigint AS qa,
             coalesce(sum(api_cost) FILTER(WHERE kind='event'),0)::bigint AS event,
             coalesce(sum(api_cost) FILTER(WHERE kind IN ('ticket','server','meeting','summary','npc','reader')),0)::bigint AS operations,
             count(*) FILTER(WHERE kind IN ('qa','review','event','ticket','server','meeting','summary','npc','reader') AND api_cost=0) AS unknown
             FROM academy_private.rp_ledger WHERE guild=$1""",
            self.guild,
        )
