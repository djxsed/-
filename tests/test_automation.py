"""실제 API 키와 Discord를 쓰지 않는 인증·역극·회의실 통합 회귀 검사."""

import asyncio
import json
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch

import discord
from test_events import OUTPUT, START, EventCase, comment, items, result, sf
from test_npc import ONE, make_scene

from ai import Notice
from roleplay.artwork import Openverse
from roleplay.bulletin import MEETING, select
from roleplay.event_discord import search_photos
from roleplay.play import send_scene
from roleplay.providers import FREE_MODEL

PHOTO = {
    "tag": "숲",
    "id": 222,
    "url": "https://cdn.discordapp.com/attachments/1/1/a.png",
    "source": "직접 등록",
    "artist": "운영진",
}


def reply(code, data):
    obj = MagicMock()
    res = obj.__aenter__.return_value
    res.status = code
    res.json = AsyncMock(return_value=data)
    res.headers = {"Retry-After": "120"}
    return obj


class Auth(IsolatedAsyncioTestCase):
    def setUp(self):
        self.session = MagicMock()
        self.client = Openverse(self.session)
        self.client.client = "client-id"
        self.client.secret = "private-secret"
        self.session.post.return_value = reply(
            200, {"access_token": "abc", "expires_in": 600}
        )

    async def test_no_anonymous_calls(self):
        self.client.secret = ""
        with self.assertRaisesRegex(Notice, "OPENVERSE_CLIENT_SECRET"):
            await search_photos(self.client, "숲")
        self.session.post.assert_not_called()
        self.session.get.assert_not_called()

    async def test_token_and_retry(self):
        self.session.get.side_effect = [
            reply(401, {}),
            reply(200, {"verified": True}),
            reply(200, {"results": []}),
        ]
        self.assertTrue((await self.client.fetch("rate_limit/"))["verified"])
        await search_photos(self.client, "숲")
        self.assertEqual(self.session.post.call_count, 2)
        self.assertEqual(self.session.get.call_count, 3)
        form = self.session.post.call_args.kwargs["data"]
        self.assertEqual(form["grant_type"], "client_credentials")
        self.assertNotIn("private-secret", str(self.session.get.call_args_list))
        for call in self.session.get.call_args_list:
            self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer abc")
            self.assertFalse(call.kwargs["allow_redirects"])
        with self.assertRaises(ValueError):
            await self.client.fetch("https://example.org")

    async def test_throttle_no_retry_storm(self):
        self.session.get.return_value = reply(429, {})
        with self.assertRaisesRegex(Notice, "429"):
            await self.client.fetch("images/")
        with self.assertRaisesRegex(Notice, "대기"):
            await self.client.fetch("images/")
        self.session.get.assert_called_once()

    async def test_bad_credentials(self):
        self.session.post.return_value = reply(400, {"detail": "private-secret"})
        with self.assertRaisesRegex(Notice, "인증") as err:
            await self.client.fetch("images/")
        self.assertNotIn("private-secret", str(err.exception))
        self.session.get.assert_not_called()

    async def test_image_rejected_does_not_lose_text(self):
        exc = discord.Forbidden(NS(status=403, reason="forbidden"), "permissions")
        channel = NS(send=AsyncMock(side_effect=[exc, 123]))
        self.assertEqual(await send_scene(channel, "지문", {"embed": object()}), 123)
        self.assertNotIn("embed", channel.send.call_args.kwargs)
        channel.send = AsyncMock(side_effect=OSError("network"))
        with self.assertRaises(OSError):
            await send_scene(channel, "지문", {"embed": object()})
        channel.send.assert_awaited_once()

    async def test_select(self):
        for text in (
            "잡담",
            "[제외] 서버 규칙",
            "[안건] 신고자",
            "[안건] api_key = 123",
            "[개인정보] 계좌",
            "서버 a@email.org",
            "서버 비밀번호",
            "/공지 이번 달",
        ):
            self.assertEqual(select(comment(11, text), False), ("", ""))
        note = comment(
            11, "[공개설정] 학교가 바뀐다\n오늘 저녁 뭐야\n서버 점검은 일요일"
        )
        self.assertEqual(select(note, True), ("[공개설정] 학교가 바뀐다", ""))
        note.author.guild_permissions = NS(administrator=True)
        self.assertEqual(
            select(note, False),
            ("[공개설정] 학교가 바뀐다\n서버 점검은 일요일", "학교가 바뀐다"),
        )


