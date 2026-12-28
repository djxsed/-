import json
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from test_event_r7 import turn
from test_event_r10 import stage

from ai import Notice
from roleplay.event_ai import Director
from roleplay.event_discord import HOOK_NAME
from roleplay.event_engine import event_dialogue, recent_dialogue
from roleplay.event_memory import intake, remember_turn
from roleplay.event_post_edit import (
    Editor,
    correct_memory,
    parse_link,
    save_post,
    target_for,
)
from roleplay.event_scene import intervention_window
from roleplay.event_style import is_attack, outcomes, signals
from test_dual import rp_for
from test_event_live import role
from test_events import START, EventCase, result

A = "검은 안개"
B = "노란 안개"
eric = "에릭 밀러"
duran = "듀란"
opening = [
    {"화자": duran, "지문": '"그 이전에, 옆을 보시오-"'},
    {
        "화자": eric,
        "지문": "화아악-!\n안개 속에서 검은 안개의 옆을 이동한 익숙한 인영.\n그의 주먹은 불길로 일렁이며, 미소 짓는다\n연화덕\n위력 6\n화아악-!!\n불길의 주먹이 검은 안개 방향을 향해 근접하여 날아간다.",
    },
]
latest = [
    {
        "화자": eric,
        "지문": "...!!!\n쿠웅-! 콰앙-! 터억!\n예상치 못한 공격에 몇 번이나 벽을 뚫고 날아가며-\n수십 번을 반복하고 나서야.\n크허업!!!\n주르륵-\n그의 입에서 피 한 웅큼이 흘러내리며, 전신의 화덕이 무력히 풀린다.\n참격의 크기가 지나치게 방대하여 몸의 절단은 피한 모양이나..",
    },
    {
        "화자": duran,
        "지문": '"에릭!!"\n검을 치켜든 채, 전방위에 화염을 발산한다.\n이내, 참격을 응축하여 휘두르려 하나-\n"크흡..!"\n[용기]의 회복력으로도 연속적인 변신 및, 데미지 반동을 억제 못하는 듯-\n결국 그조차 무릎을 꿇는다.',
    },
]
CLASH = "노란 안개가 빛의 검으로 검은 안개의 검날을 밀어내며 지하실 깊숙이 밀려왔다."
PRIOR = "왼손으로 검은 10m 검을 들어 올려 연화덕 쪽으로 크게 휘두른다."
BAD = [
    role(A, CLASH + "검은 안개는 부상과 경련을 직감했으나 왼손만으로 검을 지탱한다."),
    role(
        B,
        "빛의 검을 천장 틈새에서 꺼내 검은 안개의 검은 10m 검과 정면에서 맞부딪친다.",
        "그 집착이 네 안도의 거짓말이다.",
    ),
    role(
        A,
        "꺾인 오른팔에서 뼈소리가 나고, 불에 탄 어깨에서 연기가 피어오른다. " + PRIOR,
        "빛이 네 안도의 거짓말이라니!",
    ),
]


