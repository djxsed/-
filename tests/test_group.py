"""단체 역극과 무료 연결 진단. 외부 서버 대신 로컬 HTTP와 가짜 디스코드 이벤트를 사용한다."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, patch

import aiohttp
import discord
from aiohttp import web
from aiohttp.test_utils import TestServer
from test_dual import CONFIG, ONE, OPTS, button, chat, menu, rp_for
from test_npc import SOL, UNIT, event, interaction, make_scene, result

from ai import AI, Notice
from bot import AcademyBot
from roleplay.billing import WalletNotice
from roleplay.providers import FREE_MODEL, FREE_MODELS, normalize
from roleplay.storage import Store


def proxy(s, mid, name="수아", avatar="a", body="어디로 가?"):
    m = event(s, mid, 765432109876543210, body)
    m.author = NS(id=765432109876543210, name=name, bot=True, avatar=NS(key=avatar))
    m.webhook_id = m.author.id
    return m


class Group(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.s = make_scene()
        self.s.model = FREE_MODEL
        self.rp = rp_for()
        self.engine = self.rp.engine
        self.engine.scenes[self.s.channel.id] = self.s
        self.rp.free._request = AsyncMock(return_value=result())
        self.i = interaction(self.s)
        self.i.guild_id = CONFIG.guild
        self.i.guild.owner_id = self.i.user.id

    async def asyncTearDown(self):
        await self.engine.close()

    async def flush(self):
        with patch("roleplay.play.asyncio.sleep", new=AsyncMock()):
            await self.s.task

    def latest(self):
        return json.loads(self.rp.free._request.await_args.args[0]["input"][1]["content"])

    async def test_nonowner_acts_alone_without_previous_messages(self):
        s = self.s
        await self.engine.message(event(s, 85, user=3, body="과거 지문"))
        await self.engine.message(event(s, 101, user=3, body="지금 지문"))
        await self.flush()
        data = self.latest()
        self.assertEqual(data["새_지문"], [{"화자": "참여자1", "지문": "지금 지문"}])
        self.assertNotIn("과거 지문", str(data))
        s.channel.history.assert_not_called()
        self.assertEqual((s.spent, s.turns), (0, 1))

    async def test_independent_humans_and_tuppers_with_shared_webhook(self):
        s = self.s
        for line in [
            event(s, 101, user=444),
            event(s, 102, user=555),
            proxy(s, 103),
            proxy(s, 104, "하린"),
            proxy(s, 105, avatar="b"),
        ]:
            await self.engine.message(line)
        await self.flush()
        speakers = [row["화자"] for row in self.latest()["새_지문"]]
        self.assertEqual(len(set(speakers)), 5)
        self.assertIn("수아", speakers[2])
        self.assertIn("하린", speakers[3])
        self.assertNotIn("765432109876543210", str(self.latest()))
        await self.engine.message(proxy(s, 106))
        await self.flush()
        self.assertEqual(self.latest()["새_지문"][0]["화자"], speakers[2])
        self.assertEqual([q["화자"] for q in self.latest()["직전_장면"][0]["지문"]], speakers)
        await self.engine.message(event(s, 107, user=555))
        await self.flush()
        self.assertEqual(self.latest()["새_지문"][0]["화자"], speakers[1])

    async def test_raw_gateway_tupper_original_deleted_and_one_webhook_remains(self):
        s = self.s
        async with AcademyBot(self.rp.service, self.rp) as bot:
            raw = event(s, 101, body="수아:중복되면 안 됨")
            mirrored = proxy(s, 102, body="중복되면 안 됨")
            raw.guild = mirrored.guild = NS(id=CONFIG.guild)
            await bot.on_message(raw)
            await bot.on_message(mirrored)
            await bot.on_raw_message_delete(
                NS(guild_id=CONFIG.guild, channel_id=s.channel.id, message_id=raw.id)
            )
            await self.flush()
            self.rp.free._request.assert_awaited_once()
            payload = self.latest()["새_지문"]
            self.assertEqual(len(payload), 1)
            self.assertEqual(payload[0]["지문"], "중복되면 안 됨")
            self.assertIn("수아", payload[0]["화자"])
            self.assertEqual(s.channel.send.await_count, 1)
            for mid in (103, 104):
                await self.engine.message(event(s, mid))
            await bot.on_raw_bulk_message_delete(
                NS(guild_id=CONFIG.guild, channel_id=s.channel.id, message_ids={103, 104})
            )
            await self.flush()
            self.rp.free._request.assert_awaited_once()

    async def test_own_bot_nonproxy_controls_and_solo(self):
        s = self.s
        for mid, body in enumerate(["// 비공개", "((잡담", "/종료", "tul!list", ""], 101):
            await self.engine.message(event(s, mid, body=body))
        otherbot = event(s, 108)
        otherbot.author.bot = True
        await self.engine.message(otherbot)
        m = proxy(s, 109)
        m.interaction_metadata = NS()
        await self.engine.message(m)
        async with AcademyBot(self.rp.service, self.rp) as bot:
            bot._connection.user = NS(id=173)
            own = proxy(s, 110)
            own.guild = NS(id=CONFIG.guild)
            own.application_id = 173
            await bot.on_message(own)
        s.group = False
        await self.engine.message(proxy(s, 111))
        await self.engine.message(event(s, 112, 556))
        self.assertFalse(s.queue)
        self.assertIsNone(s.task)
        await self.engine.end(s)
        await self.engine.message(proxy(s, 113))
        self.assertFalse(s.participants)
        self.rp.free._request.assert_not_awaited()

    async def test_explicit_public_ui_and_hidden_wallet_message(self):
        self.engine.scenes.clear()
        rp = rp_for(AsyncMock())
        panel = await menu(rp, self.i, SOL, "npc")
        self.assertFalse(self.i.response.send_message.await_args.kwargs["ephemeral"])
        self.i.response.is_done.return_value = True
        await panel.on_error(self.i, WalletNotice("비공개 잔액 1234원"), button(panel, "confirm"))
        self.assertNotIn("1234원", str(self.i.edit_original_response.await_args))
        self.assertTrue(self.i.followup.send.await_args.kwargs["ephemeral"])
        self.assertIn("1234원", str(self.i.followup.send.await_args))
        await rp.prices(self.i)
        self.assertFalse(self.i.response.send_message.await_args.kwargs["ephemeral"])

    async def test_public_error_but_private_for_financial_commands(self):
        async with AcademyBot(self.rp.service, self.rp) as bot:
            self.i.response.type = None
            for cmd in (
                "역극",
                "검사",
                "질문",
                "기억",
                "종료",
                "요금",
                "무료진단",
                "충전",
                "입금반환",
                "캐시",
                "입금확인",
                "운영비",
                "결제동기화",
            ):
                self.i.command = NS(name=cmd)
                await bot.report_error(self.i, Notice("확인"))
                self.assertEqual(
                    self.i.response.send_message.await_args.kwargs["ephemeral"],
                    cmd in {"충전", "입금반환", "캐시", "입금확인", "운영비", "결제동기화"},
                )

    async def test_hidden_order_setup_help(self):
        db = AsyncMock()
        rp = rp_for(db)
        with self.assertRaisesRegex(Notice, "NPC_BANK_INFO"):
            await rp.order(self.i, 5000, "직접입금")
        with self.assertRaisesRegex(Notice, "토스결제"):
            await rp.order(self.i, 5000, "토스결제")
        db.order.assert_not_awaited()

    async def test_payment_warning_never_exposes_amount(self):
        self.s.model = SOL
        self.engine.turn = AsyncMock(side_effect=WalletNotice("내 잔액 732원"))
        await self.engine.message(proxy(self.s, 154))
        await self.flush()
        self.assertNotIn("732", str(self.s.channel.send.await_args))
        self.assertIn("/캐시", str(self.s.channel.send.await_args))

    async def test_slow_proxy_then_deleted_in_waiting_window(self):
        s = self.s
        await self.engine.message(event(s, 101, body="원문"))

        async def incoming():
            await asyncio.sleep(0.15)
            self.engine.deleted(s.channel.id, {101})
            await self.engine.message(proxy(s, 102, body="최종본"))

        wait = s.task
        await asyncio.gather(wait, incoming())
        self.rp.free._request.assert_awaited_once()
        self.assertNotIn("원문", str(self.latest()))
        self.assertIn("최종본", str(self.latest()))

    async def test_diagnosis_no_chat_no_personal_output_and_permission(self):
        hits = []

        async def handle(req):
            hits.append(req.method)
            self.assertEqual(req.headers["Authorization"], "Bearer mock-gemma")
            return web.json_response(
                {
                    "data": {
                        "label": "이름비공개",
                        "limit_remaining": 39220,
                        "free_model_daily_requests": {"remaining": 5},
                    }
                }
            )

        app = web.Application()
        app.router.add_get("/key", handle)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            self.rp.free.session = session
            with patch("roleplay.providers.KEY_URL", str(server.make_url("/key"))):
                await self.rp.diagnose(self.i)
                text = self.i.edit_original_response.await_args.kwargs["content"]
                self.assertIn("인증 성공", text)
                self.assertIn("첫 지문 대기", text)
                self.assertNotIn("이름비공개", text)
                self.assertNotIn("39220", text)
                self.assertNotIn("mock-gemma", text)
                self.i.user.id = 222
                self.i.permissions.manage_guild = False
                with self.assertRaises(Notice):
                    await self.rp.diagnose(self.i)
        self.assertEqual(hits, ["GET"])
        self.rp.free._request.assert_not_awaited()


class Gateway(IsolatedAsyncioTestCase):
    async def test_discord_message_objects_to_http_free_scene(self):
        seen = []

        async def chat_endpoint(req):
            body = await req.json()
            self.assertEqual(body["model"], FREE_MODELS[0])
            seen.append(json.loads(body["messages"][1]["content"])["새_지문"])
            return web.json_response(chat(ONE))

        server_app = web.Application()
        server_app.router.add_post("/chat", chat_endpoint)
        rp = rp_for()
        scene = make_scene()
        i = interaction(scene)
        i.guild_id = CONFIG.guild
        i.channel.guild = NS(id=CONFIG.guild)
        i.channel.send.return_value = NS(id=160)
        async with (
            TestServer(server_app) as server,
            aiohttp.ClientSession() as session,
            AcademyBot(rp.service, rp) as bot,
        ):
            rp.free.session = session
            panel = await menu(rp, i, FREE_MODEL, "npc")
            self.assertFalse(i.response.send_message.await_args.kwargs["ephemeral"])
            await button(panel, "confirm").callback(i)
            self.assertFalse(seen)
            active = rp.engine.scenes[i.channel_id]
            with patch("roleplay.providers.OPENROUTER_URL", str(server.make_url("/chat"))):
                for mid, name in ((140, "이전 글"), (161, "서연"), (162, "아린"), (163, "서연")):
                    m = discord.Message(
                        state=bot._connection,
                        channel=i.channel,
                        data={
                            "id": str(mid),
                            "type": 0,
                            "webhook_id": "987654321012345678",
                            "content": "정문에서 멈춘다",
                            "author": {
                                "id": "987654321012345678",
                                "username": name,
                                "bot": True,
                                "avatar": None,
                                "discriminator": "0000",
                            },
                        },
                    )
                    await bot.on_message(m)
                await active.task
            self.assertEqual(len(seen), 1)
            self.assertEqual(
                [row["화자"] for row in seen[0]],
                ["참여자1(서연)", "참여자2(아린)", "참여자1(서연)"],
            )
            self.assertEqual((active.turns, active.spent), (1, 0))
            self.assertIn("손을 든다", i.channel.send.await_args.args[0])
            await rp.end(i)
            self.assertFalse(rp.engine.scenes)

    async def test_categorize_and_redact(self):
        rp = rp_for(AsyncMock())
        scene = make_scene()
        scene.model = FREE_MODEL
        results = [
            ("openrouter_free_tier_daily", "하루 무료"),
            ("openrouter_free_tier_per_minute", "분당 무료"),
            ("upstream_provider_shared_pool", "공급처"),
            ("other", "명시되지"),
        ]

        async def error(req):
            return web.json_response(
                {
                    "error": {
                        "code": 429,
                        "message": "유출되면안됨",
                        "metadata": {"limit_source": self.source, "raw": "유출되면안됨"},
                    }
                },
                status=429,
                headers={"Retry-After": "45"},
            )

        app = web.Application()
        app.router.add_post("/chat", error)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            rp.free.session = session
            with (
                patch("roleplay.providers.OPENROUTER_URL", str(server.make_url("/chat"))),
                self.assertLogs("academy", level="INFO") as records,
            ):
                for self.source, word in results:
                    rp.free._retry_at.clear()
                    with self.assertRaisesRegex(Notice, word) as exc:
                        await rp.engine.turn(scene, 10002, "유출되면안됨")
                    self.assertIn("429", str(exc.exception))
                    self.assertNotIn("유출되면안됨", str(exc.exception))
            self.assertNotIn("유출되면안됨", str(records.output))
            self.assertNotIn("mock-gemma", str(records.output))
            self.assertIn("OpenRouter 요청 시작", str(records.output))
            self.assertIn("HTTP 429", str(records.output))
        self.assertFalse(rp.db.mock_calls)

    async def test_switch_free_models_on_short_explicit_429(self):
        hits = []

        async def chat_endpoint(req):
            body = await req.json()
            hits.append(body["model"])
            self.assertEqual(set(body["provider"]["max_price"].values()), {0})
            if len(hits) == 1:
                return web.json_response(
                    {"error": {"code": 429}}, status=429, headers={"Retry-After": "1"}
                )
            return web.json_response(chat(ONE))

        app = web.Application()
        app.router.add_post("/chat", chat_endpoint)
        rp = rp_for(AsyncMock())
        s = make_scene()
        s.model = FREE_MODEL
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            rp.free.session = session
            with (
                patch("roleplay.providers.OPENROUTER_URL", str(server.make_url("/chat"))),
                patch.object(AI, "_request", new=AsyncMock()) as paid,
            ):
                await rp.engine.turn(s, 1005, "대사")
                paid.assert_not_awaited()
        self.assertEqual(hits, list(FREE_MODELS[:2]))
        self.assertEqual(s.turns, 1)
        self.assertFalse(rp.db.mock_calls)

    async def test_error_inside_200_response(self):
        with self.assertRaisesRegex(Notice, "공급처"):
            normalize(
                {
                    "choices": [
                        {
                            "error": {
                                "code": "429",
                                "metadata": {"limit_source": "upstream_provider_shared_pool"},
                            }
                        }
                    ]
                },
                {},
            )


@skipUnless(os.getenv("TEST_PG_DSN"), "테스트 전용 PostgreSQL 연결이 필요합니다")
class GroupBilling(IsolatedAsyncioTestCase):
    async def test_payer_is_starter_only_for_proxy_order(self):
        db = await Store.open(secrets.randbits(55), os.environ["TEST_PG_DSN"])
        rp = rp_for(db, options=OPTS)
        try:
            s = make_scene()
            r, _ = await db.order(s.owner, 5000, "bank")
            await db.bank_approve(r["memo"], 5000, 93)
            rp.engine.scenes[s.channel.id] = s
            rp.engine.estimate = AsyncMock(return_value=800)
            rp.engine.ai._request = AsyncMock(return_value=result())
            raw = event(s, 101, 998, "수아:안녕")
            m = proxy(s, 102, body="안녕")
            await rp.engine.message(raw)
            await rp.engine.message(m)
            rp.engine.deleted(s.channel.id, {raw.id})
            with patch("roleplay.play.asyncio.sleep", new=AsyncMock()):
                await s.task
            self.assertEqual(await db.balance(s.owner), 5000 * UNIT - 7590000)
            self.assertEqual(await db.balance(998), 0)
            self.assertEqual(await db.balance(m.webhook_id), 0)
            self.assertEqual(s.turns, 1)
            rp.engine.ai._request.assert_awaited_once()
        finally:
            await rp.close()
