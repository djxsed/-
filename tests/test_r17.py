"""R17 트래픽 최적화와 R18 단일 로그인, 게이트웨이 신호를 모의 HTTP와 격리된 DB로 검증한다."""

import asyncio
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import discord
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from bot import make_web, run_discord
from discord_traffic import DiscordTraffic, retry_seconds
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

    async def test_status_probes_never_call_discord(self):
        t = DiscordTraffic(None, 1)
        b = NS(
            connected=False, is_ready=lambda: False, is_closed=lambda: False, traffic=t
        )
        t.login_limited = True
        async with TestClient(TestServer(make_web(b))) as client:
            responses = await asyncio.gather(
                *(client.get("/healthz") for _ in range(25))
            )
            self.assertTrue(all(r.status == 200 for r in responses))
            for r in responses:
                await r.read()
            req = await client.get("/readyz")
            self.assertEqual(req.status, 503)
            self.assertEqual(await req.text(), "discord-limited")
            self.assertNotIn("X-Discord-Retry-In", req.headers)
            t.login_limited = False
            t.gateway_pending = True
            self.assertEqual((await client.head("/healthz")).status, 200)
            self.assertEqual((await client.head("/readyz")).status, 503)
            self.assertEqual(t.calls, 0)

    async def test_sync_failure_is_not_rescheduled(self):
        t = DiscordTraffic(None, 1)
        with patch.object(
            t,
            "sync",
            new_callable=AsyncMock,
            side_effect=limit({"Retry-After": "39769"}),
        ) as sync:
            t.ready(None)
            await asyncio.wait_for(t.sync_task, 2)
            t.ready(None)
            sync.assert_awaited_once()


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

    async def test_old_table_ignored_and_login_immediate(self):
        # R15와 R16의 세 열만 있고 차단 시간이 남은 상태로 시작한다.
        await self.pool.execute("""CREATE TABLE IF NOT EXISTS academy_private.discord_login_retry(
            guild bigint PRIMARY KEY,retry_at timestamptz NOT NULL,failures integer NOT NULL)""")
        old = await self.pool.fetchrow(
            """INSERT INTO academy_private.discord_login_retry(guild,retry_at,failures)
            VALUES($1,clock_timestamp()+interval '40895 seconds',3) RETURNING *""",
            self.g.id,
        )
        self.addAsyncCleanup(
            self.pool.execute,
            "DELETE FROM academy_private.discord_login_retry WHERE guild=$1",
            self.g.id,
        )
        with (
            patch.object(self.store, "tx", side_effect=AssertionError("no login DB")),
            patch.object(discord.Client, "login", new_callable=AsyncMock) as login,
        ):
            await asyncio.wait_for(self.bot.login("local-only"), 2)
            login.assert_awaited_once_with("local-only")
            self.assertTrue(self.tg.gateway_pending)
        self.assertEqual(
            old,
            await self.pool.fetchrow(
                "SELECT * FROM academy_private.discord_login_retry WHERE guild=$1",
                self.g.id,
            ),
        )

    async def local(self, handler):
        app = web.Application()
        app.router.add_get("/{path:.*}", handler)
        server = TestServer(app)
        await server.start_server()
        self.addAsyncCleanup(server.close)
        self.stack.enter_context(
            patch.object(
                discord.http.Route, "BASE", str(server.make_url("")).rstrip("/")
            )
        )

    async def test_cloudflare_stops_login_without_restarting_web(self):
        calls = []

        async def cf(request):
            calls.append(request.path)
            return web.Response(
                status=429,
                text="Cloudflare Error 1015",
                headers={"Retry-After": "39769", "CF-Ray": "test"},
            )

        await self.local(cf)
        loop = asyncio.get_running_loop()
        ended = asyncio.Event()

        def capture(_signal, callback):
            self.stop = callback

        close = self.bot.http.close

        async def notify():
            await close()
            ended.set()

        with (
            patch.object(loop, "add_signal_handler", side_effect=capture),
            patch.object(loop, "remove_signal_handler"),
            patch.object(self.bot.http, "close", side_effect=notify),
            patch.object(self.bot, "connect", new_callable=AsyncMock) as connect,
            self.assertLogs("academy", level="WARNING") as logs,
        ):
            task = asyncio.create_task(run_discord(self.bot, "local-only"))
            try:
                await asyncio.wait_for(ended.wait(), 3)
                self.assertTrue(self.tg.login_limited)
                self.assertFalse(self.tg.logging_in)
                self.assertFalse(task.done())
                self.stop()
                await asyncio.wait_for(task, 2)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            connect.assert_not_awaited()
            self.assertEqual(calls, ["/users/@me"])
            self.assertEqual(self.tg.counts["limits"], 1)
            self.assertIn("Cloudflare 1015", str(logs.output))
            self.assertNotIn("자동 재시도", str(logs.output))

    async def test_via_json_application_limit_has_no_second_attempt(self):
        calls = []

        async def app(request):
            calls.append(request.path)
            if request.path == "/users/@me":
                return web.Response(
                    body=b'{"id":"9","username":"bot","discriminator":"0","avatar":null,"global_name":null,"bot":true}',
                    content_type="application/json",
                )
            return web.Response(
                body=b'{"message":"slow","retry_after":0.05,"global":false}',
                content_type="application/json",
                status=429,
                headers={"Via": "mock"},
            )

        await self.local(app)
        with self.assertRaises(discord.HTTPException) as err:
            await asyncio.wait_for(self.bot.login("local-only"), 3)
        self.assertEqual(err.exception.status, 429)
        self.assertEqual(calls, ["/users/@me", "/oauth2/applications/@me"])
        self.assertTrue(self.tg.login_limited)

    async def test_invalid_token_is_not_429(self):
        with patch.object(
            discord.Client,
            "login",
            new_callable=AsyncMock,
            side_effect=discord.LoginFailure("invalid"),
        ) as login:
            with self.assertRaises(discord.LoginFailure):
                await self.bot.login("local-only")
        login.assert_awaited_once()
        self.assertFalse(self.tg.login_limited)
        self.assertFalse(self.tg.logging_in)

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
