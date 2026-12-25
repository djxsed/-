"""외부 연결과 과금이 없는 테스트. python -m unittest discover -s tests -v"""

from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock, patch

import aiohttp
import discord
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from ai import AI, Notice, Verdict, validated
from bot import AcademyBot, LevelView, make_web
from roleplay.commands import Roleplay
from roleplay.settings import Options
from rules import CHECK, ROOT, TIERS, Rules, compact_form
from service import Config, Quota, Service, review_text

CFG = Config("mock-discord", "mock-api", 1, 2, 3, 4, openrouter_key="mock-free")
BASIC_PASS = {"passed": True, "issues": []}
PASS = {
    "semantic_issues": [],
    "stats": {k: 3 for k in ("체력", "지능", "이동속도", "힘", "냉철")},
    "skills": [],
}
FAIL = {
    **PASS,
    "semantic_issues": [
        {"field": "학년과 반", "reason": "학생인데 반이 없어요.", "change": "반을 적어 주세요."}
    ],
}


def response(data):
    return {
        "status": "completed",
        "output": [
            {
                "type": "message",
                "content": [{"type": "output_text", "text": json.dumps(data, ensure_ascii=False)}],
            }
        ],
    }


def post(content="이름: 별", checked=False, author=10, edited=None):
    return NS(
        id=100,
        content=content,
        edited_at=edited,
        author=NS(id=author),
        jump_url="https://discord.com/channels/1/100/100",
        reactions=[NS(emoji=CHECK, me=checked)],
        add_reaction=AsyncMock(),
        remove_reaction=AsyncMock(),
    )


def interaction():
    thread = Mock(spec=discord.Thread)
    thread.id, thread.parent_id, thread.owner_id = 100, CFG.forum, 10
    thread.fetch_message = AsyncMock(return_value=post())
    thread.history.return_value = AsyncMock()
    thread.send = AsyncMock()
    staff = Mock(spec=discord.TextChannel)
    staff.send = AsyncMock()
    member = NS(bot=False, roles=[], add_roles=AsyncMock())
    guild = NS(
        id=CFG.guild,
        get_channel=Mock(return_value=staff),
        me=NS(guild_permissions=discord.Permissions(manage_roles=True)),
        fetch_member=AsyncMock(return_value=member),
    )
    guild.roles = [
        NS(
            name=name,
            id=idx,
            guild=guild,
            is_default=lambda: False,
            managed=False,
            permissions=discord.Permissions.none(),
            is_assignable=lambda: True,
        )
        for idx, name in enumerate(("캐릭터 보유자", "학생", "요괴"), 101)
    ]
    guild.get_role = {r.id: r for r in guild.roles}.get
    thread.guild = guild
    return NS(
        user=NS(id=10),
        guild_id=1,
        channel_id=100,
        channel=thread,
        guild=guild,
        client=NS(user=NS(id=7)),
        permissions=NS(manage_threads=False),
        response=NS(
            is_done=Mock(return_value=False),
            send_message=AsyncMock(),
            edit_message=AsyncMock(),
            defer=AsyncMock(),
        ),
        edit_original_response=AsyncMock(),
        followup=NS(send=AsyncMock()),
    )


