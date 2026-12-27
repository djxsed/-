"""무료 요청의 순서와 중단 조건, 등급별 표시 검증. 테스트용 로컬 서버만 호출한다."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
from test_bot import PASS
from test_bot import interaction as school
from test_dual import CONFIG, OPTS, button, chat, menu, rp_for
from test_npc import ONE, SOL, interaction, make_scene

from ai import AI, Notice
from roleplay.providers import FREE_MODEL, FREE_MODELS, chat_request
from roleplay.rates import MODELS

ORDER = (
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "nvidia/nemotron-3.5-super-vl:free",
    "nvidia/nemotron-3.5-lightning:free",
    "z-ai/glm-5.3:free",
)
BUSY = {"code": 429, "metadata": {"limit_source": "upstream_provider_shared_pool"}}


class Fallback(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = AsyncMock()
        self.rp = rp_for(self.db)
        self.scene = make_scene()
        self.scene.model = FREE_MODEL
        self.sent = []
        self.now = 90.0
        self.rp.free.clock = lambda: self.now

    async def asyncTearDown(self):
        await self.rp.engine.close()

    @asynccontextmanager
    async def endpoint(self, replies):
        responses = iter(replies)

        async def handle(req):
            payload = await req.json()
            self.sent.append(payload)
            self.assertEqual(req.headers["Authorization"], "Bearer mock-gemma")
            self.assertIn(payload["model"], ORDER)
            self.assertNotIn("models", payload)
            self.assertEqual(
                payload["provider"]["max_price"], {"prompt": 0, "request": 0, "completion": 0}
            )
            status, data, headers = next(responses)
            return web.json_response(data, status=status, headers=headers)

        app = web.Application()
        app.router.add_post("/chat", handle)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            self.rp.free.session = session
            with (
                patch("roleplay.providers.OPENROUTER_URL", str(server.make_url("/chat"))),
                patch.object(AI, "_request", new=AsyncMock()) as paid,
            ):
                yield
                paid.assert_not_awaited()
                self.assertFalse(self.db.mock_calls)

    def models(self):
        return [body["model"] for body in self.sent]

    async def test_exact_order_all_six_no_double_post_or_charge(self):
        self.assertEqual(FREE_MODELS, ORDER)
        replies = [
            (429, {"error": BUSY}, {"Retry-After": "60"}),
            (200, {"error": BUSY}, {}),
            (
                200,
                {"choices": [{"error": {"code": "429", "message": "rate-limited upstream"}}]},
                {},
            ),
            (502, {}, {}),
            (503, {}, {}),
            (200, chat(ONE), {}),
        ]
        self.scene.pinned = "열쇠를 돌려준다"
        self.scene.note = "수아가 등교했다"
        async with self.endpoint(replies):
            with self.assertLogs("academy", level="INFO") as records:
                await self.rp.engine.turn(
                    self.scene, 55, [{"화자": "참여자1(수아)", "지문": "첫 번째 지문"}]
                )
        self.assertEqual(self.models(), list(ORDER))
        self.assertEqual(self.scene.model, FREE_MODEL)
        self.assertEqual((self.scene.turns, self.scene.spent), (1, 0))
        self.scene.channel.send.assert_awaited_once()
        self.assertEqual(len(self.scene.recent), 1)
        for body in self.sent:
            self.assertEqual(body["messages"], self.sent[0]["messages"])
            self.assertIn("참여자1(수아)", body["messages"][1]["content"])
        self.assertNotIn("첫 번째 지문", str(records.output))
        self.assertIn(ORDER[-1], str(records.output))
        for idx, body in enumerate(self.sent):
            self.assertEqual("response_format" in body, idx not in (2, 4))
        self.assertNotIn("enabled", self.sent[-1]["reasoning"])
        self.assertNotIn("glm", str(self.scene.channel.send.await_args))

    async def test_review_qa_and_cooldown_recovery(self):
        async with self.endpoint(
            [
                (429, {"error": BUSY}, {}),
                (200, chat(PASS), {}),
                (200, chat({"answer": "첫 답"}), {}),
                (200, chat({"answer": "두 번째 답"}), {}),
            ]
        ):
            self.assertTrue((await self.rp.free.review(5, "중위", "신청서")).passed)
            self.assertEqual(self.rp.free.waiting(), 1)
            self.assertEqual(await self.rp.free.answer(3, "학교?"), "첫 답")
            self.assertEqual(await self.rp.free.answer(3, "학교?"), "첫 답")
            self.now += 31
            self.assertEqual(self.rp.free.waiting(), 0)
            self.assertEqual(await self.rp.free.answer(3, "기숙사?"), "두 번째 답")
        self.assertEqual(self.models(), [ORDER[0], ORDER[1], ORDER[1], ORDER[0]])

    async def test_http_429_and_no_providers_retry_in_sequence(self):
        async with self.endpoint(
            [
                (429, {}, {}),
                (404, {"error": {"message": "No endpoints available"}}, {}),
                (200, chat({"answer": "테스트"}), {}),
            ]
        ):
            self.assertEqual(await self.rp.free.answer(1, "문이 열렸어?"), "테스트")
        self.assertEqual(self.models(), list(ORDER[:3]))

    async def test_all_busy_never_bill_and_stop_until_retry(self):
        async with self.endpoint([(429, {"error": BUSY}, {})] * 6):
            for mid in (222, 223):
                with self.assertRaisesRegex(Notice, "모두 혼잡"):
                    await self.rp.engine.turn(self.scene, mid, "아무도 없나?")
        self.assertEqual(self.models(), list(ORDER))
        self.assertEqual((self.scene.turns, self.scene.spent), (0, 0))
        self.scene.channel.send.assert_not_awaited()

    async def test_shared_limits_auth_and_refusal_do_not_propagate(self):
        replies = [
            (
                429,
                {
                    "error": {
                        "code": 429,
                        "metadata": {"limit_source": "openrouter_free_tier_daily"},
                    }
                },
                {},
            ),
            (
                200,
                {
                    "error": {
                        "code": "429",
                        "metadata": {"limit_source": "openrouter_free_tier_per_minute"},
                    }
                },
                {},
            ),
            (429, {"error": {"code": 429}}, {"X-RateLimit-Remaining": "0"}),
            (401, {}, {}),
            (402, {}, {}),
            (403, {}, {}),
            (400, {}, {}),
            (200, chat(ONE, reason="content_filter"), {}),
        ]
        async with self.endpoint(replies):
            for mid in range(len(replies)):
                with self.assertRaises(Notice):
                    await self.rp.engine.turn(self.scene, mid, "거절")
                self.assertEqual(len(self.sent), mid + 1)
        self.assertEqual(self.models(), [ORDER[0]] * len(replies))
        self.assertEqual(self.rp.free.waiting(), 0)

    async def test_malformed_npc_recovers_on_free_model(self):
        async with self.endpoint([(200, chat({"malformed": "안 됨"}), {}), (200, chat(ONE), {})]):
            await self.rp.engine.turn(self.scene, 123, "첫 인사")
        self.assertEqual(self.models(), list(ORDER[:2]))
        self.scene.channel.send.assert_awaited_once()

    async def test_malformed_nvidia_response_never_marks_or_bills(self):
        async with self.endpoint(
            [(429, {"error": BUSY}, {})] * 2 + [(200, chat({"passed": True}), {})]
        ):
            i = school()
            view = await menu(self.rp, i, FREE_MODEL)
            with self.assertRaisesRegex(Notice, "형식"):
                await button(view, "confirm").callback(i)
            i.channel.fetch_message.return_value.add_reaction.assert_not_awaited()
            self.assertFalse(self.rp.service.quota.history)
        self.assertEqual(self.models(), list(ORDER[:3]))

    async def test_cancellation_stops_other_models(self):
        with patch.object(self.rp.free, "_post", side_effect=asyncio.CancelledError) as request:
            with self.assertRaises(asyncio.CancelledError):
                await self.rp.engine.turn(self.scene, 41, "취소")
            request.assert_awaited_once()
        self.scene.channel.send.assert_not_awaited()

    async def test_model_override_not_allowed(self):
        payload = self.scene.payload("새 글")
        for model in ["google/gemma-4-31b-it", "other/model:free", "openrouter/free", SOL]:
            with self.assertRaises(Notice):
                chat_request(payload, model)
        with self.assertRaises(Notice):
            await self.rp.free._request(make_scene().payload("유료"))
        self.assertNotIn(FREE_MODEL, ORDER)


class ButtonNames(IsolatedAsyncioTestCase):
    async def test_public_names_length_and_sponsor(self):
        rp = rp_for(AsyncMock())
        self.assertEqual(
            tuple(MODELS.values()), ("하위 모델", "중위 모델", "상위 모델", "최상위 모델")
        )
        for kind in ["npc", "review", "qa"]:
            i = interaction(make_scene()) if kind == "npc" else school()
            i.guild_id = CONFIG.guild
            view = await menu(rp, i, FREE_MODEL, kind)
            buttons = [x.label for x in view.children if x.name == "model"]
            self.assertEqual(buttons, ["무료 모델", *MODELS.values()])
            words = [x.label for x in view.children if x.name == "length"]
            self.assertEqual(words, ["짧게", "보통", "길게"] if kind == "npc" else [])
            for mid in view.models:
                await button(view, "model", mid).callback(i)
                self.assertEqual(view.paid, mid != FREE_MODEL)
                self.assertNotRegex(view.text().lower(), r"gemma|gpt-6|nemotron|:free|glm-5")
                if view.paid:
                    self.assertIn("캐시", button(view, "confirm").label)
        sponsored = rp_for(AsyncMock(), options=replace(OPTS, sponsor=SOL))
        view = await menu(sponsored, school(), SOL)
        self.assertEqual(button(view, "model", SOL).label, "지원 · 상위 모델")
        self.assertFalse(view.paid)

    async def test_rates_and_old_history_are_redrawn_without_id(self):
        db = AsyncMock()
        rp = rp_for(db)
        i = school()
        await rp.prices(i)
        public = i.response.send_message.await_args.args[0]
        for tier in ["무료 모델", *MODELS.values()]:
            self.assertIn(tier, public)
        self.assertNotRegex(public.lower(), r"gpt-6|gemma|:free")
        row = {
            "created": datetime.now(UTC),
            "kind": "역극",
            "delta": -1200,
            "data": json.dumps(
                {"model": SOL, "usage": {"input_tokens": 800, "output_tokens": 300}}
            ),
        }
        db.history.return_value = (100, 0, [row], [])
        await rp.wallet(i)
        text = i.edit_original_response.await_args.kwargs["content"]
        self.assertIn("상위 모델", text)
        self.assertNotIn(SOL, text)
        self.assertTrue(i.response.defer.await_args.kwargs["ephemeral"])