class ResponseTests(IsolatedAsyncioTestCase):
    def test_intent(self):
        _e, r = stage()
        self.assertEqual(signals(opening, r.leads)["공격후보_행번호"], [2])
        p = signals(latest, r.leads)
        self.assertFalse(p["공격후보_행번호"])
        self.assertEqual(
            [v["변화"] for v in intake(latest, p)],
            [["피격 여파", "힘·변신 해제"], ["공격 시도 중단", "무릎 꿇음·쓰러짐"]],
        )
        self.assertFalse(intervention_window(r, latest))
        self.assertTrue(
            is_attack("화살을 쏜다. 검을 휘두르려 하나 결국 무릎을 꿇는다.")
        )
        self.assertFalse(is_attack("주먹에 정통으로 맞아 벽을 뚫고 날아간다."))
        self.assertFalse(outcomes('"쓰러졌다. 변신이 풀렸다." 무릎을 꿇지 않는다.'))

    async def test_after(self):
        e, r = stage()
        e.auto_scene = True
        e.plot = "검은 안개와 노란 안개는 사이가 나쁜 동료다."
        r.recent = A + " " + PRIOR
        rp = rp_for()
        calls = []

        def request(p):
            calls.append(json.loads(p["input"][1]["content"]))
            if p["text"]["format"]["name"] == "event_beat":
                return result(
                    {
                        "focus": A,
                        "support": B,
                        "beat": CLASH,
                        "voice": "낮게",
                        "trigger": "충돌",
                    }
                )
            if p["text"]["format"]["name"] == "event_detail":
                return result({"additions": []})
            return result(turn(BAD))

        rp.free._request = AsyncMock(side_effect=request)
        out = await Director(rp).turn(e, r, latest, False, 600)
        p = event_dialogue(e, r, out, False)
        text = str(p["messages"])
        self.assertNotIn(B, text)
        self.assertNotIn("연화덕", text)
        self.assertNotIn("반격", text)
        self.assertNotIn("거짓말", text)
        self.assertRegex(text, "기운|불길|힘|변신")
        self.assertRegex(text, "끊|중단|멎|무릎")
        self.assertEqual(sum("재작성_필수" in x for x in calls), 1)
        self.assertIn("이번_반응", calls[-1])
        self.assertNotIn(CLASH, str(calls[-1]))

    def test_legacy_bot(self):
        e, r = stage()
        r.recent = r.public_log = A + " 왼팔을 다친다."
        r.preview = {"ready": 1}
        msg = NS(id=9876, content="### " + A + "\n왼팔을 다친다.")
        engine = NS(api=NS(mine=lambda m: True))
        target = target_for(engine, e, r, msg)
        self.assertEqual(target.original, "왼팔을 다친다.")
        correct_memory(e, r, target, "왼팔로 손을 잡는다.")
        self.assertEqual(r.recent, A + " 왼팔로 손을 잡는다.")
        self.assertFalse(r.preview)
        msg.content = "지문 접수"
        with self.assertRaises(Notice):
            target_for(engine, e, r, msg)
        with self.assertRaises(Notice):
            parse_link("https://discord.com/channels/1/2/3", 4)


class EditFlow(EventCase):
    async def test_command(self):
        e = await self.draft()
        await self.en.click(self.i, e.eid, e.version, "accept")
        await self.run_one(e.eid)
        self.t = START
        self.hook.name = HOOK_NAME
        self.hook.token = "mock"
        self.hook.user = self.bot.user

        async def emit(body, thread, username, **kw):
            m = await thread.send(body)
            m.author = NS(name=username, id=99)
            m.webhook_id = 99
            return m

        self.hook.send = AsyncMock(side_effect=emit)
        self.rp.free._request = AsyncMock(
            return_value=result(
                turn(
                    [
                        role(
                            "가람",
                            "오른팔이 부러져 검을 놓친다.",
                            "아직 끝나지 않았어.",
                        )
                    ]
                )
            )
        )
        e = await self.run_one(e.eid)
        r = e.rooms[0]
        ch = self.chans[r.thread]
        m = next(m for m in ch.messages.values() if m.webhook_id)
        self.assertEqual(r.story["posts"][-1]["rows"][-1][0], m.id)
        await self.en.edit_post(self.i, m.jump_url)
        view = self.i.edit_original_response.await_args.kwargs["view"]
        target = view.target
        self.assertEqual(Editor(target, None).box.default, m.content)

        async def edit(mid, thread, content, allowed_mentions):
            self.assertEqual(mid, m.id)
            self.assertIs(thread, ch)
            self.assertFalse(allowed_mentions.everyone)
            m.content = content

        self.hook.edit_message = AsyncMock(side_effect=edit)
        self.i.user.guild_permissions.administrator = False
        with self.assertRaises(Notice):
            await save_post(self.en, self.i, target, "무단 수정")
        self.hook.edit_message.assert_not_awaited()
        self.i.user.guild_permissions.administrator = True
        fixed = '-# 검을 검집에 넣는다.\n\n"내가 먼저 물러서지."'
        async with self.db.claim(e.eid) as (current, save):
            current.rooms[0].preview = {"ready": True}
            await save()
        await save_post(self.en, self.i, target, fixed)
        new = await self.db.get(e.eid)
        room = new.rooms[0]
        self.assertEqual(m.content, fixed)
        self.assertIn(fixed, room.recent)
        self.assertIn(fixed, room.public_log)
        self.assertFalse(room.preview)
        self.assertNotIn("부러져", str([room.story, new.battle, room.note]))
        self.assertEqual(
            (room.deadline, room.turns, room.after), (r.deadline, r.turns, r.after)
        )
        with self.assertRaises(Notice):
            await save_post(self.en, self.i, target, "다른 관리자의 편집")
        self.hook.edit_message.assert_awaited_once()
        m.webhook_id = 55
        with self.assertRaises(Notice):
            await self.en.edit_post(self.i, m.jump_url)