class Automation(EventCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        for name in ("bulletin", "artwork"):
            self.stack.enter_context(patch("roleplay." + name + ".now", lambda: self.t))
        self.p = self.en.pictures
        self.p.provider.client = "id"
        self.p.provider.secret = "test-only"
        self.b = self.en.bulletins
        self.meeting = self.channel(MEETING, discord.TextChannel)
        self.meeting.guild = self.g
        self.meeting.type = discord.ChannelType.text
        self.notes = [
            comment(
                sf(self.t),
                "[결정] 서버 규칙을 토요일에 공지 <@12345> https://example.org",
            ),
            comment(sf(self.t - 1), "[제외] 서버 내부 비밀"),
            comment(sf(self.t - 2), "[공개설정] 해변에 새 등대가 있다"),
            comment(sf(self.t - 3), "서버 비밀번호 9876"),
            comment(sf(self.t - 4), "오늘 밥 뭐먹지"),
            comment(sf(self.t - 5), "서버 공지 봇", bot=True),
            comment(sf(self.t - 6), "서버 웹훅", proxy=1),
        ]
        self.notes[2].author.guild_permissions = NS(administrator=True)
        self.meeting.history = lambda **kw: items(self.notes)
        self.requests = []

        def request(payload):
            fields = json.loads(payload["input"][1]["content"])
            self.requests.append(fields)
            return result(
                {
                    "summary": "토요일에 규칙 공지 예정",
                    "suggestions": [
                        f"학교와 등대 간 탐방 {j + 1}회차를 열자"
                        for j in range(fields["제안_개수"])
                    ],
                }
            )

        self.rp.free._request = AsyncMock(side_effect=request)

    async def test_command_registration(self):
        commands = {
            g.name: g.to_dict(self.bot.tree)
            for g in self.bot.tree.get_commands(guild=self.bot.server)
        }
        for group in ("이미지", "서버정보"):
            self.assertEqual(int(commands[group]["default_member_permissions"]), 8)
            for cmd in commands[group]["options"]:
                self.assertLessEqual(len(cmd["options"]), 25)
                for opt in cmd["options"]:
                    self.assertNotEqual(opt["description"], "…")
        self.assertEqual(commands["질문"]["options"][0]["name"], "내용")

    async def test_automatic_gate_and_restart(self):
        self.assertFalse(self.b.due)
        self.assertIsNone(await self.db.claim_bulletin(False))
        await self.b.setup(
            self.i, 사용=True, 요약채널=self.news, 제안수=4, 역극반영=True
        )
        self.assertEqual(self.b.due, self.t + 86400)
        await self.b.preview(self.i)
        self.rp.free._request.assert_not_awaited()
        preview = self.i.edit_original_response.call_args.kwargs["content"]
        self.assertIn("등대", preview)
        self.assertNotIn("잡담", preview)
        self.assertIsNone(await self.db.claim_bulletin(False))
        self.t += 86400
        await self.b.tick()
        row = await self.db.automation()
        self.assertIn("게시 완료", row["status"])
        self.assertEqual(len(row["report"]["ideas"]), 4)
        self.assertEqual(self.b.due, self.t + 86400)
        self.assertEqual(self.news.send.await_count, 1)
        self.assertIn("업데이트 제안 4건", self.staff.send.call_args.args[0])
        self.assertEqual(len(self.requests), 1)
        doc = self.requests[0]
        self.assertTrue(doc["서버_배경"] and doc["기본_배경"])
        self.assertEqual(len(doc["회의_시간순_KST"]), 2)
        for excluded in (
            "12345",
            "https://",
            "밥 뭐",
            "9876",
            "비밀",
            "웹훅",
            "공지 봇",
        ):
            self.assertNotIn(excluded, str(doc["회의_시간순_KST"]))
        self.assertNotIn("토요일에 공지", str(row))
        self.assertEqual(self.rp.engine.background, "해변에 새 등대가 있다")
        self.assertEqual(self.en.ai.background, self.rp.engine.background)
        await self.en.open()
        self.assertEqual(self.b.due, self.t + 86400)
        self.t += 86400
        await self.b.tick()
        self.assertEqual(len(self.requests), 1)
        self.notes[0].content = "[결정] 서버 규칙을 금요일에 공지"
        self.t += 86400
        await self.b.tick()
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(len(self.requests[-1]["최근_제안"]), 4)
        await self.b.setup(self.i, 사용=False, 역극반영=False)
        self.assertEqual(self.rp.engine.background, "")
        self.assertEqual(self.b.due, 0)
        self.t += 86400
        self.assertIsNone(await self.db.claim_bulletin(False))

    async def test_staff_only_and_bad_source(self):
        self.i.user.guild_permissions.administrator = False
        for call in (
            self.p.check,
            self.p.setup,
            self.b.manual,
            self.b.setup,
            self.b.status,
            self.b.preview,
        ):
            with self.assertRaises(Notice):
                await call(self.i)
        self.i.user.guild_permissions.administrator = True
        self.meeting.permissions_for.return_value = discord.Permissions.none()
        with self.assertRaisesRegex(Notice, "회의실"):
            await self.b.setup(self.i, 사용=True)
        self.assertEqual(self.b.due, 0)
        self.meeting.guild = NS(id=111)
        with self.assertRaisesRegex(Notice, "회의실"):
            await self.b.setup(self.i, 사용=True)
        self.rp.free._request.assert_not_awaited()

    async def test_failure_and_recovery(self):
        await self.b.setup(self.i, 사용=True, 요약채널=self.news, 제안수=2, 주기시간=2)
        self.t += 7200
        original = self.staff.send.side_effect
        self.staff.send.side_effect = OSError("failed")
        await self.b.tick()
        row = await self.db.automation()
        self.assertTrue(row["pending"])
        self.assertFalse(row["report"])
        self.assertEqual(self.news.send.await_count, 1)
        self.assertEqual(self.b.due, self.t + 900)
        self.staff.send.side_effect = original
        await self.en.open()
        await self.b.manual(self.i)
        self.assertEqual(self.news.send.await_count, 1)
        self.rp.free._request.assert_awaited_once()
        row = await self.db.automation()
        self.assertFalse(row["pending"])
        self.assertEqual(len(row["report"]["ideas"]), 2)
        self.assertIn("제안 2건", self.staff.send.call_args.args[0])

    async def test_zero_count_unchanged_and_reset(self):
        await self.b.setup(self.i, 제안수=0, 요약채널=self.news)
        await self.b.manual(self.i)
        await self.b.manual(self.i)
        self.rp.free._request.assert_awaited_once()
        self.assertEqual(self.news.send.await_count, 1)
        self.assertFalse((await self.db.automation())["report"]["ideas"])
        await self.b.manual(self.i, 재작성=True)
        self.assertEqual(self.news.send.await_count, 2)
        self.assertFalse(self.b.due)
        with self.assertRaises(Notice):
            await self.b.reset(self.i, "아니오")
        await self.b.reset(self.i, "초기화")
        row = await self.db.automation()
        self.assertEqual(row["report"], {})
        self.assertEqual(row["bulletin"], {})
        self.assertEqual(row["due"], 0)

    async def test_claim_and_bad_output(self):
        token, *_ = await self.db.claim_bulletin(True)
        with self.assertRaisesRegex(Notice, "이미"):
            await self.b.manual(self.i)
        with self.assertRaisesRegex(Notice, "정리 중"):
            await self.b.setup(self.i, 제안수=5)
        self.t += 400
        with self.assertRaisesRegex(Notice, "만료"):
            await self.db.bulletin_progress(token, {})
        await self.b.manual(self.i)
        before = (await self.db.automation())["report"]
        self.assertTrue(before)
        self.rp.free._request = AsyncMock(
            return_value=result({"summary": "공지", "suggestions": ["중복"] * 3})
        )
        await self.b.manual(self.i, 재작성=True)
        self.assertEqual((await self.db.automation())["report"], before)
        self.assertIn(
            "제안 수", self.i.edit_original_response.call_args.kwargs["content"]
        )

    async def test_empty_and_cancel(self):
        self.notes.clear()
        await self.b.manual(self.i)
        self.rp.free._request.assert_not_awaited()
        self.assertIn(
            "선별된 글", self.i.edit_original_response.call_args.kwargs["content"]
        )
        self.assertFalse((await self.db.automation())["report"])

    async def test_pictures_budget(self):
        await self.p.setup(
            self.i, 방식="자동검색", 범위="전체", 턴간격=3, 대기분=10, 하루검색=2
        )
        with patch(
            "roleplay.artwork.search_photos", AsyncMock(return_value=[PHOTO])
        ) as search:
            self.assertFalse(await self.p.scene(self.news, "숲", "이벤트", 2))
            self.assertFalse(await self.p.scene(self.news, "없음", "이벤트", 3))
            self.assertTrue(await self.p.scene(self.news, "숲", "이벤트", 3))
            self.assertTrue(await self.p.scene(self.news, "숲", "일반역극", 3))
            self.assertFalse(await self.p.scene(self.news, "해변", "이벤트", 3))
            search.assert_awaited_once()
            self.t += 601
            self.assertTrue(await self.p.scene(self.news, "해변", "이벤트", 3))
            self.t += 601
            await self.en.open()
            self.assertEqual(self.p.cfg["daily"], 2)
            self.assertFalse(await self.p.scene(self.news, "학교", "이벤트", 3))
            self.assertEqual(search.await_count, 2)
            self.t += 86400
            self.assertTrue(await self.p.scene(self.news, "학교", "이벤트", 3))
            self.assertEqual((await self.db.automation())["searches"], 1)
            self.assertEqual(search.await_count, 3)

    async def test_race_max_budget(self):
        results = await asyncio.gather(
            *(self.db.reserve_search(2, 0) for _ in range(8))
        )
        self.assertEqual(sum(bool(v) for v in results), 2)
        self.assertIsNone(await self.db.reserve_search(0, 0))

    async def test_npc_selects_only_on_interval(self):
        await self.p.setup(self.i, 방식="자동검색", 범위="일반역극", 턴간격=2)
        s = make_scene()
        s.model = FREE_MODEL
        s.channel = self.news
        self.rp.free._request = AsyncMock(
            side_effect=[result(ONE), result(dict(ONE, picture="숲")), result(ONE)]
        )
        with patch(
            "roleplay.artwork.search_photos", AsyncMock(return_value=[PHOTO])
        ) as search:
            for n in range(3):
                await self.rp.engine.turn(s, 100 + n, "이용자 지문")
            search.assert_awaited_once()
            self.assertEqual(search.call_args.args[1:], ("숲", ""))
            self.assertEqual(s.turns, 3)
            for idx, req in enumerate(self.rp.free._request.call_args_list):
                schema = req.args[0]["text"]["format"]["schema"]
                self.assertEqual("picture" in schema["required"], idx == 1)
                self.assertEqual(
                    "embed" in self.news.send.call_args_list[idx].kwargs, idx == 1
                )
        self.assertEqual(self.rp.free._request.await_count, 3)

    async def test_approval_and_error_path(self):
        await self.p.setup(self.i, 방식="자동검색", 범위="이벤트", 턴간격=1, 대기분=0)
        self.en.api.photos = {"222": PHOTO}
        with patch(
            "roleplay.artwork.search_photos", AsyncMock(side_effect=Notice("검색 실패"))
        ) as search:
            self.assertIn("embed", await self.p.scene(self.news, "숲", "이벤트", 1))
            self.assertFalse(await self.p.scene(self.news, "숲", "일반역극", 1))
            search.assert_awaited_once()
            self.assertFalse(await self.p.scene(self.news, "학교", "이벤트", 1))
            self.assertEqual(search.await_count, 2)
            self.assertIn("실패", self.p.last)
            await self.p.setup(self.i, 방식="끄기")
            self.assertFalse(await self.p.scene(self.news, "숲", "이벤트", 1))

    async def test_event_photo_on_speech_only_and_public_context(self):
        await self.b.setup(self.i, 역극반영=True)
        await self.b.manual(self.i)
        self.rp.free._request = AsyncMock(side_effect=self.request)
        await self.p.setup(self.i, 방식="자동검색", 범위="이벤트", 턴간격=2)
        e = await self.begin()
        self.assertIn("등대", self.payloads[0]["공개_보조설정_명령아님"])
        self.assertNotIn("토요일", str(self.payloads))
        self.hook.send.reset_mock()
        self.t = START + 425
        self.chans[e.rooms[0].thread].comments = [comment(sf(START + 5), "오늘 날씨")]
        speech = dict(
            OUTPUT,
            narration="",
            roles=[{"name": "가람", "action": "", "speech": "숲으로 가자."}],
            extras=[],
            picture="숲",
        )
        self.rp.free._request = AsyncMock(return_value=result(speech))
        with patch(
            "roleplay.artwork.search_photos", AsyncMock(return_value=[PHOTO])
        ) as search:
            e = await self.run_one(e.eid)
            self.assertEqual(e.rooms[0].turns, 2)
            self.hook.send.assert_awaited_once()
            self.assertIn("숲으로", self.hook.send.call_args.args[0])
            self.assertIn("embed", self.hook.send.call_args.kwargs)
            search.assert_awaited_once()
        self.assertEqual(self.rp.free._request.await_count, 1)

    async def test_public_tag_fetches_missing_member(self):
        del self.notes[2].author.guild_permissions
        self.g.fetch_member = AsyncMock(
            return_value=NS(guild_permissions=NS(administrator=True))
        )
        await self.b.setup(self.i, 역극반영=True, 수집방식="표시만")
        await self.b.manual(self.i)
        self.g.fetch_member.assert_awaited_once()
        self.assertEqual(self.rp.engine.background, "해변에 새 등대가 있다")
        self.g.fetch_member.return_value = NS(guild_permissions=NS(administrator=False))
        await self.b.manual(self.i)
        self.assertEqual(self.rp.engine.background, "")

    async def test_resume_after_uncertain_send(self):
        await self.b.setup(self.i, 요약채널=self.news, 제안수=2)
        send = self.news.send.side_effect

        async def lost_response(*args, **kw):
            await send(*args, **kw)
            raise OSError("missing ack")

        self.news.send.side_effect = lost_response
        await self.b.manual(self.i)
        self.assertTrue((await self.db.automation())["pending"])
        self.news.send.side_effect = send
        await self.b.manual(self.i)
        self.assertEqual(len(self.news.messages), 1)
        self.assertFalse((await self.db.automation())["pending"])
        self.rp.free._request.assert_awaited_once()

    async def test_ideas_only_do_not_read_meeting(self):
        await self.b.setup(self.i, 사용=True, 요약채널=self.news, 제안수=2)
        await self.b.manual(self.i)
        before = await self.db.automation()
        self.meeting.history = MagicMock(side_effect=AssertionError("회의실 재조회"))
        self.t += 300
        self.rp.free._request = AsyncMock(
            return_value=result({"suggestions": ["새 장소 공개", "룰북에 항목 추가"]})
        )
        await self.b.suggest(self.i)
        after = await self.db.automation()
        self.meeting.history.assert_not_called()
        self.assertEqual(after["due"], before["due"])
        self.assertEqual(after["report"]["summary"], before["report"]["summary"])
        self.assertEqual(after["report"]["ideas"], ["새 장소 공개", "룰북에 항목 추가"])
        self.assertIn("업데이트 제안 2건", self.staff.send.call_args.args[0])
        self.assertEqual(self.news.send.await_count, 1)
        data = json.loads(
            self.rp.free._request.call_args.args[0]["input"][1]["content"]
        )
        self.assertIn("토요일", data["최근_서버_요약"])
        self.assertNotIn("회의_시간순_KST", data)

    async def test_no_private_text_in_disabled_context(self):
        await self.b.manual(self.i)
        self.assertEqual(self.en.ai.background, "")
        self.assertEqual(self.rp.engine.background, "")
        row = await self.db.automation()
        self.assertEqual(row["report"]["public"], "")
        self.assertNotIn("등대가 있다", str(row))
        self.assertNotIn(self.p.provider.secret, str(row))

    async def test_retarget_does_not_relay_pending(self):
        await self.b.setup(self.i, 요약채널=self.news, 제안수=1)
        self.staff.send.side_effect = OSError()
        await self.b.manual(self.i)
        self.assertTrue((await self.db.automation())["pending"])
        await self.b.setup(self.i, 제안채널=self.news)
        self.assertFalse((await self.db.automation())["pending"])
        self.news.send.assert_awaited_once()

    async def test_excluded_last_public_note(self):
        await self.b.setup(self.i, 역극반영=True)
        await self.b.manual(self.i)
        self.assertIn("등대", self.rp.engine.background)
        self.notes[:] = [comment(sf(self.t), "[제외] [공개설정] 삭제한 설정")]
        await self.b.manual(self.i)
        self.rp.free._request.assert_awaited_once()
        self.assertEqual(self.rp.engine.background, "")
        await self.en.open()
        self.assertEqual(self.en.ai.background, "")

    async def test_poll_picks_up_overdue_job_once(self):
        await self.b.setup(self.i, 사용=True, 주기시간=1, 제안수=0, 요약채널=self.news)
        self.t += 7500
        await self.en.open()
        self.bot.is_closed = MagicMock(side_effect=[False, True])
        self.bot.is_ready = MagicMock(return_value=True)
        self.bot.connected = True
        self.en.next_check = self.t + 500
        with patch("roleplay.event_engine.asyncio.sleep", new=AsyncMock()):
            await self.en.poll()
        self.assertIn(-2, self.en.jobs)
        await self.en.jobs[-2]
        self.rp.free._request.assert_awaited_once()
        self.news.send.assert_awaited_once()
        self.assertEqual(self.b.due, self.t + 3600)
        self.bot.is_closed = MagicMock(return_value=False)
