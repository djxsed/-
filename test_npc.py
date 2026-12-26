"""외부 잔액과 무관한 테스트. TEST_PG_DSN 지정 시 별도의 테스트 DB에서 통합 검증."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, TestCase, skipUnless
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import discord
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from ai import AI, Notice, numeric_issues
from bot import AcademyBot, make_web
from roleplay.checkout import Checkout
from roleplay.commands import Roleplay
from roleplay.play import Engine, Scene, actors
from roleplay.rates import PRICES, UNIT, calculate, cash, rate_text, upper
from roleplay.settings import Options
from roleplay.storage import Store
from rules import Rules
from service import Config, Service

SOL = "gpt-6.2-sol"
CFG = Config("fake-token", "fake-key", 77, 11, 12, 13)
OPTS = Options("dummy", {18: "학교"}, bank="가상 은행 안내")
USAGE = {"input_tokens": 800, "output_tokens": 300, "input_tokens_details": {"cached_tokens": 0}}
ONE = {"npc_1": {"say": ["왔어?"], "act": ["손을 든다."]}, "note": "학교 앞에서 재회했다."}


def result(data=ONE):
    return {
        "status": "completed",
        "output": [
            {"type": "message", "content": [{"type": "output_text", "text": json.dumps(data)}]}
        ],
        "usage": USAGE,
    }


def make_scene():
    ch = Mock(spec=discord.Thread)
    ch.id, ch.parent_id = 19, 18
    ch.parent = Mock(spec=discord.ForumChannel)
    ch.send = AsyncMock()
    return Scene(ch, 777, 100, SOL, "학교", actors("하린", 1, 1), "하교 중")


def event(s, mid, user=777, body="첫 인사"):
    return NS(
        id=mid,
        author=NS(id=user, bot=False),
        channel=s.channel,
        webhook_id=None,
        type=discord.MessageType.default,
        content=body,
    )


def interaction(s):
    return NS(
        id=100,
        user=NS(id=777),
        guild_id=77,
        channel_id=19,
        channel=s.channel,
        guild=NS(owner_id=11, get_channel=Mock(return_value=None)),
        permissions=NS(manage_threads=False),
        response=NS(
            defer=AsyncMock(),
            send_message=AsyncMock(),
            edit_message=AsyncMock(),
            is_done=Mock(return_value=False),
        ),
        edit_original_response=AsyncMock(),
        followup=NS(send=AsyncMock()),
    )


async def start_with(rp, i, model, names, setting, length="중"):
    await rp.start(i, names, setting)
    view = i.response.send_message.await_args.kwargs["view"]
    await view.choose(i, "model", model)
    await view.choose(i, "length", length)
    await view.choose(i, "confirm", (model, length))


class Values(TestCase):
    def test_rate_all_classes(self):
        self.assertEqual(calculate(SOL, USAGE, 1500).debit, 7590000)
        self.assertEqual(calculate(SOL, USAGE, 1500).support, 690000)
        for read, write, long, expected in [
            (0, 0, 0, 2200000),
            (1000000, 0, 0, 110000),
            (0, 1000000, 0, 2750000),
            (0, 1000000, 1000000, 5500000),
        ]:
            usage = {
                "input_tokens": 1_000_000,
                "output_tokens": 1_000_000,
                "input_tokens_details": {
                    "cached_tokens": read,
                    "cache_write_tokens": write,
                    "cache_write_tokens_details": {
                        "ttl_12h_tokens": long,
                        "ttl_30m_tokens": write - long,
                    },
                },
            }
            self.assertEqual(calculate(SOL, usage, 1000).debit, (expected + 11000000) * 1000)
        self.assertIn("출력 $11", rate_text(SOL))
        self.assertIn("읽기 $0.11", rate_text(SOL))
        self.assertEqual(cash(7590000), "7.59 캐시")
        for model in PRICES:
            self.assertGreater(upper(model, 800, 300, 1500), calculate(model, USAGE, 1500).debit)

    def test_reject_bad_usage(self):
        for v in (
            {},
            dict(USAGE, input_tokens=-1),
            dict(USAGE, output_tokens=True),
            dict(USAGE, input_tokens_details={"cached_tokens": 801}),
            dict(USAGE, input_tokens_details={"cache_write_tokens": 800, "cached_tokens": 1}),
        ):
            with self.assertRaises(Notice):
                calculate(SOL, v, 1500)

    def test_match_updated_review(self):
        data = {"stats": {x: 3 for x in ("체력", "지능", "이동속도", "힘", "냉철")}, "skills": []}
        self.assertFalse(numeric_issues("하위", data))
        data["stats"]["힘"] = 6
        self.assertTrue(numeric_issues("하위", data))
        self.assertFalse(numeric_issues("중위", data))

    def test_settings_off_bank_test(self):
        self.assertFalse(Options.load(CFG, {}).dsn)
        env = {
            "NPC_FORUM_IDS": "111111111111111111:학교,222222222222222222:도시,333333333333333333:AML",
            "DATABASE_URL": "postgresql://fake:fake@example.org/db?sslmode=require&channel_binding=require",
        }
        opt = Options.load(CFG, env)
        self.assertEqual(list(opt.forums.values()), ["학교", "도시", "AML"])
        self.assertNotIn("channel_binding", opt.dsn)
        self.assertNotIn("fake", repr(opt))
        with self.assertRaises(ValueError):
            Options.load(
                CFG,
                dict(
                    env,
                    TOSS_MODE="live",
                    TOSS_CLIENT_KEY="test_ck_FAKE",
                    TOSS_SECRET_KEY="test_sk_FAKE",
                    NPC_PUBLIC_URL="https://example.org",
                ),
            )

    def test_stage_example(self):
        s = make_scene()
        s.cast = actors("하린/2/1, 경비원/0/2", 1, 1)
        text, _note = s.render(
            result(
                {
                    "npc_1": {"say": ["일찍 왔네.", "잠깐 기다려."], "act": ["시계를 본다."]},
                    "npc_2": {"say": [], "act": ["다가온다.", "고개를 숙인다."]},
                    "note": "정문",
                }
            )
        )
        self.assertEqual(
            text,
            '### **[하린]**\n\u3000"일찍 왔네."\n\u3000"잠깐 기다려."\n\n-# \u3000시계를 본다.\n\n### **[경비원]**\n-# \u3000다가온다.\n-# \u3000고개를 숙인다.',
        )
        self.assertEqual(len(actors("A,B,C,D,E,F", 2, 2)), 6)
        self.assertEqual(actors("경비원/6/1", 1, 1)[0].say, 6)
        for n in ("경비원/0/0", "경비원/25/1", "A,A", "@everyone", "A,B,C,D,E,F,G", "a/6/6,b/6/7"):
            with self.assertRaises(Notice):
                actors(n, 1, 1)

    def test_memory_bounded_100_turns(self):
        s = make_scene()
        for n in range(100):
            output, note = s.render(result(dict(ONE, note="메모" + str(n) + "문" * 500)))
            s.remember("입력" + str(n) + "예" * 700, output, note, calculate(SOL, USAGE, 1500))
        self.assertEqual(len(s.recent), 3)
        self.assertLessEqual(len(s.note), 450)
        body = s.payload("지금")["input"][1]["content"]
        self.assertIn("입력99", body)
        self.assertNotIn("입력96", body)
        self.assertIn("메모99", body)
        self.assertLess(len(body), 6000)


class Flow(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = AsyncMock()
        self.db.balance.return_value = 800 * UNIT
        self.ai = AI(None, "dummy", "gpt-6-luna", Rules("비공개 심사 기준", "공개"))
        self.rp = Roleplay(Service(CFG, self.ai), OPTS, self.db)
        self.engine = self.rp.engine
        self.s = make_scene()
        self.engine.scenes[19] = self.s
        self.i = interaction(self.s)

    async def asyncTearDown(self):
        await self.engine.close()

    async def test_after_command_any_member_triggers(self):
        s = self.s
        await self.engine.message(event(s, 90, body="과거"))
        await self.engine.message(event(s, 101, body="// 제외글"))
        await self.engine.message(event(s, 102, user=990, body="친구 지문"))
        self.assertIsNotNone(s.task)
        self.engine.turn = AsyncMock()
        await self.engine.message(event(s, 103))
        await self.engine.message(event(s, 103))
        await s.task
        self.engine.turn.assert_awaited_once()
        self.assertEqual(self.engine.turn.await_args.args[1], 103)
        self.assertEqual(
            self.engine.turn.await_args.args[2],
            [{"화자": "참여자1", "지문": "친구 지문"}, {"화자": "참여자2", "지문": "첫 인사"}],
        )
        s.channel.history.assert_not_called()
        self.assertNotIn("비공개 심사 기준", str(s.payload("다음")))

    async def test_crowded_queue_keeps_payer_messages(self):
        for mid in range(101, 131):
            await self.engine.message(event(self.s, mid, user=4, body="복도"))
        await self.engine.message(event(self.s, 132, body="A" * 3000))
        await self.engine.message(event(self.s, 133, body="B" * 3000))
        self.engine.turn = AsyncMock()
        with patch("roleplay.play.asyncio.sleep", new=AsyncMock()):
            await self.s.task
        self.assertEqual(2, self.engine.turn.await_count)
        self.assertEqual("A" * 3000, self.engine.turn.await_args_list[0].args[2][-1]["지문"])
        self.assertEqual("B" * 3000, self.engine.turn.await_args_list[1].args[2][-1]["지문"])

    async def test_model_allow_list(self):
        rp = Roleplay(self.rp.service, replace(OPTS, models=(SOL,)), self.db)
        self.assertEqual(tuple(rp.clients), (SOL,))

    async def test_unchanged_rejected_form_not_cached(self):
        self.ai.rules = Rules("", "공개")
        self.ai._request = AsyncMock(
            return_value=result(
                {"passed": False, "issues": [{"field": "이름", "reason": "없음", "change": "작성"}]}
            )
        )
        await self.ai.review(12, "하위", "종족: 요괴")
        await self.ai.review(12, "하위", "종족: 요괴")
        self.assertEqual(self.ai._request.await_count, 2)
        self.db.free_cost.assert_not_awaited()

    async def test_private_and_stop(self):
        self.s.group = False
        await self.engine.message(event(self.s, 101, user=99))
        self.assertFalse(self.s.queue)
        self.engine.turn = AsyncMock()
        await self.engine.message(event(self.s, 102))
        await self.rp.end(self.i)
        await self.engine.message(event(self.s, 103))
        self.engine.turn.assert_not_awaited()
        self.assertFalse(self.s.active)
        self.assertFalse(self.engine.scenes)

    async def test_start_options_and_duplicate(self):
        self.engine.scenes.clear()
        await start_with(self.rp, self.i, SOL, "하린/1/2, 보라/1/1", "정문 앞", "상")
        with self.assertRaises(Notice):
            await self.rp.start(self.i, "하린", "정문 앞")
        s = self.engine.scenes[19]
        self.assertEqual(s.start, self.i.id)
        self.assertEqual(s.length, "상")
        await self.rp.memory(self.i, "열쇠를 보관하고 있다.")
        self.assertIn("열쇠", str(s.payload("계속")))
        self.i.user.id = 333
        with self.assertRaises(Notice):
            await self.rp.end(self.i)
        with self.assertRaises(Notice):
            await self.rp.memory(self.i, "삭제")

    async def test_only_inside_forum(self):
        self.i.channel.parent_id = 23
        with self.assertRaises(Notice):
            await self.rp.start(self.i, "하린", "공원")

    async def test_unauthorized_staff(self):
        self.i.channel_id = 12
        with self.assertRaises(Notice):
            await self.rp.approve(self.i, "N222", 5000)
        self.db.bank_approve.assert_not_awaited()
        self.i.user.id = 11
        self.i.channel_id = 19
        with self.assertRaises(Notice):
            await self.rp.approve(self.i, "N222", 5000)

    async def test_register_schema(self):
        async with AcademyBot(self.rp.service, self.rp) as client:
            commands = {
                x.name: x.to_dict(client.tree)
                for x in client.tree.get_commands(guild=client.server)
            }
            self.assertTrue(
                {"검사", "질문", "충전", "캐시", "역극", "기억", "종료", "운영비"}
                <= commands.keys()
            )
            self.assertEqual(
                [o["name"] for o in commands["역극"]["options"]],
                ["이름", "설정", "대사줄", "행동줄", "주변지문", "응답간격", "집계기준", "지문사진", "지문양식", "들여쓰기"],
            )
            self.assertNotIn("결제동기화", commands)

    async def test_empty_wallet_gate(self):
        self.db.balance.return_value = 0
        self.engine.estimate = AsyncMock(return_value=800)
        self.ai._request = AsyncMock()
        with self.assertRaises(Notice):
            await self.engine.turn(self.s, 500, "문장")
        self.ai._request.assert_not_awaited()

    async def test_counter_and_http(self):
        async def count(request):
            data = await request.json()
            self.assertNotIn("max_output_tokens", data)
            self.assertEqual(data["model"], SOL)
            return web.json_response({"input_tokens": 856})

        app = web.Application()
        app.router.add_post("/v1/responses/input_tokens", count)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            self.ai.session = session
            with patch("roleplay.play.URL", str(server.make_url("/v1/responses"))):
                self.assertEqual(await self.engine.estimate(self.s.payload("안녕")), 856)


@skipUnless(os.getenv("TEST_PG_DSN"), "별도 PostgreSQL 테스트 DB 필요")
class Postgres(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.guild = secrets.randbits(58)
        self.dsn = os.environ["TEST_PG_DSN"]
        self.db = await Store.open(self.guild, self.dsn)
        self.s = make_scene()
        self.uid = self.s.owner
        self.ai = AI(None, "mock", SOL, Rules("", ""))
        self.ai._request = AsyncMock(return_value=result())
        self.engine = Engine(self.db, self.ai, OPTS)
        self.engine.estimate = AsyncMock(return_value=800)

    async def asyncTearDown(self):
        await self.engine.close()
        await self.db.pool.close()

    async def fund(self, won=5000):
        r, _ = await self.db.order(self.uid, won, "bank")
        await self.db.bank_approve(r["memo"], won, 88)
        return r

    async def test_bank_concurrency_wrong_amount_persistent(self):
        r, new = await self.db.order(self.uid, 5000, "bank")
        self.assertTrue(new)
        self.assertFalse((await self.db.order(self.uid, 5000, "bank"))[1])
        with self.assertRaises(Notice):
            await self.db.bank_approve(r["memo"], 6000, 88)
        out = await asyncio.gather(
            *(self.db.bank_approve(r["memo"], 5000, x) for x in range(6)), return_exceptions=True
        )
        self.assertEqual(out.count(self.uid), 1)
        self.assertEqual(sum(isinstance(x, Notice) for x in out), 5)
        await self.db.pool.close()
        self.db = await Store.open(self.guild, self.dsn)
        self.assertEqual(await self.db.balance(self.uid), 5000 * UNIT)
        self.assertEqual(await self.db.balance(999), 0)
        await self.db.bank_reverse(r["memo"], 88)
        self.assertEqual(await self.db.balance(self.uid), 0)
        with self.assertRaises(Notice):
            await self.db.bank_reverse(r["memo"], 88)

    async def test_parallel_reserve(self):
        await self.fund(1000)
        rows = await asyncio.gather(
            *(self.db.reserve(self.uid, x, 600 * UNIT, SOL, 1500) for x in (70, 71)),
            return_exceptions=True,
        )
        self.assertEqual(rows.count(None), 1)
        self.assertEqual(await self.db.balance(self.uid), 400 * UNIT)
        for x in (70, 71):
            await self.db.release(self.uid, x)
        self.assertEqual(await self.db.balance(self.uid), 1000 * UNIT)

    async def test_delivery_and_free_services(self):
        await self.fund()
        await self.engine.turn(self.s, 1234, "안녕")
        self.assertIn("왔어", self.s.channel.send.await_args.args[0])
        await self.db.free_cost("review", SOL, USAGE, 1500)
        await self.db.free_cost("qa", SOL, USAGE, 1500)
        t = await self.db.totals()
        self.assertEqual((t["support"], t["review"], t["qa"]), (690000, 6900000, 6900000))
        with self.assertRaises(Notice):
            await self.engine.turn(self.s, 1234, "중복")
        self.ai._request.assert_awaited_once()
        b, h, ledger, _ = await self.db.history(self.uid)
        self.assertEqual((b, h, len(ledger)), (5000 * UNIT - 7590000, 0, 2))
        self.assertNotIn("왔어", str(ledger))

    async def test_send_fails_no_debit(self):
        await self.fund()
        self.s.channel.send.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            await self.engine.turn(self.s, 1235, "안녕")
        self.assertEqual(await self.db.balance(self.uid), 5000 * UNIT)

    async def test_invalid_output_and_missing_usage(self):
        await self.fund()
        self.ai._request.return_value = result({"npc_1": {"say": [], "act": []}})
        with self.assertRaises(ValueError):
            await self.engine.turn(self.s, 125, "안녕")
        self.ai._request.return_value = {**result(), "usage": {}}
        with self.assertRaises(Notice):
            await self.engine.turn(self.s, 126, "안녕")
        self.assertEqual(await self.db.balance(self.uid), 5000 * UNIT)
        self.s.channel.send.assert_not_awaited()

    async def test_stop_inflight(self):
        await self.fund()
        started = asyncio.Event()

        async def slow(payload):
            started.set()
            await asyncio.sleep(20)

        self.ai._request = slow
        self.s.task = asyncio.create_task(self.engine.turn(self.s, 1236, "정지"))
        await asyncio.wait_for(started.wait(), 3)
        self.assertLess(await self.db.balance(self.uid), 5000 * UNIT)
        await self.engine.end(self.s)
        self.assertEqual(await self.db.balance(self.uid), 5000 * UNIT)
        self.s.channel.send.assert_not_awaited()

    async def test_no_credit_no_openai(self):
        with self.assertRaises(Notice):
            await self.engine.turn(self.s, 55, "미충전")
        self.ai._request.assert_not_awaited()

    async def test_abandoned_hold_recovery(self):
        await self.fund()
        await self.db.reserve(self.uid, 49, 500 * UNIT, SOL, 1500)
        await self.db.pool.execute(
            "UPDATE academy_private.rp_turns SET created=now()-interval '6 minutes' WHERE guild=$1 AND message=49",
            self.guild,
        )
        self.assertEqual(await self.db.balance(self.uid), 5000 * UNIT)

    async def test_toss_refund_out_of_order_and_test_isolation(self):
        for mode in ("test", "live"):
            r, _ = await self.db.order(self.uid, 10000, mode)
            p = {
                "orderId": r["oid"],
                "currency": "KRW",
                "totalAmount": 10000,
                "balanceAmount": 10000,
                "status": "DONE",
                "paymentKey": "fake-example-" + mode,
            }

            async def apply(r=r, mode=mode, p=p, **kw):
                return await self.db.apply_toss(r["oid"], mode, {**p, **kw})

            for kw in (
                {"totalAmount": 111},
                {"currency": "USD"},
                {"status": "READY"},
                {"orderId": "another"},
            ):
                with self.assertRaises(Notice):
                    await apply(**kw)
            await asyncio.gather(apply(), apply(), apply())
            self.assertEqual(
                await self.db.balance(self.uid), (10000 if mode == "live" else 0) * UNIT
            )
            await apply(status="PARTIAL_CANCELED", balanceAmount=4100)
            await apply()
            self.assertEqual(
                await self.db.balance(self.uid), (4100 if mode == "live" else 0) * UNIT
            )
            await apply(status="CANCELED", balanceAmount=0)
            await apply()
            self.assertEqual(await self.db.balance(self.uid), 0)

    async def test_checkout_http_confirmation_and_untrusted_webhook(self):
        opt = replace(
            OPTS,
            mode="live",
            base_url="https://fake.invalid",
            client_key="client",
            secret="fake-password",
        )
        r, _ = await self.db.order(self.uid, 3000, "live")
        p = {
            "orderId": r["oid"],
            "currency": "KRW",
            "totalAmount": 3000,
            "balanceAmount": 3000,
            "status": "DONE",
            "paymentKey": "mock_example",
        }
        calls = []

        async def confirm(req):
            calls.append(req.method)
            self.assertEqual(req.headers["Idempotency-Key"], r["oid"])
            self.assertEqual((await req.json())["amount"], 3000)
            return web.json_response(p)

        async def lookup(req):
            calls.append(req.method)
            return web.json_response(p)

        fake = web.Application()
        fake.router.add_post("/confirm", confirm)
        fake.router.add_get("/orders/{oid}", lookup)
        async with TestServer(fake) as pg, aiohttp.ClientSession() as http:
            pay = Checkout(self.db, http, opt)
            app = make_web(NS(rp=NS(pay=pay)))
            with patch("roleplay.checkout.API", str(pg.make_url("/")).rstrip("/")):
                async with TestClient(TestServer(app)) as client:
                    page = await (await client.get("/pay/order/" + r["oid"])).text()
                    self.assertIn("계좌이체", page)
                    self.assertNotIn("fake-password", page)
                    query = {"orderId": r["oid"], "paymentKey": "mock_example", "amount": "3000"}
                    self.assertEqual(
                        (await client.get("/pay/success", params=dict(query, amount="1"))).status,
                        409,
                    )
                    self.assertEqual(calls, [])
                    for _ in range(2):
                        self.assertEqual(
                            (await client.get("/pay/success", params=query)).status, 200
                        )
                    self.assertEqual(calls.count("POST"), 1)
                    hook = {
                        "eventType": "PAYMENT_STATUS_CHANGED",
                        "data": dict(p, status="CANCELED", balanceAmount=0),
                    }
                    self.assertEqual(
                        (await client.post("/pay/events/wrong", json=hook)).status, 404
                    )
                    self.assertEqual(
                        (await client.post("/pay/events/" + pay.hook_id, json=hook)).status, 200
                    )
                    self.assertEqual(await self.db.balance(self.uid), 3000 * UNIT)
                    p.update(status="CANCELED", balanceAmount=0)
                    self.assertEqual(
                        (await client.post("/pay/events/" + pay.hook_id, json=hook)).status, 200
                    )
                    self.assertEqual(await self.db.balance(self.uid), 0)

    async def test_commands_to_ledger_to_scene_full(self):
        rp = Roleplay(Service(CFG, self.ai), OPTS, self.db)
        i = interaction(self.s)
        i.guild_id = CFG.guild
        await rp.order(i, 5000, "직접입금")
        self.assertTrue(i.response.defer.await_args.kwargs["ephemeral"])
        self.assertIn(OPTS.bank, i.edit_original_response.await_args.kwargs["content"])
        b, h, _, pending = await self.db.history(self.uid)
        self.assertEqual((b, h), (0, 0))
        memo = pending[0]["memo"]
        staff = interaction(self.s)
        staff.channel_id = CFG.staff
        staff.user.id = staff.guild.owner_id
        await rp.approve(staff, memo, 5000)
        await rp.wallet(i)
        self.assertTrue(i.response.defer.await_args.kwargs["ephemeral"])
        self.assertIn("5,000 캐시", i.edit_original_response.await_args.kwargs["content"])
        await start_with(rp, i, SOL, "하린", "학교 앞으로 간다")
        active = rp.engine.scenes[i.channel.id]
        rp.engine.estimate = AsyncMock(return_value=800)
        await rp.engine.message(event(active, i.id - 1, body="이전 내용"))
        await rp.engine.message(event(active, i.id + 1, user=555, body="시작하자"))
        with patch("roleplay.play.asyncio.sleep", new=AsyncMock()):
            await active.task
        payload = self.ai._request.await_args.args[0]
        self.assertNotIn("이전 내용", str(payload))
        self.assertIn("시작하자", str(payload))
        await rp.memory(i)
        self.assertIn("재회했다", i.response.send_message.await_args.args[0])
        self.assertFalse(i.response.send_message.await_args.kwargs["ephemeral"])
        self.assertNotIn("7.59", i.response.send_message.await_args.args[0])
        await rp.end(i)
        self.assertFalse(i.response.defer.await_args.kwargs["ephemeral"])
        self.assertTrue(i.followup.send.await_args.kwargs["ephemeral"])
        self.assertNotIn("7.59", i.edit_original_response.await_args.kwargs["content"])
        self.assertEqual(await self.db.balance(555), 0)
        self.assertFalse(rp.engine.scenes)
        self.assertEqual(await self.db.balance(self.uid), 5000 * UNIT - 7590000)
        self.assertFalse(active.recent or active.note)
