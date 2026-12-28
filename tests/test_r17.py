"""로그인 대기, 재배포, 게이트웨이 신호를 모의 HTTP와 격리된 DB로 검증한다."""

import asyncio
import time
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import discord
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from bot import make_web
from discord_traffic import DiscordTraffic, retry_delay, retry_seconds
from test_events import EventCase, items
import test_event_live as live


def limit(headers, text="limited"):
    return discord.HTTPException(
        NS(status=429, reason="limited", headers=headers), text
    )


class HeaderAndHealth(IsolatedAsyncioTestCase):
    async def test_discord_hint_beats_reset(self):
        mixed = limit(
            {
                "Retry-After": "3.2",
                "X-RateLimit-Reset-After": "41301",
                "X-RateLimit-Remaining": "0",
            }
        )
        self.assertEqual(retry_seconds(mixed), 4)
        self.assertEqual(retry_seconds(mixed, {"retry_after": 4.25}), 5)
        self.assertEqual(
            retry_seconds(
                limit(
                    {
                        "Retry-After": "Wed, 21 Oct 2015 07:28:10 GMT",
                        "Date": "Wed, 21 Oct 2015 07:28:00 GMT",
                    }
                )
            ),
            10,
        )
        self.assertEqual(retry_seconds(limit({"X-RateLimit-Reset-After": "41301"})), 0)
        self.assertEqual(
            retry_seconds(
                limit({"X-RateLimit-Remaining": "0", "X-RateLimit-Reset-After": "3.5"})
            ),
            4,
        )
        self.assertEqual(retry_seconds(limit({"Retry-After": "nan"})), 0)
        self.assertEqual(
            (await retry_delay(limit({}, "Cloudflare Error 1015"), 0))[0], 300
        )
        self.assertEqual((await retry_delay(limit({}), 40))[0], 1800)
        self.assertEqual((await retry_delay(discord.RateLimited(41301), 0))[0], 41302)

    async def test_status_probes_never_call_discord(self):
        t = DiscordTraffic(None, 1)
        b = NS(
            connected=False, is_ready=lambda: False, is_closed=lambda: False, traffic=t
        )
        t.retrying = True
        t.login_until = time.monotonic() + 41301
        async with TestClient(TestServer(make_web(b))) as client:
            responses = await asyncio.gather(
                *(client.get("/healthz") for _ in range(25))
            )
            self.assertTrue(all(r.status == 200 for r in responses))
            for r in responses:
                await r.read()
            req = await client.get("/readyz")
            self.assertEqual(req.status, 503)
            self.assertGreater(int(req.headers["X-Discord-Retry-In"]), 41200)
            t.retrying = False
            t.gateway_pending = True
            self.assertEqual((await client.head("/healthz")).status, 200)
            self.assertEqual((await client.head("/readyz")).status, 503)
            self.assertEqual(t.calls, 0)

    async def test_application_retry_keeps_session(self):
        t = DiscordTraffic(None, 1)
        app = AsyncMock(side_effect=[limit({"Retry-After": "2"}), "OK"])
        calls = []

        async def login():
            calls.append(1)
            self.assertEqual(await t.application(app), "OK")

        with patch("discord_traffic.asyncio.sleep", new_callable=AsyncMock) as delay:
            await t.login(login)
        self.assertEqual(len(calls), 1)
        self.assertEqual(app.await_count, 2)
        delay.assert_awaited_once()
        self.assertGreater(delay.await_args.args[0], 2)
        bad = AsyncMock(side_effect=discord.LoginFailure("bad"))
        with self.assertRaises(discord.LoginFailure):
            await t.login(bad)
        bad.assert_awaited_once()


