"""로컬 HTTP 모의 서버, 폐기용 PostgreSQL과 Discord 가짜 채널로만 실행한다."""

import asyncio
import time
from datetime import UTC, datetime
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import discord
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import test_event_live as live
from bot import make_web
from discord_traffic import DiscordTraffic, retry_seconds
from roleplay import recruitment
from test_events import EventCase, comment, items, sf


def limited(seconds=120):
    return discord.HTTPException(
        NS(status=429, reason="limited", headers={"Retry-After": str(seconds)}),
        "limited",
    )


class LoginTests(IsolatedAsyncioTestCase):
    async def test_real_discord_client_recovers_without_opening_gateway(self):
        guard = DiscordTraffic(None, 1)
        seen, delays = [], []

        async def me(request):
            seen.append(request.path)
            if len(seen) == 1:
                return web.Response(status=429, text="temporarily blocked")
            if len(seen) == 2:
                return web.json_response(
                    {"message": "blocked", "retry_after": 130.4}, status=429
                )
            return web.Response(
                body=b'{"id":"9","username":"Bot","avatar":null,"discriminator":"0"}',
                content_type="application/json",
            )

        async def skip_wait():
            if guard.until:
                delays.append(guard.until - time.monotonic())
                guard.until = 0

        app = web.Application()
        app.router.add_get("/users/@me", me)
        async with (
            TestServer(app) as server,
            discord.Client(
                intents=discord.Intents.none(), http_trace=guard.trace
            ) as bot,
        ):
            bot.application_info = AsyncMock(
                return_value=NS(id=9, flags=0, interactions_endpoint_url=None)
            )
            bot.connect = AsyncMock()
            guard.wait = skip_wait
            with patch.object(
                discord.http.Route, "BASE", str(server.make_url("")).rstrip("/")
            ):
                await guard.start(bot, "fake-token")
            self.assertEqual(seen, ["/users/@me"] * 3)
            self.assertEqual(guard.calls, 3)
            self.assertEqual(guard.counts["limits"], 2)
            self.assertTrue(60 <= delays[0] <= 65)
            self.assertTrue(131 <= delays[1] <= 136)
            bot.application_info.assert_awaited_once()
            bot.connect.assert_awaited_once_with(reconnect=True)

    async def test_backoff_and_health(self):
        g = DiscordTraffic(None, 1)
        for seconds in (60, 120, 240, 480, 900, 900):
            g.until = 0
            await g.pause(0)
            self.assertTrue(seconds <= g.until - time.monotonic() <= seconds + 5)
        b = NS(
            traffic=g, connected=False, is_closed=lambda: False, is_ready=lambda: True
        )
        async with TestClient(TestServer(make_web(b))) as http:
            self.assertEqual((await http.get("/healthz")).status, 200)
            self.assertEqual(await (await http.get("/healthz")).text(), "discord-retry")
            self.assertEqual((await http.get("/readyz")).status, 503)
            b.connected = True
            self.assertEqual((await http.get("/readyz")).status, 200)
            self.assertEqual(g.calls, 0)

    async def test_server_delay_and_fatal_errors(self):
        self.assertEqual(retry_seconds(limited(3666.1)), 3667)
        self.assertEqual(retry_seconds(discord.RateLimited(123.1)), 124)
        self.assertEqual(retry_seconds(limited(9), {"retry_after": 17}), 17)
        g = DiscordTraffic(None, 1)
        for exc in (
            discord.LoginFailure("invalid"),
            discord.Forbidden(NS(status=403, reason="no"), "no"),
        ):
            fn = AsyncMock(side_effect=exc)
            with self.assertRaises(type(exc)):
                await g.retry(fn)
            fn.assert_awaited_once()

    async def test_spacing_and_exempt_webhook(self):
        g = DiscordTraffic(None, 1)
        start = time.monotonic()
        await asyncio.gather(
            *(
                g.before(
                    None,
                    NS(),
                    NS(
                        headers={"Authorization": "Bot mock"},
                        method="GET",
                        url=NS(path="/users/@me"),
                    ),
                )
                for _ in range(4)
            )
        )
        self.assertGreaterEqual(time.monotonic() - start, 0.28)
        await g.before(None, NS(), NS(headers={}))
        self.assertEqual(g.calls, 4)


