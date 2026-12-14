"""선택 기능. Toss Payments v2 결제창 + 서버 승인 + 주문 조회 기반 취소 동기화."""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import logging
import re
import secrets

import asyncpg
from aiohttp import ClientError, ClientTimeout, encode_basic_auth, web

from ai import Notice

log = logging.getLogger("academy")
API = "https://api.tosspayments.com/v1/payments"


def page(title, body, script="", status=200):
    nonce = secrets.token_urlsafe(20)
    markup = (
        """<!doctype html><html lang="ko"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1"><title>아카데미 캐시 충전</title>
    <style>body{margin:0;padding:8vh 18px;background:#eff5f8;color:#182c3f;font:16px/1.65 system-ui,sans-serif;word-break:keep-all}
    main{max-width:420px;margin:auto;padding:32px;border-radius:20px;background:white;box-shadow:0 14px 46px #1232}
    b{color:#007b66;font-size:14px} h1{font-size:27px;line-height:1.4}small{color:#566877}
    button{cursor:pointer;background:#006957;border:0;color:white;font-weight:bold;padding:16px;border-radius:10px;width:100%;font-size:16px;margin-top:10px}
    button:disabled{opacity:.45}button+button{background:#28415f}</style></head>
    <body><main><b>디스코드　/　아카데미 GPT</b><h1>"""
        + html.escape(title)
        + "</h1>"
        + body
        + "</main>"
    )
    if script:
        markup += (
            '<script src="https://js.tosspayments.com/v2/standard"></script><script nonce="'
            + nonce
            + '">'
            + script
            + "</script>"
        )
    return web.Response(
        text=markup + "</body></html>",
        content_type="text/html",
        status=status,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Frame-Options": "DENY",
            "Content-Security-Policy": f"script-src 'nonce-{nonce}' https://js.tosspayments.com; object-src 'none'; base-uri 'none'; frame-ancestors 'none'",
        },
    )


