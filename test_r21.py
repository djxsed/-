"""R21 변경 경로만 검사한다. 실제 네트워크 대신 격리된 DB와 Discord 모형 사용."""

from unittest.mock import AsyncMock
from types import SimpleNamespace as NS
import discord
import test_r15 as fixtures
from test_events import items
from ai import Notice
from operations.forums import CAST, GROUP
from operations.policy import points
from operations.quarantine import BIN
from operations.knowledge import link


class Flows(fixtures.AutomationSetup):
    async def test_forum(self):
        def make(cid, name, postname, body, archived):
            f = self.channel(cid, discord.ForumChannel)
            f.name = name
            f.guild = self.g
            f.category_id = 51
            f.nsfw = False
            f.threads = []
            t = self.thread(f, postname, archived=archived)
            t.is_private.return_value = False
            t.applied_tags = []
            t.messages[t.id] = NS(
                id=t.id,
                content=body,
                webhook_id=None,
                author=self.person,
                created_at=discord.utils.utcnow(),
                edited_at=None,
            )
            f.archived_threads = lambda **kw: items([t] if archived else [])
            return f, t

        self.g.get_thread = self.chans.get
        f, t = make(238, "유저 이벤트", "설산", "눈사람과 함께하는 눈꽃축제", False)
        await self.o.source(self.i, f, "유저이벤트", "공개")
        ref = (await self.o.kb.search("눈꽃축제", "qa", local=False, history=False))[0]
        self.assertIn(f"/{t.id}/{t.id}", link(self.g.id, ref))
        self.assertTrue(self.o.kb.usable(ref))
        await self.o.source(self.i, f, "제외")
        self.assertFalse(self.o.kb.usable(ref))
        ca, tc = make(
            CAST, "신청서", "가람", "가람의 능력은 기상 조작\n오너 연락처 비밀", True
        )
        gr, tg = make(
            GROUP, "집단 개설 신청", "등대연합", "등대연합은 항구에 있어요", False
        )
        for q, kind, cid in [
            ("가람 캐릭터 능력은?", "qa", CAST),
            ("등대연합 집단의 위치", "meeting", GROUP),
        ]:
            r = (await self.o.kb.search(q, kind))[0]
            self.assertEqual(r["source"], cid)
            self.assertNotIn("비밀", r["body"])
        ca.permissions_for.return_value = discord.Permissions.none()
        self.assertFalse(await self.o.kb.forums.lookup("가람 캐릭터", "qa", 2))
        tc.fetch_message.assert_awaited_once()
        tg.fetch_message.assert_awaited_once()

    async def test_weighted_and_review(self):
        self.o.cfg["warning"] = "자동"
        mod = self.h.mod
        self.assertEqual(
            [points(k, 3) for k in ("1.2", "2.2", "3.1", "4.2", "추가1")],
            [1, 2, 3, 5, 3],
        )
        r = await mod.create(self.person, "3.2", "비난", "", "msg:333")
        self.assertAlmostEqual(
            (r["due"] - r["created"]).total_seconds(), 72 * 3600, delta=2
        )
        with self.assertRaises(Notice):
            await mod.appeal(self.person.id, r["id"], "확인")
        await self.pool.execute(
            "UPDATE academy_events.mod_cases SET due=now() WHERE id=$1", r["id"]
        )
        await mod.sweep()
        applied = await self.h.fetch("case", r["id"])
        self.assertEqual(applied["level"], 3)
        self.person.timeout.assert_awaited_once()
        await self.pool.execute(
            "UPDATE academy_events.strikes SET decay=now() WHERE guild=$1", self.g.id
        )
        await mod.sweep()
        left = await self.h.fetch("case", r["id"])
        self.assertEqual(left["remaining"], 2)
        await mod.resolve(left, False, 123)
        self.assertEqual(
            await self.pool.fetchval(
                "SELECT score FROM academy_events.strikes WHERE guild=$1", self.g.id
            ),
            0,
        )
        await mod.create(self.person, "4.1", "위험", "", "msg:444", True)
        self.g.ban.assert_awaited_once()

    async def test_day_and_mode(self):
        await self.h.contact(self.i, 티켓="끔", 질의응답="허가")
        self.assertFalse(self.o.cfg["ticket_chat"])
        self.assertTrue(self.o.cfg["qa_approve"])
        await self.h.contact(self.i, 티켓="허가", 질의응답="자동")
        self.assertTrue(self.o.cfg["ticket_approve"])
        self.assertFalse(self.o.cfg["qa_approve"])
        m = self.message(349, "계속 시비 거는 거야")
        fake = self.message(351, "너 싸우자")
        fake.webhook_id = 3
        self.o.router.ask = AsyncMock(
            return_value=dict(
                definite=True,
                reason="반복된 분쟁 유도",
                quote="시비 거는 거야",
                severity=2,
            )
        )
        await self.h.mod.review_day([m, fake])
        await self.h.mod.review_day([m, fake])
        self.o.router.ask.assert_awaited_once()
        r = await self.pool.fetchrow(
            "SELECT * FROM academy_events.mod_cases WHERE guild=$1", self.g.id
        )
        self.assertEqual(
            (r["state"], r["weight"], r["origin"]), ("caution", 2, "msg:349")
        )
        await self.h.mod.appeal(self.person.id, r["id"], "상황을 설명하는 대화였어요.")
        await self.h.mod.sweep()
        self.person.timeout.assert_not_awaited()

    async def test_bin(self):
        o = self.o
        folder = self.channel(BIN, discord.CategoryChannel)
        folder.guild = self.g
        self.g.default_role.id = self.g.id
        deny = discord.PermissionOverwrite(view_channel=False)
        folder.overwrites = {self.g.default_role: deny}
        folder.overwrites_for.return_value = deny
        self.g.fetch_channel = AsyncMock(side_effect=self.chans.get)

        async def stage(n):
            ch = self.channel(n, discord.TextChannel)
            ch.guild = self.g
            ch.category_id = 22
            ch.overwrites = {}

            async def move(**kw):
                ch.category_id = kw["category"].id
                ch.overwrites = folder.overwrites
                return ch

            ch.edit = AsyncMock(side_effect=move)
            await self.h.bin.stage(ch, 123)
            self.assertTrue(ch.edit.call_args.kwargs["sync_permissions"])
            ch.delete.assert_not_awaited()
            return ch

        a, b, c = await stage(1441), await stage(1442), await stage(1443)
        await self.h.bin.sweep()
        a.delete.assert_not_awaited()
        b.category_id = 22
        c.overwrites = {}
        await o.pool.execute(
            "UPDATE academy_events.channel_bin SET due=now() WHERE guild=$1", o.gid
        )
        await self.h.bin.sweep()
        a.delete.assert_awaited_once()
        b.delete.assert_not_awaited()
        c.delete.assert_not_awaited()
        self.assertEqual(
            await o.pool.fetchval(
                "SELECT state FROM academy_events.channel_bin WHERE guild=$1", o.gid
            ),
            "held",
        )
