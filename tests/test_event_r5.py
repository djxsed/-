"""RP-R5. 실제 Discord, 모델, 운영 DB에 연결하지 않는 회귀 검사."""

import asyncio
import json
from copy import deepcopy
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

import test_event_live as live
from roleplay.event_ai import Director
from roleplay.event_engine import event_dialogue, restart
from roleplay.event_performance import (
    battle_context,
    battle_page,
    recent_location,
    remember_battle,
    tactics,
)
from roleplay.event_scene import performance_profiles
from roleplay.event_store import Room
from roleplay.event_style import format_parts, quality_issue, signals
from roleplay.events import actions, refresh_drafts
from test_dual import rp_for
from test_event_live import role, scene
from test_events import OUTPUT, START, EventCase, comment, result, sf

VOICE = """말투: 평소엔 존대하지 않는다.
상처를 입으면 웃음이 터지며 말을 길게 늘인다.
대사 예시: “좀 더, 더어! 나를 즐기게 해다오!!”
힘 5, 속도 6, 체력 4
기술: 얼음 폭풍 · 위력 6
기술: 화염 폭풍 · 위력 5"""


class Acting(IsolatedAsyncioTestCase):
    def test_pending_is_not_same_as_sent(self):
        e, r = scene()
        r.preview = {"result": {"messages": [["가람", "옛말"]]}}
        r.cue = {"beat": "옛말"}
        r.pending = {"messages": [["가람", "이전"]], "index": 0}
        for i, changed in enumerate(
            ({"sending": 8}, {"index": 1}, {"receipts": {"msg": 1}})
        ):
            e.rooms.append(Room(101 + i, str(i), [], pending={**r.pending, **changed}))
        before = deepcopy(e.rooms[1:])
        refresh_drafts(e)
        self.assertFalse(r.pending or r.preview or r.cue)
        self.assertEqual(before, e.rooms[1:])

    def test_voice_and_conditions_not_reduced_to_tags(self):
        e, _ = scene()
        e.cast["가람"]["info"] = VOICE + "\n비공개 목표: abcddd\n정호를 배신한다."
        profile = performance_profiles(e.cast, ["가람"])["가람"]
        self.assertIn("상처를 입으면 웃음이 터지며 말을 길게 늘인다.", profile)
        self.assertIn("좀 더, 더어!", profile)
        self.assertIn("존대하지 않는다", profile)
        self.assertNotIn("abcddd", profile)
        self.assertNotIn("정호", profile)

    async def test_writer_reads_current_profile_and_unresolved_damage(self):
        rp = rp_for()
        e, r = scene()
        e.cast["가람"]["info"] = VOICE + "\n비공개 목표: abcddd"
        r.recent = '가람　"허허, 정하거라."\n-# 문을 열었다.'
        remember_battle(e, [["가람", "팔에 남은 상처에서 피가 흐른다."]])
        plan = {
            "focus": "가람",
            "support": "",
            "beat": "가람이 합류한다.",
            "trigger": "",
            "voice": "옛 말투",
        }
        out = dict(
            OUTPUT, roles=[role("가람", "문고리를 뽑는다.", "도망쳐!")], extras=[]
        )
        rp.free._request = AsyncMock(side_effect=[result(plan), result(out)])
        await Director(rp).turn(e, r, [{"화자": "A", "지문": "도움!!"}], False, 300)
        data = json.loads(
            rp.free._request.await_args_list[1].args[0]["input"][1]["content"]
        )
        self.assertIn("즐기게 해다오", data["최신_연기원문"]["가람"])
        self.assertIn("상처", str(data["전투_이력"]))
        for forbidden in ("abcddd", "정하거라", "옛 말투"):
            self.assertNotIn(forbidden, str(data))

    def test_direct_headings_and_leaked_order(self):
        e, r = scene()
        e.style_mode, e.writing = "직접", "# 안녕? 난 보스야"
        self.assertEqual(format_parts(e, "", "안녕? 난 보스야"), ["# 안녕? 난 보스야"])
        e.writing = "대사: ## 대사\n행동: -# 움직임"
        self.assertEqual(
            format_parts(e, "일어난다.", "간다."), ["## 간다.\n\n-# 일어난다."]
        )
        e.style_mode = "기본"
        out = dict(
            OUTPUT,
            narration="〔순서:행〕풍경",
            extras=[],
            roles=[
                role(
                    "가람",
                    "앞으로 나간다.\n〔순서:대행〕손톱이 뿔을 긁는다.\n“배짱 하나는 좋구나.”",
                    '-# "배짱 하나는 좋구나."\n〔순서:대행〕',
                )
            ],
        )
        body = "\n".join(m[1] for m in event_dialogue(e, r, out, False)["messages"])
        self.assertNotIn("순서", body)
        self.assertEqual(body.count("배짱 하나는"), 1)
        self.assertNotIn('-# 　"', body)
        self.assertIn("카가각", body)
        self.assertIn("-# 　손톱", body)

    def test_attacks_taunts_and_response(self):
        rows = [
            {"지문": v}
            for v in (
                '"검을 휘두른다!"',
                "주먹을 날릴 준비를 한다.",
                "손톱으로 찌르려고 한다.",
                "고간 킥!!!!",
                "체인소처럼 절단시켜버리는 기술.",
                "침입 목적은 무엇이오?",
            )
        ]
        p = signals(rows)
        self.assertEqual(p["공격후보_행번호"], [3, 4, 5])
        self.assertIn(6, p["답할_행번호"])
        self.assertIn(
            "반문",
            quality_issue(
                dict(
                    OUTPUT,
                    roles=[
                        role("가람", speech="네가 끼어든 이유부터 말할 수 있겠느냐?")
                    ],
                ),
                "",
                signals(rows[-1:]),
            ),
        )

    def test_other_player_target_and_tactics(self):
        rows = [
            {"화자": "배역aaaaaaaaaa(선냐)", "지문": "이선에게 어퍼컷!"},
            {"화자": "배역bbbbbbbbbb(이선)", "지문": "휴전하자."},
        ]
        self.assertEqual(signals(rows, ["가람"])["공격후보_행번호"], [])
        self.assertEqual(signals(rows, ["가람"])["참가자간_행동"], [1])
        self.assertFalse(tactics({"가람": VOICE}, {}, 1))
        self.assertEqual(tactics({"가람": VOICE}, {}, 2)["가람"][0], "얼음 폭풍")
        state = {"가람": {"최근기술": ["얼음 폭풍을 발동했다."]}}
        self.assertEqual(tactics({"가람": VOICE}, state, 1)["가람"][0], "화염 폭풍")

    def test_location_and_answer(self):
        e, r = scene()
        r.public_log = "운동장에서 걸어간다.\n가람 -# 국밥집 앞에 닿자 문을 열었다.\n-# 국밥을 시킨다."
        self.assertIn("국밥집", recent_location(r))
        out = dict(
            OUTPUT,
            answer_due=True,
            extras=[],
            roles=[
                role("가람", "", "같이 먹으러 가자는 말이지? 좋아, 오늘은 내가 살게.")
            ],
        )
        posts = str(event_dialogue(e, r, out, False)["messages"])
        self.assertNotIn("말이지?", posts)
        self.assertIn("내가 살게", posts)

    def test_damage_and_power(self):
        e, r = scene()
        e.cast["가람"]["info"] = VOICE
        self.assertIn(
            "위력 6 · 힘 5", battle_page("얼음 폭풍을 발동한다.", VOICE, "반격")
        )
        self.assertNotIn(
            "위력 6",
            battle_page("위력 6의 일격을 버틴다.", VOICE, "방어").split(chr(96))[1],
        )
        out = dict(
            OUTPUT,
            narration="",
            extras=[],
            roles=[
                role(
                    "가람",
                    "가람의 무릎이 꺾이고 상체가 접혔다.\n무릎이 꺾이고 상체가 접힌다.",
                ),
                role("가람", "얼음 폭풍을 발동한다."),
            ],
        )
        msg = event_dialogue(e, r, out, False)["messages"]
        self.assertFalse(e.battle)
        self.assertEqual(str(msg).count("무릎이"), 1)
        remember_battle(e, msg)
        remember_battle(e, [["가람", "뿔에 금이 갔다."], ["정호", "칼이 부러졌다."]])
        restart(e)
        mem = str(battle_context(e, r, ["가람"]))
        self.assertIn("무릎", mem)
        self.assertIn("뿔", mem)
        self.assertNotIn("칼이", mem)


