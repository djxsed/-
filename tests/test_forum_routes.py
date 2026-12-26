"""포럼 경계, 원문 보호, 계정 권한, 복구를 실제 테스트 PostgreSQL과 Discord 모의 객체로 검증한다."""

from __future__ import annotations

import asyncio
import json
from dataclasses import asdict
from functools import partial
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import AsyncMock, Mock

import discord
from test_events import (
    CFG,
    MOVE,
    OUTPUT,
    PLAN,
    PLOT,
    START,
    EventCase,
    comment,
    items,
    result,
    sf,
)

from ai import Notice
from roleplay.event_ai import PLAN as PLAN_SCHEMA
from roleplay.event_ai import TURN, routed
from roleplay.event_engine import new_event
from roleplay.event_routes import (
    CREATE,
    OFF,
    PREFER,
    REUSE,
    default_policy,
    key,
    thread_id,
    topic_match,
)
from roleplay.event_store import Event, Room, dump


class Names(TestCase):
    def test_forum_and_place_names(self):
        f = NS(name="🏫・하람-고등학교")
        aml = NS(name="A.M.L. 반-요괴-협회")
        self.assertEqual([default_policy(x) for x in [f, aml]], [PREFER, PREFER])
        for name in (
            "기숙사",
            "동아리",
            "도시",
            "대병원",
            "A.M.L. 반-요괴-협회 숙소",
            "도시 바깥/다른곳",
        ):
            self.assertEqual(default_policy(NS(name=name)), CREATE)
        self.assertTrue(topic_match(f, "하람고 정문", "🏫 │ 정 문"))
        self.assertTrue(topic_match(aml, "협회 회의실", "【본부】 회의실"))
        self.assertFalse(topic_match(f, "정문", "정문 옆 골목"))
        self.assertFalse(topic_match(f, "정문", "〔이벤트 27·abcd〕 정문"))
        self.assertTrue(topic_match(f, "제1교실", "제１교실"))

    def test_urls(self):
        self.assertEqual(
            thread_id("<https://discord.com/channels/123/456/789>", 123), 456
        )
        self.assertEqual(thread_id("456", 123), 456)
        for bad in (
            "0",
            "-3",
            "https://discord.com/channels/321/456",
            "https://other.invalid/channels/123/456",
            "not-an-id",
            str(2**64),
        ):
            with self.assertRaises(Notice):
                thread_id(bad, 123)

    def test_request_scoped_ai_choices(self):
        a = routed(PLAN_SCHEMA, {"F1": 1, "F2": 2})
        b = routed(PLAN_SCHEMA, {"F1": 3})
        self.assertEqual(a["properties"]["forum"]["enum"], ["F1", "F2"])
        self.assertEqual(b["properties"]["forum"]["enum"], ["F1"])
        self.assertNotIn("forum", PLAN_SCHEMA["properties"])
        self.assertNotIn("forum", TURN["properties"]["branches"]["items"]["properties"])

    def test_legacy_event_decode(self):
        e = new_event(CFG, "스탠다드", **PLOT)
        data = asdict(e)
        for k in (
            "routes",
            "openings",
            "receipts",
            "role_alerted",
            "no_ping",
            "deferred",
            "retry_routes",
        ):
            del data[k]
        data.update(
            hook=12,
            signup=4,
            rooms=[
                {"thread": 4, "place": "정문", "leads": ["가람"], "after": 42},
                {"thread": 5, "place": "옥상", "leads": ["정호"], "note": "기억"},
            ],
        )
        restored = Event.load(dump(data))
        self.assertEqual(
            [(r.forum, r.hook, r.anchor, r.reused) for r in restored.rooms],
            [(18, 12, 4, False), (18, 12, 5, False)],
        )
        self.assertEqual(
            (restored.rooms[0].after, restored.rooms[1].note), (42, "기억")
        )


def denied():
    return discord.Forbidden(NS(status=403, reason="Forbidden"), "Missing Permissions")


