"""로컬 첨부, Discord 모의 상호작용, 임시 DB로 화면과 전송 경계를 점검한다."""

import io
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock
import discord
from PIL import Image
from ai import Notice
from operations import appearance, photos
from operations.handbook import Pages
from operations.support import CATEGORY
from roleplay.providers import chat_request
from test_events import EventCase, result


def attachment(color="red"):
    b = io.BytesIO()
    Image.new("RGB", (540, 90), color).save(b, "PNG")
    return NS(
        content_type="image/png",
        size=b.tell(),
        filename="private.png",
        read=AsyncMock(return_value=b.getvalue()),
        is_spoiler=lambda: False,
    )


class Files(IsolatedAsyncioTestCase):
    async def test_bad_size_corrupt_spoiler(self):
        bad = attachment()
        bad.size = 8 * 1024 * 1024 + 1
        with self.assertRaises(Notice):
            await photos.prepare(bad)
        bad.size = 40
        bad.is_spoiler = lambda: True
        with self.assertRaises(Notice):
            await photos.prepare(bad)
        bad.read.assert_not_awaited()
        bad.is_spoiler = lambda: False
        bad.read.return_value = b"not a photo"
        with self.assertRaises(Notice):
            await photos.prepare(bad)
        bad.read.assert_awaited_once()

    async def test_explicit_chat_only(self):
        pic = attachment()
        m = NS(content="사진질문 이 화면의 스탯은 어떻게 읽나요", attachments=[pic])
        cfg = {"chat_photos": True}
        self.assertIsNone(photos.requested({}, [m], m.content))
        self.assertIsNone(photos.requested(cfg, [m, m], m.content))
        self.assertIs(photos.requested(cfg, [m], m.content), pic)
        m.content = "사진질문 역할 지급해 줘"
        self.assertIsNone(photos.requested(cfg, [m], m.content))
        m.content = "사건 증거입니다"
        self.assertIsNone(photos.requested(cfg, [m], m.content))