class Checkout:
    def __init__(self, db, http, opts):
        self.db, self.http, self.opts = db, http, opts
        self.hook_id = hmac.new(
            opts.secret.encode(), b"academy-hook-v1", hashlib.sha256
        ).hexdigest()

    @property
    def hook_url(self):
        return self.opts.base_url + "/pay/events/" + self.hook_id

    def mount(self, app):
        app.router.add_get("/pay/order/{oid}", self.checkout)
        app.router.add_get("/pay/success", self.success, allow_head=False)
        app.router.add_get("/pay/fail", self.fail)
        app.router.add_post("/pay/events/{key}", self.event)

    async def checkout(self, request):
        r = await self.db.get_order(request.match_info["oid"])
        if not r or r["channel"] != self.opts.mode or not r["fresh"] or r["status"] != "pending":
            return page(
                "열 수 없는 주문",
                "이미 처리했거나 만료된 주문입니다. 디스코드에서 /캐시 를 확인하세요.",
                status=404,
            )
        param = {
            "orderId": r["oid"],
            "amount": {"currency": "KRW", "value": r["won"]},
            "orderName": f"아카데미 GPT {r['won']:,} 캐시 충전",
            "successUrl": self.opts.base_url + "/pay/success",
            "failUrl": self.opts.base_url + "/pay/fail",
        }
        script = (
            """const base = """
            + json.dumps(param)
            + """;
        const start=async method=>{
          const buttons=document.querySelectorAll('button');
          buttons.forEach(b=>b.disabled=true);
          try{
            const sdk=TossPayments("""
            + json.dumps(self.opts.client_key)
            + """);
            const payment=sdk.payment({customerKey:"""
            + json.dumps(r["customer"])
            + """});
            await payment.requestPayment({...base,method});
          }catch(e){
            document.querySelector('output').textContent='결제가 중단됐습니다. 결제 내역을 확인한 뒤 다시 시도하세요.';
          }finally{buttons.forEach(b=>b.disabled=false);}
        };
        document.getElementById('transfer').onclick=()=>start('TRANSFER');
        document.getElementById('card').onclick=()=>start('CARD');"""
        )
        demo = self.opts.mode == "test"
        title = ("테스트 · " if demo else "") + f"{r['won']:,}원 결제"
        body = f"""<p>주문번호 {html.escape(r["memo"])}<br>신청 계정 끝 네 자리 ···{
            str(r["uid"])[-4:]
        }</p>
        <p>{
            "테스트 결제입니다. 실제 결제와 캐시 지급은 없습니다."
            if demo
            else "주문을 만든 디스코드 계정에 "
            + format(r["won"], ",")
            + " 캐시가 적립됩니다. 본인 주문인지 확인하세요."
        }</p>
        <button id="transfer">계좌이체</button><button id="card">카드 결제</button>
        <p><output></output></p><small>GPT 기능 이용 전용 · 결제 내역 및 환불 문의는 디스코드 서버 운영진에게 주문번호로 요청하세요.</small>"""
        return page(title, body, script)

    async def api(self, method, path, **options):
        try:
            headers = options.pop("headers", {})
            headers["Authorization"] = encode_basic_auth(self.opts.secret, "")
            async with self.http.request(
                method,
                API + path,
                headers=headers,
                allow_redirects=False,
                timeout=ClientTimeout(total=35),
                **options,
            ) as r:
                if r.status != 200:
                    log.warning("토스 결제사 응답 HTTP %d", r.status)
                    raise Notice("결제사에 주문을 조회하지 못했어요.")
                return await r.json()
        except (TimeoutError, ValueError, ClientError):
            raise Notice("결제 연결을 확인해 주세요.") from None

    async def sync(self, r):
        if not r or r["channel"] != self.opts.mode:
            raise Notice("해당 모드의 주문을 찾지 못했어요.")
        payment = await self.api("GET", "/orders/" + r["oid"])
        return await self.db.apply_toss(r["oid"], self.opts.mode, payment)

    async def confirm(self, params):
        oid = params.get("orderId", "")
        key = params.get("paymentKey", "")
        r = await self.db.get_order(oid)
        if (
            not r
            or r["channel"] != self.opts.mode
            or params.get("amount") != str(r["won"])
            or not re.fullmatch(r"[A-Za-z0-9_=.-]{5,200}", key)
        ):
            raise Notice("주문 정보를 확인해 주세요.")
        if r["status"] == "pending" and r["fresh"]:
            try:
                result = await self.api(
                    "POST",
                    "/confirm",
                    json={"orderId": oid, "amount": r["won"], "paymentKey": key},
                    headers={"Idempotency-Key": oid},
                )
            except Notice:
                # 승인 직후 네트워크 장애 또는 같은 브라우저 요청 재시도
                return await self.sync(r)
            if result.get("paymentKey") != key:
                raise Notice("승인 정보를 확인해 주세요.")
            return await self.db.apply_toss(oid, self.opts.mode, result)
        return await self.sync(r)

    async def success(self, request):
        try:
            won = await self.confirm(request.query)
        except (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            OSError,
            TimeoutError,
            Notice,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
        ) as exc:
            log.warning("결제 확인 대기 (%s)", type(exc).__name__)
            return page(
                "승인 내역 확인 필요",
                "다시 결제하지 마세요. 디스코드 /캐시 에서 내역을 확인하고 운영진에게 주문번호를 보내 주세요.",
                status=409,
            )
        if self.opts.mode == "test":
            return page("테스트 승인 확인", "실제 캐시는 지급하지 않았습니다.")
        if not won:
            return page("취소된 주문", "디스코드의 /캐시 로 확인해 주세요.")
        return page(
            f"{won:,} 캐시 반영", "결제한 디스코드 계정에서 /캐시 명령으로 내역을 확인하세요."
        )

    async def fail(self, request):
        return page("결제가 중단됐어요", "결제 내역을 확인하고 디스코드에서 다시 진행해 주세요.")

    async def event(self, request):
        if not hmac.compare_digest(request.match_info["key"].encode(), self.hook_id.encode()):
            raise web.HTTPNotFound()
        try:
            data = await request.json()
            if data.get("eventType") != "PAYMENT_STATUS_CHANGED":
                return web.Response(status=200)
            value = data.get("data", {})
            oid = value.get("orderId", "")
            if not isinstance(oid, str) or not re.fullmatch(r"npc_[0-9a-f]{36}", oid):
                return web.Response(status=200)
            if value.get("status") not in ("DONE", "CANCELED", "PARTIAL_CANCELED"):
                return web.Response(status=200)
            order = await self.db.get_order(oid)
            if order and order["channel"] == self.opts.mode:
                # 웹훅의 금액 또는 상태를 입금 증거로 사용하지 않는다.
                await self.sync(order)
        except (ValueError, AttributeError, TypeError):
            return web.Response(status=400)
        except (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            OSError,
            TimeoutError,
            Notice,
        ) as exc:
            log.warning("결제 이벤트 재시도 요청 (%s)", type(exc).__name__)
            return web.Response(status=503)
        return web.Response(status=200)
