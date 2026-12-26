"""외부 Discord나 결제에 접근하지 않는다. TEST_PG_DSN은 폐기할 로컬 PostgreSQL에만 지정한다."""

import asyncio
import os
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch
import discord
import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer
from ai import AI, Notice, obj
from roleplay.event_ai import STR
from roleplay.providers import FREE_MODEL
from roleplay.recruitment import reconcile, board, public_place
from roleplay.play import Scene, Actor
from operations import actions, records, knowledge
from operations.runtime import BUMP
from operations.tickets import trusted
from test_events import EventCase, items, result, comment
from test_dual import RULES


class Wire(IsolatedAsyncioTestCase):
    async def test_fragmented_gpt_and_auth(self):
        seen = []

        async def serve(req):
            body = await req.json()
            seen.append(body)
            self.assertTrue(req.headers["Authorization"].endswith("example"))
            if len(seen) > 1:
                return web.json_response(
                    {"error": {"message": "secret content"}}, status=401
                )
            return web.json_response(
                {
                    "status": "completed",
                    "output": [
                        {"type": "reasoning"},
                        {
                            "type": "message",
                            "content": [
                                {"type": "output_text", "text": v}
                                for v in ['{"answer":', '"확인"}']
                            ],
                        },
                    ],
                }
            )

        app = web.Application()
        app.router.add_post("/v1/responses", serve)
        async with TestServer(app) as server, aiohttp.ClientSession() as s:
            with patch("ai.URL", str(server.make_url("/v1/responses"))):
                client = AI(s, "example", "gpt-6-luna", RULES)
                self.assertEqual(await client.answer(5, "안녕"), "확인")
                with self.assertRaisesRegex(Notice, "401") as err:
                    await client.answer(5, "다른 질문")
                self.assertNotIn("secret content", str(err.exception))
        self.assertEqual(seen[0]["text"]["format"]["type"], "json_schema")
        self.assertFalse(seen[0]["store"])

    def test_signup_idempotence(self):
        e = NS(capacity=2, participants=[111], checked=[])
        reconcile(e, [111, 222, 333])
        self.assertEqual(e.participants, [111, 222])
        e.participants.remove(222)
        reconcile(e, [111, 222, 333])
        self.assertEqual(e.participants, [111])
        reconcile(e, [333])
        self.assertEqual(e.participants, [])
        self.assertEqual(
            public_place("헌티드-아카데미 채널 안에 포스트 생성"), "헌티드-아카데미"
        )

    def test_ticket_guard(self):
        d = [dict(body="신청 기간은 월요일부터 금요일까지입니다.")]
        ans = dict(
            answer="금요일까지입니다.",
            confident=True,
            source=1,
            quote="신청 기간은 월요일부터 금요일까지",
        )
        self.assertTrue(trusted(ans, d, "신청 기간"))
        self.assertFalse(trusted(ans, d, "신청 기간 변경해 줘"))
        self.assertFalse(
            trusted(dict(ans, quote="신청 기간은 토요일부터"), d, "신청 기간")
        )