class SceneTests(IsolatedAsyncioTestCase):
    @staticmethod
    def guard(e, r, lines):
        from roleplay.event_continuity import Continuity
        from roleplay.event_memory import participants
        from roleplay.event_response import Response

        profile = signals(lines, r.leads)
        changes = intake(lines, profile)
        c = Continuity(e, r, lines, r.leads, participants(lines), changes)
        return Response(e, r, lines, r.leads, profile, c, changes)

    def test_kneeling_subject(self):
        from roleplay.event_continuity import snapshot

        e, r = stage()
        self.assertNotIn(
            "자세", snapshot(e, r, [(A, "무릎을 꿇은 듀란을 본다.")]).get(A, {})
        )
        self.assertIn(
            "자세", snapshot(e, r, [(A, "듀란 앞에서 스스로 무릎을 꿇는다.")])[A]
        )

    def test_relationships(self):
        e, r = stage()
        e.plot = "검은 안개와 노란 안개는 불편한 동료다. 검은 안개가 노란 안개를 공격하지 않는다."
        watch = self.guard(e, r, latest)
        self.assertTrue(watch.conflict(A, CLASH))
        self.assertTrue(watch.conflict(B, CLASH))
        self.assertFalse(watch.conflict(B, "검은 안개와 함께 적의 검을 쳐낸다."))
        self.assertFalse(watch.conflict(B, "검은 안개에게 날아오는 화살을 쳐낸다."))
        self.assertFalse(watch.conflict(B, "검은 안개를 감싸며 검을 휘두른다."))
        self.assertFalse(
            watch.conflict(A, "노란 안개에게 등을 맡기고 참가자의 화살을 쳐낸다.")
        )
        # 발언 속 의심, 동료 둘을 노리는 제삼자의 공격으로 원고에 없는 배신을 만들지 않는다.
        for text in (
            '"검은 안개가 노란 안개를 공격했어?"',
            "검은 안개와 노란 안개를 공격한다.",
        ):
            self.assertTrue(
                self.guard(e, r, [{"화자": eric, "지문": text}]).conflict(A, CLASH)
            )
        e.plot = "검은 안개와 노란 안개는 서로의 숙적이다."
        self.assertFalse(self.guard(e, r, latest).conflict(A, CLASH))
        e.plot = "평소 동료다."
        self.assertFalse(
            self.guard(
                e, r, [{"화자": "상황", "지문": "노란 안개가 검은 안개를 공격한다."}]
            ).conflict(A, CLASH)
        )

    def test_other_event(self):
        e, r = stage()
        from roleplay.event_ai import cast_of

        e.cast = cast_of("가람,해원")
        r.leads = list(e.cast)
        r.focus = "가람"
        e.plot = "가람과 해원은 평소 티격태격하는 동료다."
        watch = self.guard(
            e,
            r,
            [{"화자": "기자", "지문": '"실종된 아이가 있대요. 저 좀 도와줄래요?"'}],
        )
        self.assertTrue(watch.conflict("해원", "가람에게 칼을 겨눈다."))
        self.assertTrue(
            watch.inspect(
                turn(
                    [
                        role("가람", "해원에게 눈을 돌린다.", "아직도 화났어?"),
                        role("해원", "가람을 보며 웃는다.", "그래."),
                    ]
                )
            )
        )
        self.assertFalse(
            watch.inspect(
                turn(
                    [
                        role(
                            "가람", "아이의 사진을 기자에게서 확인한다.", "역에서 봤어."
                        ),
                        role("해원", "역 쪽으로 몸을 튼다.", "내가 안내하지."),
                    ]
                )
            )
        )

    async def test_five_turns(self):
        from dataclasses import asdict

        from roleplay.event_performance import remember_battle
        from roleplay.event_store import Event

        e, r = stage()
        e.auto_scene = False
        e.plot = "두 안개는 불편한 동료"
        e.extra = ""
        old = "왼손으로 검 끝을 겨우 10cm쯤 띄우자, 지하실 천장에서 먼지가 떨어진다."
        rows = [
            (
                [{"화자": duran, "지문": '"왜 통로를 지키는 것이오?"'}],
                [role(A, old, "나는 이곳을 지켜야만 해.")],
                "이곳을",
            ),
            (
                opening,
                [
                    role(
                        A,
                        old + "\n연화덕의 불길이 옆구리를 파고든다. " + PRIOR,
                        '"#"\n"옆이라고…!"',
                    )
                ],
                "옆구리",
            ),
            (latest, BAD, "기운"),
            (
                [{"화자": duran, "지문": '"에릭을 데리러 갈 거요. 길을 비켜주겠소?"'}],
                [
                    role(
                        A,
                        "에릭과 듀란 사이에서 비켜서 통로를 내준다.",
                        "그를 데려가. 길은 열어 두지.",
                    )
                ],
                "데려가",
            ),
            (
                [{"화자": eric, "지문": "바닥을 짚고 듀란 쪽으로 손을 뻗는다."}],
                [
                    role(
                        A,
                        "에릭이 손을 뻗은 쪽으로 돌조각을 걷어낸다.",
                        "네 손으로 잡아. 내가 비켜줄 테니.",
                    )
                ],
                "돌조각",
            ),
        ]
        for i, (lines, parts, want) in enumerate(rows):
            rp = rp_for()
            rp.free._request = AsyncMock(return_value=result(turn(parts, clue="")))
            out = await Director(rp).turn(e, r, lines, False, 600)
            p = event_dialogue(e, r, out, False)
            text = str(p["messages"])
            self.assertIn(want, text)
            self.assertNotIn('"#"', text)
            if i:
                self.assertNotIn("10cm", text)
            if i > 1:
                self.assertNotIn("연화덕", text)
                self.assertNotIn(B, text)
            self.assertLessEqual(rp.free._request.await_count, 2)
            p["posted"] = {str(j): 100 * i + j + 1 for j in range(len(p["messages"]))}
            remember_turn(e, r, p)
            remember_battle(e, p["messages"])
            r.recent = recent_dialogue(p["messages"])
            r.note = p["note"]
            r.public_log += "\n" + r.recent
            r.turns += 1
            e = Event.load(json.dumps(asdict(e)))
            r = e.rooms[0]

    def test_past_edit_preserves_more_recent_actions(self):
        e, r = stage()
        from roleplay.event_performance import remember_battle

        first = "검을 돌바닥에 박는다. 오른팔이 꺾인다."
        second = "검을 뽑아낸다. 통로가 열렸다."
        for index, text in enumerate((first, second)):
            pending = {"messages": [[A, text]], "posted": {"0": 100 + index}}
            remember_turn(e, r, pending)
            remember_battle(e, pending["messages"])
            r.recent = recent_dialogue(pending["messages"])
            r.public_log += "\n" + r.recent
            r.turns += 1
        r.hook = 5
        target = target_for(
            None, e, r, NS(id=100, author=NS(name=A), webhook_id=5, content=first)
        )
        correct_memory(e, r, target, "검을 돌바닥에 박는다. 왼팔이 꺾인다.")
        self.assertNotIn("오른팔", str([r.story, r.public_log, e.battle]))
        self.assertIn("왼팔", str(r.story["physical"]))
        self.assertNotIn("무기", r.story["physical"][A])
        self.assertIn(second, r.recent)

    async def test_bot_edit_rollback(self):
        from contextlib import asynccontextmanager
        from copy import deepcopy

        e, r = stage()
        r.thread = 123
        r.recent = r.public_log = A + " 첫 원문"
        msg = NS(
            id=87, content="### " + A + "\n첫 원문", webhook_id=None, edit=AsyncMock()
        )

        async def apply(content, allowed_mentions):
            msg.content = content

        msg.edit.side_effect = apply
        ch = NS(
            id=r.thread,
            parent_id=r.forum or e.forum,
            guild=NS(id=5),
            fetch_message=AsyncMock(return_value=msg),
        )
        engine = NS(
            guard=AsyncMock(),
            api=NS(
                thread=AsyncMock(return_value=ch), guild=ch.guild, mine=lambda _: True
            ),
        )

        @asynccontextmanager
        async def claim(eid):
            yield deepcopy(e), AsyncMock(side_effect=RuntimeError("db"))

        engine.edit_claim = claim
        target = target_for(engine, e, r, msg)
        with self.assertRaisesRegex(Notice, "되돌렸"):
            await save_post(engine, None, target, "새 원문")
        self.assertEqual(msg.edit.await_count, 2)
        self.assertEqual(msg.content, "### " + A + "\n첫 원문")
