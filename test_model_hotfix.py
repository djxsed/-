"""가짜 모델·메시지 및 격리된 TEST_PG_DSN 전용 회귀 시험."""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from test_dual import CONFIG, chat, rp_for
from test_event_recovery import payload
from test_events import OUTPUT, START, EventCase, comment, result, sf

from ai import Notice, obj
from operations import ui
from operations.models import Router
from roleplay.event_ai import STR, fixed_model
from roleplay.event_engine import PAUSED
from roleplay.providers import (
    FREE_MODEL,
    FREE_MODELS,
    FREE_ROUTER,
    READERS,
    OpenRouter,
    chat_request,
    normalize,
)
from roleplay.settings import Options
from service import Config

GPT = "gpt-6-luna"


def reply(text):
    out = chat(None)
    out["choices"][0]["message"]["content"] = text
    return out


def ops_for(rp):
    o = NS(bot=NS(rp=rp), cfg={}, pool=None, warn=AsyncMock())
    o.router = Router(o)
    rp.ops = o
    return o


class Provider(IsolatedAsyncioTestCase):
    def test_key_normalization_and_bad_model_isolation(self):
        cfg = Config.load(
            dict(
                DISCORD_TOKEN="discord",
                GUILD_ID="1010101010101010",
                FORUM_CHANNEL_ID="1010101010101011",
                QA_CHANNEL_ID="1010101010101012",
                STAFF_CHANNEL_ID="1010101010101013",
                OPENROUTER_API_KEY=' "Authorization: Bearer test-reader" ',
                OPENAI_API_KEY="Bearer 'test-writer'",
            )
        )
        self.assertEqual(
            (cfg.openrouter_key, cfg.api_key), ("test-reader", "test-writer")
        )
        env = {
            "DATABASE_URL": "postgresql://localhost/existing",
            "WALLET_LOCK_ID": "ABC",
            "SPONSOR_MODEL": "unavailable",
            "NPC_MODELS": json.dumps([GPT, GPT, "unavailable"]),
        }
        opts = Options.startup(cfg, env)
        self.assertEqual(
            (opts.dsn, opts.wallet_lock, opts.models, opts.sponsor),
            (env["DATABASE_URL"], "abc", (GPT,), ""),
        )
        for value in ("obsolete", "[]", "[invalid", ",,,"):
            opts = Options.startup(cfg, dict(env, NPC_MODELS=value))
            self.assertEqual((opts.dsn, opts.models), (env["DATABASE_URL"], ()))

    async def test_no_key_is_not_consent_to_pay(self):
        rp = rp_for(AsyncMock(), replace(CONFIG, openrouter_key=""))
        o = ops_for(rp)
        for feature in ("event", "ticket", "server", "summary", "review", "meeting"):
            self.assertEqual(o.router.default(feature), FREE_MODEL)
            self.assertIs(o.router.client(feature, GPT), rp.clients[GPT])
        with self.assertRaisesRegex(Notice, "OPENROUTER_API_KEY"):
            o.router.client("event", FREE_MODELS[0])
        data = {"질문": "유지"}
        self.assertIs(await o.router.organize("요약", data), data)
        self.assertIn("OPENROUTER_API_KEY", o.warn.await_args.args[0])
        rp.db.assert_not_called()
        rp = rp_for(AsyncMock(), replace(CONFIG, api_key=""))
        o = ops_for(rp)
        with self.assertRaisesRegex(Notice, "OPENAI_API_KEY"):
            fixed_model(rp, GPT)
        with self.assertRaisesRegex(Notice, "OPENAI_API_KEY"):
            o.router.client("reader", GPT)

    async def test_catalog_cached_exact_never_uses_router(self):
        rp = rp_for()
        session = MagicMock()
        rp.free.session = session
        res = session.get.return_value.__aenter__.return_value
        res.status = 200
        res.json = AsyncMock(
            return_value={"data": [{"id": READERS[2]}, {"id": "test/paid"}]}
        )
        order = await rp.free.available_order(READERS)
        self.assertEqual(order, (READERS[2], FREE_ROUTER))
        self.assertEqual(await rp.free.available_order(FREE_MODELS), (FREE_ROUTER,))
        session.get.assert_called_once()
        self.assertFalse(session.get.call_args.kwargs["allow_redirects"])
        rp.free._post = AsyncMock(return_value=(200, chat(OUTPUT), {}))
        self.assertEqual((await rp.free._request(payload()))["_model"], FREE_ROUTER)
        self.assertEqual(
            chat_request(payload(), FREE_ROUTER)["provider"]["max_price"]["prompt"], 0
        )
        rp.free.order = (FREE_MODELS[1],)
        self.assertEqual((await rp.free._request(payload()))["_model"], FREE_MODELS[1])
        other = payload()
        other["text"]["format"]["name"] = "npc_scene"
        with self.assertRaises(Notice):
            chat_request(other, FREE_ROUTER)

    async def test_catalog_outage_and_free_pool(self):
        rp = rp_for()
        rp.free.session = MagicMock()
        rp.free.session.get.side_effect = TimeoutError()
        o = ops_for(rp)
        calls = []

        async def post(c, p, mid):
            body = chat_request(p, mid)
            self.assertEqual(set(body["provider"]["max_price"].values()), {0})
            calls.append(mid)
            if mid in READERS:
                return 404, {}, {}
            return (
                200,
                reply(
                    [
                        {"type": "text", "text": "결정한 내용은 "},
                        {"type": "text", "text": "없음"},
                    ]
                ),
                {},
            )

        with patch.object(OpenRouter, "_post", post):
            data = await o.router.organize("제안", {"집계": 5, "비고": "미정"})
        self.assertEqual(calls, [*READERS, FREE_MODELS[0]])
        self.assertEqual(data, {"집계": 5, "자료_정리": "결정한 내용은 없음"})
        o.warn.assert_not_called()

    async def test_account_error_stops_free_rotation_and_does_not_leak(self):
        for status in (401, 403, 429):
            rp = rp_for()
            rp.free.session = object()
            o = ops_for(rp)
            message = {
                "error": {
                    "message": "secret-test",
                    "metadata": {"limit_source": "openrouter_free_tier_daily"},
                }
            }
            source = {"자료": "private-doc"}
            with patch.object(
                OpenRouter, "_post", AsyncMock(return_value=(status, message, {}))
            ) as post:
                self.assertIs(await o.router.organize("회의", source), source)
                post.assert_awaited_once()
            warning = o.warn.await_args.args[0]
            self.assertIn(str(status), warning)
            self.assertNotIn("secret-test", warning)
            self.assertNotIn("private-doc", warning)

    async def test_retired_id_and_timeout_use_free_candidates(self):
        rp = rp_for()
        rp.free._post = AsyncMock(
            side_effect=[
                (400, {"error": {"message": "not a valid model ID"}}, {}),
                (200, chat(OUTPUT), {}),
            ]
        )
        self.assertEqual((await rp.free._request(payload()))["_model"], FREE_MODELS[1])
        rp.free.session = object()
        o = ops_for(rp)
        o.router.ask = AsyncMock(
            side_effect=[
                Notice("OpenRouter 504 · 응답 시간 초과"),
                {"answer": "정리 완료"},
            ]
        )
        self.assertEqual(await o.router.read_brief("진단", {}), "정리 완료")
        self.assertEqual(
            [call.kwargs["exact"] for call in o.router.ask.await_args_list],
            [READERS[0], FREE_MODEL],
        )

    def test_plain_text_only_in_reader(self):
        schema = obj(answer=STR)
        with self.assertRaises(ValueError):
            normalize(reply("그냥 설명"), schema)
        for text in (
            '{"answer": "일부',
            '{"answer":"a","answer":"b"}',
            "<think>내부</think>답",
            "",
            '{"summary":4}',
        ):
            with self.assertRaises(ValueError):
                normalize(reply(text), schema, reader=True)
        with self.assertRaises(Notice):
            normalize(chat({"answer": "일부"}, "length"), schema, reader=True)
        data = normalize(chat({"summary": "회의 요지"}), schema, reader=True)
        self.assertIn("회의 요지", str(data))

    async def test_event_slot_independent_of_busy_background(self):
        rp = rp_for()
        o = ops_for(rp)
        rp.free._request = AsyncMock(return_value=result(OUTPUT))
        async with (
            o.router.read_slots,
            o.router.slow,
            o.router.slow,
            o.router.slots,
            o.router.slots,
            o.router.slots,
            o.router.slots,
        ):
            async with asyncio.timeout(1):
                await o.router.request("event", payload())
        rp.free._request.assert_awaited_once()