class MultiForum(EventCase):
    def add_forum(self, cid, name):
        f = self.channel(cid, discord.ForumChannel)
        f.guild = self.g
        f.category_id = cid + 1000
        f.type = discord.ChannelType.forum
        f.name = name
        f.flags = NS(require_tag=False)
        f.threads = []
        f.archived_threads = lambda **kw: items([])
        f.create_thread = AsyncMock(side_effect=partial(self.create_thread, forum=f))
        f.webhooks = AsyncMock(return_value=[])
        f.create_webhook = AsyncMock(return_value=NS(id=100 + cid, send=AsyncMock()))
        self.g.forums.append(f)
        return f

    def old(self, f, name, *, archived=False):
        c = self.thread(f, name, archived=archived)
        original = comment(c.id, "기존 장소 설명")
        original.edit, original.delete, original.add_reaction = (
            AsyncMock(),
            AsyncMock(),
            AsyncMock(),
        )
        c.messages[c.id] = original
        previous = comment(c.id + 1, "이벤트 시작 전 대화")
        previous.edit, previous.delete = AsyncMock(), AsyncMock()
        c.comments = [previous]
        if archived:
            f.archived_threads = Mock(side_effect=lambda **kw: items([c]))
        return c

    def intact(self, c):
        c.edit.assert_not_awaited()
        c.delete.assert_not_awaited()
        original = c.messages[c.id]
        self.assertEqual(original.content, "기존 장소 설명")
        original.add_reaction.assert_not_awaited()
        for m in (original, c.comments[0]):
            m.edit.assert_not_awaited()
            m.delete.assert_not_awaited()

    async def accept(self, e):
        await self.en.click(self.i, e.eid, (await self.db.get(e.eid)).version, "accept")
        return await self.run_one(e.eid)

    async def live(self):
        e = await self.accept(await self.draft())
        self.t = START
        self.rp.free._request.side_effect = lambda p: result(OUTPUT)
        return await self.run_one(e.eid)

    async def test_active_archived_new_and_return_trip(self):
        school = self.old(self.forum, "🏫 하람고 정문")
        aml = self.add_forum(24, "A.M.L. 반-요괴-협회")
        meeting = self.old(aml, "회의실", archived=True)
        city = self.add_forum(25, "도시")
        e = await self.accept(await self.draft())
        self.assertTrue(e.rooms[0].reused)
        self.assertNotEqual(e.signup, school.id)
        self.assertEqual(e.rooms[0].anchor, e.signup)
        self.assertIn(
            school.messages[e.signup].jump_url,
            [
                getattr(btn, "url", None)
                for btn in self.news.messages[e.recruitment].kw["view"].children
            ],
        )
        school.messages[e.signup].add_reaction.assert_not_awaited()
        self.news.messages[e.recruitment].add_reaction.assert_awaited_once_with("✅")
        self.forum.create_thread.assert_not_awaited()
        self.t = START
        self.rp.free._request.side_effect = lambda p: result(
            dict(
                OUTPUT,
                branches=[
                    dict(MOVE, place="회의실", forum="F2"),
                    dict(MOVE, place="골목", forum="F3", leads=["가람"]),
                ],
            )
        )
        e = await self.run_one(e.eid)
        self.assertEqual(
            [(r.forum, r.reused, r.leads) for r in e.rooms],
            [(18, True, []), (24, True, ["정호"]), (25, False, ["가람"])],
        )
        self.assertEqual(e.rooms[1].thread, meeting.id)
        self.assertNotEqual(e.rooms[1].anchor, meeting.id)
        aml.archived_threads.assert_called_once_with(limit=None)
        aml.create_thread.assert_not_awaited()
        self.assertEqual(city.create_thread.await_count, 1)
        new = self.chans[e.rooms[2].thread]
        self.assertIn(
            f"/{meeting.id}/{e.rooms[1].anchor}",
            "\n".join(m.content for m in school.messages.values()),
        )
        self.assertIn(
            f"/{school.id}/{e.signup}",
            "\n".join(m.content for m in new.messages.values()),
        )
        await self.en.open()
        self.assertEqual(self.rp.event_threads, {school.id, meeting.id, new.id})
        self.rp.free._request.side_effect = self.request
        e = await self.run_one(e.eid)
        self.assertEqual([r.hook for r in e.rooms], [99, 124, 125])
        self.assertIs(
            aml.create_webhook.return_value.send.await_args.kwargs["thread"], meeting
        )
        self.assertIs(
            city.create_webhook.return_value.send.await_args.kwargs["thread"], new
        )
        for idx, c in enumerate((school, meeting, new)):
            c.comments.append(comment(sf(START + 30), f"새 댓글 {idx}"))
        self.t = START + 424
        before = len(self.payloads)
        e = await self.run_one(e.eid)
        self.assertEqual(
            sorted([m["지문"] for d in self.payloads[before:] for m in d["이번_지문"]]),
            ["새 댓글 0", "새 댓글 1", "새 댓글 2"],
        )
        await self.en.move(self.i, e.eid, "회의실", "정문", 주연="정호")
        e = await self.run_one(e.eid)
        self.assertEqual([r.leads for r in e.rooms], [["정호"], [], ["가람"]])
        await self.en.revise(self.i, e.eid, 소개="새 소식")
        e = await self.run_one(e.eid)
        school.messages[e.signup].edit.assert_awaited()
        await self.en.click(self.i, e.eid, e.version, "finish")
        self.t += 5
        e = await self.run_one(e.eid)
        self.assertEqual(
            e.state,
            "waiting",
            (
                [m.content for m in self.staff.messages.values()][-4:],
                [(r.done, r.retry, r.deadline, r.pending) for r in e.rooms],
            ),
        )
        for c in (school, meeting, new):
            self.assertEqual(await self.db.owner(c.id), e.eid)
        meeting.archived = True
        count = meeting.send.await_count
        await self.en.click(self.i, e.eid, e.version, "close")
        await self.en.open()
        self.assertIn(school.id, self.rp.event_threads)
        e = await self.run_one(e.eid)
        self.assertEqual(e.state, "closed")
        self.assertEqual(meeting.send.await_count, count)
        self.assertTrue(meeting.archived)
        for c in (school, meeting):
            self.intact(c)
            self.assertIsNone(await self.db.owner(c.id))
        self.assertFalse(self.rp.event_threads)
        notes = json.loads((await self.db.summary(e.eid, 1))["notes"])
        self.assertEqual([r["포럼"] for r in notes], [18, 24, 25])

    async def test_ambiguous_then_pin_and_cancel(self):
        a = self.old(self.forum, "정 문")
        b = self.old(self.forum, "정문!")
        e = await self.draft()
        await self.en.click(self.i, e.eid, e.version, "accept")
        await self.en.run(e.eid)
        e = await self.db.get(e.eid)
        self.assertTrue(e.retry)
        self.assertFalse(e.rooms)
        self.forum.create_thread.assert_not_awaited()
        await self.en.bind(
            self.i,
            e.eid,
            "정문",
            self.forum,
            f"https://discord.com/channels/{self.g.id}/{b.id}",
        )
        e = await self.run_one(e.eid)
        self.assertEqual(e.rooms[0].thread, b.id)
        await self.en.click(self.i, e.eid, e.version, "reject")
        await self.run_one(e.eid)
        self.assertIsNone(await self.db.owner(b.id))
        a.send.assert_not_awaited()
        self.intact(a)
        self.intact(b)

    async def test_forbidden_foreign_busy_and_locked_targets(self):
        f = self.add_forum(23, "대병원")
        c = self.old(f, "정문")
        e = await self.draft()
        with self.assertRaises(Notice):
            await self.en.bind(self.i, e.eid, "정문", self.forum, str(c.id))
        c.guild = NS(id=self.g.id + 1)
        with self.assertRaises(Notice):
            await self.en.bind(self.i, e.eid, "정문", f, str(c.id))
        c.guild = self.g
        c.locked = True
        with self.assertRaises(Notice):
            await self.en.bind(self.i, e.eid, "정문", f, str(c.id))
        c.locked = False
        c.type = discord.ChannelType.private_thread
        with self.assertRaises(Notice):
            await self.en.bind(self.i, e.eid, "정문", f, str(c.id))
        c.type = discord.ChannelType.public_thread
        self.rp.opening.add(c.id)
        with self.assertRaises(Notice):
            await self.en.bind(self.i, e.eid, "정문", f, str(c.id))
        self.rp.opening.clear()
        self.rp.engine.scenes[c.id] = NS()
        with self.assertRaises(Notice):
            await self.en.bind(self.i, e.eid, "정문", f, str(c.id))
        self.rp.engine.scenes.clear()
        f.permissions_for.return_value.read_message_history = False
        with self.assertRaises(Notice):
            await self.en.bind(self.i, e.eid, "정문", f, str(c.id))
        self.assertNotIn(f, self.en.api.catalog(self.role.id).values())
        c.send.assert_not_awaited()
        self.intact(c)

    async def test_thread_ownership_two_events(self):
        c = self.old(self.forum, "정문")
        one, two = await self.draft(), await self.draft()
        for e in (one, two):
            await self.en.click(self.i, e.eid, e.version, "accept")
        await asyncio.gather(self.en.run(one.eid), self.en.run(two.eid))
        winner, waiting = sorted(
            [await self.db.get(e.eid) for e in (one, two)], key=lambda e: e.retry
        )
        self.assertEqual(winner.state, "scheduled")
        self.assertTrue(waiting.retry)
        self.assertFalse(waiting.rooms)
        self.assertEqual(await self.db.owner(c.id), winner.eid)
        self.assertEqual(c.send.await_count, 1)
        await self.en.open()
        await self.en.click(self.i, winner.eid, winner.version, "reject")
        await self.run_one(winner.eid)
        await self.en.retry(self.i, waiting.eid)
        again = await self.run_one(waiting.eid)
        self.assertEqual(again.rooms[0].thread, c.id)
        self.assertNotEqual(again.signup, winner.signup)
        self.intact(c)

    async def test_claim_is_atomic_even_without_memory_cache(self):
        a, b = await self.draft(), await self.draft()

        async def compete(eid):
            async with self.db.claim(eid) as (e, save):
                e.rooms.append(Room(7878, "정문", [], forum=18, reused=True))
                await save()
                return eid

        results = await asyncio.gather(
            compete(a.eid), compete(b.eid), return_exceptions=True
        )
        self.assertEqual(sum(isinstance(x, Notice) for x in results), 1)
        owner = await self.db.owner(7878)
        self.assertIn(owner, results)
        loser = b if a.eid == owner else a
        self.assertFalse((await self.db.get(loser.eid)).rooms)
        c = self.old(self.forum, "옥상")
        c.id = 7878
        self.i.channel = c
        self.rp.event_threads.clear()
        with self.assertRaisesRegex(Notice, "이벤트"):
            await self.rp.begin(self.i, CFG["model"], {}, "", False, 1)
        self.assertFalse(self.rp.opening)

    async def test_news_and_existing_roles_without_permission_edits(self):
        roles = [self.manager]
        self.g.create_role = AsyncMock()
        for n, name in enumerate(("관리진2팀", "관리진1팀", "부관리진"), 61):
            roles.append(
                NS(
                    id=n,
                    name=name,
                    guild=self.g,
                    managed=False,
                    is_default=lambda: False,
                )
            )
        self.g.get_role = {o.id: o for o in roles + [self.role]}.get
        self.role.mentionable = False
        self.role.edit = AsyncMock()
        self.news.type = discord.ChannelType.news
        self.news.permissions_for.return_value.mention_everyone = False
        self.forum.permissions_for.return_value.mention_everyone = False
        await self.en.setup(
            self.i, *[roles[0], self.role, self.news, self.forum, *roles[1:]]
        )
        self.assertEqual((await self.db.config())[0]["managers"], [51, 61, 62, 63])
        for r in roles:
            self.i.user.roles = [r]
            await self.en.guard(self.i)
        self.i.user.guild_permissions.administrator = False
        with self.assertRaises(Notice):
            await self.en.policy(self.i, self.forum, CREATE)
        self.i.user.guild_permissions.administrator = True
        self.i.user.roles = [self.role]
        with self.assertRaises(Notice):
            await self.en.guard(self.i)
        self.i.user.roles = [roles[-1]]
        with self.assertRaises(Notice):
            await self.en.setup(self.i, self.role, self.role, self.news)
        e = await self.accept(await self.draft())
        post = self.news.messages[e.recruitment]
        self.assertNotIn("<@&", post.content)
        self.assertNotIn("@everyone", post.content)
        self.assertEqual(post.kw["allowed_mentions"].to_dict().get("parse"), [])
        self.assertTrue(e.no_ping)
        self.assertIn(
            "역할 알림 없이", "\n".join(m.content for m in self.staff.messages.values())
        )
        self.g.create_role.assert_not_awaited()
        self.role.edit.assert_not_awaited()
        self.news.set_permissions.assert_not_awaited()
        self.forum.set_permissions.assert_not_awaited()
        self.t = START
        await self.run_one(e.eid)
        self.assertEqual(self.news.send.await_count, 1)
        self.assertIn(
            "<@177>",
            " ".join(
                m.content for m in self.chans[e.rooms[0].thread].messages.values()
            ),
        )

    async def test_bot_already_can_mention_and_discord_command_options(self):
        self.role.mentionable = False
        self.news.permissions_for.return_value.mention_everyone = True
        e = await self.accept(await self.draft())
        post = self.news.messages[e.recruitment]
        self.assertIn("<@&52>", post.content)
        allowed = post.kw["allowed_mentions"].to_dict()
        self.assertEqual(allowed["roles"], [52])
        self.assertFalse(allowed["parse"])
        group = self.bot.tree.get_command("이벤트", guild=self.bot.server).to_dict(
            self.bot.tree
        )
        commands = {d["name"]: d for d in group["options"]}
        self.assertLessEqual({"포럼정책", "장소지정", "이동"}, commands.keys())
        opts = {opt["name"]: opt for opt in commands["설정"]["options"]}
        self.assertEqual(set(opts["공지"]["channel_types"]), {0, 5})
        self.assertNotIn("카테고리", opts)
        self.assertFalse(opts["포럼"]["required"])
        self.assertEqual(
            [
                opts[k]["type"]
                for k in ("관리역할", "관리역할2", "관리역할3", "관리역할4")
            ],
            [8] * 4,
        )

    async def test_policies_aliases_and_permissions(self):
        aml = self.add_forum(21, "A.M.L. 반-요괴-협회")
        housing = self.add_forum(22, "A.M.L. 반-요괴-협회 숙소")
        city = self.add_forum(23, "도시")
        far = self.add_forum(24, "도시 바깥/다른곳")
        media = self.add_forum(25, "미디어")
        media.type = discord.ChannelType.media
        hospital = self.add_forum(26, "대병원")
        hospital.permissions_for.side_effect = lambda u: (
            discord.Permissions.none() if u is self.role else discord.Permissions.all()
        )
        restricted = self.add_forum(self.en.api.cfg.forum, "입학-신청서-캐신")
        self.assertEqual(self.en.api.policy(restricted), OFF)
        for place, target in [
            ("협회 본관", aml),
            ("협회 숙소 현관", housing),
            ("도시 외곽 신호등", far),
            ("시내 정류장", city),
        ]:
            self.assertEqual(self.en.api.infer(place, 18, 52), target.id)
        self.assertNotIn(media, self.en.api.forums())
        self.assertNotIn(hospital, self.en.api.catalog(52).values())
        with self.assertRaises(Notice):
            self.en.api.infer("대병원 병동", 18, 52)
        await self.en.policy(self.i, city, OFF)
        await self.en.policy(self.i, self.forum, REUSE)
        await self.en.open()
        self.assertEqual(self.en.api.policy(city), OFF)
        with self.assertRaises(Notice):
            self.en.api.infer("도시 광장", 18, 52)
        e = await self.draft()
        with self.assertRaises(Notice):
            await self.en.api.find(
                e, self.forum, "정문", self.en.api.policy(self.forum), 0
            )
        await self.en.policy(self.i, restricted, CREATE)
        with self.assertRaises(Notice):
            await self.en.bind(self.i, e.eid, "정문", restricted, "123")
        await self.en.policy(self.i)
        self.assertIn(
            "신규 전용", self.i.edit_original_response.await_args.kwargs["content"]
        )

    async def test_mini_uses_model_catalog_and_blocks_unlisted_forum(self):
        f = self.add_forum(23, "기숙사")
        await self.en.setup(self.i, 포럼해제=True)
        cfg, _ = await self.db.config()
        self.assertFalse(cfg["forum"])
        self.rp.free._request.side_effect = lambda p: result(
            dict(PLAN, forum="F2", place="라운지")
        )
        eid = await self.en.mini(cfg)
        e = await self.db.get(eid)
        self.assertEqual(e.forum, f.id)
        self.assertEqual(e.state, "draft")
        f.create_thread.assert_not_awaited()
        self.rp.free._request.side_effect = lambda p: result(dict(PLAN, forum="9999"))
        with self.assertRaises(Notice):
            await self.en.mini(cfg)
        self.rp.free._request.side_effect = self.request
        e = await self.accept(e)
        self.assertEqual(e.rooms[0].forum, f.id)
        self.forum.create_thread.assert_not_awaited()

    async def test_403_creates_alternate_and_keeps_other_branch_running(self):
        city = self.add_forum(22, "도시")
        hospital = self.add_forum(23, "대병원")
        create = city.create_thread.side_effect
        city.create_thread.side_effect = denied()
        e = await self.accept(await self.draft())
        self.rp.free._request.side_effect = lambda p: result(
            dict(
                OUTPUT,
                finished=True,
                branches=[
                    dict(MOVE, forum="F2", place="야시장"),
                    dict(MOVE, forum="F3", place="병동", leads=["가람"]),
                ],
            )
        )
        self.t = START
        e = await self.run_one(e.eid)
        self.assertFalse(e.deferred)
        self.assertFalse(e.openings)
        self.assertEqual(
            [(r.forum, r.leads) for r in e.rooms],
            [(18, []), (18, ["정호"]), (hospital.id, ["가람"])],
        )
        self.assertNotEqual(e.rooms[0].thread, e.rooms[1].thread)
        self.assertEqual(e.rooms[1].place, "야시장")
        self.assertTrue(e.rooms[1].linked)
        self.assertTrue(e.rooms[0].done)
        city.create_thread.side_effect = create
        await self.en.open()
        self.assertEqual((await self.db.get(e.eid)).rooms[1].thread, e.rooms[1].thread)
        self.assertEqual(hospital.create_thread.await_count, 1)
        self.assertEqual(city.create_thread.await_count, 1)

    async def test_partial_link_failure_does_not_duplicate_post_or_move_early(self):
        city = self.add_forum(24, "도시")
        e = await self.live()
        orig = self.chans[e.rooms[0].thread]
        send = orig.send.side_effect
        orig.send.side_effect = denied()
        await self.en.move(self.i, e.eid, "정문", "도시 정류장", 주연="가람")
        e = await self.run_one(e.eid)
        self.assertFalse(e.rooms[1].linked)
        self.assertIn("가람", e.rooms[0].leads)
        self.assertTrue(e.deferred)
        self.assertTrue(e.deferred[0]["error"])
        dest = self.chans[e.rooms[1].thread]
        orig.send.side_effect = send
        await self.en.open()
        await self.en.retry(self.i, e.eid)
        e = await self.run_one(e.eid)
        self.assertEqual(city.create_thread.await_count, 1)
        self.assertEqual(
            sum("출발지 ·" in m.content for m in dest.messages.values()), 1
        )
        self.assertTrue(e.rooms[1].linked)
        self.assertEqual([r.leads for r in e.rooms], [["정호"], ["가람"]])

    async def test_creation_response_lost_then_restart(self):
        real = self.forum.create_thread.side_effect

        async def lost(**kw):
            await real(**kw)
            raise TimeoutError()

        self.forum.create_thread.side_effect = lost
        e = await self.draft()
        await self.en.click(self.i, e.eid, e.version, "accept")
        await self.en.run(e.eid)
        interrupted = await self.db.get(e.eid)
        self.assertIn(key("정문"), interrupted.openings)
        self.assertFalse(interrupted.rooms)
        self.g.active_threads.return_value = list(self.forum.threads)
        self.forum.threads.clear()
        await self.en.open()
        self.t += 61
        e = await self.run_one(e.eid)
        self.assertEqual(e.state, "scheduled")
        self.assertEqual(self.forum.create_thread.await_count, 1)
        self.assertFalse(e.openings)
        self.assertEqual(e.signup, e.rooms[0].thread)

    async def test_uncertain_creation_needs_check(self):
        create = self.forum.create_thread.side_effect
        self.forum.create_thread.side_effect = TimeoutError()
        e = await self.draft()
        await self.en.click(self.i, e.eid, e.version, "accept")
        await self.en.run(e.eid)
        self.t += 61
        await self.en.run(e.eid)
        self.assertEqual(self.forum.create_thread.await_count, 1)
        with self.assertRaises(Notice):
            await self.en.bind(self.i, e.eid, "정문", self.forum)
        self.forum.create_thread.side_effect = create
        await self.en.bind(self.i, e.eid, "정문", self.forum, 생성실패확인=True)
        e = await self.run_one(e.eid)
        self.assertEqual(self.forum.create_thread.await_count, 2)
        self.assertEqual(e.state, "scheduled")

    async def test_anchor_and_news_recovered_by_owned_marker(self):
        ch = self.old(self.forum, "정문")

        def lose(channel):
            real = channel.send.side_effect

            async def disconnect(content, **kw):
                await real(content, **kw)
                channel.send.side_effect = real
                raise OSError()

            channel.send.side_effect = disconnect

        lose(ch)
        lose(self.news)
        e = await self.draft()
        await self.en.click(self.i, e.eid, e.version, "accept")
        await self.en.run(e.eid)
        for _ in range(2):
            self.t += 61
            await self.en.open()
            await self.en.run(e.eid)
        e = await self.db.get(e.eid)
        self.assertEqual(e.state, "scheduled")
        self.assertEqual(len(ch.messages), 2)
        self.assertEqual(ch.send.await_count, 1)
        self.assertEqual(self.news.send.await_count, 1)
        self.intact(ch)

    async def test_missing_permission_tag_webhook_and_dead_post(self):
        self.forum.permissions_for.return_value.send_messages = False
        c = self.old(self.forum, "정문")
        self.forum.permissions_for.return_value.manage_webhooks = False
        e = await self.live()
        self.assertTrue(e.rooms[0].reused)
        self.assertTrue(e.rooms[0].warned_hook)
        self.forum.create_webhook.assert_not_awaited()
        f = self.add_forum(20, "동아리")
        f.flags.require_tag = True
        f.available_tags = [NS(moderated=True)]
        await self.en.move(self.i, e.eid, "정문", "동아리 강당", 주연="정호")
        e = await self.run_one(e.eid)
        f.create_thread.assert_not_awaited()
        self.assertIn("정호", e.rooms[0].leads)
        f.available_tags.append(NS(id=1, moderated=False))
        await self.en.retry(self.i, e.eid)
        e = await self.run_one(e.eid)
        self.assertEqual(
            f.create_thread.await_args.kwargs["applied_tags"], [f.available_tags[1]]
        )
        del self.chans[c.id]
        self.bot.fetch_channel = AsyncMock(
            side_effect=discord.NotFound(NS(status=404, reason="not found"), "gone")
        )
        self.t = e.end + 4
        e = await self.run_one(e.eid)
        self.assertTrue(e.rooms[0].failures)
        self.assertTrue(e.rooms[1].done)
        self.rp.free._request.side_effect = self.request
        await self.en.retire(
            self.i, e.eid, "정문", "복구 불가로 마지막 저장 기록까지 마감"
        )
        e = await self.run_one(e.eid)
        await self.en.click(self.i, e.eid, e.version, "close")
        e = await self.run_one(e.eid)
        self.assertIsNone(await self.db.owner(c.id))
        self.intact(c)

    async def test_install_backfills_old_body_without_rewriting_it(self):
        e = await self.draft()
        body = asdict(e)
        body.update(
            state="scheduled",
            signup=197,
            rooms=[
                {
                    "thread": 197,
                    "place": "기숙사",
                    "leads": ["봄"],
                    "after": 211,
                    "note": "저장한 기억",
                }
            ],
        )
        async with self.db.db.tx() as c:
            await c.execute(
                "WITH m AS (DELETE FROM academy_events.drafts WHERE eid=$1 RETURNING *) INSERT INTO academy_events.runs SELECT * FROM m",
                e.eid,
            )
            await c.execute(
                "UPDATE academy_events.runs SET body=$2,state='scheduled' WHERE eid=$1",
                e.eid,
                dump(body),
            )
        await self.db.install()
        await self.db.install()
        self.assertEqual(await self.db.owner(197), e.eid)
        restored = await self.db.get(e.eid)
        self.assertEqual(restored.rooms[0].forum, 18)
        self.assertEqual(restored.rooms[0].note, "저장한 기억")
        raw = await self.db.db.pool.fetchval(
            "SELECT body FROM academy_events.runs WHERE eid=$1", e.eid
        )
        self.assertEqual(json.loads(raw), body)

    async def test_no_default_unique_place_and_two_matching_forums(self):
        await self.en.setup(self.i, 포럼해제=True)
        aml = self.add_forum(21, "A.M.L. 반-요괴-협회")
        first = self.old(aml, "정문")
        e = await self.draft()
        self.assertEqual(e.forum, aml.id)
        self.old(self.forum, "정문")
        with self.assertRaises(Notice):
            await self.draft()
        e = await self.accept(e)
        self.assertEqual(e.rooms[0].thread, first.id)
        self.intact(first)

    async def test_same_name_uses_distinct_thread_in_other_forum(self):
        school = self.old(self.forum, "정문")
        aml = self.add_forum(21, "A.M.L. 반-요괴-협회")
        another = self.old(aml, "정문")
        e = await self.accept(await self.draft())
        self.t = START
        self.rp.free._request.side_effect = lambda p: result(
            dict(OUTPUT, branches=[dict(MOVE, place="정문", forum="F2")])
        )
        e = await self.run_one(e.eid)
        self.assertEqual([r.thread for r in e.rooms], [school.id, another.id])
        self.assertNotEqual(e.rooms[0].place, e.rooms[1].place)
        self.assertEqual(e.rooms[1].leads, ["정호"])
        self.intact(school)
        self.intact(another)

    async def test_per_event_route_overrides_model_and_cannot_rebind_active(self):
        f = self.add_forum(24, "도시")
        building = self.old(f, "북쪽 상가")
        e = await self.draft()
        await self.en.bind(self.i, e.eid, "옥상", f, str(building.id))
        with self.assertRaises(Notice):
            await self.en.bind(self.i, e.eid, "광장", f, str(building.id))
        await self.en.open()
        e = await self.accept(e)
        self.t = START
        e = await self.run_one(e.eid)
        self.assertEqual((e.rooms[1].forum, e.rooms[1].thread), (f.id, building.id))
        f.create_thread.assert_not_awaited()
        with self.assertRaises(Notice):
            await self.en.bind(self.i, e.eid, "옥상", self.forum)
        self.intact(building)

    async def test_posting_permission_denied_no_silent_fallback(self):
        f = self.add_forum(22, "도시")
        e = await self.draft()
        await self.en.bind(self.i, e.eid, "정문", f)
        f.permissions_for.return_value.send_messages = False
        e = await self.db.get(e.eid)
        await self.en.click(self.i, e.eid, e.version, "accept")
        await self.en.run(e.eid)
        e = await self.db.get(e.eid)
        self.assertTrue(e.retry)
        f.create_thread.assert_not_awaited()
        self.forum.create_thread.assert_not_awaited()
        self.assertFalse(e.rooms)
        self.assertFalse(e.openings)
        c = self.old(f, "도시 정문")
        await self.en.bind(self.i, e.eid, "정문", f, str(c.id))
        e = await self.run_one(e.eid)
        self.assertEqual(e.rooms[0].thread, c.id)
        self.assertTrue(e.rooms[0].reused)
        self.intact(c)

    async def test_news_permission_lost_after_recruitment(self):
        e = await self.accept(await self.draft())
        self.news.send.side_effect = denied()
        self.t = START
        e = await self.run_one(e.eid)
        self.assertEqual(e.state, "live")
        self.assertGreater(e.rooms[0].deadline, self.t)
        self.assertEqual(self.news.send.await_count, 1)
        self.assertNotIn(
            "신청자 공지", "\n".join(m.content for m in self.staff.messages.values())
        )

    async def test_no_change_when_signup_id_is_not_the_event_comment(self):
        ch = self.old(self.forum, "정문")
        e = await self.accept(await self.draft())
        e.signup = e.rooms[0].anchor = ch.id
        with self.assertRaises(Notice):
            await self.en.api.signup(e)
        other = await ch.send("별도 봇 글")
        e.signup = e.rooms[0].anchor = other.id
        with self.assertRaises(Notice):
            await self.en.api.signup(e)
        self.intact(ch)

    async def test_locked_or_unreadable_archive_never_makes_duplicate(self):
        c = self.old(self.forum, "정문", archived=True)
        c.locked = True
        e = await self.draft()
        await self.en.click(self.i, e.eid, e.version, "accept")
        await self.en.run(e.eid)
        self.assertTrue((await self.db.get(e.eid)).retry)
        c.locked = False
        self.forum.archived_threads.side_effect = denied()
        self.t += 62
        await self.en.run(e.eid)
        self.assertTrue((await self.db.get(e.eid)).retry)
        self.forum.create_thread.assert_not_awaited()
        self.intact(c)

    async def test_school_alias_cannot_be_selected_opens_in_origin(self):
        self.forum.name = "헌티드-아카데미"
        school = self.add_forum(23, "하람고등학교")
        school.permissions_for.side_effect = lambda u: (
            discord.Permissions.none() if u is self.role else discord.Permissions.all()
        )
        e = await self.accept(await self.draft())
        self.t = START
        self.rp.free._request.side_effect = lambda p: result(dict(OUTPUT, branches=[]))
        e = await self.run_one(e.eid)
        await self.en.move(
            self.i, e.eid, e.rooms[0].place, "하람고등학교 정문 앞", 주연="가람"
        )
        n = await self.run_one(e.eid)
        self.assertFalse(n.deferred)
        self.assertEqual(len(n.rooms), 2)
        self.assertEqual(n.rooms[1].forum, self.forum.id)
        self.assertEqual(n.rooms[1].leads, ["가람"])
        school.create_thread.assert_not_called()
        self.assertEqual(self.news.send.await_count, 1)

    async def test_no_writable_alternative_preserves_leads_and_deferred(self):
        city = self.add_forum(22, "도시")
        city.create_thread.side_effect = denied()
        e = await self.accept(await self.draft())
        self.forum.permissions_for.return_value.send_messages = False
        self.t = START
        self.rp.free._request.side_effect = lambda p: result(
            dict(OUTPUT, branches=[dict(MOVE, forum="F2", place="도시 정문")])
        )
        e = await self.run_one(e.eid)
        self.assertEqual(len(e.rooms), 1)
        self.assertEqual(len(e.deferred), 1)
        self.assertIn("정호", e.rooms[0].leads)
        self.assertFalse(e.rooms[0].done)
        self.forum.permissions_for.return_value.send_messages = True
        await self.en.retry(self.i, e.eid)
        n = await self.run_one(e.eid)
        self.assertFalse(n.deferred)
        self.assertEqual(n.rooms[1].leads, ["정호"])
        self.assertEqual(len(n.rooms), 2)
        self.assertTrue(n.rooms[1].alternative)