class Integration(EventCase):
    async def test_db_cooldown_and_command_changes(self):
        first = self.bot.traffic
        await first.restore()
        self.bot.tree.sync = AsyncMock()
        await first.sync(self.bot)
        await first.pause(234)
        second = DiscordTraffic(self.rp.db, self.g.id)
        await second.restore()
        self.assertGreater(second.until - time.monotonic(), 230)
        second.until = 0
        await second.sync(self.bot)
        self.bot.tree.sync.assert_awaited_once()
        self.bot.tree.remove_command("질문", guild=self.bot.server)
        await second.sync(self.bot)
        self.assertEqual(self.bot.tree.sync.await_count, 2)

    async def test_member_lookup_and_burst(self):
        ops = self.bot.ops
        ops.cfg["sources"] = {str(self.news.id): {"scope": "admin", "label": "규정"}}
        who = NS(id=155, bot=False)
        self.g.fetch_member = AsyncMock(
            return_value=NS(guild_permissions=discord.Permissions.all())
        )
        rows = [
            NS(
                id=n + 1,
                author=who,
                webhook_id=None,
                content=f"하람고 소식 {n}",
                edited_at=None,
                created_at=datetime.now(UTC),
            )
            for n in range(150)
        ]
        self.news.history = Mock(side_effect=lambda **kw: items(rows))
        with patch.object(ops.kb, "allowed", return_value=True):
            await asyncio.gather(*(ops.changed(self.news.id) for _ in range(8)))
            self.news.history.assert_called_once()
            self.g.fetch_member.assert_awaited_once_with(155)
            self.assertEqual(await ops.kb.refresh(), 150)
            self.assertEqual(self.g.fetch_member.await_count, 2)

    async def test_no_board_edit_if_unchanged(self):
        e = await live.LiveFlow.one_room(self)
        post = self.news.messages[e.recruitment]
        post.content = recruitment.board(e)
        post.components = [NS(children=recruitment.view(e, self.g.id).children)]
        post.edit.reset_mock()
        await recruitment.update_board(post, e, self.g.id)
        post.edit.assert_not_awaited()
        e.capacity = 1
        await recruitment.update_board(post, e, self.g.id)
        post.edit.assert_awaited_once()

    async def test_webhook_429_uses_saved_scene(self):
        e = await live.LiveFlow.one_room(self)
        self.ch.comments = [comment(sf(self.t + 2), "누구냐!")]
        self.t = e.rooms[0].deadline + 2
        self.hook.send.side_effect = [limited(125), None]
        n = await self.run_one(e.eid)
        r = n.rooms[0]
        self.assertEqual(r.failures, 0)
        self.assertGreaterEqual(r.retry, self.t + 125)
        self.assertTrue(r.pending)
        self.assertFalse(r.warned_hook)
        self.assertNotIn("### 가람", str(self.ch.send.await_args_list))
        calls = self.rp.free._request.await_count
        self.t = r.retry
        await self.en.open()
        n = await self.run_one(e.eid)
        self.assertFalse(n.rooms[0].pending)
        self.assertEqual(self.hook.send.await_count, 2)
        self.assertEqual(self.rp.free._request.await_count, calls)

    async def test_between_windows_and_idle(self):
        e = await live.LiveFlow.one_room(self)
        self.ch.send.reset_mock()
        self.t = e.rooms[0].deadline + 10
        e = await self.run_one(e.eid)
        self.t = e.rooms[0].deadline + 10
        self.ch.comments = [comment(sf(self.t - 3), "공지를 기다리며")]
        e = await self.run_one(e.eid)
        self.ch.send.assert_awaited_once()
        self.assertEqual(e.rooms[0].idle, 2)
        self.t = e.rooms[0].deadline + 8
        self.ch.comments.append(comment(sf(self.t - 2), "또 다른 틈"))
        e = await self.run_one(e.eid)
        self.assertEqual(e.checks, 1)
        self.t = e.rooms[0].deadline
        e = await self.run_one(e.eid)
        self.assertEqual(e.checks, 2)
        self.assertEqual(self.hook.send.await_count, 2)

    async def test_new_window_after_rejected_notice(self):
        e = await live.LiveFlow.one_room(self)
        self.ch.comments = [comment(sf(self.t + 5), "문을 향해 달린다.")]
        self.t = e.rooms[0].deadline + 5
        send = self.ch.send.side_effect

        async def fail_notice(content, **kw):
            if "지문 접수" in content:
                self.ch.send.side_effect = send
                raise limited(125)
            return await send(content, **kw)

        self.ch.send.side_effect = fail_notice
        n = await self.run_one(e.eid)
        r = n.rooms[0]
        self.assertGreaterEqual(r.retry, self.t + 125)
        self.t = r.retry
        n = await self.run_one(e.eid)
        self.hook.send.assert_awaited_once()
        self.assertEqual(n.rooms[0].deadline, self.t + n.rooms[0].span)
        self.rp.free._request.assert_awaited_once()

    async def test_unchanged_ticket_needs_no_history_on_next_scan(self):
        tickets = self.bot.ops.tickets
        self.bot.ops.cfg["category"] = 55
        self.g.text_channels = [self.news]
        self.news.category_id = 55
        self.news.last_message_id = 501
        self.news.history = Mock(
            side_effect=lambda **kw: items([NS(id=501, author=self.bot.user)])
        )
        await tickets.recover(True)
        tickets.next_scan = 0
        await tickets.recover()
        self.news.history.assert_called_once()
        self.news.last_message_id = 502
        tickets.next_scan = 0
        await tickets.recover()
        self.assertEqual(self.news.history.call_count, 2)