class Live(EventCase):
    async def test_restore_event_defaults_and_explicit_backup(self):
        e = await self.draft()
        await self.en.setup(self.i, 모델="중위")
        await self.en.change_model(self.i, e.eid, "하위")
        await self.en.change_model(self.i, e.eid, "서버 기본")
        current = await self.db.get(e.eid)
        self.assertEqual(current.model, "gpt-6.1-terra")
        self.assertFalse(current.model_locked)
        o = self.bot.ops
        await o.models(self.i, "event", FREE_MODEL, GPT)
        self.assertIn("대체 하위", self.en.model_label(current))
        self.rp.free._request = AsyncMock(side_effect=Notice("OpenRouter 401"))
        client = self.rp.clients[GPT]
        client._request = AsyncMock(return_value=result(OUTPUT))
        await o.router.request("event", payload(), original=current.model)
        client._request.assert_awaited_once()
        self.assertEqual(await self.rp.db.balance(self.i.user.id), 0)

    async def test_admin_paid_reader_without_free_key_and_cost(self):
        o = self.bot.ops
        self.i.user.guild_permissions.administrator = False
        with self.assertRaises(Notice):
            await o.setup(self.i, 정리모델=GPT)
        self.i.user.guild_permissions.administrator = True
        self.rp.free = None
        client = self.rp.clients[GPT]
        client._request = AsyncMock(return_value=result({"answer": "일정 미정"}))
        await o.setup(self.i, 정리모델=GPT)
        self.assertIn(GPT, ui.reader_text(o))
        self.assertIn(GPT, await self.en.bulletins.summary())
        self.assertEqual(o.router.readers(), (GPT,))
        await o.test(self.i, "reader")
        client._request.assert_awaited_once()
        self.assertEqual(client._request.await_args.args[0]["model"], GPT)
        self.assertGreater((await self.rp.db.totals())["operations"], 0)
        self.assertEqual(await self.rp.db.balance(self.i.user.id), 0)
        await o.setup(self.i, 정리모델="off")
        self.assertEqual(o.router.readers(), ())

    async def test_title_edit_and_paid_resume_preserve_failed_turn(self):
        e = await self.begin()
        r = e.rooms[0]
        self.t = START + 430
        self.chans[r.thread].comments = [comment(sf(START + 80), "발소리에 멈췄다.")]
        async with self.db.claim(e.eid) as (saved, save):
            saved.rooms[0].retry = PAUSED
            saved.rooms[0].failures = 3
            await save()
        await self.en.revise(self.i, e.eid, 제목="바뀐 제목")
        updated = await self.run_one(e.eid)
        self.assertEqual(updated.rooms[0].retry, PAUSED)
        await self.en.resume(self.i, e.eid, 모델=GPT, 남은분=30)
        client = self.rp.clients[GPT]
        client._request = AsyncMock(side_effect=self.request)
        updated = await self.run_one(e.eid)
        self.assertEqual(updated.rooms[0].turns, 2)
        self.assertEqual(updated.recruitment, e.recruitment)
        self.assertEqual(updated.participants, e.participants)
        self.assertTrue(updated.model_locked)
        self.assertEqual(updated.model, GPT)
        self.assertTrue(client._request.await_count)
        self.assertTrue(
            any("발소리에" in str(call) for call in client._request.await_args_list)
        )

    async def test_recover_idle_notice_without_duplicate_or_skipping_input(self):
        e = await self.begin()
        r = e.rooms[0]
        self.t = r.deadline + 4
        ch = self.chans[r.thread]
        send = ch.send.side_effect

        async def lost(*args, **kwargs):
            await send(*args, **kwargs)
            ch.send.side_effect = send
            raise OSError()

        ch.send.side_effect = lost
        n = await self.run_one(e.eid)
        self.assertTrue(n.rooms[0].pending["idle"])
        sent = max(ch.messages)
        until = n.rooms[0].pending["deadline"]
        ch.comments = [comment(sf(self.t + 20), "늦지 않게 반응했다.")]
        self.t += 61
        await self.en.open()
        n = await self.run_one(e.eid)
        self.assertEqual(
            (n.rooms[0].after, n.rooms[0].deadline, n.rooms[0].idle), (sent, until, 1)
        )
        self.assertEqual(sent, max(ch.messages))
        self.t = until + 4
        n = await self.run_one(e.eid)
        self.assertEqual(n.rooms[0].turns, 2)
        self.assertIn("늦지 않게", str(self.payloads))

    async def test_confirm_deleted_previous_source_requires_404(self):
        e = await self.begin()
        async with self.db.claim(e.eid) as (saved, save):
            r = saved.rooms[0]
            r.source = {"thread": 12345, "forum": r.forum, "hook": 0}
            r.retry = PAUSED
            r.failures = 1
            await save()
        self.bot.fetch_channel = AsyncMock(return_value=object())
        with self.assertRaises(Notice):
            await self.en.resume(self.i, e.eid, 삭제확인=True)
        self.bot.fetch_channel.side_effect = discord.Forbidden(
            NS(status=403, reason="no"), "no"
        )
        with self.assertRaises(Notice):
            await self.en.resume(self.i, e.eid, 삭제확인=True)
        self.assertTrue((await self.db.get(e.eid)).rooms[0].source)
        self.bot.fetch_channel.side_effect = discord.NotFound(
            NS(status=404, reason="gone"), "gone"
        )
        await self.en.resume(self.i, e.eid, 삭제확인=True)
        n = await self.db.get(e.eid)
        self.assertFalse(n.rooms[0].source)
        self.assertEqual(n.rooms[0].thread, e.rooms[0].thread)
        self.assertEqual(n.recruitment, e.recruitment)
