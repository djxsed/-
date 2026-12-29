"""실제 키·외부 요청 없이 지연된 본문, 중복 병합, 실패 공유 및 우선순위 검증."""
import asyncio
import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
from test_dual import chat, rp_for
from test_event_recovery import payload
from test_events import OUTPUT, EventCase
from test_model_hotfix import ops_for

from ai import GENERATION_TIMEOUT, Notice, obj
from roleplay.providers import FREE_MODELS, FREE_ROUTER, READERS, reserve_model


class Generation(IsolatedAsyncioTestCase):
    async def test_headers_arrive_before_body_and_one_waiter_leaves(self):
        rp = rp_for()
        router = ops_for(rp).router
        started = asyncio.Event()
        calls = []

        async def catalog(req):
            calls.append("catalog")
            return web.json_response({"data": [{"id": mid} for mid in READERS]})

        async def delayed(req):
            calls.append((await req.json())["model"])
            response = web.StreamResponse(status=200)
            await response.prepare(req)
            await response.write(b" ")
            started.set()
            # R19의 읽기 10초와 바깥 13초 제한을 한 번에 넘긴다.
            await asyncio.sleep(14)
            await response.write(json.dumps(chat({"answer": "끝까지 받음"})).encode())
            await response.write_eof()
            return response

        for field in ("total", "connect", "sock_read", "sock_connect"):
            self.assertIsNone(getattr(GENERATION_TIMEOUT, field))
        app = web.Application()
        app.router.add_post("/generate", delayed)
        app.router.add_get("/catalog", catalog)
        async with TestServer(app) as server, aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=.05, sock_read=.05)
        ) as session:
            rp.free.session = session
            with (
                patch("roleplay.providers.OPENROUTER_URL", str(server.make_url("/generate"))),
                patch("roleplay.providers.CATALOG_URL", str(server.make_url("/catalog"))),
                self.assertLogs("academy", level="INFO") as logs,
            ):
                def submit():
                    return asyncio.create_task(router.read_brief("정리", {"대화": "누출금지"}))

                one, two, leave = submit(), submit(), submit()
                await asyncio.wait_for(started.wait(), timeout=5)
                leave.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await leave
                self.assertEqual(await asyncio.gather(one, two), ["끝까지 받음"] * 2)
        self.assertEqual(calls, ["catalog", READERS[0]])
        self.assertNotIn("504", str(logs.output))
        self.assertNotIn("누출금지", str(logs.output))
        self.assertFalse(router._reading)

    async def test_single_waiter_cancel_releases_job(self):
        router = ops_for(rp_for()).router
        start = asyncio.Event()
        stop = asyncio.Event()

        async def produce(*args):
            try:
                start.set()
                await asyncio.Event().wait()
            finally:
                stop.set()

        router._read_order = produce
        task = asyncio.create_task(router.read_brief("정리", {}))
        await start.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(stop.is_set())
        self.assertFalse(router._reading)

    async def test_reserves_after_priority_and_shared_skips(self):
        rp = rp_for()
        router = ops_for(rp).router
        c = rp.free
        now = 10
        c.clock = lambda: now
        self.assertFalse(any(map(reserve_model, (*READERS, *FREE_MODELS[:3]))))
        self.assertTrue(all(map(reserve_model, FREE_MODELS[3:])))
        self.assertTrue(reserve_model("google/gemma-5-medium:free"))
        self.assertFalse(reserve_model("nvidia/nemotron-3.5-super-vl:free"))
        order = [*FREE_MODELS[:3], FREE_ROUTER, *FREE_MODELS[3:]]
        c._post = AsyncMock(side_effect=[(503, {}, {})] * 4 + [
            (429, {"error": {"metadata": {"limit_source": "upstream_provider_shared_pool"}}}, {}),
            (404, {}, {}), (404, {}, {}),
        ])
        with self.assertRaisesRegex(Notice, "404"):
            await c._request(payload())
        self.assertEqual([x.args[1] for x in c._post.await_args_list], order)
        now += 35
        for mid in FREE_MODELS[3:]:
            client = router.client("event", mid)
            client._post = AsyncMock()
            with self.assertRaises(Notice):
                await client._request(payload())
            client._post.assert_not_awaited()
        c._post = AsyncMock(return_value=(200, chat(OUTPUT), {}))
        self.assertIn((await c._request(payload()))["_model"], FREE_MODELS[:3])
        now += 300
        fixed = router.client("event", FREE_MODELS[3])
        fixed._post = AsyncMock(return_value=(200, chat(OUTPUT), {}))
        self.assertEqual((await fixed._request(payload()))["_model"], FREE_MODELS[3])
        self.assertGreater(c._retry_at[FREE_MODELS[-1]], now)

    async def test_bulletin_format_and_genuine_failure(self):
        c = rp_for().free
        p = payload()
        p["text"]["format"] = {
            "name": "event_bulletin",
            "schema": obj(suggestions={"type": "array", "items": {"type": "string"},
                                       "minItems": 1, "maxItems": 1}),
        }
        c._post = AsyncMock(side_effect=[
            (200, chat({"suggestions": ["첫째", "둘째"]}), {}),
            (200, chat(["유효한 제안"]), {}),
        ])
        result = await c._request(p)
        self.assertEqual(result["_model"], FREE_MODELS[1])
        self.assertEqual(json.loads(result["output"][0]["content"][0]["text"]),
                         {"suggestions": ["유효한 제안"]})
        c._post = AsyncMock(side_effect=TimeoutError())
        with self.assertRaisesRegex(Notice, "연결") as exc:
            await c._request(p)
        self.assertNotIn("504", str(exc.exception))
        c._post.assert_awaited_once()
        self.assertEqual(c._retry_at, {})

    async def test_disconnected_reader_does_not_spin_through_models(self):
        rp = rp_for()
        router = ops_for(rp).router
        c = router.client("reader", READERS[0])
        c._post = AsyncMock(side_effect=aiohttp.ClientConnectionError())
        with self.assertRaisesRegex(Notice, "연결이 끊겼어요"):
            await router.read_brief("회의", {})
        self.assertEqual(list(router.free), [READERS[0]])
        self.assertEqual(c._post.await_count, 1)


class LongBulletin(EventCase):
    async def test_renew_and_release(self):
        token, *_ = await self.db.claim_bulletin(True)
        next_tick = asyncio.Event()
        renewed = asyncio.Event()

        async def sleep(seconds):
            if next_tick.is_set():
                renewed.set()
                await asyncio.Event().wait()
            self.t += seconds
            next_tick.set()

        with patch("roleplay.event_store.asyncio", wraps=asyncio) as clock:
            clock.sleep = sleep
            async with self.db.renew_bulletin(token):
                await asyncio.wait_for(renewed.wait(), 3)
                # 최초 작업 기한이 지났지만, 같은 토큰으로 작성 중이면 재진입하지 않는다.
                self.t += 260
                self.assertIsNone(await self.db.claim_bulletin(True))
                await self.db.bulletin_progress(token, {})
        self.assertTrue(await self.db.finish_bulletin(token, 0, "완료"))
