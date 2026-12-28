"""실제 디스코드/모델/결제 요청 없이 이벤트 동작을 확인한다. TEST_PG_DSN은 테스트 전용."""

from __future__ import annotations

import json
import os
import secrets
from contextlib import ExitStack
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase, skipUnless
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import discord

from ai import Notice
from bot import AcademyBot
from roleplay.artwork import Openverse
from roleplay.event_ai import KST, cast_of, choose, clock, minutes, ranges, weekends
from roleplay.event_discord import collect, search_photos
from roleplay.event_engine import PAUSED, event_dialogue, new_event
from roleplay.event_store import Room
from roleplay.event_writing import Part, Writer, manuscript, missing
from roleplay.events import Editor, actions, controls
from roleplay.providers import FREE_MODEL, chat_request
from roleplay.storage import Store
from test_dual import CONFIG, rp_for

START = clock("2027-01-01 19:00")
CFG = {
    "notify": 52,
    "manager": 51,
    "category": 53,
    "news": 54,
    "forum": 18,
    "model": FREE_MODEL,
    "world": "검은 종이 울린다",
}
PLOT = {
    "title": "정문",
    "brief": "구조 요청",
    "plot": "대피시킨다",
    "cast": cast_of("가람,정호"),
    "place": "정문",
}
MOVE = {
    "forum": "F1",
    "place": "옥상",
    "leads": ["정호"],
    "intro": "계단을 올라간다.",
    "picture": "옥상",
}
OUTPUT = {
    "narration": "**종**이 울렸다.",
    "roles": [
        {"name": "가람", "action": "손을 든다", "speech": "멈춰."},
        {"name": "정호", "action": "고개를 돌린다", "speech": "저기!"},
    ],
    "extras": [{"name": "행인", "body": "도망친다"}],
    "note": "기록",
    "pace": "일반",
    "minutes": 7,
    "progress": True,
    "clue": "계단을 봐.",
    "finished": False,
    "picture": "없음",
    "branches": [],
}
PLAN = {
    "forum": "F1",
    "title": "교실의 소음",
    "brief": "발소리",
    "plot": "교실을 살핀다",
    "cast": [{"name": "수아", "info": "경비원"}],
    "extra": "겨울",
    "place": "교실",
    "duration": 35,
    "freedom": "상",
    "picture": "교실",
}
SUMMARY = {
    "summary": "모두 구조했다",
    "weekend": 1,
    "reason": "주말 저녁",
    "complete": True,
}


def sf(t):
    return discord.utils.time_snowflake(datetime.fromtimestamp(t, KST))


def comment(mid, text="지문", *, proxy=None, bot=False, uid=710):
    return NS(
        id=mid,
        type=discord.MessageType.default,
        webhook_id=proxy,
        content=text,
        author=NS(name="세라", bot=bot, id=uid, avatar=NS(key="aa")),
    )


async def items(rows):
    for x in rows:
        yield x


def result(data):
    return {
        "status": "completed",
        "output": [
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_text",
                        "text": json.dumps(data, ensure_ascii=False),
                    }
                ],
            }
        ],
        "usage": {"input_tokens": 1000, "output_tokens": 100},
    }


class Unit(IsolatedAsyncioTestCase):
    def test_clock(self):
        self.assertEqual(minutes("3-7,5-9,10-15", "대형", 333), 15)
        self.assertEqual(minutes("3-7,5-9,10-15", "일반", 0), 5)
        self.assertEqual(minutes("4,5,10", "휴식", 8), 4)
        self.assertEqual(ranges("10000,1,1")[0], (10000, 10000))
        self.assertEqual(ranges("0,0,0"), [(0, 0)] * 3)
        for value in ("9-3,5,10", "-1,0,0", "1,2"):
            with self.assertRaises(Notice):
                ranges(value)
        self.assertEqual(weekends(START)[1], clock("2027-01-02 18:00"))
        for n in range(7):
            for t in weekends(START + n * 86400):
                self.assertIn(datetime.fromtimestamp(t, KST).weekday(), (5, 6))
                self.assertGreater(t, START + n * 86400)

    async def test_collector(self):
        e = new_event(CFG, "스탠다드", **PLOT)
        e.hook = 88
        r = Room(1, "정문", [], after=sf(START), deadline=START + 120)
        msgs = [
            comment(sf(START) - 1),
            comment(sf(START + 20), "첫 글"),
            comment(sf(START + 21), "다른 캐릭터", proxy=777, bot=True),
            comment(sf(START + 30), "금지", proxy=88, bot=True),
            comment(sf(START + 31), "// 제외"),
            comment(sf(START + 31), "제외", bot=True),
            comment(sf(START + 120), "마지막"),
            comment(sf(START + 120) + 2**22, "늦음"),
        ]
        ch = NS(history=lambda **k: items(msgs))
        rows = await collect(ch, e, r, r.deadline, 9)
        self.assertEqual([x["지문"] for x in rows], ["첫 글", "다른 캐릭터", "마지막"])
        self.assertIn("세라", rows[1]["화자"])
        self.assertNotEqual(rows[0]["화자"], rows[1]["화자"])

    async def test_model_boundary(self):
        rp = rp_for(AsyncMock())
        with patch.dict(os.environ, {"EVENT_ALLOW_PAID": "0"}):
            self.assertEqual(choose(rp, "하위"), "gpt-6-luna")
            self.assertEqual(choose(rp, "무료"), FREE_MODEL)
        self.assertFalse(rp.db.mock_calls)

    async def test_ui_and_director(self):
        rp = rp_for()
        async with AcademyBot(rp.service, rp) as bot:
            group = bot.tree.get_command("이벤트", guild=bot.server).to_dict(bot.tree)
            self.assertEqual(len(group["options"]), 24)
            commands = {c["name"]: c for c in group["options"]}
            self.assertTrue(
                {"지문수정", "도움말", "찾기", "삭제", "장문", "재개", "일시정지", "모델변경"}
                <= commands.keys()
            )
            self.assertTrue(commands["현황"]["options"][0]["autocomplete"])
            self.assertTrue(commands["업데이트"]["options"][0]["autocomplete"])
            self.assertEqual(
                [o["name"] for o in commands["원고"]["options"]], ["제목", "파일"]
            )
            self.assertTrue(all(o["required"] for o in commands["원고"]["options"]))
            self.assertEqual(
                commands["원고"]["options"][1]["type"],
                discord.AppCommandOptionType.attachment.value,
            )
            self.assertTrue(
                {"미니알림", "스탠다드알림"}
                <= {o["name"] for o in commands["설정"]["options"]}
            )
            self.assertTrue(
                all(
                    p["description"] != "…"
                    for c in commands.values()
                    for p in c.get("options", [])
                )
            )
            for opt in commands["설정"]["options"]:
                if opt["name"] in ("최소일", "최대일"):
                    self.assertEqual(opt["min_value"], 1)
                    self.assertNotIn("max_value", opt)
            e = new_event(CFG, "스탠다드", **PLOT)
            r = Room(1, "정문", ["가람"], turns=4, after=8)
            e.rooms.append(r)
            self.assertTrue(controls(e).is_persistent())
            self.assertEqual(len(Editor(e, False).children), 5)
            rp.free._request = AsyncMock(return_value=result(OUTPUT))
            out = await bot.events.ai.turn(
                e, r, [{"화자": "A", "지문": "@everyone"}], False, 810
            )
            p = rp.free._request.await_args.args[0]
            self.assertIn("하람고등학교", p["input"][0]["content"])
            self.assertIn(CFG["world"], p["input"][0]["content"])
            self.assertEqual(chat_request(p)["provider"]["max_price"]["request"], 0)
            m = event_dialogue(e, r, out, False)["messages"]
            self.assertEqual([name for name, txt in m if name], ["가람"])
            self.assertIn("단서", m[-1][1])
            self.assertEqual(len(m), 1)
            self.assertIn("[행인]", m[0][1])
            rp.free._request = AsyncMock(return_value=result({"other": False}))
            with self.assertRaises(Notice):
                await bot.events.ai.turn(e, r, [], False, 20)

    async def test_photo_candidates(self):
        a = {
            "id": "317186d8-abdd-4f7c-945a-1849fd0a77da",
            "title": "Blue Sky",
            "creator": "A",
            "mature": False,
            "license": "cc0",
            "foreign_landing_url": "https://example.org/photo",
            "url": "https://example.org/untrusted.jpeg",
        }
        s = MagicMock()
        res = s.get.return_value.__aenter__.return_value
        res.status = 200
        res.json = AsyncMock(
            return_value={
                "results": [
                    a,
                    dict(a, title="a cartoon character"),
                    dict(a, license="by-nc"),
                    dict(a, mature=True),
                    dict(a, unstable__sensitivity=["sensitive_text"]),
                    dict(a, id="/fake"),
                    dict(a, foreign_landing_url="http://localhost"),
                ]
            }
        )
        provider = Openverse(s)
        provider.client = "unit-id"
        provider.secret = "unit-secret"
        auth = s.post.return_value.__aenter__.return_value
        auth.status = 200
        auth.json = AsyncMock(return_value={"access_token": "t", "expires_in": 7200})
        found = await search_photos(provider, "하늘")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["title"], "Blue Sky")
        self.assertEqual(
            found[0]["url"],
            "https://api.openverse.org/v1/images/" + a["id"] + "/thumb/",
        )
        self.assertEqual(s.get.call_args.kwargs["headers"]["Authorization"], "Bearer t")
        self.assertEqual(s.get.call_args.kwargs["params"]["mature"], "false")
        res.headers = {"Retry-After": "90"}
        res.status = 429
        with self.assertRaisesRegex(Notice, "한도"):
            await search_photos(provider, "하늘")


