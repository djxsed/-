"""R15 통합 회귀. 격리된 TEST_PG_DSN 이외의 실제 서버·API·결제를 사용하지 않는다."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import AsyncMock, Mock, patch
import discord
from ai import Notice
from operations import actions
from operations.daily import now
from operations.topics import select
from operations.moderation import MATURE
from operations.publishing import post
from operations.support import CATEGORY
from roleplay.events import Editor, SettingsEditor, controls
from rules import Rules
from test_events import EventCase, comment, items


class Local(TestCase):
    def test_topics(self):
        raw = Rules.load().qa
        self.assertIn("/자동화", select(raw, "봇 질문 사용법"))
        self.assertIn("타임아웃", select(raw, "경고"))
        self.assertLess(len(select(raw, "스탯")), len(raw))
        self.assertNotIn("오리진 캐릭터]", select(raw, "스탯 속도"))


class AutomationSetup(EventCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        o = self.o = self.bot.ops
        self.h = o.center
        self.pool = o.pool
        self.g.default_role = Mock(spec=discord.Role)
        self.g.me = Mock(spec=discord.Member, id=9, top_role=10)
        self.g.text_channels = [self.news, self.staff]
        self.staff.category_id = 33
        self.news.category_id = 55
        self.staff.permissions_for.side_effect = lambda x: (
            discord.Permissions.all() if x is self.g.me else discord.Permissions.none()
        )
        self.staff.get_partial_message.side_effect = lambda mid: self.staff.messages[
            mid
        ]
        self.person = Mock(
            spec=discord.Member,
            id=12345,
            bot=False,
            top_role=1,
            timed_out_until=None,
            guild=self.g,
            roles=[],
            guild_permissions=discord.Permissions.none(),
        )
        self.g.fetch_member = AsyncMock(return_value=self.person)
        self.bot.fetch_user = AsyncMock(return_value=self.person)
        self.g.ban = AsyncMock()
        self.addAsyncCleanup(o.close)

    def message(self, n, text="테스트입니다", ch=None):
        m = comment(n, text)
        m.author = self.person
        m.channel = ch or self.news
        m.mentions = m.attachments = []
        m.jump_url = "https://discord.com/channels/1/2/" + str(n)
        m.reply = AsyncMock()
        m.guild = self.g
        return m


class Automation15(AutomationSetup):
    async def test_commands(self):
        tree = self.bot.tree
        group = tree.get_command("자동화", guild=self.bot.server).to_dict(tree)
        self.assertEqual(group["default_member_permissions"], 8)
        for cmd in group["options"]:
            self.assertLessEqual(len(cmd["options"]), 25)
            for opt in cmd["options"]:
                self.assertLessEqual(len(opt.get("choices", [])), 25)
        self.assertTrue(self.bot.intents.dm_messages and self.bot.intents.voice_states)
        self.assertEqual(self.o.cfg["category"], CATEGORY)
        await self.h.settings(self.i, 공지채널=self.news, 공지="자동", 경고="허가")
        await self.o.open()
        self.assertEqual(self.o.cfg["announce_mode"], "자동")

    async def test_private_command(self):
        self.i.channel_id = self.news.id
        self.i.channel = self.news
        self.o.router.school_ai = Mock(
            return_value=NS(answer=AsyncMock(return_value="비공개 답변"))
        )
        await self.bot.ask(self.i, "명령어 사용법")
        self.news.send.assert_not_awaited()
        self.assertIn(
            "비공개 답변", self.i.edit_original_response.call_args.kwargs["content"]
        )

    async def test_ticket_open_isolated_close_reopen(self):
        await self.o.configure(123, {"panel_id": 301, "panel_channel": 54})
        ch = self.channel(400, discord.TextChannel)
        ch.category_id = CATEGORY
        ch.guild = self.g
        self.chans[CATEGORY] = Mock(spec=discord.CategoryChannel)
        self.g.create_text_channel = AsyncMock(return_value=ch)
        self.i.user = self.person
        self.i.channel_id = 54
        self.i.message = NS(id=301)
        self.i.id = 88888888888
        await asyncio.gather(
            *(self.h.support.open(self.i, "general") for _ in range(2))
        )
        self.g.create_text_channel.assert_awaited_once()
        perms = self.g.create_text_channel.call_args.kwargs["overwrites"]
        self.assertFalse(perms[self.g.default_role].view_channel)
        self.assertTrue(perms[self.person].view_channel)
        self.assertEqual(len(perms), 3)
        with self.assertRaises(Notice):
            await self.h.support.change(
                ch, NS(id=2, guild_permissions=discord.Permissions.none()), False
            )
        await self.h.support.change(ch, self.person, False)
        self.assertFalse(ch.set_permissions.call_args.kwargs["send_messages"])
        await self.h.support.change(ch, self.person, True)
        self.assertTrue(ch.set_permissions.call_args.kwargs["send_messages"])
        await self.h.support.change(ch, self.person, False)
        self.o.cfg["retention"] = 3
        await self.pool.execute(
            "UPDATE academy_events.tickets SET closed=now()-interval '4 days' WHERE guild=$1",
            self.g.id,
        )
        ch.history = lambda **kw: items(list(ch.messages.values())[::-1])
        await ch.send("추가 확인 필요")
        await self.h.support.cleanup()
        ch.delete.assert_not_awaited()
        await self.h.support.change(ch, self.person, True)
        await self.h.support.change(ch, self.person, False)
        await self.pool.execute(
            "UPDATE academy_events.tickets SET closed=now()-interval '4 days' WHERE guild=$1",
            self.g.id,
        )
        await self.h.support.cleanup()
        # 관리자 카테고리가 설정되지 않으면 삭제하지 않는다.
        ch.delete.assert_not_awaited()
        self.assertEqual(await self.pool.fetchval("SELECT pause_reason FROM academy_events.tickets WHERE guild=$1 AND channel=$2",self.g.id,ch.id),"closed")

    async def test_appeal_blocks_stale_and_overdue(self):
        mod = self.h.mod
        self.o.cfg["warning"] = "자동"
        r = await mod.create(self.person, "폭언", "정황 확인", "링크", "a")
        self.person.send.assert_awaited_once()
        await self.pool.execute(
            "UPDATE academy_events.mod_cases SET due=now()-interval '1 day' WHERE id=$1",
            r["id"],
        )
        m = self.message(445, "상대방과 주고받은 극중 대사예요.")
        m.channel = NS(send=AsyncMock())
        await self.h.dm(m)
        await mod.sweep()
        with self.assertRaises(Notice):
            await mod.resolve(r, True, 123)
        updated = await self.h.fetch("case", r["id"])
        self.assertEqual(updated["state"], "appeal")
        await mod.resolve(updated, False, 123)
        self.person.timeout.assert_not_awaited()

    async def test_penalty_month_and_caps(self):
        mod = self.h.mod

        async def add(n, rule="수동"):
            return await mod.create(self.person, rule, "근거", "", str(n), True, True)

        levels = [await add(1, "질문장난"), await add(2, "질문장난")]
        self.assertEqual([r["state"] for r in levels], ["applied", "limit"])
        self.assertEqual((await add(3, "티켓장난"))["level"], 3)
        self.assertEqual((await add(4, "티켓장난"))["state"], "limit")
        self.assertEqual((await add(5, "티켓장난"))["state"], "limit")
        await add(6)
        for call, n in zip(
            self.person.timeout.await_args_list, [30, 720, 1440], strict=True
        ):
            self.assertAlmostEqual(
                (call.args[0] - discord.utils.utcnow()).total_seconds(),
                60 * n,
                delta=15,
            )
        await self.pool.execute(
            "UPDATE academy_events.strikes SET decay=now()-interval '1 day' WHERE guild=$1",
            self.g.id,
        )
        await mod.sweep()
        self.assertEqual((await add(7))["level"], 4)
        await add(8)
        self.g.ban.assert_awaited_once()
        self.assertEqual(self.g.ban.call_args.kwargs["delete_message_seconds"], 0)

    async def test_permission_failure_no_warning(self):
        self.person.timeout.side_effect = OSError()
        mod = self.h.mod
        r = await mod.create(self.person, "도배", "12초", "링크", "spam", True)
        result = await mod.resolve(r, True, 123)
        self.assertEqual(result["state"], "failed")
        self.assertEqual(
            await self.pool.fetchval(
                "SELECT score FROM academy_events.strikes WHERE guild=$1", self.g.id
            ),
            0,
        )
        with self.assertRaises(Notice):
            await mod.resolve(r, True, 123)

    async def test_dm_failure_no_auto(self):
        self.person.send.side_effect = OSError()
        r = await self.h.mod.create(self.person, "폭언", "주의", "", "a")
        self.assertEqual(r["state"], "blocked")
        with self.assertRaises(Notice):
            await self.h.mod.resolve(r, True, 123)

    async def test_prank_and_debounce(self):
        m = self.message(100, "ㅋㅋㅋㅋ")
        self.assertTrue(await self.h.mod.prank(m, True))
        m.reply.assert_awaited_once()
        self.assertTrue(await self.h.mod.prank(self.message(101, "장난임"), True))
        self.assertEqual(
            await self.pool.fetchval(
                "SELECT state FROM academy_events.mod_cases WHERE guild=$1", self.g.id
            ),
            "review",
        )
        self.person.timeout.assert_not_awaited()

    async def test_proxy_and_maturity(self):
        m = self.message(1, "시발")
        m.webhook_id = 45
        await self.h.observe(m)
        self.assertEqual(sum(self.h.counts.values()), 1)
        self.news.category_id = MATURE
        with patch.object(self.h.mod, "classify", new_callable=AsyncMock) as classify:
            for i in range(2, 6):
                await self.h.observe(self.message(i, "시발" + str(i)))
            classify.assert_not_awaited()
        self.assertNotIn((54, 45), self.h.mod.buffers)

    async def test_qa_review_no_pause(self):
        qa = self.channel(self.bot.service.cfg.qa, discord.TextChannel)
        qa.guild = self.g
        qa.category_id = 55
        qa.get_partial_message.return_value.to_reference.return_value = None
        m = self.message(1200, "신청 기준은 어떻게 되나요?", qa)
        self.o.router.ask = AsyncMock(side_effect=Notice("자료 미확인"))
        await self.bot.on_message(m)
        await asyncio.gather(*self.h.tasks)
        m.reply.assert_awaited_once()
        j = actions.unpack(
            await self.pool.fetchrow(
                "SELECT * FROM academy_events.jobs WHERE guild=$1", self.g.id
            )
        )
        self.assertTrue(j["body"]["qa"])
        self.assertEqual(
            (await actions.execute(self.o, j, self.i.user, "fast"))["state"], "done"
        )
        qa.send.assert_awaited_once()
        self.assertFalse(
            await self.pool.fetchval(
                "SELECT 1 FROM academy_events.tickets WHERE guild=$1", self.g.id
            )
        )

    async def test_verified_qa_cache(self):
        qa = self.channel(self.bot.service.cfg.qa, discord.TextChannel)
        qa.guild = self.g
        qa.category_id = 55
        evidence = "신청은 캐릭터 포럼에서 진행해요."
        self.o.kb.search = AsyncMock(
            return_value=[dict(source=0, mid=0, body=evidence)]
        )
        self.o.router.ask = AsyncMock(
            return_value=dict(confident=True, source=1, answer=evidence, quote=evidence)
        )
        for n in (101, 102):
            m = self.message(n, "캐릭터 포럼은 어디인가요?", qa)
            await self.bot.on_message(m)
            await asyncio.gather(*self.h.tasks)
            self.assertEqual(m.reply.await_args.args[0], evidence)
        self.o.router.ask.assert_awaited_once()
        self.assertEqual(self.o.kb.search.await_count, 2)

    async def test_role_evidence(self):
        role = Mock(
            spec=discord.Role,
            id=42,
            managed=False,
            permissions=discord.Permissions.none(),
            mention="<@&42>",
        )
        role.name = "학생"
        role.is_default.return_value = False
        role.is_assignable.return_value = True
        self.g.get_role = lambda n: role
        self.o.cfg.update(restore_roles=True, grant=[42], restore_agents=[333])
        m = self.message(300, "학생 역할이 빠졌어요")
        log = NS(
            target=self.person,
            id=93,
            user_id=222,
            before=NS(roles=[role]),
            after=NS(roles=[]),
        )
        self.g.audit_logs = lambda **kw: items([log])
        self.assertFalse(await self.h.support.restore_role(m))
        log.user_id = 333
        self.assertIn("다시", await self.h.support.restore_role(m))
        await self.h.support.restore_role(m)
        self.person.add_roles.assert_awaited_once()

    async def test_daily_once_and_posts(self):
        day = now().date() - timedelta(days=1)
        self.h.counts[day, 54, "채팅"] = 4
        self.o.cfg.update(
            announce=54,
            announce_mode="자동",
            campaign=54,
            campaign_mode="허가",
            updates_mode="자동",
        )
        self.o.router.ask = AsyncMock(
            return_value=dict(
                report="활동이 많아요",
                notice="같이 놀아요",
                campaign="쪽지가 왔어요",
                update="프롬프트",
                value="간결",
                reason="읽기 쉬운 답변",
            )
        )
        await self.h.flush()
        one = await self.h.run(True)
        self.assertEqual(one, await self.h.run(True))
        self.assertIn("채팅 4", one)
        self.assertIn("qa", self.o.cfg["notes"])
        self.news.send.assert_awaited_once()
        self.o.router.ask.assert_awaited_once()
        await self.h.recover()

    async def test_notice_edit_pillow(self):
        msg = await post(
            self.o, "공지", self.news, "하늘에 번개가 지나갑니다.", 123, "Pillow"
        )
        self.assertIn("file", msg.kw)
        self.news.get_partial_message.return_value = msg
        msg.edit.return_value = msg
        await post(self.o, "공지", self.news, "수정된 공지", 123, "없음", edit=msg.id)
        self.assertEqual(msg.edit.await_args.kwargs["attachments"], [])
        with self.assertRaises(Notice):
            await post(self.o, "공지", self.news, "수정", 123, edit=55)

    async def test_plan_version_prevents_double(self):
        h = self.h
        num = await h.plans.create(
            dict(action="메시지", value="첫 문안", target=54), "a"
        )
        old = await h.fetch("plan", num)
        await h.plans.update(old, 123, "변경")
        with self.assertRaises(Notice):
            await h.plans.decide(old, True, 123)
        r = await h.fetch("plan", num)
        await asyncio.gather(
            *(h.plans.decide(r, True, 123) for _ in range(2)), return_exceptions=True
        )
        self.news.send.assert_awaited_once()
        self.assertEqual(self.news.send.await_args.args[0], "변경")

    async def test_event_live_buttons(self):
        e = await self.begin()
        v = controls(e)
        self.assertTrue(any("종료 시각" == x.item.label for x in v.children))
        modal = Editor(e, True)
        self.assertEqual(len(modal.children), 1)
        modal.children[0]._value = "2027-01-01 21:30"
        await modal.on_submit(self.i)
        self.assertEqual((await self.db.get(e.eid)).end, e.end + 5400)
        modal = SettingsEditor(e, "venue")
        modal.children[0]._value = "새 정문"
        await modal.on_submit(self.i)
        self.assertEqual((await self.db.get(e.eid)).place, "새 정문")