class Ops(EventCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.o = self.bot.ops
        self.pool = self.rp.db.pool
        self.g.default_role = NS(id=self.g.id)
        self.g.text_channels = [self.staff, self.news]
        self.staff.name, self.news.name = "관리실", "모집"
        self.g.roles = [self.role, self.manager]
        self.staff.permissions_for.side_effect = lambda r: (
            discord.Permissions.none()
            if r == self.g.default_role
            else discord.Permissions.all()
        )
        self.staff.category_id = 34
        self.news.category_id = 55
        self.o.cfg = {}
        self.addAsyncCleanup(self.o.close)

    async def job(self, jid):
        return actions.unpack(
            await self.pool.fetchrow(
                "SELECT * FROM academy_events.jobs WHERE guild=$1 AND id=$2",
                self.g.id,
                jid,
            )
        )

    async def test_draft_migrate_restore_and_purge(self):
        e = await self.draft()
        self.assertEqual(await self.db.recent_titles(), [])
        self.assertFalse(
            await self.pool.fetchval(
                "SELECT 1 FROM academy_events.runs WHERE eid=$1", e.eid
            )
        )
        await self.pool.execute(
            "WITH m AS (DELETE FROM academy_events.drafts WHERE eid=$1 RETURNING *) INSERT INTO academy_events.runs SELECT * FROM m",
            e.eid,
        )
        await self.db.install()
        await self.db.install()
        self.assertTrue(
            await self.pool.fetchval(
                "SELECT 1 FROM academy_events.drafts WHERE eid=$1", e.eid
            )
        )
        self.assertIn("승인 대기", (await records.catalog(self.o, "미진행"))[0])
        reason = "미진행"

        async def remove():
            await records.remove(self.o, self.i, e.eid, reason, f"삭제 {e.eid}")

        with patch.object(self.staff, "send", AsyncMock(side_effect=OSError())):
            with self.assertRaises(Notice):
                await remove()
        self.assertEqual((await self.db.get(e.eid)).title, e.title)
        await remove()
        self.assertEqual(len(await records.catalog(self.o, "휴지통")), 1)
        with self.assertRaises(Notice):
            await records.trash_action(self.o, self.i, e.eid, f"영구삭제 {e.eid}")
        await records.trash_action(self.o, self.i, e.eid)
        self.assertEqual((await self.db.get(e.eid)).plot, e.plot)
        await remove()
        await self.pool.execute(
            "UPDATE academy_events.trash SET created=now()-interval '31 days' WHERE guild=$1",
            self.g.id,
        )
        with self.assertRaises(Notice):
            await records.trash_action(self.o, self.i, e.eid, "삭제")
        await records.trash_action(self.o, self.i, e.eid, f"영구삭제 {e.eid}")
        self.assertFalse(await records.catalog(self.o, "휴지통"))

    async def test_npc_flags_and_protection(self):
        await self.db.set_channels(0, 54)
        rid, cid = await self.db.begin_npc()
        await self.db.save_npc(
            rid, cid, "기숙사", ["봄"], ["세라"], "정원에서 봄과 세라가 만났다."
        )
        await self.en.post_reports()
        await records.flags(self.o, 123, rid, dict(canon=True, world=True))
        self.assertTrue(await self.o.kb.search("기숙사", "qa", local=False))
        with self.assertRaises(Notice):
            await records.remove(self.o, self.i, rid, "중복", f"삭제 {rid}")
        await records.flags(self.o, 123, rid, dict(canon=False, world=False))
        await records.remove(self.o, self.i, rid, "중복", f"삭제 {rid}")
        self.assertFalse(await self.db.summary(rid, 1))
        await records.trash_action(self.o, self.i, rid)
        self.assertEqual((await self.db.summary(rid, 1))["guests"], ["세라"])

    async def test_double_approval_and_send(self):
        b = dict(
            action="공지",
            summary="제안",
            dest=self.news.id,
            text="업데이트",
            proposal="제안 공지",
        )
        jid = await actions.create(self.o, "meeting", 123, b)
        j = await self.job(jid)
        with self.assertRaises(Notice):
            await actions.execute(self.o, j, self.i.user, "run")
        approved = await actions.execute(self.o, j, self.i.user, "approve")
        results = await asyncio.gather(
            *(actions.execute(self.o, approved, self.i.user, "run") for _ in range(2)),
            return_exceptions=True,
        )
        self.assertEqual(sum(isinstance(x, Notice) for x in results), 1)
        self.assertEqual(self.news.send.await_count, 1)
        self.assertEqual((await self.job(jid))["state"], "done")

    async def test_rule_and_rollback(self):
        b = dict(
            action="규정",
            summary="학교",
            label="학교",
            value="학교 개방 시간은 오후 3시입니다.",
            text="안내",
            dest=self.news.id,
        )
        await actions.prepare(self.o, b)
        jid = await actions.create(self.o, "meeting", 123, b)
        j = await actions.execute(self.o, await self.job(jid), self.i.user, "approve")
        j = await actions.execute(self.o, j, self.i.user, "run")
        self.assertEqual(j["state"], "done")
        self.assertIn(
            "3시",
            (await self.o.kb.search("학교 개방 시간", "ticket", local=False))[0][
                "body"
            ],
        )
        j = await actions.execute(self.o, j, self.i.user, "undo")
        self.assertEqual(j["state"], "reverted")
        self.assertFalse(
            await self.o.kb.search("학교 개방 시간", "ticket", local=False)
        )

    async def test_ticket_isolation_and_restart(self):
        self.o.cfg["category"] = 55
        ch = self.news
        msg = comment(554, "학교 신청 기간은?")
        msg.attachments = []
        msg.jump_url = "https://discord.com/channels/1/2/554"
        msg.channel = ch
        ch.history = lambda **kw: items([msg])
        self.o.tickets.schedule = lambda c: None
        await self.o.tickets.accept(msg)
        self.o.router.ask = AsyncMock(
            return_value=dict(
                confident=False,
                summary="신청 문의",
                answer="운영진 확인 필요",
                source=0,
                quote="",
                topic="신청",
                cause="설정 모름",
                solution="마감 확인",
            )
        )
        await self.o.tickets.answer(ch, 554, 0)
        row = await self.pool.fetchrow(
            "SELECT * FROM academy_events.tickets WHERE guild=$1", self.g.id
        )
        self.assertTrue(row["paused"])
        self.assertEqual(row["seen"], 554)
        self.assertEqual(self.staff.send.await_count, 1)
        self.assertIn("운영진", self.news.send.await_args.args[0])
        self.assertIsNone(await self.o.tickets.answer(ch, 554, 0))
        self.assertEqual(self.staff.send.await_count, 1)
        j = actions.unpack(
            await self.pool.fetchrow(
                "SELECT * FROM academy_events.jobs WHERE guild=$1", self.g.id
            )
        )
        j = await actions.execute(self.o, j, self.i.user, "approve")
        j = await actions.execute(self.o, j, self.i.user, "run")
        self.assertEqual(j["state"], "done")
        self.assertFalse(
            await self.pool.fetchval(
                "SELECT paused FROM academy_events.tickets WHERE guild=$1", self.g.id
            )
        )

    async def test_settings_scope_metrics_and_fallback(self):
        await self.o.setup(self.i, 로그=self.staff, 갱신분=10)
        await self.o.setup(self.i, 범프알림=True)
        await self.o.open()
        self.assertEqual(self.o.cfg["refresh"], 10)
        self.i.user.guild_permissions.administrator = False
        with self.assertRaises(Notice):
            await self.o.setup(self.i, 범프알림=False)
        self.i.user.guild_permissions.administrator = True
        with patch.dict(os.environ, {"OPS_ALLOW_PAID": "1"}):
            await self.o.models(self.i, "ticket", "gpt-6-luna", FREE_MODEL)
            self.rp.clients["gpt-6-luna"]._request = AsyncMock(
                side_effect=Notice("HTTP 429")
            )
            self.rp.free._request = AsyncMock(return_value=result({"answer": "ok"}))
            out = await self.o.router.ask("ticket", "응답", {}, obj(answer=STR))
            self.assertEqual(out, {"answer": "ok"})
            await self.o.metrics(self.i)
            self.assertIn(
                "429", self.i.edit_original_response.await_args.kwargs["content"]
            )
        self.assertEqual(await self.rp.db.balance(123), 0)

    async def test_bump_once_and_scene_checkpoint(self):
        ch = self.channel(BUMP, discord.TextChannel)
        ch.guild = self.g
        await self.o.configure(123, {"bump": True})
        await self.pool.execute(
            "UPDATE academy_events.ops SET bump_due=0 WHERE guild=$1", self.g.id
        )
        await asyncio.gather(self.o.bump(), self.o.bump())
        self.assertEqual(ch.send.await_count, 1)
        thread = self.thread(self.forum, "정문")
        s = Scene(
            thread, 123, 44, FREE_MODEL, "정문", [Actor("하린", 1, 1)], "테스트", rid=56
        )
        s.participants[("user", 10)] = "참여자1"
        await self.o.save_scene(s)
        await self.o.recover_scenes()
        s2 = self.rp.engine.scenes[thread.id]
        self.assertEqual(s2.participants, s.participants)
        self.assertEqual(s2.rid, s.rid)
        await self.rp.engine.close()
        self.assertNotIn(thread.id, self.rp.engine.scenes)
        await self.o.recover_scenes()
        restored = self.rp.engine.scenes[thread.id]
        self.assertEqual(restored.rid, s.rid)
        await self.rp.engine.end(restored)
        await self.o.recover_scenes()
        self.assertNotIn(thread.id, self.rp.engine.scenes)

    async def test_migration_of_reactions_and_no_public_codes(self):
        e = await self.draft()
        await self.en.click(self.i, e.eid, e.version, "accept")
        e = await self.run_one(e.eid)
        ch = self.chans[e.rooms[0].thread]
        m = ch.messages[e.signup]
        news = self.news.messages[e.recruitment]
        m.reactions = [
            NS(emoji="✅", users=lambda **kw: items([NS(id=887, bot=False)]))
        ]
        async with self.db.claim(e.eid) as (old, save):
            old.migrated = False
            await save()
        await self.o.repair(self.i, e.eid, 보상="유물")
        await self.o.repair(self.i, e.eid, 보상="유물 1개")
        new = await self.db.get(e.eid)
        self.assertEqual(sorted(new.participants), [177, 887])
        self.assertEqual(self.news.send.await_count, 1)
        self.assertNotIn("EV", news.content)
        self.assertNotIn("https", news.content)
        self.assertNotIn("✅", m.edit.await_args.kwargs["content"])
        self.assertIn("유물 1개", board(new))
        self.assertNotIn("목표", board(new))

    async def test_public_and_staff_sources_edit_and_withdraw(self):
        from unittest.mock import Mock
        from datetime import datetime, UTC, timedelta

        author = Mock(spec=discord.Member)
        author.bot = False
        author.guild_permissions = discord.Permissions.all()
        when = datetime.now(UTC)
        row = NS(
            id=1234,
            author=author,
            webhook_id=None,
            content="공용 열람실 개방은 아침 일곱 시",
            created_at=when,
            edited_at=None,
        )
        self.news.history = lambda **kw: items([row])
        await self.o.source(self.i, self.news, "규정", "관리실")
        self.assertFalse(await self.o.kb.search("공용 열람실", "ticket", local=False))
        self.assertTrue(await self.o.kb.search("공용 열람실", "server", local=False))
        await self.o.source(self.i, self.news, "규정", "공개")
        self.assertTrue(await self.o.kb.search("공용 열람실", "ticket", local=False))
        row.content = "공용 열람실 개방은 오후 세 시"
        row.edited_at = when + timedelta(hours=1)
        await self.o.changed(self.news.id)
        data = await self.o.kb.search("공용 열람실", "ticket", local=False)
        self.assertEqual(len(data), 1)
        self.assertIn("오후", data[0]["body"])
        row.content = "[폐기] 공용 열람실 개방"
        await self.o.changed(self.news.id)
        self.assertFalse(await self.o.kb.search("공용 열람실", "ticket", local=False))
        await self.o.source(self.i, self.news, "제외")
        self.assertNotIn(str(self.news.id), self.o.cfg["sources"])

    async def test_ticket_direct_once_and_skip_bots(self):
        self.o.cfg["category"] = 55
        m = comment(834, "기숙사 신청 기간이 언제야?")
        m.channel = self.news
        m.attachments = []
        m.jump_url = "https://discord.com/channels/1/2/834"
        self.news.history = lambda **kw: items([m])
        self.o.tickets.schedule = lambda ch: None
        self.o.kb.search = AsyncMock(
            return_value=[
                dict(label="FAQ", source=0, body="기숙사 신청 기간은 금요일까지입니다.")
            ]
        )
        self.o.router.ask = AsyncMock(
            return_value={
                "confident": True,
                "quote": "기숙사 신청 기간은 금요일까지",
                "topic": "기숙사",
                "answer": "금요일까지예요.",
                "source": 1,
            }
        )
        m.author.bot = True
        self.assertTrue(await self.o.tickets.accept(m))
        self.assertFalse(
            await self.pool.fetchval(
                "SELECT 1 FROM academy_events.tickets WHERE guild=$1", self.g.id
            )
        )
        m.author.bot = False
        await self.o.tickets.accept(m)
        await self.o.tickets.answer(self.news, 834, 0)
        await self.o.tickets.accept(m)
        await self.o.tickets.answer(self.news, 834, 0)
        self.news.send.assert_awaited_once()
        self.staff.send.assert_not_awaited()
        self.assertIn("금요일", self.news.send.await_args.args[0])
        self.assertEqual(self.o.router.ask.await_count, 1)

    async def test_role_guard_channel_update_and_undo(self):
        role = self.role
        role.is_assignable = lambda: True
        role.permissions = discord.Permissions.none()
        member = NS(
            id=99,
            bot=False,
            guild=self.g,
            roles=[],
            add_roles=AsyncMock(),
            remove_roles=AsyncMock(),
        )
        self.g.fetch_member = AsyncMock(return_value=member)
        b = dict(
            action="역할지급",
            role=role.id,
            uid=99,
            summary="기숙사",
            text="대상",
            dest=self.news.id,
        )
        with self.assertRaises(Notice):
            await actions.prepare(self.o, b)
        await self.o.grants(self.i, role, True)
        role.permissions.administrator = True
        with self.assertRaises(Notice):
            await actions.prepare(self.o, b)
        role.permissions.administrator = False
        await actions.prepare(self.o, b)
        await actions.apply(self.o, b)
        member.add_roles.assert_awaited_once()
        member.roles = [role]
        with self.assertRaises(Notice):
            await actions.apply(self.o, b)
        await actions.apply(self.o, b, True)
        member.remove_roles.assert_awaited_once()
        self.news.slowmode_delay = 0
        b = dict(
            action="저속모드",
            target=self.news.id,
            value="15",
            summary="간격",
            text="적용",
            dest=self.news.id,
        )
        await actions.prepare(self.o, b)
        await actions.apply(self.o, b)
        self.assertEqual(self.news.edit.await_args.kwargs["slowmode_delay"], 15)
        self.news.slowmode_delay = 6
        with self.assertRaises(Notice):
            await actions.apply(self.o, b, True)
        self.news.slowmode_delay = 15
        await actions.apply(self.o, b, True)
        self.assertEqual(self.news.edit.await_args.kwargs["slowmode_delay"], 0)

    async def test_meeting_to_approval_update_and_undo(self):
        await self.en.setup(self.i, 자동미니=False)
        self.o.router.ask = AsyncMock(
            return_value=dict(
                cause="지연",
                solution="조정",
                proposal="제안 드립니다",
                text="공지입니다",
            )
        )
        await self.o.propose(
            self.i, "자동미니", "주기적 진행", 변경값="켜기", 공지채널=self.news
        )
        row = actions.unpack(
            await self.pool.fetchrow(
                "SELECT * FROM academy_events.jobs WHERE guild=$1", self.g.id
            )
        )
        self.assertFalse((await self.db.config())[0].get("next"))
        for op in ("approve", "notice", "run", "update", "undo"):
            self.assertIn(op, actions.available(row))
            row = await actions.execute(self.o, row, self.i.user, op)
            if op == "run":
                self.assertTrue((await self.db.config())[0]["next"])
        self.assertEqual(self.news.send.await_count, 2)
        self.assertEqual(row["state"], "reverted")
        self.assertFalse((await self.db.config())[0]["next"])

    async def test_server_analysis_and_summary_case(self):
        self.o.hits[self.news.id] = 4
        await self.o.flush()
        self.o.router.ask = AsyncMock(return_value=dict(answer="회고 완료"))
        text = await knowledge.analyze(self.o, "활동 현황")
        import json

        json.dumps(self.o.router.ask.await_args.args[2], ensure_ascii=False)
        self.assertIn("확인된 사실", text)
        self.assertIn("회고 완료", text)
        await self.db.set_channels(0, 54)
        rid, cid = await self.db.begin_npc()
        await self.db.save_npc(rid, cid, "연습", ["제타"], [], "장면")
        self.o.cfg["review"] = True
        await self.o.auto_review()
        await self.o.auto_review()
        self.assertEqual(self.staff.send.await_count, 1)
        self.assertIn("회고 완료", self.staff.send.await_args.args[0])
        self.assertFalse(await records.catalog(self.o, "연계없음"))
        self.assertFalse(
            await self.pool.fetchval(
                "SELECT canon FROM academy_events.record_flags WHERE guild=$1",
                self.g.id,
            )
        )

    async def test_recruit_buttons_survive_restart(self):
        from roleplay.recruitment import Signup

        e = await self.draft()
        await self.en.click(self.i, e.eid, e.version, "accept")
        e = await self.run_one(e.eid)
        await self.en.open()
        self.assertIn((e.news, e.recruitment), self.en.recruit_ids)
        self.i.message = self.news.messages[e.recruitment]
        self.i.channel_id = e.news
        self.i.user.bot = False
        for op, expected in [("join", True), ("join", True), ("cancel", False)]:
            key = f"academy-join:{e.eid}:{op}"
            button = Signup(discord.ui.Button(label="신청", custom_id=key), e.eid, op)
            await button.callback(self.i)
            self.assertEqual(
                self.i.user.id in (await self.db.get(e.eid)).participants, expected
            )

    async def test_automatic_model_overrides_old_gpt_and_usage_is_separate(self):
        from roleplay.event_ai import choose

        self.o.cfg["model_event"] = {"auto": True, "main": FREE_MODEL}
        self.assertEqual(choose(self.rp, "gpt-6-luna"), FREE_MODEL)
        usage = {"input_tokens": 80, "output_tokens": 30}
        await self.rp.account_free("ticket", "gpt-6-luna", usage)
        self.assertGreater((await self.rp.db.totals())["operations"], 0)
        self.assertEqual(await self.rp.db.balance(123), 0)

    async def test_staff_gate_and_private_logs(self):
        self.staff.permissions_for.side_effect = lambda r: discord.Permissions.all()
        with self.assertRaises(Notice):
            await self.o.setup(self.i, 범프알림=True)
        with self.assertRaises(Notice):
            self.en.api.staff()
        with self.assertRaises(Notice):
            records.audit_channel(self.o)