class MigrationAndTraffic(EventCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.store = self.rp.db
        self.pool = self.store.pool
        self.tg = self.bot.traffic
        self.o = self.bot.ops
        self.addAsyncCleanup(self.o.close)
        self.g.default_role = NS(id=self.g.id)
        self.staff.permissions_for.side_effect = lambda role: (
            discord.Permissions.none()
            if role is self.g.default_role
            else discord.Permissions.all()
        )
        self.news.category_id = 50
        self.g.text_channels = [self.news]
        self.g.owner_id = 501

    async def test_old_deadline_migrates_once_and_new_deadline_survives(self):
        await self.pool.execute(
            "INSERT INTO academy_private.discord_login_retry(guild,retry_at,failures) VALUES($1,clock_timestamp()+interval '41301 seconds',3)",
            self.g.id,
        )
        self.assertFalse(await self.tg._claim())
        self.assertTrue(298 <= self.tg.remaining() <= 300)
        checkpoint = await self.pool.fetchval(
            "SELECT retry_at FROM academy_private.discord_login_retry WHERE guild=$1",
            self.g.id,
        )
        nextbot = DiscordTraffic(self.store, self.g.id)
        self.assertFalse(await nextbot._claim())
        self.assertEqual(
            checkpoint,
            await self.pool.fetchval(
                "SELECT retry_at FROM academy_private.discord_login_retry WHERE guild=$1",
                self.g.id,
            ),
        )
        await self.pool.execute(
            "UPDATE academy_private.discord_login_retry SET retry_at=now()-interval '1 second' WHERE guild=$1",
            self.g.id,
        )
        a, b = (
            DiscordTraffic(self.store, self.g.id),
            DiscordTraffic(self.store, self.g.id),
        )
        wins = await asyncio.gather(a._claim(), b._claim())
        self.assertEqual(sum(wins), 1)
        owner = a if wins[0] else b
        owner.basis = "HTTP 429 · Retry-After"
        owner.login_until = time.monotonic() + 41301
        await owner._record()
        later = DiscordTraffic(self.store, self.g.id)
        self.assertFalse(await later._claim())
        self.assertGreater(later.remaining(), 41298)
        await self.pool.execute(
            "UPDATE academy_private.discord_login_retry SET retry_at=now()-interval '1 second' WHERE guild=$1",
            self.g.id,
        )
        attempt = AsyncMock()
        await DiscordTraffic(self.store, self.g.id).login(attempt)
        attempt.assert_awaited_once()
        self.assertFalse(
            await self.pool.fetchval(
                "SELECT 1 FROM academy_private.discord_login_retry WHERE guild=$1",
                self.g.id,
            )
        )

    async def test_real_library_login_429_only_one_normal_request(self):
        calls = []

        async def me(request):
            calls.append(request.path)
            return web.json_response(
                {
                    "message": "Too many requests",
                    "retry_after": 41301.25,
                    "global": False,
                },
                status=429,
                headers={
                    "Via": "mock",
                    "Retry-After": "41302",
                    "X-RateLimit-Reset-After": "84200",
                },
            )

        app = web.Application()
        app.router.add_get("/users/@me", me)
        server = TestServer(app)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        # 정상 로그인 한 번 이후에는 시간을 앞당기지 않고 작업을 종료한다.
        reached = asyncio.Event()

        async def stop():
            if self.tg.remaining():
                reached.set()
                await asyncio.Event().wait()

        with (
            patch.object(self.tg, "wait_login", side_effect=stop),
            patch.object(
                discord.http.Route, "BASE", str(server.make_url("")).rstrip("/")
            ),
        ):
            task = asyncio.create_task(self.bot.login("local-only"))
            try:
                await asyncio.wait_for(asyncio.shield(reached.wait()), 4)
                self.assertEqual(calls, ["/users/@me"])
                self.assertTrue(41299 <= self.tg.remaining() <= 41303)
                self.assertEqual(self.tg.counts["limits"], 1)
            finally:
                task.cancel()
                result = await asyncio.gather(task, return_exceptions=True)
                if not isinstance(result[0], asyncio.CancelledError):
                    raise result[0]
        guard = DiscordTraffic(self.store, self.g.id)
        self.assertFalse(await guard._claim())
        self.assertGreater(guard.remaining(), 41290)

    async def test_scheduled_refresh_skips_unchanged_but_not_manual(self):
        self.o.cfg["sources"] = {
            str(self.news.id): dict(scope="public", label="규정", latest=True)
        }
        self.news.last_message_id = 101
        self.news.history = Mock(side_effect=lambda **k: items([]))
        await self.o.kb.refresh()
        await self.o.kb.refresh(scheduled=True)
        self.news.history.assert_called_once()
        self.news.last_message_id = 102
        await self.o.kb.refresh(scheduled=True)
        await self.o.kb.refresh()
        self.assertEqual(self.news.history.call_count, 3)

    async def test_recent_sources_hit_without_http(self):
        d = self.o.kb.discovery
        m = NS(
            id=102,
            type=discord.MessageType.default,
            channel=self.news,
            author=NS(id=501, bot=False),
            webhook_id=None,
            content="별소금은 하람고의 천체 관측 동아리입니다.",
        )
        d.observe(m)
        with (
            patch.object(self.bot.http, "token", "offline"),
            patch.object(d, "page", new_callable=AsyncMock) as page,
        ):
            docs = await d.find("별소금이 뭐야?", "", "qa")
            self.assertTrue(docs[0]["reliable"])
            other = await d.find("별소금", "", "npc")
            self.assertEqual(docs, other)
            self.assertEqual(d.counts["최근 기록"], 1)
            self.assertEqual(d.counts["재사용"], 1)
            page.assert_not_awaited()
            d.discard({m.id})
            self.assertFalse(d.valid(docs[0]))
            self.assertFalse(d.recent)

    async def test_idle_window_and_final_read(self):
        e = await live.LiveFlow.one_room(self)
        room = e.rooms[0]
        room.deadline = self.t + 400
        e.end = self.t + 800
        e.prewrite = False
        e.turn_mode = "지문"
        self.ch.last_message_id = room.after
        self.t += 5
        with patch(
            "roleplay.event_engine.collect", new_callable=AsyncMock, return_value=[]
        ) as history:
            await self.en.prepare(e, room)
            self.t += 45
            await self.en.prepare(e, room)
            self.assertEqual(history.await_count, 1)
            self.t = room.deadline
            await self.en.prepare(e, room)
            self.assertEqual(history.await_count, 2)