class Basics(TestCase):
    def test_configuration(self):
        env = {"DISCORD_TOKEN": "a", "OPENAI_API_KEY": "secret", "PORT": "8080"}
        for n, field in enumerate(
            ("GUILD_ID", "FORUM_CHANNEL_ID", "STAFF_CHANNEL_ID", "QA_CHANNEL_ID")
        ):
            env[field] = str(1234567890123456 + n)
        config = Config.load(env)
        self.assertEqual(8080, config.port)
        self.assertNotIn("secret", repr(config))
        for key, bad in (
            ("GUILD_ID", "link"),
            ("STAFF_CHANNEL_ID", env["QA_CHANNEL_ID"]),
            ("OPENAI_API_KEY", ""),
            ("DISCORD_TOKEN", ""),
            ("PORT", "-2"),
        ):
            with self.assertRaises(ValueError):
                Config.load({**env, key: bad})

    def test_prompt_markers_and_independence(self):
        with TemporaryDirectory() as folder:
            base = Path(folder)
            (base / "prompts").mkdir()
            for name in ("review", "qa"):
                (base / "prompts" / f"{name}.txt").write_text("[[여기에 입력]]\n", encoding="utf8")
            self.assertEqual(Rules.load(base), Rules("", ""))
            (base / "prompts/review.txt").write_text("[[여기에 입력]]\n심사비공개", encoding="utf8")
            (base / "prompts/qa.txt").write_text("공개된규정", encoding="utf8")
            rules = Rules.load(base)
            self.assertNotIn("심사비공개", rules.instructions("qa"))
            self.assertNotIn("공개된규정", rules.instructions("review"))
            self.assertEqual(rules.review, "심사비공개")

    def test_form_structured(self):
        form = (ROOT / "character-form.txt").read_text(encoding="utf8")
        form = form.replace("이름 :", "**이름**： 별").replace("이동속도:", "이동속도: 3")
        form = form.replace("특징:", "특징: 제외대상").replace("관계:", "관계도: 제외대상")
        slots = compact_form(form)
        self.assertIsInstance(slots, list)
        self.assertEqual((len(slots), slots[1], slots[12]), (17, "별", "3"))
        self.assertNotIn("제외대상", str(slots))
        self.assertNotIn("외모", str(slots))

    def test_reorder_typo_and_no_loss(self):
        form = "## 인사\n키/몸무게: 173/68\n지능: 3\n힘: 4\n냉철: 2\n성별: 남\n종족: 인간\n나이: 21\n이름: 강"
        self.assertEqual(compact_form(form)[1], "강")
        text = compact_form(
            form.replace("냉철", "냉쳘") + "\n외모: 검정, 성격: 차분\n[가속] {중}\n설명: 설명문"
        )
        for keep in ("냉쳘", "성격: 차분", "[가속] {중}", "설명문"):
            self.assertIn(keep, text)
        self.assertNotIn("사진", compact_form("**외모**: 사진\n관계 :\n성격: 활발"))
        self.assertIn("체력: -2", compact_form("체력: -2"))

    def test_optional_continuation_is_not_a_required_value(self):
        form = "성격: 조용함\n**외모**:\n검은 눈, 장발\n푸른 외투\n특징: 나무, 그림\n그림 수집\n체력: 3\n관계도: https://example.org\n냉쳘: 3"
        self.assertEqual(compact_form(form), "성격: 조용함\n체력: 3\n냉쳘: 3")
        self.assertIn("성격 차분", compact_form("외모: 단발\n성격 차분"))
        self.assertIn("성격: 단호함", compact_form("특징: 푸른색, 성격: 단호함"))

    def test_quota_third_use_starts_full_wait(self):
        t = [0]
        q = Quota(lambda: t[0])
        for t[0] in (0, 300, 599):
            with q.use(10, "review"):
                pass
        t[0] = 601
        with self.assertRaisesRegex(Notice, "9분 58초"):
            q.check(10, "review")
        q.check(11, "review")
        q.check(10, "qa")
        t[0] = 1199
        q.check(10, "review")
        with q.use(10, "review"):
            pass
        self.assertEqual(q.history[(10, "review")], [1199])

    def test_inflight_and_refund(self):
        q = Quota()
        with self.assertRaises(ValueError), q.use(10, "review", 12):
            with self.assertRaises(Notice):
                q.check(10, "review")
            with self.assertRaises(Notice), q.use(11, "review", 12):
                self.fail()
            raise ValueError()
        self.assertFalse(q.history or q.active or q.posts)

    def test_invalid_response_is_never_a_pass(self):
        for raw in (
            {"status": "incomplete"},
            {"status": "completed", "output": []},
            {
                "status": "completed",
                "output": [{"type": "message", "content": [{"type": "refusal"}]}],
            },
            response({"passed": "false", "issues": []}),
            response({"passed": False, "issues": []}),
            response({"passed": True, "issues": FAIL["semantic_issues"]}),
        ):
            with self.assertRaises(ValueError):
                validated("review", raw)

    def test_long_output_safety(self):
        output = review_text(
            "중위", Verdict(False, (("이름", "@everyone", "*수정*" * 900),) * 8), False
        )
        self.assertLess(len(output), 1900)
        self.assertNotIn("/검사", output)
        self.assertNotIn("@everyone", output)