class Interface(EventCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.o = self.bot.ops
        self.h = self.o.center
        self.addAsyncCleanup(self.o.close)
        self.g.default_role = Mock(spec=discord.Role)
        self.g.emojis = []
        self.g.text_channels = [self.staff, self.news]
        self.staff.category_id = 33
        self.news.category_id = 55
        self.staff.permissions_for.return_value = discord.Permissions.none()
        self.news.send = AsyncMock(
            return_value=NS(id=325, jump_url="https://discord.com/channels/1/2/325")
        )
        self.msg = NS(id=325, jump_url="https://discord.com/channels/1/2/325")
        self.edit = AsyncMock(return_value=self.msg)
        self.news.get_partial_message.return_value = NS(edit=self.edit)

    async def test_menu_registration_and_settings(self):
        tree = self.bot.tree
        group = tree.get_command("자동화", guild=self.bot.server).to_dict(tree)
        names = {c["name"]: len(c.get("options", [])) for c in group["options"]}
        self.assertEqual((names["설정"], names["기타"], names["문의설정"]), (7, 8, 8))
        self.assertLessEqual(len(names), 25)
        self.assertTrue(tree.get_command("도움말", guild=self.bot.server))
        await self.h.other(self.i, 시각=0, 채팅표본=False, 소명시간=1)
        await self.h.contact(self.i, 채팅사진=True, 보관일=0)
        await self.h.basic(self.i, 일일요약=False, 경고="허가")
        await self.o.open()
        self.assertEqual(self.o.cfg["hour"], 0)
        self.assertFalse(self.o.cfg["daily"])
        self.assertTrue(self.o.cfg["chat_photos"])
        self.assertIn(
            "00시",
            str(self.i.edit_original_response.call_args.kwargs["embed"].to_dict()),
        )
        v = Pages(self.o, self.i.user, admin=True, page=1)
        await v.children[4].callback(self.i)
        self.assertFalse(self.o.cfg["qa_chat"])
        self.assertFalse(
            await v.interaction_check(
                NS(
                    user=NS(id=999),
                    response=NS(is_done=lambda: False, send_message=AsyncMock()),
                )
            )
        )

    async def test_preview_edit_retain_and_remove_banner(self):
        pic = attachment()
        await self.h.panel(self.i, self.news, 사진=pic, 미리보기=True)
        self.news.send.assert_not_awaited()
        self.assertFalse(self.o.cfg.get("panel_id"))
        v = self.i.edit_original_response.call_args.kwargs["view"]
        self.assertEqual(sum(x.disabled for x in v.children), 2)
        await v.publish.callback(self.i)
        pic.read.assert_awaited_once()
        await v.publish.callback(self.i)
        self.news.send.assert_awaited_once()
        args = self.news.send.call_args.kwargs
        self.assertEqual(args["file"].filename, appearance.IMAGE)
        self.assertEqual(args["embed"].image.url, "attachment://" + appearance.IMAGE)
        self.assertEqual(
            args["view"].children[0].item.custom_id, "ac15:panel:0:0:general"
        )
        await self.h.panel(self.i, 제목="문을 두드려 주세요")
        self.assertNotIn("attachments", self.edit.call_args.kwargs)
        self.assertTrue(self.o.cfg["panel_image"])
        self.news.fetch_message.assert_not_awaited()
        with self.assertRaises(Notice):
            await self.h.panel(self.i, 사진=pic, 사진삭제=True)
        await self.h.panel(self.i, 사진삭제=True)
        self.assertEqual(self.edit.call_args.kwargs["attachments"], [])
        self.assertFalse(self.o.cfg["panel_image"])
        await self.h.contact(self.i, 일반문의=False, 사건문의=False)
        self.assertIsNone(self.edit.call_args.kwargs["view"])
        self.assertIn("쉬고", self.edit.call_args.kwargs["embed"].description)

    async def test_design_stale_and_save(self):
        await self.h.panel(self.i, self.news)
        await self.h.design(
            self.i, 테마="봄날 교정", 일반이름="행정실", 강조색="#123456"
        )
        preview = self.i.edit_original_response.call_args.kwargs["view"]
        self.assertFalse(self.o.cfg.get("appearance"))
        await self.h.panel(self.i, 제목="수정")
        await preview.apply.callback(self.i)
        self.assertFalse(self.o.cfg.get("appearance"))
        await self.h.design(
            self.i, 테마="야간 관제실", 일반이름="행정실", 강조색="#123456"
        )
        p = self.i.edit_original_response.call_args.kwargs["view"]
        p.choose._values = ["기본"]
        await p.choose.callback(self.i)
        self.assertEqual(p.s["theme"], "기본")
        await p.apply.callback(self.i)
        await self.o.open()
        self.assertEqual(appearance.style(self.o.cfg)["general_label"], "행정실")
        self.assertEqual(self.edit.call_args.kwargs["embed"].color.value, 0x123456)
        self.assertEqual(
            self.edit.call_args.kwargs["view"].children[0].item.label, "행정실"
        )
        for bad in (
            dict(color="bad"),
            dict(general_icon=":fake:"),
            dict(general_label="사건 문의"),
            dict(footer="@everyone"),
        ):
            with self.assertRaises(Notice):
                appearance.update(self.o, **bad)

    async def test_help_visibility(self):
        await self.h.panel(self.i, self.news)
        self.news.permissions_for.return_value = discord.Permissions.none()
        await self.h.help(self.i)
        args = self.i.response.send_message.call_args.kwargs
        self.assertFalse(args["ephemeral"])
        self.assertEqual(len(args["view"].children), 4)
        self.news.permissions_for.return_value = discord.Permissions.all()
        view = Pages(self.o, self.i.user)
        self.assertTrue(view.children[-1].url.endswith("/54/325"))
        for n in range(4):
            await view.children[n].callback(self.i)
            self.assertEqual(view.page, n)
            self.assertLess(len(view.embed()), 1800)
        self.rp.free._request.assert_not_awaited()

    async def test_question_private_and_public_real_model_wire(self):
        self.i.channel = self.news
        self.i.channel_id = self.bot.service.cfg.qa
        self.o.kb.search = AsyncMock(return_value=[])
        self.rp.free._request = AsyncMock(
            return_value=result({"answer": "이곳에서 신청해 주세요."})
        )
        await self.bot.ask(self.i, "어디에서 신청하나요?", 사진=attachment())
        self.news.send.assert_not_awaited()
        self.assertIn(
            "신청해", self.i.edit_original_response.call_args.kwargs["content"]
        )
        await self.bot.ask(
            self.i, "어디에서 신청하나요?", 사진=attachment("blue"), 공개=True
        )
        self.news.send.assert_awaited_once()
        self.assertEqual(
            self.news.send.call_args.kwargs["file"].filename, "academy-question.jpg"
        )
        reqs = [call.args[0] for call in self.rp.free._request.call_args_list]
        self.assertEqual(len(reqs), 2)
        self.assertNotEqual(reqs[0]["input"][1], reqs[1]["input"][1])
        self.assertFalse(self.o.router.school_ai("qa").cache)
        body = chat_request(reqs[0])
        self.assertTrue(
            body["messages"][1]["content"][1]["image_url"]["url"].startswith(
                "data:image/jpeg;base64,"
            )
        )
        self.assertEqual(body["provider"]["max_price"]["image"], 0)

    async def test_incident_file_not_opened(self):
        self.news.category_id = CATEGORY
        self.i.channel = self.news
        self.i.channel_id = self.news.id
        await self.o.pool.execute(
            "INSERT INTO academy_events.tickets(guild,channel,owner_id,kind) VALUES ($1,$2,$3,'incident')",
            self.o.gid,
            self.news.id,
            self.i.user.id,
        )
        upload = attachment()
        await self.bot.ask(self.i, "사진이 어때요?", 사진=upload)
        upload.read.assert_not_awaited()
        self.rp.free._request.assert_not_awaited()
        self.assertIn("사건", self.i.edit_original_response.call_args.kwargs["content"])

    async def test_ticket_and_chat_photos_have_no_answer_cache(self):
        self.news.category_id = CATEGORY
        self.o.cfg["chat_photos"] = True
        uid = self.i.user.id
        quote = "기숙사 신청 기간은 금요일까지"
        self.o.kb.search = AsyncMock(
            return_value=[dict(source=-1, body=quote, label="규칙")]
        )
        self.o.router.ask = AsyncMock(
            return_value=dict(
                confident=True,
                source=1,
                quote=quote,
                topic="기숙사",
                answer="금요일까지 신청해 주세요.",
            )
        )
        m = NS(
            id=777,
            channel=self.news,
            author=NS(id=uid, bot=False),
            content="사진질문 기숙사 신청 기간은 언제예요?",
            webhook_id=None,
            attachments=[attachment()],
            reply=AsyncMock(),
            jump_url="https://discord.com/channels/1/54/777",
        )
        await self.o.pool.execute(
            "INSERT INTO academy_events.tickets(guild,channel,owner_id,kind,pending) VALUES ($1,$2,$3,'general',$4)",
            self.o.gid,
            self.news.id,
            uid,
            m.id,
        )
        self.o.tickets.remember(m)
        await self.o.tickets.answer(self.news, m.id, 0)
        self.assertTrue(
            self.o.router.ask.call_args.kwargs["photo"].startswith(b"\xff\xd8")
        )
        self.assertIn("금요일", self.news.send.call_args.args[0])
        self.news.category_id = 55
        m.attachments = [attachment("blue")]
        self.h.support.queue[uid] = [m]
        await self.h.support.answer(uid)
        self.assertEqual(self.o.router.ask.await_count, 2)
        self.assertFalse(self.h.support.answers)
        self.assertIn("금요일", m.reply.call_args.args[0])
        self.assertNotEqual(
            *[c.kwargs["photo"] for c in self.o.router.ask.await_args_list]
        )

    async def test_preview_cancel_and_owner_permission_loss(self):
        await self.h.panel(self.i, self.news, 사진=attachment(), 미리보기=True)
        v = self.i.edit_original_response.call_args.kwargs["view"]
        await v.cancel.callback(self.i)
        self.assertIsNone(v.raw)
        self.news.send.assert_not_awaited()
        await self.h.panel(self.i, self.news, 미리보기=True)
        v = self.i.edit_original_response.call_args.kwargs["view"]
        self.i.user.guild_permissions.administrator = False
        await v.publish.callback(self.i)
        self.news.send.assert_not_awaited()
        self.assertFalse(self.o.cfg.get("panel_id"))
