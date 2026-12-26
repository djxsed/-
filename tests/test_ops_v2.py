"""Discord와 외부 모델 호출은 대역, 작업·잠금·마이그레이션은 임시 PostgreSQL에서 검증한다."""

import asyncio
import json
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch, Mock
import discord

from ai import Notice
from operations import actions, proposals, ui
from operations.access import MANAGEMENT_CATEGORY, in_management
from roleplay.providers import READERS, FREE_MODELS, chat_request, OpenRouter
from test_events import EventCase, items, comment, result


class Update(EventCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.o = self.bot.ops
        self.pool = self.rp.db.pool
        self.g.default_role = NS(id=self.g.id)
        self.g.text_channels = [self.staff, self.news]
        self.g.roles = [self.role, self.manager]
        self.staff.permissions_for.side_effect = lambda r: (
            discord.Permissions.none()
            if r == self.g.default_role
            else discord.Permissions.all()
        )
        self.staff.category_id = 34
        self.news.category_id = 55
        self.b = self.en.bulletins
        self.addAsyncCleanup(self.o.close)
        self.stack.enter_context(patch("operations.tickets.DEBOUNCE", 0.005))

    async def job(self):
        return actions.unpack(
            await self.pool.fetchrow(
                "SELECT * FROM academy_events.jobs WHERE guild=$1 ORDER BY id DESC LIMIT 1",
                self.g.id,
            )
        )

    def message(self, ch, num, body="기숙사 신청 마감은?", admin=False):
        m = comment(num, body)
        m.attachments = []
        m.jump_url = f"https://discord.com/channels/{self.g.id}/{ch.id}/{num}"
        m.channel = ch
        m.guild = self.g
        if admin:
            m.author.guild_permissions = NS(administrator=True)
        return m

    def ticket_ai(self, direct=True):
        self.o.kb.search = AsyncMock(
            return_value=[
                dict(label="공개", body="기숙사 신청 마감은 금요일입니다.", source=0)
            ]
        )
        self.o.router.ask = AsyncMock(
            return_value=dict(
                confident=direct,
                source=1,
                quote="기숙사 신청 마감은 금요일",
                topic="기숙사",
                answer="금요일입니다.",
                summary="신청 문의",
                cause="마감 확인",
                solution="관리자 확인 후 답변",
            )
        )

    async def wait_ticket(self, ch):
        await asyncio.wait_for(self.o.tickets.work[ch.id], 2)

    async def test_live_create_cached_and_history_race(self):
        self.ticket_ai()
        await self.o.configure(123, {"category": 55})
        for n, ch in enumerate([self.news, self.channel(99, discord.TextChannel)]):
            ch.guild = self.g
            ch.category_id = 55
            ch.history = lambda **kw: items([])
            if n:
                await self.bot.on_guild_channel_create(ch)
            await self.bot.on_message(self.message(ch, 200 + n * 10, admin=True))
            await self.bot.on_message(self.message(ch, 201 + n * 10))
            await self.wait_ticket(ch)
            ch.send.assert_awaited_once()
            self.assertIn("금요일", ch.send.call_args.args[0])
        self.assertEqual(self.o.router.ask.await_count, 2)

    async def test_permission_late_partial_and_duplicate(self):
        self.ticket_ai()
        self.o.cfg["category"] = 55
        partial = Mock(spec=discord.PartialMessageable)
        partial.id = self.news.id
        m = self.message(partial, 390)
        await self.bot.on_message(m)
        await self.wait_ticket(self.news)
        await self.bot.on_message(m)
        self.news.send.assert_awaited_once()
        self.assertNotIn(m.id, self.o.tickets.recent)

    async def test_recover_while_offline_and_paused(self):
        self.ticket_ai()
        self.o.cfg["category"] = 55
        m = self.message(self.news, 301)
        self.news.last_message_id = m.id
        self.news.history = lambda **kw: items([m])
        await self.o.tickets.recover(True)
        await self.wait_ticket(self.news)
        await self.o.tickets.recover(True)
        self.news.send.assert_awaited_once()
        self.o.cfg["pause_staff"] = True
        await self.bot.on_message(self.message(self.news, 302, admin=True))
        await self.bot.on_message(self.message(self.news, 303))
        self.assertNotIn(self.news.id, self.o.tickets.work)
        self.assertIn("담당자 응답", " ".join(await self.o.tickets.inspect()))
        await self.o.ticket(self.i, self.news, "재개")
        await self.bot.on_message(self.message(self.news, 304))
        await self.wait_ticket(self.news)
        self.assertEqual(self.news.send.await_count, 2)

    async def test_review_followup_and_fast(self):
        self.ticket_ai(False)
        self.o.cfg["category"] = 55
        await self.bot.on_message(self.message(self.news, 410))
        await self.wait_ticket(self.news)
        self.assertIn("전달", self.news.send.call_args.args[0])
        old = await self.job()
        self.assertIn("setup", actions.available(old))
        await self.bot.on_message(self.message(self.news, 411, "추가 질문"))
        with self.assertRaises(Notice):
            await actions.execute(self.o, old, self.i.user, "fast")
        j = await self.job()
        self.assertIn("추가 질문", j["body"]["followup"])
        final = await actions.execute(self.o, j, self.i.user, "fast")
        self.assertEqual(final["state"], "done")
        self.assertEqual(self.news.send.await_count, 2)
        self.assertFalse(
            await self.pool.fetchval(
                "SELECT paused FROM academy_events.tickets WHERE guild=$1", self.g.id
            )
        )

    async def test_review_change_action_value_and_send(self):
        self.ticket_ai(False)
        self.o.cfg["category"] = 55
        await self.bot.on_message(self.message(self.news, 420))
        await self.wait_ticket(self.news)
        j = await self.job()
        view = proposals.Adjust(j, 123)
        view.kind = "FAQ"
        view.build()
        form = proposals.AdjustForm(view)
        for k, text in (
            ("label", "교내 신청"),
            ("value", "기숙사 신청은 금요일까지"),
            ("text", "FAQ를 갱신했습니다."),
        ):
            form.fields[k]._value = text
        await form.on_submit(self.i)
        edited = await self.job()
        self.assertEqual(edited["body"]["action"], "FAQ")
        self.assertEqual(edited["state"], "pending")
        self.assertEqual(self.news.send.await_count, 1)
        done = await actions.execute(self.o, edited, self.i.user, "fast")
        self.assertEqual(done["state"], "done")
        self.assertEqual(self.news.send.call_args.args[0], "FAQ를 갱신했습니다.")
        self.assertEqual(
            await actions.current(self.o, done["body"]), "기숙사 신청은 금요일까지"
        )
        await actions.execute(self.o, done, self.i.user, "undo")
        self.assertFalse(await actions.current(self.o, done["body"]))

    async def test_old_pause_guard(self):
        self.o.cfg["category"] = 55
        await self.o.tickets.pause(self.news.id, True, 123)
        self.assertEqual(await self.o.tickets.release_legacy(123), 0)
        await self.pool.execute(
            "UPDATE academy_events.tickets SET pause_reason='' WHERE guild=$1",
            self.g.id,
        )
        await self.db.install()
        self.assertEqual(await self.o.tickets.release_legacy(123), 1)

    async def test_manage_location_and_shared(self):
        self.i.channel = self.news
        self.i.channel_id = self.news.id
        with self.assertRaises(Notice):
            await self.o.setup(self.i)
        self.news.category_id = MANAGEMENT_CATEGORY
        await self.o.setup(self.i, 정리모델=READERS[1])
        self.assertFalse(self.i.response.defer.call_args.kwargs["ephemeral"])
        view = self.i.edit_original_response.call_args.kwargs["view"]
        self.assertIsInstance(view, ui.Dashboard)
        self.i.user.id = 456
        self.assertTrue(await view.interaction_check(self.i))
        self.en.admin_room(self.i)
        await self.en.guard(self.i)
        self.assertEqual(self.o.router.readers(), (READERS[1], READERS[0], READERS[2]))
        self.i.user.guild_permissions.administrator = False
        self.assertFalse(await view.interaction_check(self.i))
        with self.assertRaises(Notice):
            await self.o.setup(self.i)
        with self.assertRaises(Notice):
            self.en.admin_room(self.i)
        thread = self.thread(self.forum, "테스트")
        thread.parent = self.news
        self.i.channel = thread
        self.i.channel_id = thread.id
        self.assertTrue(in_management(self.i, self.bot.service.cfg))
        self.i.guild_id += 1
        self.assertFalse(in_management(self.i, self.bot.service.cfg))

    async def test_reader_fallback_and_writing(self):
        self.rp.free.session = object()
        calls = []

        async def post(c, payload, mid):
            body = chat_request(payload, mid)
            calls.append(body)
            if len(calls) == 1:
                return 503, {}, {}
            if len(calls) == 2:
                return 200, {"choices": []}, {}
            return (
                200,
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "content": json.dumps({"answer": "주제별 정리 결과"})
                            },
                        }
                    ]
                },
                {},
            )

        self.rp.free._request = AsyncMock(
            return_value=result(
                {"suggestions": ["기숙사 규정 안내", "자율 안내 시간", "새 학기 행사"]}
            )
        )
        with patch.object(OpenRouter, "_post", post):
            await self.b.suggest(self.i, 배경설명="이번 신입생 지원")
        self.assertEqual([x["model"] for x in calls], list(READERS))
        self.assertTrue(all(x["provider"]["max_price"]["prompt"] == 0 for x in calls))
        self.assertFalse(set(FREE_MODELS) & set(READERS))
        body = json.loads(
            self.rp.free._request.call_args.args[0]["input"][1]["content"]
        )
        self.assertEqual(body["자료_정리"], "주제별 정리 결과")
        self.assertEqual(body["이번_배경"], "이번 신입생 지원")
        self.assertNotIn("이번 신입생 지원", str(await self.db.automation()))
        self.o.cfg["reader"] = "off"
        await self.b.suggest(self.i)
        new = json.loads(self.rp.free._request.call_args.args[0]["input"][1]["content"])
        self.assertNotIn("이번_배경", new)
        self.assertEqual(new["최근_제안"], [])
        with self.assertRaises(Notice):
            await self.b.suggest(self.i, 배경설명="비밀번호 1234")

    async def test_reader_fails_returns_source(self):
        self.rp.free.session = object()
        self.o.router.ask = AsyncMock(side_effect=Notice("응답 지연"))
        source = {"회의": "원문"}
        self.assertEqual(await self.o.router.organize("요약", source), source)
        self.assertEqual(self.o.router.ask.await_count, 3)
        self.staff.send.assert_awaited_once()

    async def test_pages_and_permission(self):
        pages = list(proposals.idea_pages("a" * 20, ["안" * 500] * 10, 200))
        self.assertGreater(len(pages), 1)
        self.assertEqual(
            [x.num for _, v in pages for x in v.children], list(range(1, 11))
        )
        self.i.user.guild_permissions.administrator = False
        with self.assertRaises(Notice):
            await proposals.open_idea(self.i, "a" * 20, 1)

    async def test_number_bound_to_batch_and_single_apply(self):
        self.o.cfg["announce"] = self.news.id
        self.rp.free._request = AsyncMock(
            side_effect=[
                result({"suggestions": [prefix + x for x in ("가", "나", "다")]})
                for prefix in ("처음", "다음")
            ]
        )
        await self.b.suggest(self.i)
        original = next(iter(self.staff.messages.values()))
        button = original.kw["view"].children[1]
        await self.b.suggest(self.i)
        self.i.message = original
        self.o.router.ask = AsyncMock(
            return_value=dict(
                action="FAQ",
                value="입학 신청은 금요일 마감",
                solution="공개 FAQ 추가",
                cause="반복 질문",
                proposal="제안 문구",
                text="공지 문구",
            )
        )
        await asyncio.gather(
            *(proposals.open_idea(self.i, button.batch, button.num) for _ in range(2))
        )
        self.o.router.ask.assert_awaited_once()
        j = await self.job()
        self.assertEqual(j["body"]["summary"], "처음나")
        self.news.send.assert_not_awaited()
        self.assertFalse(await actions.current(self.o, j["body"]))
        outcomes = await asyncio.gather(
            *(actions.execute(self.o, j, self.i.user, "fast") for _ in range(2)),
            return_exceptions=True,
        )
        self.assertEqual(sum(isinstance(r, Notice) for r in outcomes), 1)
        done = await self.job()
        self.assertEqual(done["state"], "done")
        self.assertEqual(
            await actions.current(self.o, done["body"]), "입학 신청은 금요일 마감"
        )
        self.news.send.assert_awaited_once()
        self.assertNotIn("update", actions.available(done))
        await self.b.reset(self.i, "초기화")
        with self.assertRaises(Notice):
            await proposals.open_idea(self.i, button.batch, 2)

    async def test_plan_no_generated_ids(self):
        self.o.router.ask = AsyncMock(
            return_value=dict(
                action="역할지급",
                value="9999999999999999",
                solution="검토",
                cause="문의",
                proposal="제안",
                text="공지",
            )
        )
        b = await proposals.plan(self.o, "역할 추가")
        self.assertIn("needs", b)
        self.assertFalse(b.get("role"))
        j = dict(body=b, kind="meeting", state="pending")
        self.assertFalse({"approve", "fast", "run"} & set(actions.available(j)))
        v = proposals.Adjust(j, 123)
        self.assertEqual(len(v.children), 5)
        self.assertLessEqual(len(proposals.AdjustForm(v).children), 5)

    async def test_ticket_action_plan_requires_confirmation(self):
        self.ticket_ai(False)
        self.o.cfg["category"] = 55
        await self.bot.on_message(self.message(self.news, 444))
        await self.wait_ticket(self.news)
        j = await self.job()
        self.o.router.ask = AsyncMock(
            return_value=dict(
                action="역할지급",
                value="999",
                solution="대상 권한을 검토하세요.",
                text="지급 완료",
            )
        )
        updated = await actions.execute(self.o, j, self.i.user, "plan")
        self.assertIn("needs", updated["body"])
        self.assertNotIn("fast", actions.available(updated))
        self.assertEqual(updated["body"]["uid"], 710)
        self.assertNotIn("role", updated["body"])
        self.assertEqual(self.news.send.await_count, 1)
        with self.assertRaises(Notice):
            await actions.execute(self.o, updated, self.i.user, "approve")

    async def test_permission_failure_then_restore(self):
        self.o.cfg["category"] = 55
        self.ticket_ai()
        perm = discord.Permissions.all()
        perm.send_messages = False
        self.news.permissions_for.return_value = perm
        await self.bot.on_message(self.message(self.news, 498))
        await self.wait_ticket(self.news)
        self.o.router.ask.assert_not_awaited()
        self.assertIn("메시지 보내기", " ".join(await self.o.tickets.inspect()))
        self.news.permissions_for.return_value = discord.Permissions.all()
        await self.o.tickets.recover()
        await self.wait_ticket(self.news)
        self.news.send.assert_awaited_once()

    async def test_unknown_delivery_does_not_repeat_mutation(self):
        b = dict(
            combined=True,
            action="FAQ",
            label="자료",
            summary="내용 추가",
            dest=self.news.id,
            value="도서관 개방",
            text="설정 변경",
        )
        await actions.prepare(self.o, b)
        await actions.create(self.o, "meeting", 123, b)
        self.news.send.side_effect = TimeoutError()
        j = await actions.execute(self.o, await self.job(), self.i.user, "fast")
        self.assertEqual(await actions.current(self.o, b), "도서관 개방")
        self.assertTrue(j["body"]["uncertain_send"])
        self.assertEqual(actions.available(j), ["undo"])
        self.news.send.assert_awaited_once()

    async def test_reuse_latest_with_persistent_buttons(self):
        self.rp.free._request = AsyncMock(
            return_value=result({"suggestions": ["한 건", "두 건", "세 건"]})
        )
        await self.b.suggest(self.i)
        ids = [x.custom_id for x in self.staff.send.call_args.kwargs["view"].children]
        await self.b.suggest(self.i, 다시보기=True)
        self.rp.free._request.assert_awaited_once()
        self.assertEqual(
            ids,
            [x.custom_id for x in self.staff.send.call_args.kwargs["view"].children],
        )
        self.assertEqual(
            await self.pool.fetchval(
                "SELECT count(*) FROM academy_events.idea_sets WHERE guild=$1",
                self.o.gid,
            ),
            1,
        )