@skipUnless(os.getenv("TEST_PG_DSN"), "테스트 전용 DB 필요")
class EventCase(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.t = START - 600
        for mod in ("event_store", "event_engine", "events"):
            self.stack.enter_context(patch("roleplay." + mod + ".now", lambda: self.t))
        self.seq = 100
        cfg = replace(CONFIG, guild=secrets.randbits(54) + 1000)
        db = await Store.open(cfg.guild, os.environ["TEST_PG_DSN"])
        self.rp = rp_for(db, cfg)
        self.addAsyncCleanup(self.rp.close)
        self.bot = AcademyBot(self.rp.service, self.rp)
        self.addAsyncCleanup(self.bot.close)
        self.bot._connection.user = NS(id=9)
        self.chans = {}
        self.staff = self.channel(3, discord.TextChannel)
        self.news = self.channel(54, discord.TextChannel)
        self.forum = self.channel(18, discord.ForumChannel)
        self.forum.name = "학교"
        self.forum.category_id = 53
        self.forum.flags = NS(require_tag=False)
        self.forum.create_thread = AsyncMock(side_effect=self.create_thread)
        self.hook = NS(id=99, send=AsyncMock())
        self.forum.webhooks = AsyncMock(return_value=[])
        self.forum.create_webhook = AsyncMock(return_value=self.hook)
        self.manager = NS(id=51, is_default=lambda: False)
        self.role = NS(
            id=52, mention="<@&52>", is_default=lambda: False, mentionable=True
        )
        self.g = NS(
            id=cfg.guild,
            me=NS(id=9),
            get_channel=self.chans.get,
            get_role={51: self.manager, 52: self.role}.get,
        )
        self.g.forums = [self.forum]
        self.g.active_threads = AsyncMock(return_value=[])
        for f in (self.staff, self.news, self.forum):
            f.guild = self.g
        self.news.type = self.staff.type = discord.ChannelType.text
        self.forum.type = discord.ChannelType.forum
        self.forum.threads = []
        self.forum.archived_threads = lambda **k: items([])
        for role in (self.role, self.manager):
            role.guild = self.g
            role.managed = False
        self.role.name = "이벤트 소식"
        self.manager.name = "이벤트 관리자"
        self.bot.get_guild = lambda gid: self.g
        self.bot.get_channel = self.chans.get
        self.i = NS(
            guild_id=cfg.guild,
            channel_id=3,
            guild=self.g,
            channel=self.staff,
            client=self.bot,
            user=NS(
                id=123, roles=[self.manager], guild_permissions=NS(administrator=True)
            ),
            edit_original_response=AsyncMock(),
            response=AsyncMock(),
        )
        self.en = self.bot.events
        await self.en.open()
        await self.bot.ops.open()
        self.db = self.en.db
        self.assertIsNotNone(self.db)
        await self.en.setup(
            self.i,
            self.manager,
            self.role,
            self.news,
            self.forum,
            세계관=CFG["world"],
        )
        self.assertFalse(self.i.response.defer.await_args.kwargs["ephemeral"])
        self.subs = [NS(id=177, bot=False), NS(id=9, bot=True)]
        self.payloads = []
        self.rp.free._request = AsyncMock(side_effect=self.request)

    def request(self, p):
        if p["text"]["format"]["name"] == "event_detail":
            return result({"additions": []})
        data = json.loads(p["input"][1]["content"])
        self.payloads.append(data)
        kind = p["text"]["format"]["name"]
        if kind == "event_beat":
            return result(
                {
                    "focus": "가람",
                    "support": "",
                    "trigger": "",
                    "beat": "손을 들어 앞을 막는다.",
                    "voice": "낮은 목소리",
                }
            )
        if kind == "event_turn":
            if data["현재_장소"] == "정문" and data["첫_장면"] and data["회차"] == 1:
                return result(dict(OUTPUT, branches=[MOVE]))
            return result(OUTPUT)
        if kind == "event_summary":
            return result(SUMMARY)
        if kind == "event_plan":
            return result(PLAN)
        raise AssertionError(kind)

    def channel(self, cid, spec):
        c = Mock(spec=spec)
        c.id = cid
        c.messages = {}
        c.comments = []
        c.permissions_for.return_value = discord.Permissions.all()

        async def send(content, **kw):
            self.assertLessEqual(len(content.encode("utf-16-le")), 4000)
            self.seq += 1
            m = NS(
                id=sf(self.t) + self.seq,
                content=content,
                type=discord.MessageType.default,
                kw=kw,
                author=NS(id=9, bot=True),
                webhook_id=None,
                reactions=[],
                edit=AsyncMock(),
            )
            if isinstance(c, discord.Thread):
                c.archived = False
                m.jump_url = f"https://discord.com/channels/{self.g.id}/{c.id}/{m.id}"
            m.add_reaction = AsyncMock()
            m.clear_reaction = AsyncMock()
            m.components = [NS(children=kw["view"].children)] if kw.get("view") else []
            if c is self.news:
                m.reactions = [NS(emoji="✅", users=lambda **kw: items(self.subs))]
            c.messages[m.id] = m
            return m

        c.send = AsyncMock(side_effect=send)
        c.history = lambda **kw: items(list(c.messages.values()))
        c.fetch_message = AsyncMock(side_effect=c.messages.__getitem__)
        self.chans[cid] = c
        return c

    def thread(self, f, title, *, owner=710, archived=False):
        self.seq += 1
        c = self.channel(
            sf(self.t - (86400 if owner != 9 else 0)) + self.seq, discord.Thread
        )
        c.guild = self.g
        c.type = discord.ChannelType.public_thread
        c.owner_id = owner
        c.name = title
        c.parent_id = f.id
        c.parent = f
        c.archived, c.locked = archived, False
        c.history = lambda **k: items(c.comments + list(c.messages.values()))
        if not archived:
            f.threads.append(c)
        return c

    async def create_thread(self, *, forum=None, **kw):
        f = forum or self.forum
        c = self.thread(f, kw["name"], owner=9)
        m = await c.send(kw.pop("content"), **kw)
        del c.messages[m.id]
        m.id = c.id
        m.jump_url = f"https://discord.com/channels/{self.g.id}/{c.id}/{m.id}"
        c.messages[c.id] = m
        return NS(thread=c, message=m)

    async def run_one(self, eid):
        await self.en.run(eid)
        e = await self.db.get(eid)
        self.assertEqual(e.retry, 0, [m.content for m in self.staff.messages.values()])
        return e

    async def draft(self):
        await self.en.standard(
            self.i,
            "정문",
            "비상",
            "2027-01-01 19:00",
            "2027-01-01 20:00",
            "정문",
            "가람|선생|https://example.com/p.webp;정호",
            "목표",
        )
        e = (await self.db.active())[0]
        await self.run_one(e.eid)
        return e

    async def begin(self):
        e = await self.draft()
        self.assertFalse(self.news.messages)
        await self.en.click(self.i, e.eid, e.version, "accept")
        with self.assertRaises(Notice):
            await self.en.click(self.i, e.eid, e.version, "accept")
        e = await self.run_one(e.eid)
        self.assertEqual(e.state, "scheduled")
        self.assertIn("<@&52>", self.news.send.await_args.args[0])
        self.assertEqual(len(e.rooms), 1)
        self.assertFalse(self.rp.free._request.await_count)
        self.t = START
        e = await self.run_one(e.eid)
        self.assertEqual(e.state, "live")
        self.assertEqual(self.news.send.await_count, 1)
        self.assertIn(
            "<@177>",
            " ".join(
                m.content for m in self.chans[e.rooms[0].thread].messages.values()
            ),
        )
        self.assertNotIn("<@9>", self.news.send.await_args.args[0])
        self.assertEqual(
            self.hook.send.await_args_list[0].kwargs["avatar_url"],
            "https://example.com/p.webp",
        )
        self.assertEqual([r.leads for r in e.rooms], [["가람"], ["정호"]])
        e = await self.run_one(e.eid)
        self.assertTrue(all(r.deadline == START + 420 for r in e.rooms))
        return e


class Flow(EventCase):
    async def test_update_existing_event(self):
        e = await self.begin()
        async with self.db.claim(e.eid) as (event, save):
            event.rooms[0].preview = {"result": {"messages": [["가람", "옛 초안"]]}}
            event.rooms[0].cue = {"signature": "old"}
            event.rooms[1].pending = {
                "index": 1,
                "messages": [["정호", "이미 보냄"]],
                "sending": 9,
            }
            event.participants = [88]
            await save()
        # R3 이전처럼 새 설정이 없는 저장본을 만든다.
        await self.db.db.pool.execute(
            "UPDATE academy_events.runs SET body=body-'style_mode'-'indent' WHERE guild=$1 AND eid=$2",
            self.db.guild,
            e.eid,
        )
        self.rp.free._request.reset_mock()
        self.hook.send.reset_mock()
        await self.en.update_event(self.i, e.eid)
        updated = await self.db.get(e.eid)
        self.assertEqual((updated.style_mode, updated.indent), ("기본", 1))
        self.assertIn(
            "-# \u3000", self.i.edit_original_response.await_args.kwargs["content"]
        )
        self.assertEqual(updated.participants, [88])
        self.assertEqual(updated.rooms[0], e.rooms[0])
        self.assertEqual(updated.rooms[1].pending["sending"], 9)
        self.assertEqual(updated.rooms[1].pending["index"], 1)
        self.hook.send.assert_not_awaited()
        self.rp.free._request.assert_not_awaited()
        await self.en.pause(self.i, e.eid)
        await self.en.update_event(self.i, e.eid, 지문양식="자동", 들여쓰기=0)
        await self.en.update_event(self.i, e.eid)
        paused = await self.db.get(e.eid)
        self.assertEqual((paused.style_mode, paused.indent), ("자동", 0))
        self.assertTrue(paused.suspended_at)
        self.assertIsNone(paused.alarm())
        self.assertEqual(paused.rooms, updated.rooms)

    async def test_standard_flow(self):
        e = await self.begin()
        async with self.db.claim(e.eid):
            with self.assertRaises(Notice):
                async with self.db.claim(e.eid):
                    pass
        self.rp.event_threads.clear()
        await self.en.open()
        self.assertEqual(self.rp.event_threads, {r.thread for r in e.rooms})
        self.t = START + 425
        for idx, r in enumerate(e.rooms):
            self.chans[r.thread].comments = [
                comment(sf(START + 5), "미신청자" + str(idx)),
                comment(sf(START + 426), "늦은 글"),
            ]
        e = await self.run_one(e.eid)
        self.assertEqual([r.turns for r in e.rooms], [2, 2])
        self.assertEqual(
            sorted(
                d["이번_지문"][0]["지문"] for d in self.payloads if d.get("이번_지문")
            ),
            ["미신청자0", "미신청자1"],
        )
        await self.en.revise(self.i, e.eid, 모델="하위", 접수시간="1,2,3")
        e = await self.run_one(e.eid)
        self.assertEqual(e.model, "gpt-6-luna")
        self.assertEqual(e.rooms[1].note, "기록")
        self.assertEqual(e.rooms[1].deadline, self.t + 120)
        await self.en.revise(self.i, e.eid, 모델="무료", 종료="2027-01-01 19:08")
        self.t = START + 484
        for r in e.rooms:
            self.chans[r.thread].comments = [
                comment(sf(START + 480), "끝"),
                comment(sf(START + 481), "마감 후"),
            ]
        e = await self.run_one(e.eid)
        self.assertEqual(e.state, "waiting")
        self.assertEqual(e.start, weekends(self.t)[1])
        for data in self.payloads[-3:-1]:
            self.assertTrue(data["마감"])
            self.assertEqual([m["지문"] for m in data["이번_지문"]], ["끝"])
        self.assertEqual(
            (await self.db.summary(e.eid, 1))["summary"], SUMMARY["summary"]
        )
        self.assertNotIn(e.eid, await self.db.due())
        self.subs = [NS(id=189, bot=False)]
        await self.en.click(self.i, e.eid, e.version, "next")
        e = await self.run_one(e.eid)
        self.assertEqual(e.episode, 2)
        self.assertEqual(self.news.send.await_count, 1)
        self.assertTrue(
            any(
                "일정 확정" in m.content
                for m in self.chans[e.rooms[0].thread].messages.values()
            )
        )
        self.assertNotIn("<@177>", self.news.send.await_args.args[0])
        self.t = e.start
        e = await self.run_one(e.eid)
        self.assertEqual(self.payloads[-1]["지난_회차"], SUMMARY["summary"])
        await self.en.click(self.i, e.eid, e.version, "finish")
        self.t += 5
        e = await self.run_one(e.eid)
        self.assertEqual(e.state, "waiting")
        await self.en.click(self.i, e.eid, e.version, "close")
        e = await self.run_one(e.eid)
        self.assertEqual(e.state, "closed")
        self.assertFalse(self.rp.event_threads)
        self.assertEqual((await self.db.summary(e.eid, None))["episode"], 2)

    async def test_mini(self):
        cfg, _rev = await self.db.config()
        self.assertEqual(cfg["low"], 1)
        self.assertTrue(86400 <= cfg["next"] - self.t <= 7 * 86400)
        self.t = cfg["next"]
        await self.en.automatic_mini()
        e = (await self.db.active())[0]
        e = await self.run_one(e.eid)
        self.assertEqual(e.kind, "미니")
        self.assertFalse(self.forum.create_thread.await_count)
        await self.en.click(self.i, e.eid, e.version, "reject")
        e = await self.run_one(e.eid)
        self.assertEqual(e.state, "rejected")
        self.assertFalse(self.forum.create_thread.await_count)
        eid = await self.en.mini(cfg)
        await self.en.revise(self.i, eid, 제목="교실", 기타="복선")
        e = await self.run_one(eid)
        await self.en.click(self.i, eid, e.version, "accept")
        e = await self.run_one(eid)
        self.assertEqual((e.title, e.state), ("교실", "live"))
        self.assertNotIn(
            "<@&52>", self.forum.create_thread.await_args.kwargs["content"]
        )
        self.assertIn("<@&52>", self.news.messages[e.recruitment].content)
        self.assertEqual((e.end - e.start) // 60, 35)
        self.assertEqual(self.payloads[-1]["기타"], "복선")
        self.t = e.rooms[0].deadline + 4
        calls = self.rp.free._request.await_count
        e = await self.run_one(eid)
        self.assertEqual(self.rp.free._request.await_count, calls)
        self.assertEqual(e.rooms[0].idle, 1)

    async def test_authorization(self):
        self.i.channel_id = 111
        with self.assertRaises(Notice):
            await self.en.guard(self.i)
        self.i.channel_id = 3
        self.i.user.roles = []
        with self.assertRaises(Notice):
            await self.en.guard(self.i)
        self.i.user.roles = [self.manager]
        self.i.user.guild_permissions.administrator = False
        with self.assertRaises(Notice):
            await self.draft()
        await self.en.guard(self.i)

    async def test_paid_accounts_and_failure(self):
        e = await self.begin()
        await self.en.revise(self.i, e.eid, 모델="하위")
        client = self.rp.clients["gpt-6-luna"]

        async def partial(p):
            if json.loads(p["input"][1]["content"])["현재_장소"] == "정문":
                raise Notice("한도")
            return result(OUTPUT)

        client._request = AsyncMock(side_effect=partial)
        self.t = START + 424
        for r in e.rooms:
            self.chans[r.thread].comments = [comment(sf(START + 200))]
        e = await self.run_one(e.eid)
        self.assertEqual(e.rooms[0].retry, PAUSED)
        self.assertEqual(e.rooms[1].turns, 2)
        self.assertGreater((await self.rp.db.totals())["event"], 0)
        self.assertEqual(await self.rp.db.balance(710), 0)
        await self.en.revise(self.i, e.eid, 모델="무료")
        e = await self.run_one(e.eid)
        self.assertEqual([r.turns for r in e.rooms], [2, 2])

    async def test_photos_need_approval_and_cdn_signatures_are_not_saved(self):
        candidate = {
            "id": 333,
            "tag": "학교",
            "artist": "A",
            "url": "https://images.pexels.com/photos/333/p.jpg",
            "page": "https://www.pexels.com/photo/sky-333/",
        }
        self.en.pictures.provider.client = "unit-id"
        self.en.pictures.provider.secret = "unit-secret"
        await self.en.setup(self.i, 자동사진=True)
        with patch(
            "roleplay.artwork.search_photos", AsyncMock(return_value=[candidate])
        ):
            e = await self.draft()
        self.assertIn("333", self.en.candidates)
        self.assertFalse(self.en.api.art(self.forum, "학교"))
        await self.en.photo_manage(self.i, "인물 없는 사진 승인", 333)
        await self.en.profile(
            self.i,
            e.eid,
            "가람",
            사진주소="https://cdn.discordapp.com/attachments/9/10/avatar.png?ex=test&hm=test",
        )
        e = await self.run_one(e.eid)
        self.assertEqual(
            e.cast["가람"]["url"],
            "https://cdn.discordapp.com/attachments/9/10/avatar.png",
        )
        await self.en.click(self.i, e.eid, e.version, "accept")
        await self.run_one(e.eid)
        self.assertEqual(
            self.forum.create_thread.await_args.kwargs["embed"].image.url,
            candidate["url"],
        )
        await self.en.photo_manage(self.i, "승인 취소", 333)
        self.assertFalse(self.en.api.art(self.forum, "학교"))

    async def test_outage_and_old_controls(self):
        e = await self.draft()
        await self.en.click(self.i, e.eid, e.version, "accept")
        self.t = e.end + 120
        e = await self.run_one(e.eid)
        self.assertEqual(e.state, "draft")
        self.assertFalse(self.news.messages)
        await self.en.revise(
            self.i, e.eid, 시작="2027-01-02 19:00", 종료="2027-01-02 21:00"
        )
        with self.assertRaises(Notice):
            await self.en.click(self.i, e.eid, e.version, "accept")
        e = await self.run_one(e.eid)
        await self.en.click(self.i, e.eid, e.version, "accept")
        e = await self.run_one(e.eid)
        self.t = e.end + 600
        e = await self.run_one(e.eid)
        self.assertEqual(e.state, "missed")
        self.assertFalse(self.rp.free._request.await_count)

    async def test_no_duplicated_first_post_after_network_failure(self):
        e = await self.draft()
        await self.en.click(self.i, e.eid, e.version, "accept")
        send = self.news.send.side_effect
        self.news.send.side_effect = OSError()
        await self.en.run(e.eid)
        e = await self.db.get(e.eid)
        self.assertEqual((len(e.rooms), e.state), (1, "posting"))
        self.news.send.side_effect = send
        self.t += 62
        e = await self.run_one(e.eid)
        self.assertEqual(self.forum.create_thread.await_count, 1)
        self.assertEqual(e.state, "scheduled")

    async def test_npc_collision_and_failed_summary(self):
        e = await self.begin()
        self.i.channel = self.chans[e.rooms[0].thread]
        with self.assertRaisesRegex(Notice, "이벤트 전용"):
            self.rp.check_forum(self.i)
        self.i.channel = self.staff
        self.en.ai.summarize = AsyncMock(side_effect=Notice("테스트"))
        self.t = e.end + 5
        e = await self.run_one(e.eid)
        self.assertEqual(e.state, "waiting")
        self.assertIn("옥상", (await self.db.summary(e.eid, 1))["summary"])
        self.assertEqual(len(json.loads((await self.db.summary(e.eid, 1))["notes"])), 2)


class Records(EventCase):
    async def set_records(self):
        self.board = self.channel(68, discord.TextChannel)
        self.board.type = discord.ChannelType.text
        self.board.guild = self.g
        self.g.text_channels = [self.board]
        await self.en.records(self.i, self.board)

    async def finish_one(self):
        await self.set_records()
        e = await self.begin()
        self.chans[e.rooms[0].thread].comments = [
            comment(sf(START + 350), "임무를 완수했다.", proxy=787, bot=True)
        ]
        self.t = e.end + 5
        e = await self.run_one(e.eid)
        self.assertEqual(e.state, "waiting")
        return e

    async def test_post_and_lookup_by_name_and_visibility(self):
        e = await self.finish_one()
        self.assertIn(-1, await self.db.due())
        await self.en.post_reports()
        self.assertNotIn(-1, await self.db.due())
        self.assertEqual(len(self.board.messages), 1)
        msg = next(iter(self.board.messages.values()))
        self.assertIn(f"역극 #{e.eid}", msg.content)
        for text in ("가람", "정호", "세라", "모두 구조했다"):
            self.assertIn(text, msg.content)
        for text in ("임무를 완수했다.", "주말 저녁", "선생", "example.com"):
            self.assertNotIn(text, msg.content)
        self.assertFalse(msg.kw["allowed_mentions"].to_dict()["parse"])
        await self.en.post_reports()
        self.assertEqual(len(self.board.messages), 1)
        await self.en.revise(self.i, e.eid, 등장인물="신규")
        row = await self.db.summary(e.eid, 1)
        self.assertIn("가람", row["names"])
        self.assertNotIn("신규", row["names"])
        self.i.channel_id = 68
        await self.en.lookup(self.i, 캐릭터="세라")
        self.assertIn(
            "요약 열기", self.i.edit_original_response.await_args.kwargs["content"]
        )
        self.assertTrue(self.i.response.defer.await_args.kwargs["ephemeral"])
        self.board.permissions_for.return_value = discord.Permissions.none()
        await self.en.lookup(self.i, 번호=e.eid)
        self.assertNotIn(
            "가람", self.i.edit_original_response.await_args.kwargs["content"]
        )
        self.i.channel_id = 3
        await self.en.lookup(self.i, 번호=e.eid, 회차=1)
        self.assertIn(
            "가람", self.i.edit_original_response.await_args.kwargs["content"]
        )
        await self.en.find(self.i, 검색어="신규", 상태="waiting")
        self.assertIn(
            f"#{e.eid}", self.i.edit_original_response.await_args.kwargs["content"]
        )

    async def test_terminal_delete_and_wallet_isolation(self):
        e = await self.finish_one()
        await self.en.post_reports()
        with self.assertRaises(Notice):
            await self.db.delete_event(e.eid)
        with self.assertRaises(Notice):
            await self.en.delete(self.i, e.eid, f"삭제 {e.eid}")
        self.assertTrue(await self.db.owner(e.rooms[0].thread))
        await self.en.click(self.i, e.eid, e.version, "close")
        with self.assertRaises(Notice):
            await self.db.delete_event(e.eid)
        await self.run_one(e.eid)
        async with self.db.claim(e.eid):
            with self.assertRaises(Notice):
                await self.db.delete_event(e.eid)
        await self.en.delete(self.i, e.eid)
        self.assertIn(
            f"삭제 {e.eid}", self.i.edit_original_response.await_args.kwargs["content"]
        )
        await self.en.delete(self.i, e.eid, "삭제 999999")
        self.assertTrue(await self.db.summary(e.eid, 1))
        self.i.user.guild_permissions.administrator = False
        with self.assertRaises(Notice):
            await self.en.delete(self.i, e.eid, f"삭제 {e.eid}")
        self.i.user.guild_permissions.administrator = True
        other = new_event(CFG, "스탠다드", **PLOT)
        await self.db.create(other)
        await self.en.delete(self.i, e.eid, f"삭제 {e.eid}")
        self.assertIsNone(await self.db.summary(e.eid, None))
        self.assertIsNone(await self.db.owner(e.rooms[0].thread))
        with self.assertRaises(Notice):
            await self.db.get(e.eid)
        self.assertEqual((await self.db.get(other.eid)).state, "draft")
        self.assertEqual(len(self.board.messages), 1)
        self.assertEqual((await self.db.preferences())["event_channel"], 68)
        self.assertEqual(await self.rp.db.balance(123), 0)

    async def test_restart_when_discord_accepted_but_response_lost(self):
        e = await self.finish_one()
        real = self.board.send.side_effect

        async def lost(*args, **kwargs):
            await real(*args, **kwargs)
            raise OSError("connection")

        self.board.send.side_effect = lost
        await self.en.post_reports()
        self.assertEqual(len(self.board.messages), 1)
        self.assertFalse((await self.db.summary(e.eid, 1))["message"])
        self.board.send.side_effect = real
        await self.en.open()
        self.t += 61
        await self.en.post_reports()
        self.assertEqual(len(self.board.messages), 1)
        self.assertTrue((await self.db.summary(e.eid, 1))["message"])
        with self.assertRaises(Notice):
            await self.en.retry_record(self.i, e.eid, 1)

    async def test_long_post_and_failure_recovery(self):
        await self.set_records()
        rid, ch = await self.db.begin_npc()
        await self.db.save_npc(rid, ch, "학교", ["별"] * 50, [], "밤🌃" * 2500 + "끝.")
        self.board.permissions_for.return_value = discord.Permissions.none()
        for _ in range(3):
            await self.en.post_reports()
            self.t += 62
        self.assertIsNone(await self.db.next_post())
        self.assertFalse(self.board.messages)
        self.board.permissions_for.return_value = discord.Permissions.all()
        await self.en.retry_record(self.i, rid)
        await self.en.post_reports()
        self.assertGreater(len(self.board.messages), 3)
        self.assertIn("끝.", list(self.board.messages.values())[-1].content)
        self.assertEqual(
            sum(m.content.count("🌃") for m in self.board.messages.values()), 2500
        )
        with self.assertRaises(Notice):
            await self.db.delete_event(rid)

    async def test_npc_finish_before_memory_clear_and_channel_opt_out(self):
        from roleplay.play import actors

        await self.set_records()
        th = self.thread(self.forum, "늦은 귀가")
        i = NS(
            id=100,
            channel=th,
            channel_id=th.id,
            guild_id=self.g.id,
            guild=self.g,
            user=NS(id=123),
            response=AsyncMock(),
            edit_original_response=AsyncMock(),
        )
        await self.rp.begin(
            i, FREE_MODEL, actors("하린", 1, 1), "비공개 설정", True, "중"
        )
        s = self.rp.engine.scenes[th.id]
        s.pinned = "개인 메모"
        s.remember(
            [{"화자": "참여자1(세라)", "지문": "원문"}],
            "대사",
            "하린이 세라를 만났다.",
            NS(debit=0),
        )
        await self.rp.end(i)
        self.assertFalse(s.note)
        await self.en.post_reports()
        msg = next(iter(self.board.messages.values()))
        for text in ("하린", "세라", "만났다", f"#{s.rid}"):
            self.assertIn(text, msg.content)
        for text in ("비공개 설정", "원문", "개인 메모"):
            self.assertNotIn(text, msg.content)
        await self.rp.begin(i, FREE_MODEL, actors("강", 1, 1), "설정", True, "중")
        second = self.rp.engine.scenes[th.id]
        self.assertNotEqual(s.rid, second.rid)
        await self.en.records(self.i, 대상="일반 역극", 끄기=True)
        await self.rp.end(i)
        await self.en.post_reports()
        self.assertEqual(len(self.board.messages), 1)
        self.assertIsNone(await self.db.summary(second.rid, 1))
        self.assertEqual((await self.db.preferences())["event_channel"], 68)

    async def test_partial_settings_and_unbounded_input(self):
        await self.en.setup(self.i, 최소일=1, 최대일=1)
        cfg, _ = await self.db.config()
        self.assertEqual(cfg["next"] - self.t, 86400)
        self.assertEqual(cfg["forum"], 18)
        await self.en.setup(self.i, 최소일=500, 최대일=800)
        cfg, _ = await self.db.config()
        self.assertTrue(500 * 86400 <= cfg["next"] - self.t <= 800 * 86400)
        with self.assertRaises(Notice):
            await self.en.setup(self.i, 최소일=8, 최대일=7)
        large = "긴 이야기" * 1200
        names = ";".join(
            f"주연{i}|" + ("설정" * 300 if i == 0 else "조사") for i in range(18)
        )
        await self.en.standard(
            self.i,
            "학교",
            "학교 내부" * 500,
            "2027-01-01 19:00",
            "2027-01-01 20:00",
            "정문",
            names,
            large,
            장소수=18,
            접수시간="5,200,900",
        )
        e = (await self.db.active())[0]
        self.assertEqual(len(e.cast), 18)
        self.assertEqual(e.plot, large)
        await self.en.click(self.i, e.eid, e.version, "accept")
        e = await self.run_one(e.eid)
        self.assertEqual(e.state, "scheduled")
        await self.en.revise(self.i, e.eid, 스토리=large + "추가", 세계관=large)
        edited = await self.db.get(e.eid)
        self.assertEqual(edited.plot, large + "추가")
        self.assertEqual(edited.world, large)
        body = event_dialogue(
            e, e.rooms[0], dict(OUTPUT, narration="지문🌟" * 3000), False
        )
        messages = body["messages"]
        self.assertEqual(sum(txt.count("🌟") for who, txt in messages), 3000)
        self.assertTrue(
            all(len(txt.encode("utf-16-le")) <= 3640 for _, txt in messages)
        )

    async def test_manual_photo_and_cache(self):
        photo = NS(content_type="image/png", width=512, size=1024, to_file=AsyncMock())
        self.g.filesize_limit = 2000
        self.staff.send.side_effect = None
        self.staff.send.return_value = NS(
            attachments=[
                NS(url="https://cdn.discordapp.com/attachments/1/2/p.png?ex=23")
            ]
        )
        with patch("roleplay.artwork.search_photos", AsyncMock()) as get:
            await self.en.photos(self.i, "학교", 파일=photo)
            get.assert_not_awaited()
            key = next(iter(self.en.candidates))
            self.assertFalse(self.en.api.art(self.forum, "학교"))
            await self.en.photo_manage(self.i, "인물 없는 사진 승인", int(key))
            self.assertTrue(self.en.api.art(self.forum, "학교"))
            self.assertNotIn("?ex", self.en.api.photos[key]["url"])
            get.return_value = [dict(self.en.api.photos[key], id=124)]
            await self.en.photos(self.i, "학교", "school")
            await self.en.photos(self.i, "학교", "school")
            get.assert_awaited_once()

    async def test_attachment_autocomplete_and_turn_settings(self):
        e = await self.draft()
        self.i.command = NS(name="현황")
        choices = await self.en.event_numbers(self.i, str(e.eid))
        self.assertEqual(choices[0].value, e.eid)
        self.assertIn("정문", choices[0].name)
        self.i.command.name = "삭제"
        self.assertFalse(await self.en.event_numbers(self.i, ""))
        self.i.command.name = "현황"
        self.i.channel_id = 123
        self.assertFalse(await self.en.event_numbers(self.i, ""))
        self.i.channel_id = 3
        body = "복선과 설정\n" * 2500
        raw = body.encode("utf-8-sig")
        file = NS(filename="story.txt", size=len(raw), read=AsyncMock(return_value=raw))
        self.g.filesize_limit = 300000
        await self.en.long_settings(self.i, e.eid, "스토리", file)
        await self.en.revise(self.i, e.eid, 지문분량="행동 위주로 30줄", 출력토큰=6500)
        e = await self.db.get(e.eid)
        self.assertEqual(e.plot, body.strip())
        editor = Editor(e, False)
        self.assertIsNone(editor.children[3].default)
        self.assertFalse(editor.children[3].required)
        self.assertIn("보존", editor.children[3].placeholder)
        editor.children[0]._value = "다른 제목"
        await editor.on_submit(self.i)
        edited = await self.db.get(e.eid)
        self.assertEqual(edited.title, "다른 제목")
        self.assertEqual(edited.plot, body.strip())
        await self.en.status(self.i, e.eid)
        self.assertTrue(any("file" in m.kw for m in self.staff.messages.values()))
        room = Room(108, "정문", ["가람"], after=8)
        await self.en.ai.turn(e, room, [], False, 300)
        request = self.rp.free._request.await_args.args[0]
        self.assertEqual(request["max_output_tokens"], 6500)
        self.assertIn("30줄", request["input"][1]["content"])
        self.i.user.guild_permissions.administrator = False
        with self.assertRaises(Notice):
            await self.en.long_settings(self.i, e.eid, "스토리", file)

    async def test_roles_and_channels_persist_independently(self):
        await self.set_records()
        role_list = [
            NS(
                id=j,
                name=str(j),
                is_default=lambda: False,
                managed=False,
                permissions=discord.Permissions.none(),
                guild=self.g,
                is_assignable=lambda: True,
            )
            for j in (61, 62, 63)
        ]
        self.g.me.guild_permissions = discord.Permissions(manage_roles=True)
        self.g.get_role = {r.id: r for r in [self.role, self.manager, *role_list]}.get
        await self.en.review_roles(self.i, *role_list)
        self.bot.service.role_ids = ()
        await self.en.open()
        self.assertEqual(self.bot.service.role_ids, [61, 62, 63])
        pref = await self.db.preferences()
        self.assertEqual(pref["npc_channel"], 68)
        self.assertEqual(pref["event_channel"], 68)

    async def test_pre_patch_report_private_until_notified(self):
        e = await self.draft()
        await self.set_records()
        await self.rp.db.pool.execute(
            """INSERT INTO academy_events.episodes(guild,eid,episode,summary,notes)
               VALUES ($1,$2,1,'이전 요약','[]')""",
            self.g.id,
            e.eid,
        )
        await self.en.open()
        await self.en.post_reports()
        self.assertFalse(self.board.messages)
        self.assertFalse(await self.db.lookup(e.eid, 1, "", [68], 0))
        row = (await self.db.lookup(e.eid, 1, "가람", None, 0))[0]
        self.assertTrue(row["legacy"])
        await self.en.history(self.i, e.eid)
        self.assertIn(
            "이전 요약", self.i.edit_original_response.await_args.kwargs["content"]
        )

    async def test_manual_persistence_recheck_and_consume(self):
        from test_bot import interaction

        from rules import CHECK

        i = interaction()
        i.guild_id = i.guild.id = self.g.id
        service = self.bot.service
        await service.review(i, "오리진", publish=True)
        self.assertIn(i.channel_id, await self.db.pending_reviews())
        service.manual.clear()
        service.persisted.clear()
        await self.en.open()
        self.assertIn(i.channel_id, service.manual)
        self.bot.get_channel = lambda _: i.channel
        i.channel.permissions_for.return_value = discord.Permissions(
            manage_threads=True
        )
        i.guild.get_channel.return_value.permissions_for.return_value = (
            discord.Permissions(view_channel=True)
        )
        payload = NS(
            message_id=100,
            channel_id=100,
            guild_id=self.g.id,
            emoji=CHECK,
            member=NS(id=20, bot=False),
        )
        await self.bot.on_raw_reaction_add(payload)
        await self.bot.on_raw_reaction_add(payload)
        self.assertFalse(await self.db.pending_reviews())
        i.guild.fetch_member.return_value.add_roles.assert_awaited_once()


class LongWriting(EventCase):
    def upload(self, text, name="원고.txt"):
        raw = text.encode("utf-8-sig")
        self.g.filesize_limit = 5000000
        return NS(filename=name, size=len(raw), read=AsyncMock(return_value=raw))

    def view(self):
        response = self.i.edit_original_response.await_args.kwargs
        self.assertIn("이벤트 #", response["content"])
        self.assertLessEqual(len(response["content"].encode("utf-16-le")), 4000)
        v = response["view"]
        self.assertIsInstance(v, Writer)
        self.assertLessEqual(len(v.to_components()), 5)
        return v

    async def submit(self, name, *values):
        v = self.view()
        buttons = [c for c in v.children if getattr(c, "name", None) == name]
        if buttons:
            await buttons[0].callback(self.i)
        else:
            await v.choose(self.i, name)
        modal = self.i.response.send_modal.await_args.args[0]
        self.assertIsInstance(modal, Part)
        self.assertEqual(modal.name, name)
        self.assertEqual(len(modal.children), len(values))
        self.assertTrue(
            all(
                c["components"][0]["max_length"] <= 4000
                for c in modal.to_dict()["components"]
            )
        )
        for child, value in zip(modal.children, values):
            child._value = value
        await modal.on_submit(self.i)
        return await self.db.get(v.eid)

    async def test_required_title_and_persistent_answers(self):
        group = self.bot.tree.get_command("이벤트", guild=self.bot.server).to_dict(
            self.bot.tree
        )
        options = {
            c["name"]: {a["name"]: a for a in c["options"]} for c in group["options"]
        }
        self.assertEqual(
            [k for k, v in options["스탠다드"].items() if v["required"]], ["제목"]
        )
        self.assertEqual(
            [k for k, v in options["장문"].items() if v["required"]], ["번호"]
        )
        self.assertEqual(
            options["스탠다드"]["원고"]["type"],
            discord.AppCommandOptionType.attachment.value,
        )
        await self.en.standard(self.i, "크리스마스의 종")
        draft = await self.db.get(self.view().eid)
        self.assertEqual(missing(draft), ["장소", "일정", "소개", "등장인물", "스토리"])
        self.assertTrue(draft.composing)
        self.assertIsNone(draft.alarm())
        self.assertNotIn("accept", dict(actions(draft)))
        with self.assertRaises(Notice):
            await self.en.click(self.i, draft.eid, draft.version, "accept")
        with self.assertRaisesRegex(Notice, "필수"):
            await self.en.finish_writing(self.i, draft.eid, draft.version)
        await self.submit("장소", "학교 정문")
        await self.submit("일정", "2027-01-01 19:00", "2027-01-01 21:30")
        await self.submit("소개", "성탄절에 들려온 종소리")
        await self.submit("등장인물", "가람|교사|https://example.org/hero.jpg")
        await self.submit("등장인물", "정호|학생")
        beginning = "눈" * 4000
        d = await self.submit("스토리", beginning)
        self.assertEqual(missing(d), [])
        self.assertIn(
            "스토리 이어쓰기", [getattr(c, "label", "") for c in self.view().children]
        )
        self.assertNotIn("accept", dict(actions(d)))
        await self.en.open()
        await self.en.long_settings(self.i, d.eid)
        blocks = [beginning] + [str(j) + "봄" * 3900 for j in range(6)]
        for block in blocks[1:]:
            d = await self.submit("스토리", block)
        self.assertEqual(d.plot, "\n".join(blocks))
        self.assertGreater(len(d.plot), 26000)
        self.assertEqual(d.forum, self.forum.id)
        self.assertEqual(d.end - d.start, 9000)
        self.assertEqual(list(d.cast), ["가람", "정호"])
        self.assertFalse(self.staff.messages)
        self.assertFalse(self.news.messages)
        self.rp.free._request.assert_not_called()
        self.assertFalse(d.panel)
        await self.view().choose(self.i, "done")
        e = await self.run_one(d.eid)
        self.assertIn("accept", dict(actions(e)))
        self.assertFalse(e.composing)
        self.assertTrue(self.staff.messages)
        self.assertFalse(self.news.messages)
        await self.en.click(self.i, e.eid, e.version, "accept")
        e = await self.run_one(d.eid)
        self.assertEqual(e.state, "scheduled")
        self.assertTrue(self.news.messages)
        self.assertFalse(
            any("봄봄봄" in m.content for m in self.news.messages.values())
        )
        await self.en.ai.turn(e, e.rooms[0], [], False, 400)
        self.assertEqual(self.payloads[-2]["큰_이야기"], d.plot)
        self.assertNotIn("큰_이야기", self.payloads[-1])
        self.assertNotIn("봄봄봄", json.dumps(self.payloads[-1], ensure_ascii=False))

    async def test_large_sectioned_manuscript(self):
        words = "장면 속 이야기🌟\n" * 7000 + "결말"
        cast = "가람|" + "설정" * 4000 + "\n정호|학생"
        text = (
            "[장소]\r\n학교 정문\r\n[시작]\r\n2027-01-01 19:00\r\n[종료]\r\n2027-01-01 21:30\r\n"
            "[소개]\n모집 문구\n[등장인물]\n"
            + cast
            + "\n[스토리]\n"
            + words
            + "\n[세계관]\n밤하늘\n[기타]\n비밀\n[지문분량]\n대사는 짧게"
        )
        await self.en.standard(self.i, "큰 이벤트", 원고=self.upload(text))
        e = (await self.db.active())[0]
        self.assertFalse(e.composing)
        self.assertEqual(e.plot, words)
        self.assertEqual(e.world, "밤하늘")
        self.assertEqual(e.cast["가람"]["info"], "설정" * 4000)
        self.assertEqual(
            (e.brief, e.extra, e.writing), ("모집 문구", "비밀", "대사는 짧게")
        )
        self.assertEqual(e.end - e.start, 9000)
        self.assertIn("accept", dict(actions(e)))
        self.assertFalse(self.news.messages)
        d = await self.run_one(e.eid)
        self.assertFalse(d.retry)

    async def test_plain_file_and_text_file_append_replace(self):
        body = "겨울" * 9000
        await self.en.standard(self.i, "사건")
        eid = self.view().eid
        await self.en.long_settings(self.i, eid, "스토리", self.upload(body))
        self.assertEqual((await self.db.get(eid)).plot, body)
        await self.en.long_settings(self.i, eid, "스토리", 내용="계속")
        await self.en.long_settings(
            self.i, eid, "스토리", self.upload("마지막"), 방식="이어쓰기"
        )
        self.assertEqual((await self.db.get(eid)).plot, body + "\n계속\n마지막")
        await self.en.long_settings(self.i, eid, "스토리", 내용="새 원고", 방식="교체")
        self.assertEqual((await self.db.get(eid)).plot, "새 원고")
        await self.en.long_settings(self.i, eid, "소개", self.upload(body))
        self.assertEqual((await self.db.get(eid)).brief, body)
        await self.en.long_settings(self.i, eid, "기타")
        modal = self.i.response.send_modal.await_args.args[0]
        modal.children[0]._value = "첫 복선"
        await modal.on_submit(self.i)
        d = await self.submit("기타", "두 번째 복선")
        self.assertEqual(d.extra, "첫 복선\n두 번째 복선")

    async def test_append_multiple_actors_and_profiles(self):
        await self.en.standard(
            self.i, "첫눈", 등장인물="수아|초기|https://example.org/hero.jpg"
        )
        eid = self.view().eid
        await self.submit("인물설정", "수아", "강" * 3700)
        d = await self.submit("인물설정", "수아", "물" * 3800)
        self.assertEqual(
            d.cast["수아"]["info"], "초기\n" + "강" * 3700 + "\n" + "물" * 3800
        )
        self.assertEqual(d.cast["수아"]["url"], "https://example.org/hero.jpg")
        with self.assertRaisesRegex(Notice, "등록"):
            await self.en.long_settings(self.i, eid, "등장인물", 내용="수아|교체")
        await self.en.long_settings(
            self.i,
            eid,
            "인물설정",
            self.upload("상세 설정\n" + "성격" * 4300),
            이름="수아",
        )
        e = await self.db.get(eid)
        self.assertEqual(e.cast["수아"]["info"], "상세 설정\n" + "성격" * 4300)
        self.assertEqual(e.cast["수아"]["url"], "https://example.org/hero.jpg")
        self.assertIsNone(Editor(e, False).children[2].default)

    async def test_wrong_inputs_never_clobber(self):
        for bad in ("[스토리]\n두 번\n[스토리]\n충돌", "[소개]\n[스토리]\n설정"):
            with self.assertRaises(Notice):
                manuscript(bad)
        with self.assertRaisesRegex(Notice, "빠졌거나"):
            await self.en.standard(
                self.i, "첫눈", 스토리="명령", 원고=self.upload("파일")
            )
        self.assertFalse(await self.db.active())
        await self.en.standard(self.i, "첫눈", 스토리="진짜 원고")
        e = await self.db.get(self.view().eid)
        stale = self.view()
        modal = Part(e, "스토리")
        modal.children[0]._value = "늦은 원고"
        await self.en.long_settings(self.i, e.eid, "스토리", 내용="계속")
        with self.assertRaises(Notice):
            await modal.on_submit(self.i)
        with self.assertRaises(Notice):
            await stale.choose(self.i, "스토리")
        with self.assertRaises(Notice):
            await self.en.long_settings(
                self.i, e.eid, "스토리", self.upload("바꿈", ".exe")
            )
        with self.assertRaises(Notice):
            await self.en.long_settings(
                self.i, e.eid, "스토리", self.upload("바꿈"), 내용="동시"
            )
        self.i.user.guild_permissions.administrator = False
        with self.assertRaises(Notice):
            await self.en.long_settings(self.i, e.eid)
        with self.assertRaises(Notice):
            await modal.on_submit(self.i)
        self.assertEqual((await self.db.get(e.eid)).plot, "진짜 원고\n계속")

    async def test_existing_default_forum_missing_and_long_server_lore(self):
        await self.en.setup(
            self.i, 포럼해제=True, 세계관파일=self.upload("하늘" * 4500)
        )
        await self.en.setup(self.i, 세계관="금지구역", 세계관추가=True)
        cfg, _ = await self.db.config()
        self.assertEqual(cfg["world"], "하늘" * 4500 + "\n금지구역")
        await self.en.standard(self.i, "첫눈")
        eid = self.view().eid
        self.assertEqual((await self.db.get(eid)).forum, 0)
        await self.submit("장소", "학교 정문")
        self.assertEqual((await self.db.get(eid)).forum, self.forum.id)

    async def test_long_intro_button_only_on_news(self):
        body = "겨울의 학교에서\n" * 1600 + "마지막 장면"
        await self.en.standard(
            self.i,
            "긴 공지",
            원고=self.upload(
                "[소개]\n"
                + body
                + "\n[시작]\n2027-01-01 19:00\n[종료]\n2027-01-01 21:00\n"
                "[등장인물]\n수아\n[장소]\n정문\n[스토리]\n관리자만 아는 결말"
            ),
        )
        e = (await self.db.active())[0]
        await self.en.click(self.i, e.eid, e.version, "accept")
        e = await self.run_one(e.eid)
        for ch in (self.news, self.chans[e.rooms[0].thread]):
            text = "".join(m.content for m in ch.messages.values())
            self.assertNotIn("마지막 장면", text)
            if ch is self.news:
                self.assertIn(
                    "소개 전문",
                    [
                        b.item.label
                        for b in ch.messages[e.recruitment].kw["view"].children
                        if hasattr(b, "item")
                    ],
                )
                self.assertIn("마지막 장면", e.brief)
            else:
                self.assertNotIn("겨울의 학교에서", text)
            self.assertNotIn("관리자만 아는 결말", text)

    async def test_selected_forum_and_split_export(self):
        await self.en.setup(self.i, 포럼해제=True)
        story = "☁하늘🌟이야기" * 2100
        await self.en.standard(self.i, "크리스마스", 스토리=story)
        view = self.view()
        await view.choose(self.i, "장소", forum=self.forum)
        modal = self.i.response.send_modal.await_args.args[0]
        modal.children[0]._value = "우주 정거장"
        await modal.on_submit(self.i)
        e = await self.db.get(view.eid)
        self.assertEqual((e.place, e.forum), ("우주 정거장", self.forum.id))
        self.g.filesize_limit = 5001
        await self.en.status(self.i, e.eid)
        chunks = [
            m.kw["file"].fp.read()
            for m in self.staff.messages.values()
            if "file" in m.kw
        ]
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(c) <= 5001 for c in chunks))
        self.assertEqual("".join(c.decode("utf-8") for c in chunks), story)

    async def test_force_draft_and_edit_after_review(self):
        await self.en.standard(
            self.i,
            "긴 사건",
            "내용",
            "2027-01-01 19:00",
            "2027-01-01 20:00",
            "학교 정문",
            "아린",
            "첫부",
            나눠쓰기=True,
        )
        v = self.view()
        e = await self.db.get(v.eid)
        self.assertTrue(e.composing)
        self.assertNotIn("accept", dict(actions(e)))
        await self.submit("스토리", "중간부")
        await self.view().choose(self.i, "done")
        e = await self.run_one(v.eid)
        self.assertFalse(e.composing)
        await self.en.click(self.i, e.eid, e.version, "write")
        revised = await self.submit("스토리", "후반부")
        self.assertTrue(revised.composing)
        self.assertEqual(revised.plot, "첫부\n중간부\n후반부")
        with self.assertRaises(Notice):
            await self.en.click(self.i, e.eid, e.version, "accept")
        self.assertFalse(self.news.messages)


