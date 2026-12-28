"""로컬 HTTP 모의 서버, 폐기용 PostgreSQL과 Discord 가짜 채널로만 실행한다."""

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

import discord
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

import test_event_live as live
from bot import make_web, run_discord
from discord_traffic import DiscordTraffic, retry_seconds
from roleplay import recruitment
from test_events import EventCase, comment, items, sf


def limited(seconds=120):
    return discord.HTTPException(
        NS(status=429, reason="limited", headers={"Retry-After": str(seconds)}),
        "limited",
    )


class LoginTests(IsolatedAsyncioTestCase):
    async def test_login_429_propagates_once(self):
        guard = DiscordTraffic(None, 1)
        seen = []

        async def me(request):
            seen.append(request.path)
            return web.Response(status=429, text="temporarily blocked")

        app = web.Application()
        app.router.add_get("/users/@me", me)
        async with (
            TestServer(app) as server,
            discord.Client(
                intents=discord.Intents.none(), http_trace=guard.trace
            ) as bot,
        ):
            bot.connect = AsyncMock()
            with (
                patch.object(
                    discord.http.Route, "BASE", str(server.make_url("")).rstrip("/")
                ),
                self.assertRaises(discord.HTTPException) as err,
            ):
                await asyncio.wait_for(run_discord(bot, "test-token"), 2)
            self.assertEqual(err.exception.status, 429)
            self.assertEqual(seen, ["/users/@me"])
            self.assertEqual(guard.calls, 1)
            self.assertEqual(guard.counts["limits"], 1)
            bot.connect.assert_not_awaited()

    async def test_health_is_actual_gateway_state(self):
        b = NS(connected=False, is_ready=lambda: True, is_closed=lambda: False)
        async with TestClient(TestServer(make_web(b))) as http:
            for path in ("/", "/healthz", "/readyz"):
                self.assertEqual((await http.get(path)).status, 503)
            self.assertEqual((await http.get("/livez")).status, 200)
            b.connected = True
            self.assertEqual((await http.get("/healthz")).status, 200)

    async def test_no_added_spacing_or_global_wait(self):
        g = DiscordTraffic(None, 1)
        params = NS(
            headers={"Authorization": "Bot mock"},
            method="GET",
            url=NS(path="/users/@me"),
        )
        ctx = NS()
        with patch("asyncio.sleep", new_callable=AsyncMock) as sleep:
            for _ in range(40):
                await g.before(None, ctx, params)
            await g.after(None, ctx, NS(response=NS(status=429)))
            await g.before(None, ctx, params)
            await g.before(None, NS(), NS(headers={}))
            sleep.assert_not_awaited()
        self.assertEqual(g.calls, 41)
        self.assertEqual(retry_seconds(limited(160.2)), 161)
        self.assertEqual(retry_seconds(NS()), 0)


class Integration(EventCase):
    async def test_legacy_pause_ignored_and_changed_commands_only(self):
        self.bot.tree.sync = AsyncMock()
        await self.bot.traffic.sync(self.bot)
        pool = self.rp.db.pool
        await pool.execute(
            "ALTER TABLE academy_private.discord_runtime ADD COLUMN IF NOT EXISTS pause_until timestamptz"
        )
        await pool.execute(
            "UPDATE academy_private.discord_runtime SET pause_until=now()+interval '3 hours' WHERE guild=$1",
            self.g.id,
        )
        second = DiscordTraffic(self.rp.db, self.g.id)
        await asyncio.wait_for(second.sync(self.bot), 2)
        self.bot.tree.sync.assert_awaited_once()
        self.bot.tree.remove_command("질문", guild=self.bot.server)
        await asyncio.wait_for(second.sync(self.bot), 2)
        self.assertEqual(self.bot.tree.sync.await_count, 2)

    async def test_scheduled_event_starts_while_sync_blocked(self):
        e = await self.draft()
        await self.en.click(self.i, e.eid, e.version, "accept")
        e = await self.run_one(e.eid)
        self.t = e.start - 1
        self.news.fetch_message.reset_mock()
        await recruitment.restore_board(self.en, e)
        self.news.fetch_message.assert_not_awaited()
        self.t = e.start
        self.en.scan_at = self.t + 5
        self.en.next_check = self.t + 45
        self.bot.is_ready = Mock(return_value=True)
        self.bot.ops.ready = Mock()
        entered, done = asyncio.Event(), asyncio.Event()

        async def blocked(**kw):
            entered.set()
            await asyncio.Event().wait()

        self.bot.tree.sync = AsyncMock(side_effect=blocked)
        run = self.en.run

        async def observe(eid):
            await run(eid)
            done.set()

        self.en.run = observe
        self.addAsyncCleanup(self.bot.traffic.close)
        self.addAsyncCleanup(self.en.close)
        await self.bot.on_ready()
        await self.bot.on_ready()
        await asyncio.wait_for(entered.wait(), 2)
        await asyncio.wait_for(done.wait(), 5)
        self.assertFalse(self.bot.traffic.sync_task.done())
        self.bot.tree.sync.assert_awaited_once()
        current = await self.db.get(e.eid)
        self.assertEqual(current.state, "live")
        self.assertTrue(current.rooms[0].turns)
        self.assertIn(177, current.participants)

    async def test_restart_board_read_releases_event_for_turn(self):
        e = await live.LiveFlow.one_room(self)
        original = self.news.fetch_message.side_effect

        async def read(mid):
            async with self.db.claim(e.eid) as (running, save):
                self.assertEqual(running.state, "live")
            return original(mid)

        self.news.fetch_message.side_effect = read
        self.subs.append(NS(id=509, bot=False))
        await recruitment.restore_board(self.en, e)
        self.assertIn(509, (await self.db.get(e.eid)).participants)

    async def test_sigterm_releases_owned_claim(self):
        e = await self.draft()
        loop = asyncio.get_running_loop()
        stop = None

        def capture(_signal, callback):
            nonlocal stop
            stop = callback

        async def start(_token):
            async with self.db.claim(e.eid):
                loop.call_soon(stop)
                await asyncio.Event().wait()

        with (
            patch.object(loop, "add_signal_handler", side_effect=capture),
            patch.object(loop, "remove_signal_handler"),
        ):
            await asyncio.wait_for(run_discord(NS(start=start), "test"), 2)
        async with self.db.claim(e.eid) as (saved, _):
            self.assertEqual(saved.eid, e.eid)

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
