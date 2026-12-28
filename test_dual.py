"""공급자 격리, 요금표, 버튼, 정보 범위 및 PostgreSQL 원장 검증. 외부 API를 호출하지 않는다."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, TestCase, skipUnless
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote, urlsplit

import aiohttp
import discord
from aiohttp import web
from aiohttp.test_utils import TestServer
from test_bot import PASS, post
from test_bot import interaction as school
from test_npc import ONE, SOL, USAGE, event, interaction, make_scene, result

from ai import AI, SCHEMAS, Notice, numeric_issues
from bot import LevelView
from roleplay.commands import Roleplay
from roleplay.play import actors
from roleplay.providers import FREE_MODEL, FREE_MODELS, OpenRouter, chat_request, normalize
from roleplay.rates import MODELS, PRICES, UNIT, calculate
from roleplay.settings import Options
from roleplay.storage import Store, WalletMismatch
from rules import Rules
from service import Config, Service

CONFIG = Config("mock", "mock-api", 1, 2, 3, 4, openrouter_key="mock-gemma")
OPTS = Options("", {18: "학교"})
RULES = Rules("검사전용규칙", "질문전용설정")


def chat(content, reason="stop"):
    return {
        "choices": [{"finish_reason": reason, "message": {"content": json.dumps(content)}}],
        "usage": {"prompt_tokens": 91, "completion_tokens": 44},
    }


def rp_for(db=None, cfg=CONFIG, options=OPTS):
    return Roleplay(Service(cfg, AI(None, cfg.api_key, cfg.model, RULES)), options, db)


def button(panel, name, value=None):
    return next(b for b in panel.children if b.name == name and (value is None or b.value == value))


async def menu(rp, i, mid, kind="review"):
    if kind == "review":
        await rp.select_school(i, tier="하위")
        panel = i.response.edit_message.await_args.kwargs["view"]
    elif kind == "qa":
        i.channel_id = CONFIG.qa
        await rp.select_school(i, question="학교 이름은?")
        panel = i.response.send_message.await_args.kwargs["view"]
    else:
        await rp.start(i, "하린", "문 앞")
        panel = i.response.send_message.await_args.kwargs["view"]
    await button(panel, "model", mid).callback(i)
    return panel


class Models(TestCase):
    def test_environment_without_openai(self):
        env = {"DISCORD_TOKEN": "mock", "OPENROUTER_API_KEY": "key_not_logged"}
        for n, k in enumerate(
            ("GUILD_ID", "FORUM_CHANNEL_ID", "STAFF_CHANNEL_ID", "QA_CHANNEL_ID")
        ):
            env[k] = str(123456789012345 + n)
        cfg = Config.load(env)
        self.assertEqual(cfg.api_key, "")
        self.assertNotIn("key_not_logged", repr(cfg))
        self.assertEqual(tuple(rp_for(cfg=cfg).clients), (FREE_MODEL,))

    def test_only_four_paid_and_markup(self):
        prices = {
            "gpt-6.3-astra": (8800000, 440000, 11000000, 22000000, 44000000),
            SOL: (2200000, 110000, 2750000, 5500000, 11000000),
            "gpt-6.1-terra": (1100000, 55000, 1375000, 2750000, 5500000),
            "gpt-6-luna": (110000, 11000, 137500, 275000, 550000),
        }
        self.assertEqual(set(prices), set(MODELS))
        self.assertEqual(set(prices), set(PRICES))
        for model, expected in prices.items():
            for read, short, long, idx in ((0, 0, 0, 0), (1, 0, 0, 1), (0, 1, 0, 2), (0, 0, 1, 3)):
                u = {
                    "input_tokens": UNIT,
                    "output_tokens": UNIT,
                    "input_tokens_details": {
                        "cached_tokens": read * UNIT,
                        "cache_write_tokens": (short + long) * UNIT,
                        "cache_write_tokens_details": {
                            "ttl_30m_tokens": short * UNIT,
                            "ttl_12h_tokens": long * UNIT,
                        },
                    },
                }
                cost = calculate(model, u, 1000)
                self.assertEqual(cost.debit, (expected[idx] + expected[4]) * 1000)
        with self.assertRaises(ValueError):
            Options.load(CONFIG, {"NPC_MODELS": "not-a-model"})

    def test_bad_paid_settings_keep_only_free_with_valid_forums(self):
        opts = Options.startup(
            CONFIG,
            {
                "NPC_FORUM_IDS": "222222222222222222:학교",
                "DATABASE_URL": "bad",
                "NPC_BANK_INFO": "bank",
            },
        )
        self.assertFalse(opts.dsn or opts.bank)
        self.assertEqual(opts.forums, {222222222222222222: "학교"})

    def test_supabase_uri_placeholder(self):
        password = "a@/ 한글!+:?#%7z"
        dsn = "postgresql://postgres.test:[YOUR-PASSWORD]@aws-0-region.pooler.supabase.com:5432/postgres"
        opt = Options.load(CONFIG, {"DATABASE_URL": dsn, "SUPABASE_DB_PASSWORD": password})
        self.assertEqual(unquote(urlsplit(opt.dsn).password), password)
        self.assertNotIn("postgres.", repr(opt))
        with self.assertRaises(ValueError):
            Options.load(CONFIG, {"DATABASE_URL": dsn})

    def test_skill_rules_preserved(self):
        skill = dict(
            name="안개",
            kind="normal",
            power=1,
            cooldown=None,
            actual_power=None,
            reduction_limit=None,
            increase=None,
            increases=[],
            duration=None,
            summons=[],
            effects=["utility"],
        )

        def inspect(**kw):
            return numeric_issues("중위", dict(PASS, skills=[{**skill, **kw}]))

        self.assertFalse(inspect())
        self.assertIn("실질", str(inspect(effects=["utility", "healing"])))
        self.assertIn("한계", str(inspect(effects=["attack_reduction"])))
        self.assertIn(
            "30지문", str(inspect(effects=["attack_reduction"], reduction_limit=6, cooldown=29))
        )
        self.assertFalse(inspect(effects=["attack_reduction"], reduction_limit=6, cooldown=30))

    def test_free_config_and_shapes(self):
        scene = make_scene()
        scene.model = FREE_MODEL
        scene.cast = actors("하린/2/0", 1, 1)
        payload = scene.payload("인사")
        schema = payload["text"]["format"]["schema"]
        body = chat_request(payload)
        self.assertEqual(FREE_MODELS[0], "google/gemma-4-31b-it:free")
        self.assertEqual(body["model"], FREE_MODELS[0])
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(
            body["provider"],
            {"allow_fallbacks": True, "max_price": {"prompt": 0, "completion": 0, "request": 0}},
        )
        self.assertNotIn("models", body)
        self.assertIn('"minItems":2', body["messages"][0]["content"])
        self.assertIn("빈 배열", str(body))
        with self.assertRaises(ValueError):
            normalize(chat(ONE), schema)
        with self.assertRaises(Notice):
            normalize(chat(PASS, "length"), schema)
        with self.assertRaises(Notice):
            chat_request(make_scene().payload("인사"))

    def test_reject_incomplete_or_malformed_reviews(self):
        for invalid in [
            {"passed": True},
            dict(PASS, stats={}),
            dict(PASS, skills=[{}]),
            dict(PASS, stats={**PASS["stats"], "힘": False}),
            dict(PASS, stats={**PASS["stats"], "힘": float("nan")}),
            dict(PASS, semantic_issues=""),
            dict(PASS, ignored=[]),
        ]:
            with self.assertRaises(ValueError):
                normalize(chat(invalid), SCHEMAS["review_numeric"])
        data = chat({})
        data["choices"][0]["message"]["content"] = '{"answer":"a","answer":"b"}'
        with self.assertRaises(ValueError):
            normalize(data, SCHEMAS["qa"])
        data["choices"][0]["message"]["content"] = '```json\n{"answer":"답변"}\n```'
        self.assertIn("답변", str(normalize(data, SCHEMAS["qa"])))

    def test_free_error_in_success_status(self):
        with self.assertRaisesRegex(Notice, "한도"):
            normalize({"error": {"code": 429, "message": "internal"}}, SCHEMAS["qa"])

    def test_legacy_key_alone_cannot_enable_free(self):
        env = {"DISCORD_TOKEN": "fake", "CEREBRAS_API_KEY": "unused", "OPENAI_API_KEY": "secret"}
        for n, k in enumerate(
            ("GUILD_ID", "FORUM_CHANNEL_ID", "STAFF_CHANNEL_ID", "QA_CHANNEL_ID")
        ):
            env[k] = str(123456789012345 + n)
        cfg = Config.load(env)
        self.assertFalse(cfg.openrouter_key)
        self.assertFalse(rp_for(cfg=cfg).free)
        self.assertEqual(cfg.api_key, "secret")
        with self.assertRaisesRegex(ValueError, "OPENROUTER_API_KEY"):
            Config.load({**env, "OPENAI_API_KEY": ""})


class Users(IsolatedAsyncioTestCase):
    async def test_openrouter_requests_for_all_tasks(self):
        calls = []

        async def handle(req):
            self.assertEqual(req.headers["Authorization"], "Bearer fake-free")
            body = await req.json()
            calls.append(body)
            self.assertEqual(body["model"], FREE_MODELS[0])
            self.assertEqual(body["messages"][0]["role"], "system")
            self.assertEqual(body["response_format"], {"type": "json_object"})
            self.assertEqual(body["max_tokens"], [3500, 1600, 1600][len(calls) - 1])
            self.assertNotIn("prompt_cache_key", body)
            self.assertNotIn("max_completion_tokens", body)
            content = [PASS, {"answer": "2054년"}, ONE][len(calls) - 1]
            return web.json_response(chat(content))

        app = web.Application()
        app.router.add_post("/v1/chat/completions", handle)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            with patch(
                "roleplay.providers.OPENROUTER_URL", str(server.make_url("/v1/chat/completions"))
            ):
                c = OpenRouter(session, "fake-free", RULES)
                self.assertTrue((await c.review(1, "중위", "신청서")).passed)
                self.assertEqual(await c.answer(19, "언제?"), "2054년")
                s = make_scene()
                s.model = FREE_MODEL
                rp = rp_for()
                rp.engine.free = c
                await rp.engine.turn(s, 200, "학생증을 꺼낸다.")
                self.assertEqual((s.turns, s.spent, s.note), (1, 0, ONE["note"]))
                self.assertIn("-# \u3000손을 든다.", s.channel.send.await_args.args[0])
        self.assertEqual(len(calls), 3)
        self.assertIn("semantic_issues", str(calls[0]))
        self.assertNotIn("검사전용규칙", str(calls[1:]))
        self.assertNotIn("질문전용설정", str(calls[2]))
        self.assertEqual(calls[2]["reasoning"], {"enabled": False})

    async def test_openrouter_limit_never_falls_back_or_touches_wallet(self):
        requests = []

        async def reject(req):
            requests.append((await req.json())["model"])
            return web.json_response(
                {
                    "error": {
                        "code": 429,
                        "metadata": {"limit_source": "openrouter_free_tier_daily"},
                    }
                },
                status=429,
            )

        app = web.Application()
        app.router.add_post("/limit", reject)
        db = AsyncMock()
        rp = rp_for(db)
        s = make_scene()
        s.model = FREE_MODEL
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            rp.free.session = session
            with (
                patch("roleplay.providers.OPENROUTER_URL", str(server.make_url("/limit"))),
                patch.object(AI, "_request", new=AsyncMock()) as paid,
            ):
                with self.assertRaisesRegex(Notice, "한도"):
                    await rp.engine.turn(s, 150, "안녕")
                with self.assertRaisesRegex(Notice, "한도"):
                    await rp.free.review(1, "하위", "신청서")
                self.assertEqual(requests, [FREE_MODELS[0], FREE_MODELS[0]])
                paid.assert_not_awaited()
                self.assertFalse(db.mock_calls)
                s.channel.send.assert_not_awaited()

    async def test_invalid_gemma_does_not_pass_or_spend(self):
        async def handle(req):
            return web.json_response(chat({"passed": True, "issues": []}))

        app = web.Application()
        app.router.add_post("/mock", handle)
        db = AsyncMock()
        rp = rp_for(db)
        i = school()
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            rp.free.session = session
            with patch("roleplay.providers.OPENROUTER_URL", str(server.make_url("/mock"))):
                view = await menu(rp, i, FREE_MODEL)
                self.assertIn("무료 모델", view.text())
                self.assertNotIn("Gemma", view.text())
                self.assertIn("OpenRouter", view.text())
                with self.assertRaisesRegex(Notice, "형식"):
                    await button(view, "confirm").callback(i)
        self.assertFalse(db.mock_calls or rp.free.cache or rp.service.quota.history)
        i.channel.fetch_message.return_value.add_reaction.assert_not_awaited()
        i.channel.send.assert_not_awaited()

    async def test_disconnected_db_disables_all_paid_flows(self):
        base = rp_for().service
        with patch.object(Store, "open", side_effect=OSError()):
            rp = await Roleplay.open(base, replace(OPTS, dsn="mock"))
        self.assertEqual(list(rp.clients), [FREE_MODEL])
        i = school()
        for fun, args in ((rp.wallet, ()), (rp.order, (5000, "직접입금"))):
            with self.assertRaisesRegex(Notice, "지갑 연결"):
                await fun(i, *args)
        p = await menu(rp, i, FREE_MODEL)
        self.assertFalse(p.paid)

    async def test_owner_only_stale_confirmation_and_free_scene(self):
        db = AsyncMock()
        rp = rp_for(db)
        i = interaction(make_scene())
        i.guild_id = 1
        i.channel.send.return_value = NS(id=135)
        p = await menu(rp, i, FREE_MODEL, "npc")
        self.assertEqual(len(p.models), 5)
        self.assertEqual([len(row["components"]) for row in p.to_components()], [1, 4, 3, 2])
        stranger = school()
        self.assertFalse(await p.interaction_check(stranger))
        self.assertTrue(await p.interaction_check(i))
        stale = button(p, "confirm").value
        await button(p, "model", SOL).callback(i)
        self.assertIn("7.59", p.text())
        self.assertIn("다른 사람과 웹훅", p.text())
        self.assertIn("모두의 지문", button(p, "confirm").label)
        await p.choose(i, "confirm", stale)
        self.assertFalse(rp.engine.scenes)
        await button(p, "model", FREE_MODEL).callback(i)
        await button(p, "length", "하").callback(i)
        await button(p, "confirm").callback(i)
        s = rp.engine.scenes[19]
        self.assertEqual((s.model, s.start, s.limit), (FREE_MODEL, 135, 40))
        await rp.engine.message(event(s, 125))
        self.assertFalse(s.queue)
        self.assertFalse(db.mock_calls)
        await rp.engine.close()

    async def test_original_post_and_author_replies(self):
        i = school()
        rp = rp_for()

        def reply(mid, uid, content):
            return NS(
                author=NS(id=uid, bot=False),
                content=content,
                id=mid,
                edited_at=None,
                webhook_id=None,
                type=discord.MessageType.default,
            )

        replies = [
            reply(102, 99, "타인 비밀"),
            reply(103, 10, "과거사: 하람고에 왔다.\n[캐신끝]"),
            reply(104, 10, "이후 잡담"),
        ]
        i.channel.history.return_value.__aiter__.return_value = replies
        rp.free._request = AsyncMock(return_value=result(PASS))
        p = await menu(rp, i, FREE_MODEL)
        await button(p, "confirm").callback(i)
        body = rp.free._request.await_args.args[0]["input"][1]["content"]
        self.assertIn("하람고에 왔다", body)
        self.assertNotIn("타인 비밀", body)
        self.assertNotIn("이후 잡담", body)
        self.assertIn("통과", i.channel.send.await_args.args[0])

    async def test_cancel_and_origin(self):
        rp = rp_for(AsyncMock())
        i = school()
        rp.free._request = AsyncMock()
        p = await menu(rp, i, SOL)
        await button(p, "cancel").callback(i)
        view = LevelView(rp.service, i, rp)
        await view.choose(i, "오리진")
        rp.free._request.assert_not_awaited()
        self.assertFalse(rp.db.mock_calls)
        i.guild.get_channel.return_value.send.assert_awaited_once()


@skipUnless(os.getenv("TEST_PG_DSN"), "테스트 전용 PostgreSQL 연결이 필요합니다")
class Wallet(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.db = await Store.open(secrets.randbits(55), os.environ["TEST_PG_DSN"])
        self.rp = rp_for(self.db)
        self.i = school()
        self.i.id = 301
        self.uid = self.i.user.id
        self.rp.engine.estimate = AsyncMock(return_value=800)
        self.client = self.rp.clients[SOL]
        self.client._request = AsyncMock(return_value=result(PASS))
        order, _ = await self.db.order(self.uid, 5000, "bank")
        await self.db.bank_approve(order["memo"], 5000, 88)
        self.paid = calculate(SOL, USAGE, 1500).debit

    async def asyncTearDown(self):
        await self.rp.close()

    async def test_rls_and_no_public_tables(self):
        async with self.db.tx() as c:
            self.assertIsNone(await c.fetchval("select to_regclass('public.rp_wallet')"))
            self.assertEqual(
                await c.fetchval("""select count(*) from pg_class
                where relnamespace='academy_private'::regnamespace and relkind='r' and relrowsecurity
                and relname IN ('rp_installation','rp_wallet','rp_orders','rp_turns','rp_ledger','discord_login_retry')"""),
                6,
            )
            self.assertFalse(
                await c.fetchval("""select exists(select from pg_namespace n,
                 aclexplode(n.nspacl) a where n.nspname='academy_private' and a.grantee=0)""")
            )

    async def test_paid_review_once_across_double_click_and_cache(self):
        p = await menu(self.rp, self.i, SOL)
        self.client._request.assert_not_awaited()
        go = button(p, "confirm")
        await asyncio.gather(go.callback(self.i), go.callback(self.i))
        self.assertTrue(self.i.followup.send.await_args.kwargs["ephemeral"])
        self.assertNotIn("개인 사용", self.i.edit_original_response.await_args.kwargs["content"])
        self.i.id += 1
        p = await menu(self.rp, self.i, SOL)
        await button(p, "confirm").callback(self.i)
        self.client._request.assert_awaited_once()
        self.rp.engine.estimate.assert_awaited_once()
        self.assertIn("재사용", self.i.edit_original_response.await_args.kwargs["content"])
        b, h, rows, _ = await self.db.history(self.uid)
        self.assertEqual(
            (b, h, len(rows), rows[0]["kind"]), (5000 * UNIT - self.paid, 0, 2, "검사")
        )
        self.assertNotIn("이름: 별", str(rows))

    async def test_no_charge_edited_or_bad_response(self):
        self.i.channel.fetch_message.side_effect = [post(), post("다른 글")]
        p = await menu(self.rp, self.i, SOL)
        await button(p, "confirm").callback(self.i)
        self.assertFalse(self.client.cache)
        self.i.channel.fetch_message.side_effect = None
        self.i.id += 1
        self.client._request.return_value = result({})
        p = await menu(self.rp, self.i, SOL)
        with self.assertRaises(Notice):
            await button(p, "confirm").callback(self.i)
        self.i.channel.send.assert_not_awaited()
        self.assertEqual(await self.db.balance(self.uid), 5000 * UNIT)

    async def test_paid_qa_rollback_and_retry(self):
        self.client._request.return_value = result({"answer": "하람고등학교"})
        self.i.channel.send.side_effect = TimeoutError
        p = await menu(self.rp, self.i, SOL, "qa")
        with self.assertRaises(TimeoutError):
            await button(p, "confirm").callback(self.i)
        self.assertFalse(self.client.cache)
        self.assertFalse(self.rp.service.quota.history)
        self.assertEqual(await self.db.balance(self.uid), 5000 * UNIT)
        self.i.id += 1
        self.i.channel.send.side_effect = None
        p = await menu(self.rp, self.i, SOL, "qa")
        await button(p, "confirm").callback(self.i)
        b, h, rows, _ = await self.db.history(self.uid)
        self.assertEqual((b, h, rows[0]["kind"]), (5000 * UNIT - self.paid, 0, "질문"))
        self.assertEqual((await self.db.totals())["paid_help"], 6900000)

    async def test_independent_models_shared_quota(self):
        self.rp.free._request = AsyncMock(return_value=result(PASS))
        for model in [FREE_MODEL, SOL, FREE_MODEL]:
            self.i.id += 1
            p = await menu(self.rp, self.i, model)
            await button(p, "confirm").callback(self.i)
        self.i.id += 1
        p = await menu(self.rp, self.i, SOL)
        with self.assertRaisesRegex(Notice, "10분"):
            await button(p, "confirm").callback(self.i)
        self.client._request.assert_awaited_once()
        self.rp.free._request.assert_awaited_once()
        self.assertEqual(await self.db.balance(self.uid), 5000 * UNIT - self.paid)

    async def test_sponsored_review_does_not_spend_balance(self):
        rp = rp_for(self.db, options=replace(OPTS, sponsor=SOL))
        rp.clients[SOL]._request = AsyncMock(return_value=result(PASS))
        p = await menu(rp, self.i, SOL)
        self.assertFalse(p.paid)
        await button(p, "confirm").callback(self.i)
        self.assertEqual(await self.db.balance(self.uid), 5000 * UNIT)
        self.assertEqual((await self.db.totals())["review"], 6900000)
        i = interaction(make_scene())
        i.guild_id = 1
        npc = await menu(rp, i, SOL, "npc")
        self.assertTrue(npc.paid)

    async def test_guard_redeploy_correct_and_wrong_server(self):
        dsn = os.environ["TEST_PG_DSN"]
        lock_id = self.db.lock_id
        same = await Store.open(self.db.guild, dsn, lock_id)
        try:
            self.assertEqual(await same.balance(self.uid), 5000 * UNIT)
        finally:
            await same.pool.close()
        with self.assertRaises(WalletMismatch):
            await Store.open(self.db.guild, dsn, "wrong")
        with self.assertRaises(WalletMismatch):
            await Store.open(self.db.guild + 1, dsn, lock_id)
        self.assertEqual(await self.db.balance(self.uid), 5000 * UNIT)
        self.assertEqual(self.db.lock_id, lock_id)

    async def test_staff_can_copy_protection_code(self):
        self.i.channel_id = CONFIG.staff
        self.i.guild.owner_id = self.uid
        await self.rp.totals(self.i)
        self.assertIn(self.db.lock_id, self.i.edit_original_response.await_args.kwargs["content"])

    async def test_read_only_balance_audit(self):
        from pathlib import Path

        script = (Path(__file__).resolve().parents[1] / "roleplay" / "audit.sql").read_text(
            encoding="utf8"
        )
        await self.db.reserve(self.uid, 441, 7 * UNIT, SOL, 1500)
        async with self.db.tx() as c:
            rows = await c.fetch(script)
        record = next(r for r in rows if r["서버 ID"] == str(self.db.guild))
        self.assertEqual((record["원장 불일치"], record["예약 불일치"]), (0, 0))
        self.assertEqual((record["총 캐시"], record["예약 캐시"]), (5000, 7))

    async def test_http_gpt_billed_from_actual_usage(self):
        calls = []

        async def serve(req):
            data = await req.json()
            calls.append((req.path, data))
            self.assertEqual(req.headers["Authorization"], "Bearer mock-api")
            if req.path.endswith("/input_tokens"):
                return web.json_response({"input_tokens": 860})
            return web.json_response(
                {
                    **result(PASS),
                    "usage": {
                        "input_tokens": 860,
                        "output_tokens": 300,
                        "input_tokens_details": {
                            "cached_tokens": 400,
                            "cache_write_tokens": 260,
                            "cache_write_tokens_details": {
                                "ttl_30m_tokens": 260,
                                "ttl_12h_tokens": 0,
                            },
                        },
                    },
                }
            )

        app = web.Application()
        app.router.add_post("/v1/responses", serve)
        app.router.add_post("/v1/responses/input_tokens", serve)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            client = AI(session, "mock-api", SOL, RULES)
            rp = Roleplay(Service(CONFIG, client), OPTS, self.db)
            url = str(server.make_url("/v1/responses"))
            with patch("ai.URL", url), patch("roleplay.play.URL", url):
                p = await menu(rp, self.i, SOL)
                await button(p, "confirm").callback(self.i)
        self.assertEqual([r[0] for r in calls], ["/v1/responses/input_tokens", "/v1/responses"])
        self.assertEqual(calls[1][1]["model"], SOL)
        self.assertFalse(calls[1][1]["store"])
        # (200*2 + 400*0.1 + 260*2.5 + 300*10)*1.1*1500 = 6.7485 캐시
        self.assertEqual(await self.db.balance(self.uid), 5000 * UNIT - 6748500)