class TxtImport(EventCase):
    TEMPLATE = (
        "[제목]\n파일에 남은 예전 제목\n"
        "[소개] 모집 안내\n[시작] 2027-01-01 19:00\n[종료] 2027-01-01 21:30\n"
        "[장소]\n학교 정문(시작, 기존 포스트 재사용), 지하실, 옥상\n"
        "[등장인물]\n초반 보스: 가람(Garam), 정호.\n후반 보스: 정호.\n"
        "공통 기믹 — 암호: 신호를 듣고 이동한다.\n"
        "가람(Garam): 교사, 종을 지킨다.\n정호: 학생\n"
        "[스토리]\n[1화]\n사건의 진상\n[기타] 비공개\n"
        "[유동성] 상\n[포럼] #별-학교\n[접수 시간] 2-5,7,9\n[장소수] 3\n"
        "[사진] 눈\n[지문분량] 장면 전체 8~14줄\n[출력 토큰] 4096\n[모델] 무료\n[세계관] 새 학기"
    )

    def upload(self, text=None):
        raw = (
            (self.TEMPLATE if text is None else text)
            .replace("\n", "\r\n")
            .encode("utf-8-sig")
        )
        self.g.filesize_limit = 500000
        return NS(filename="사건.TXT", size=len(raw), read=AsyncMock(return_value=raw))

    async def test_title_and_file_go_directly_to_private_review(self):
        self.forum.name = "별-학교"
        existing = self.thread(self.forum, "학교 정문")
        file = self.upload()
        await self.en.file_event(self.i, "새 제목", file)
        file.read.assert_awaited_once()
        self.i.response.send_modal.assert_not_called()
        self.assertNotIn("view", self.i.edit_original_response.await_args.kwargs)
        self.assertTrue(self.i.response.defer.await_args.kwargs["ephemeral"])
        (e,) = await self.db.active()
        self.assertFalse(e.composing)
        self.assertIn("accept", dict(actions(e)))
        self.assertEqual(
            (e.title, e.start, e.end, e.forum, e.place),
            ("새 제목", START, START + 9000, 18, "학교 정문"),
        )
        self.assertEqual(
            (e.model, e.timers, e.cap, e.output_tokens, e.freedom, e.picture),
            (FREE_MODEL, "2-5,7,9", 3, 4096, "상", "눈"),
        )
        self.assertEqual(
            (e.brief, e.plot, e.world, e.writing),
            ("모집 안내", "[1화]\n사건의 진상", "새 학기", "장면 전체 8~14줄"),
        )
        self.assertEqual(set(e.cast), {"가람", "정호"})
        self.assertEqual(e.cast["가람"]["info"], "(Garam) 교사, 종을 지킨다.")
        for key in ("비공개", "옥상", "공통 기믹", "후반 보스"):
            self.assertIn(key, e.extra)
        await self.run_one(e.eid)
        self.assertFalse(self.news.messages)
        self.rp.free._request.assert_not_called()
        await self.en.click(self.i, e.eid, e.version, "accept")
        e = await self.run_one(e.eid)
        self.assertEqual(e.rooms[0].thread, existing.id)
        self.assertNotIn("진상", self.news.send.await_args.args[0])

    async def test_legacy_attachment_ignores_other_inputs_even_with_split_requested(
        self,
    ):
        text = (
            "[소개]안내\n[시작]2027-01-01 19:00\n[종료]2027-01-01 21:30\n"
            "[장소]정문\n[등장인물]가람|교사|0000;정호|학생|0000\n"
            "수아|마법사|https://example.com/profile.jpg\n[스토리]결말\n[포럼]<#18>"
        )
        await self.en.standard(
            self.i,
            "새 제목",
            원고=self.upload(text),
            나눠쓰기=True,
            소개="잘못된 소개",
            시작="잘못된 시간",
            포럼=NS(id=999),
            유동성="최상",
            모델="하위",
            장소수=18,
            출력토큰=8192,
            사진="도시",
            접수시간="이전",
            세계관="이전",
            기타="이전",
        )
        (e,) = await self.db.active()
        self.assertFalse(e.composing)
        self.assertEqual(
            (e.brief, e.start, e.model, e.forum, e.world, e.extra),
            ("안내", START, FREE_MODEL, 18, CFG["world"], ""),
        )
        self.assertEqual(
            (e.freedom, e.cap, e.output_tokens, e.picture, e.timers),
            ("중", 4, 0, "학교", "3-7,5-9,10-15"),
        )
        self.assertEqual(e.cast["정호"]["url"], "")
        self.assertEqual(e.cast["수아"]["url"], "https://example.com/profile.jpg")

    async def test_invalid_txt_creates_no_draft_or_question(self):
        self.i.edit_original_response.reset_mock()
        self.forum.name = "별-학교"
        for old, new in (
            ("상\n[포럼]", "중간\n[포럼]"),
            ("4096", "0"),
            ("2-5,7,9", "1,-1,6"),
            ("[장소수] 3", "[장소수] -1"),
            ("#별-학교", "<#9999>"),
            ("[사진] 눈", "[사진] ???"),
            ("[모델] 무료", "[모델] 임의"),
            ("2027-01-01 19:00", "2027-01-01 22:00"),
            ("정호: 학생", "정호|학생|http://invalid"),
            ("[소개] 모집 안내", "[소개] "),
            ("[스토리]", "[장소수] 2\n[스토리]"),
        ):
            with self.subTest(new=new), self.assertRaises(Notice):
                await self.en.file_event(
                    self.i, "실패", self.upload(self.TEMPLATE.replace(old, new))
                )
        with self.assertRaisesRegex(Notice, r"\[소개\].*\[장소\].*\[등장인물\]"):
            await self.en.file_event(self.i, "실패", self.upload("[스토리]\n조각"))
        with (
            patch.dict(self.rp.clients, {FREE_MODEL: self.rp.free}, clear=True),
            self.assertRaises(Notice),
        ):
            await self.en.file_event(
                self.i, "실패", self.upload(self.TEMPLATE.replace("무료", "하위"))
            )
        self.assertFalse(await self.db.active())
        self.i.response.send_modal.assert_not_called()
        self.i.edit_original_response.assert_not_called()
        self.rp.free._request.assert_not_called()

    async def test_forum_name_must_be_unique_eligible_and_local(self):
        self.forum.name = "별-학교"
        other = self.channel(99, discord.ForumChannel)
        other.type, other.guild, other.name = (
            discord.ChannelType.forum,
            self.g,
            self.forum.name,
        )
        self.g.forums.append(other)
        with self.assertRaisesRegex(Notice, "겹쳐요"):
            await self.en.file_event(self.i, "실패", self.upload())
        await self.en.policy(self.i, self.forum, "제외")
        with self.assertRaisesRegex(Notice, "제외"):
            await self.en.file_event(
                self.i, "실패", self.upload(self.TEMPLATE.replace("#별-학교", "18"))
            )
        self.assertFalse(await self.db.active())
        await self.en.file_event(
            self.i, "정상", self.upload(self.TEMPLATE.replace("#별-학교", "99"))
        )
        (e,) = await self.db.active()
        self.assertEqual(e.forum, 99)

    async def test_separate_recruitment_mentions_and_legacy_config(self):
        update = NS(
            id=82,
            mention="<@&82>",
            name="업데이트 알림",
            is_default=lambda: False,
            mentionable=True,
            managed=False,
            guild=self.g,
        )
        self.g.get_role = {51: self.manager, 52: self.role, 82: update}.get
        legacy, rev = await self.db.config()
        legacy.pop("standard_notify", None)
        await self.db.configure(legacy, rev)
        self.assertEqual(new_event(legacy, "스탠다드", **PLOT).notify, 52)
        await self.en.setup(self.i, 스탠다드알림=update)
        await self.en.setup(self.i, 최소일=1)
        cfg, _ = await self.db.config()
        self.assertEqual((cfg["notify"], cfg["standard_notify"]), (52, 82))
        self.assertIn("스탠다드 모집 <@&82>", self.en.describe(cfg))
        with self.assertRaises(Notice):
            await self.en.setup(self.i, 스탠다드알림=self.manager)
        e = await self.draft()
        self.assertEqual(e.notify, 82)
        await self.en.click(self.i, e.eid, e.version, "accept")
        await self.run_one(e.eid)
        self.assertNotIn("<@&52>", self.news.send.await_args.args[0])
        self.assertIn("<@&82>", self.news.send.await_args.args[0])
        self.assertEqual(
            self.news.send.await_args.kwargs["allowed_mentions"].roles, [update]
        )
        eid = await self.en.mini(cfg)
        mini = await self.run_one(eid)
        self.assertEqual(mini.notify, 52)
        await self.en.click(self.i, eid, mini.version, "accept")
        await self.run_one(eid)
        self.assertNotIn("<@&", self.forum.create_thread.await_args.kwargs["content"])
        m = self.news.messages[(await self.db.get(eid)).recruitment]
        post = dict(m.kw, content=m.content)
        self.assertIn("<@&52>", post["content"])
        self.assertNotIn("<@&82>", post["content"])
        self.assertEqual(post["allowed_mentions"].roles, [self.role])
        await self.en.setup(self.i, 미니알림=update, 스탠다드알림=self.role)
        cfg, _ = await self.db.config()
        self.assertEqual((cfg["notify"], cfg["standard_notify"]), (82, 52))
        self.assertEqual((await self.db.get(e.eid)).notify, 82)

    async def test_multi_actor_exchange_then_solo_in_one_room(self):
        e = await self.draft()
        await self.en.click(self.i, e.eid, e.version, "accept")
        await self.run_one(e.eid)
        turns = [
            dict(
                OUTPUT,
                narration="눈" * 2500,
                roles=[
                    {"name": "가람", "action": "손을 든다.", "speech": "멈춰."},
                    {
                        "name": "정호",
                        "action": "앞을 막는다.",
                        "speech": "이미 늦었어.",
                    },
                    {"name": "가람", "action": "칼을 내린다.", "speech": "그렇다면…"},
                    {"name": "다른 장소", "action": "미등록 인물", "speech": "제외"},
                ],
            ),
            dict(
                OUTPUT,
                roles=[{"name": "정호", "action": "고개를 숙인다.", "speech": ""}],
            ),
        ]
        self.rp.free._request = AsyncMock(side_effect=[result(turns[0]), result({"additions":[]}), result(turns[1])])
        self.t = START
        e = await self.run_one(e.eid)
        self.assertEqual(
            [m.kwargs["username"] for m in self.hook.send.await_args_list],
            ["가람", "정호", "가람"],
        )
        self.assertEqual(self.rp.free._request.await_count, 2)
        self.assertEqual(e.performed, ["가람", "정호"])
        r = e.rooms[0]
        self.assertIn("이미 늦었어", r.recent)
        self.assertIn("그렇다면", r.recent)
        self.chans[r.thread].comments = [
            comment(sf(START + 5), "가람의 칼을 보며 정호에게 묻는다.")
        ]
        self.t = r.deadline + 4
        self.hook.send.reset_mock()
        await self.run_one(e.eid)
        self.hook.send.assert_awaited_once()
        self.assertEqual(self.hook.send.await_args.kwargs["username"], "정호")
        self.assertEqual(self.rp.free._request.await_count, 3)
        prompt = self.rp.free._request.await_args.args[0]["input"]
        data = json.loads(prompt[1]["content"])
        self.assertEqual(data["직전_연기"], r.recent)
        self.assertEqual(set(data["지문에_언급된_주연"]), {"가람", "정호"})
        self.assertIn("같은 턴", prompt[0]["content"])