class Flow(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.t = 0.0
        self.ai = AI(
            None, "dummy", "gpt-6-luna", Rules("일반규정", "공개설정"), clock=lambda: self.t
        )
        self.ai._request = AsyncMock(return_value=response(PASS))
        self.s = Service(CFG, self.ai, clock=lambda: self.t)
        self.rp = Roleplay(self.s, Options("", {}), None)
        self.rp.free._request = self.ai._request
        self.i = interaction()
        self.fetch = self.i.channel.fetch_message

    async def test_success_on_first_message_only(self):
        text = await self.s.review(self.i, "하위")
        self.assertIn("통과", text)
        self.fetch.return_value.add_reaction.assert_awaited_once_with("✅")
        self.assertEqual([c.args for c in self.fetch.await_args_list], [(100,)] * 3)

    async def test_role_grant_to_application_owner_even_for_moderator(self):
        self.i.user.id = 999
        self.i.permissions.manage_threads = True
        g = self.i.guild
        member = g.fetch_member.return_value
        holder, student, monster = g.roles
        member.roles = [student]
        await self.s.review(self.i, "하위", publish=True)
        g.fetch_member.assert_awaited_once_with(10)
        self.assertEqual(member.add_roles.await_args.args, (monster, holder))
        self.assertTrue(member.add_roles.await_args.kwargs["atomic"])
        member.roles = [holder]
        await self.s.review(self.i, "하위", publish=True)
        member.add_roles.assert_awaited_once()

    async def test_no_role_before_delivery_or_after_changed_or_failed(self):
        g = self.i.guild
        member = g.fetch_member.return_value
        self.ai._request.return_value = response(FAIL)
        await self.s.review(self.i, "중위", publish=True)
        self.ai._request.return_value = response(PASS)
        self.fetch.side_effect = [post(), post(), post(edited="latest")]
        await self.s.review(self.i, "하위", publish=True)
        self.fetch.side_effect = None
        self.i.channel.send.side_effect = OSError("cannot announce")
        with self.assertRaises(OSError):
            await self.s.review(self.i, "하위", publish=True)
        member.add_roles.assert_not_awaited()

    async def test_role_collision_or_privilege_refused_without_losing_pass(self):
        g = self.i.guild
        g.roles.append(g.roles[0])
        await self.s.review(self.i, "중위", publish=True)
        self.assertIn(self.i.channel.id, self.s.passed)
        g.roles.pop()
        g.roles[-1].permissions.administrator = True
        await self.s.review(self.i, "상위", publish=True)
        self.assertEqual(g.get_channel.return_value.send.await_count, 2)
        g.fetch_member.return_value.add_roles.assert_not_awaited()

    async def test_origin_only_on_qualified_manual_approval(self):
        await self.s.review(self.i, "오리진", publish=True)
        g = self.i.guild
        member = g.fetch_member.return_value
        member.add_roles.assert_not_awaited()
        async with AcademyBot(self.s, self.rp) as bot:
            bot.get_channel = lambda _: self.i.channel
            payload = NS(
                message_id=100,
                channel_id=100,
                guild_id=1,
                emoji=CHECK,
                member=NS(id=20, bot=False),
            )
            self.i.channel.permissions_for.return_value = discord.Permissions.none()
            await bot.on_raw_reaction_add(payload)
            member.add_roles.assert_not_awaited()
            self.i.channel.permissions_for.return_value = discord.Permissions(
                manage_threads=True
            )
            g.get_channel.return_value.permissions_for.return_value = (
                discord.Permissions(view_channel=True)
            )
            await bot.on_raw_reaction_add(payload)
            await bot.on_raw_reaction_add(payload)
            member.add_roles.assert_awaited_once()
            self.assertEqual(
                {r.id for r in member.add_roles.await_args.args}, {101, 102, 103}
            )

    async def test_reject_then_pass_edited(self):
        old, new = post("이름: 별\n학년: 2", True), post("이름: 별\n2학년 1반", edited="v2")
        self.fetch.side_effect = [old, old, new, new, new]
        self.ai._request.side_effect = [response(FAIL), response(PASS)]
        reply = await self.s.review(self.i, "중위")
        self.assertIn("불통과", reply)
        self.assertIn("반을 적어", reply)
        self.assertNotIn("❌", reply)
        old.add_reaction.assert_not_awaited()
        old.remove_reaction.assert_awaited_once_with(CHECK, self.i.client.user)
        await self.s.review(self.i, "중위")
        new.add_reaction.assert_awaited_once_with(CHECK)
        self.assertIn("2학년 1반", self.ai._request.await_args.args[0]["input"][1]["content"])

    async def test_nonbot_check_is_never_removed(self):
        self.ai._request.return_value = response(FAIL)
        await self.s.review(self.i, "상위")
        self.fetch.return_value.remove_reaction.assert_not_awaited()

    async def test_during_review_change(self):
        before, after = post("구버전"), post("신버전")
        self.fetch.side_effect = [before, after]
        self.assertIn("판정을 취소", await self.s.review(self.i, "중위"))
        before.add_reaction.assert_not_awaited()
        after.add_reaction.assert_not_awaited()

    async def test_race_after_adding_reaction(self):
        original = post()
        self.fetch.side_effect = [original, original, post(edited="v3")]
        self.assertIn("판정을 취소", await self.s.review(self.i, "하위"))
        original.remove_reaction.assert_awaited_once_with(CHECK, self.i.client.user)

    async def test_post_edit_event(self):
        await self.s.review(self.i, "상위")
        changed = post("수정본", checked=True)
        self.fetch.return_value = changed
        await self.s.edited(self.i.channel, self.i.client.user)
        changed.remove_reaction.assert_awaited_once_with(CHECK, self.i.client.user)
        self.assertFalse(self.s.passed)

    async def test_origin_without_ai_and_duplicate(self):
        self.fetch.return_value = post("", checked=True)
        await self.s.review(self.i, "오리진")
        with self.assertRaisesRegex(Notice, "이미 관리실"):
            await self.s.review(self.i, "오리진")
        self.ai._request.assert_not_awaited()
        self.i.guild.get_channel.assert_called_with(CFG.staff)
        sender = self.i.guild.get_channel.return_value.send
        sender.assert_awaited_once()
        self.assertIn("channels/1/100/100", sender.await_args.args[0])
        self.assertFalse(sender.await_args.kwargs["allowed_mentions"].users)
        self.assertEqual(len(self.s.quota.history[(10, "review")]), 1)
        self.fetch.return_value = post("새 신청서")
        await self.s.review(self.i, "오리진")
        self.assertEqual(sender.await_count, 2)

    async def test_denied_wrong_channel_user_and_server(self):
        self.i.user.id = 11
        with self.assertRaises(Notice):
            await self.s.review(self.i, "중위")
        self.i.permissions.manage_threads = True
        self.i.guild_id = 9
        with self.assertRaises(Notice):
            await self.s.review(self.i, "중위")
        self.i.guild_id = 1
        self.i.channel.parent_id = 555
        with self.assertRaises(Notice):
            await self.s.review(self.i, "중위")
        with self.assertRaises(Notice):
            await self.s.ask(self.i, "어디야?")
        self.ai._request.assert_not_awaited()

    async def test_after_edit_optional_sections_and_new_stats(self):
        form = "이름: 가람\n성격: 차분\n외모:\n긴 머리\n특징: 비공개사항\n나이: 17\n체력: 4"
        before = post(form)
        after = post(form.replace("체력: 4", "체력: 5"), edited="v2")
        self.fetch.side_effect = [before, before, before, after, after, after]
        await self.s.review(self.i, "중위")
        await self.s.review(self.i, "중위")
        self.assertEqual(2, self.ai._request.await_count)
        content = self.ai._request.await_args.args[0]["input"][1]["content"]
        self.assertIn("체력: 5", content)
        self.assertNotIn("체력: 4", content)
        self.assertIn(
            "긴 머리", content
        )  # 최신판은 심사 자료의 원문을 보내고 선택 항목을 판정에서 제외한다.
        self.assertIn("비공개사항", content)

    async def test_origin_never_to_model_even_when_staff_channel_missing(self):
        self.i.guild.get_channel.return_value = None
        with self.assertRaisesRegex(Notice, "관리실"):
            await self.s.review(self.i, "오리진")
        self.ai._request.assert_not_awaited()
        self.assertFalse(self.s.quota.history)

    async def test_fourth_attempt_never_calls_model(self):
        for n in range(3):
            self.fetch.return_value = post(f"이름: 버전{n}")
            await self.s.review(self.i, "하위")
        with self.assertRaisesRegex(Notice, "10분"):
            await self.s.review(self.i, "중위")
        self.assertEqual(3, self.ai._request.await_count)
        self.t += 600
        await self.s.review(self.i, "중위")
        self.assertEqual(4, self.ai._request.await_count)

    async def test_cache_scope_ttl_and_prefix(self):
        for tier, body in [("하위", "A"), ("하위", "A"), ("하위", "B"), ("상위", "B")]:
            await self.ai.review(100, tier, body)
        self.assertEqual(3, self.ai._request.await_count)
        items = [call.args[0] for call in self.ai._request.await_args_list]
        self.assertEqual(len({v["prompt_cache_key"] for v in items}), 1)
        self.assertEqual(items[0]["input"][0], items[-1]["input"][0])
        self.assertFalse(items[0]["store"])
        self.assertTrue(items[0]["text"]["format"]["strict"])
        self.t = 3601
        await self.ai.review(100, "상위", "B")
        self.ai.rules = Rules("개정", "공개설정")
        await self.ai.review(100, "상위", "B")
        self.assertEqual(5, self.ai._request.await_count)

    async def test_qa_private_prompt_not_sent(self):
        self.i.channel_id = CFG.qa
        self.ai._request.return_value = response({"answer": "확인된 설정이에요."})
        self.assertIn("확인된 설정", await self.s.ask(self.i, "질문"))
        await self.s.ask(self.i, "질문")
        self.ai._request.assert_awaited_once()
        payload = str(self.ai._request.await_args.args)
        self.assertNotIn("일반규정", payload)
        self.assertIn("공개설정", payload)

    async def test_empty_prompts(self):
        self.ai.rules = Rules("", "")
        self.i.channel_id = CFG.qa
        with self.assertRaisesRegex(Notice, "준비 중"):
            await self.s.ask(self.i, "질문")
        self.ai._request.assert_not_awaited()
        self.i.channel_id = 100
        self.ai._request.return_value = response(BASIC_PASS)
        self.assertIn("필수 정보만", await self.s.review(self.i, "하위"))

    async def test_timeout_does_not_cache_or_decide(self):
        self.ai._request.side_effect = TimeoutError
        with self.assertRaises(Notice):
            await self.s.review(self.i, "하위")
        self.assertFalse(self.ai.cache or self.s.quota.history or self.ai.pending)
        self.fetch.return_value.add_reaction.assert_not_awaited()

    async def test_button_owner_and_only_once(self):
        view = LevelView(self.s, self.i, self.rp)
        self.assertEqual(tuple(c.label for c in view.children), TIERS)
        stranger = interaction()
        stranger.user.id = 77
        self.assertFalse(await view.interaction_check(stranger))
        self.assertTrue(await view.interaction_check(self.i))
        await view.children[1].callback(self.i)
        panel = self.i.response.edit_message.await_args.kwargs["view"]
        await view.children[2].callback(self.i)
        self.ai._request.assert_not_awaited()
        await panel.choose(self.i, "confirm", (panel.model, panel.length))
        self.ai._request.assert_awaited_once()
        self.assertIn("중위", self.i.edit_original_response.await_args.kwargs["content"])

    async def test_discord_commands_real_serialization(self):
        async with AcademyBot(self.s, self.rp) as bot:
            defs = [cmd.to_dict(bot.tree) for cmd in bot.tree.get_commands(guild=bot.server)]
            self.assertEqual([d["name"] for d in defs[:2]], ["검사", "질문"])
            self.assertEqual(defs[1]["options"][0]["name"], "내용")
            self.assertTrue(bot.intents.message_content)
            self.assertIn("무료진단", [defn["name"] for defn in defs])
            await bot.inspect_post(self.i)
            kwargs = self.i.response.send_message.await_args.kwargs
            self.assertFalse(kwargs["ephemeral"])
            self.assertEqual(len(kwargs["view"].to_components()[0]["components"]), 4)
            self.i.channel_id = CFG.qa
            self.ai._request.return_value = response({"answer": "공개 답변"})
            await bot.ask(self.i, "학교는 어디 있나요?")
            self.assertFalse(self.i.response.send_message.await_args.kwargs["ephemeral"])
            panel = self.i.response.send_message.await_args.kwargs["view"]
            await panel.choose(self.i, "confirm", (panel.model, panel.length))
            self.assertIn("공개 답변", self.i.channel.send.await_args.args[0])

    async def test_uptime_endpoints(self):
        bot = NS(connected=False, is_ready=lambda: True, is_closed=lambda: False)
        async with TestClient(TestServer(make_web(bot))) as http:
            self.assertEqual((await http.get("/healthz")).status, 503)
            self.assertEqual((await http.get("/livez")).status, 200)
            bot.connected = True
            self.assertEqual((await http.head("/healthz")).status, 200)
            self.assertEqual(await (await http.get("/")).text(), "ready")
            self.assertEqual((await http.get("/prompts/review.txt")).status, 404)

    async def test_local_responses_http(self):
        calls = []

        async def receive(req):
            calls.append(await req.json())
            if len(calls) == 1:
                return web.json_response(response(PASS))
            return web.json_response({"error": "dummy"}, status=429)

        app = web.Application()
        app.router.add_post("/v1/responses", receive)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            with patch("ai.URL", str(server.make_url("/v1/responses"))):
                ai = AI(session, "dummy", CFG.model, Rules("검사기준", "공개정보"))
                self.assertTrue((await ai.review(8, "하위", "샘플")).passed)
                with self.assertRaisesRegex(Notice, "사용 한도"):
                    await ai.answer(10, "질문")
        self.assertEqual(calls[0]["model"], "gpt-6-luna")
        self.assertNotEqual(calls[0]["prompt_cache_key"], calls[1]["prompt_cache_key"])