class Changes(EventCase):
    async def test_edit_supersedes_unfinished_generation(self):
        e = await live.LiveFlow.one_room(self)
        r = e.rooms[0]
        self.ch.comments = [comment(sf(START + 2), "식사하러 갈래?")]
        self.t = r.deadline - 30
        began = asyncio.Event()
        calls = []

        async def slow(snapshot, *args):
            calls.append(snapshot.cast["가람"]["info"])
            if len(calls) == 1:
                began.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    pass  # 취소 직후에도 구버전 응답이 도착하는 경우
            return dict(
                OUTPUT, narration="", extras=[], roles=[role("가람", speech=calls[-1])]
            )

        self.en.ai.turn = slow
        generating = asyncio.create_task(self.en.run(e.eid))
        try:
            await asyncio.wait_for(began.wait(), 3)
            await asyncio.wait_for(
                self.en.profile(
                    self.i, e.eid, "가람", 설정="말투: 새 말투\n예시: 새 대사"
                ),
                3,
            )
            await asyncio.wait_for(generating, 3)
        finally:
            generating.cancel()
            await asyncio.gather(generating, return_exceptions=True)
        changed = await self.db.get(e.eid)
        self.assertFalse(changed.rooms[0].preview)
        self.assertEqual(changed.rooms[0].deadline, r.deadline)
        self.assertEqual(changed.rooms[0].after, r.after)
        self.assertEqual(changed.state, "live")
        refreshed = await self.run_one(e.eid)
        self.assertIn("새 대사", str(refreshed.rooms[0].preview))
        self.assertIn("\n", calls[-1])
        self.hook.send.assert_not_called()
        self.t = r.deadline
        await self.run_one(e.eid)
        self.assertEqual(len(calls), 2)
        self.assertIn("새 대사", str(self.hook.send.await_args_list))
        self.assertNotIn("선생", str(self.hook.send.await_args_list))

    async def test_find_finished_episode_and_schedule(self):
        e = await self.begin()
        self.t = e.end + 1
        e = await self.run_one(e.eid)
        self.assertEqual(e.state, "waiting")
        await self.en.find(self.i, 검색어=f"#{e.eid}")
        view = self.i.edit_original_response.await_args.kwargs["view"]
        self.assertIn("2화 일정 수정", view.children[0].item.label)
        self.assertTrue(await self.db.search_runs("가 람", "waiting", 0))
        self.assertTrue(await self.db.choices("정문", False))
        self.assertIn("next", dict(actions(e)))
        await self.en.click(self.i, e.eid, 0, "dates")
        self.i.response.send_modal.assert_awaited()
        await self.en.revise(
            self.i, e.eid, 시작="2027-01-05 19:00", 종료="2027-01-05 20:00"
        )
        edited = await self.db.get(e.eid)
        await self.en.click(self.i, e.eid, edited.version, "next")
        self.assertEqual((await self.db.get(e.eid)).episode, 2)
