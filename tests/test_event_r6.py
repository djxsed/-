"""실제 Discord·OpenRouter를 호출하지 않는 무료 지문 회귀 검사."""

import json
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

import test_event_live as live
from roleplay.event_ai import Director, cast_of
from roleplay.event_engine import event_dialogue
from roleplay.event_performance import remember_battle
from roleplay.event_style import signals
from roleplay.providers import chat_request
from test_dual import chat, rp_for
from test_event_live import role, scene
from test_events import OUTPUT, START, EventCase, comment, result, sf

WALL = """듀란의 연이은 참격이 검은 안개를 향해 파고든다. 검은색 10m 검이 이를 막아내지만, 팔의 경련이 심해져 검끝이 돌바닥을 긁으며 통로 방어선이 위태롭게 흔들린다. 노란 안개가 유물을 품에 안고 한 걸음 물러나며 빛의 검을 통로와 비스듬히 교차시킨다. 전등 불빛이 흔들려 그림자가 길게 드리워지고, 계단 잔해가 진입로를 더욱 좁힌다.
검은 안개의 떨리는 팔이 몸을 감싸 안으며 검의 궤도를 낮추려 애쓴다. 진압봉들이 다가오는 각도를 끊으려 검을 바닥 쪽으로 틀지만, 무리한 저항에 팔의 경련은 더욱 심해진다.
검은 안개의 검은 진압봉이 다가오는 쪽을 비스듬히 막아선다. 선두의 봉이 검날에 부딪혀 옆으로 밀린다.
지하실 입구로 진입하던 경찰들의 기세가 한풀 꺾이는가 싶더니, 듀란의 반격에 또다시 밀려났다.
검은 안개는 검기를 거두지 않은 채, 노란 안개와 유물이 있는 쪽을 흘끔 보고는 입을 다물었다."""
LINES = [
    {"화자": "듀란", "지문": "이내 검은 안개를 향해 계속해서 연이은 참격을 시도한다."}
]


def duel():
    e, r = scene()
    e.cast = cast_of("검은 안개,노란 안개")
    r.leads = list(e.cast)
    e.plot, e.extra, e.auto_scene = "짧은 전투", "", False
    e.style_mode = "기본"
    return e, r


class ActorTurn(IsolatedAsyncioTestCase):
    async def test_only_stage_twice(self):
        e, r = duel()
        # R9부터 준비되지 않은 수치는 생략한다. 이 검증에서는 방어 수치를 명시한다.
        e.cast["검은 안개"]["info"] = "힘 7\n방어: 위력 7"
        rp = rp_for()
        self.assertEqual(signals(LINES, r.leads)["공격후보_행번호"], [1])
        rp.free._post = AsyncMock(return_value=(200, chat({"narration": WALL}), {}))
        out = await Director(rp).turn(e, r, LINES, False, 500)
        self.assertEqual(rp.free._post.await_count, 2)
        m = event_dialogue(e, r, out, False)["messages"]
        self.assertEqual({n for n, _ in m}, {"검은 안개"})
        body = "\n".join(text for _, text in m)
        for token in ("경련", '"', "## ", "-# ", chr(96), "위력"):
            self.assertIn(token, body)
        self.assertNotIn("입을 다물었다", body)
        self.assertNotIn("〔", body)
        self.assertLess(len(body), len(WALL))
        self.assertIn("옆구리가 빈다", body)
        remember_battle(e, m)
        self.assertIn("경련", str(e.battle["검은 안개"]["상태변화"]))

    async def test_rewrite_and_wire_contract(self):
        e, r = duel()
        rp = rp_for()
        first = dict(OUTPUT, roles=[], extras=[], narration=WALL)
        second = dict(
            first,
            roles=[role("검은 안개", "팔을 바꿔 쥔다.", '## "한 번 더!!"')],
            narration="",
            combat={
                "actor": "검은 안개",
                "state": "반격",
                "impact": "검날로 받아낸다.",
                "counter": "손잡이를 휘둘러 반격한다.",
            },
        )
        rp.free._request = AsyncMock(side_effect=[result(first), result(second)])
        out = await Director(rp).turn(e, r, LINES, False, 500)
        req = rp.free._request.await_args_list[0].args[0]
        for compact in (False, True):
            text = chat_request(dict(req, _compact_turn=compact))["messages"][0][
                "content"
            ]
            schema = json.loads(
                text[text.rindex('{"type":"object","properties":{"roles":') :]
            )
            self.assertEqual(schema["properties"]["roles"]["minItems"], 1)
            self.assertNotIn("narration", schema["properties"])
        self.assertEqual(rp.free._request.await_count, 2)
        m = event_dialogue(e, r, out, False)["messages"]
        self.assertEqual({n for n, _ in m}, {"검은 안개"})
        body = "\n".join(text for _, text in m)
        self.assertEqual(body.count("한 번 더!!"), 1)
        self.assertIn("반격한다", body)
        self.assertNotIn("전등 불빛", body)

    async def test_aliases_and_markup(self):
        e, r = duel()
        rp = rp_for()
        rp.free._post = AsyncMock(
            return_value=(
                200,
                chat(
                    {
                        "roles": {
                            "검은 안개": {
                                "dialogue": [
                                    '## "흐아아앗-!!"',
                                    '### **"다들 덤벼라!"**',
                                ],
                                "act": "〔순서:대행대행〕그가 발을 박찬다.\n돌바닥이 갈라진다.",
                                "sfx": "콰아앙!",
                            }
                        }
                    }
                ),
                {},
            )
        )
        out = await Director(rp).turn(e, r, [], False, 300)
        m = event_dialogue(e, r, out, False)["messages"]
        self.assertEqual(rp.free._post.await_count, 1)
        self.assertEqual([n for n, _ in m], ["검은 안개"])
        text = m[0][1].replace("\u3000", "")
        self.assertTrue(text.startswith('## "흐아아앗-!!"'))
        self.assertIn('### **"다들 덤벼라!"**', text)
        self.assertEqual(text.count(chr(96) + "콰아앙!" + chr(96)), 1)
        self.assertIn("-# 돌바닥이 갈라진다.", text)
        self.assertNotIn("〔", text)
        self.assertNotIn('-# "', text)

    def test_silence_future_and_direct(self):
        e, r = duel()
        e.cast["검은 안개"]["info"] = "발화 불가"
        e.cast["노란 안개"]["info"] = "5화부터 등장"
        out = dict(OUTPUT, roles=[], extras=[], narration=WALL)
        msg = event_dialogue(e, r, out, False)["messages"]
        self.assertEqual([n for n, _ in msg], ["검은 안개"])
        self.assertNotIn('"', msg[0][1])
        self.assertNotIn("노란 안개", msg[0][1])
        e.style_mode, e.writing = "직접", "# 안녕? 난 보스야"
        out.update(narration="", roles=[role("검은 안개", speech="안녕? 난 보스야")])
        self.assertEqual(
            event_dialogue(e, r, out, False)["messages"],
            [["검은 안개", "# 안녕? 난 보스야"]],
        )
        r.leads = ["노란 안개"]
        self.assertFalse(event_dialogue(e, r, out, False)["messages"])

    def test_quoted_action_and_scene(self):
        e, r = duel()
        out = dict(
            OUTPUT,
            narration="전구가 꺼진다.",
            roles=[role("검은 안개", '-# 　"그 손 떼!"\n검날을 걷어 올린다.')],
            extras=[],
        )
        msg = event_dialogue(e, r, out, False)["messages"]
        self.assertEqual([n for n, _ in msg], ["검은 안개"])
        self.assertIn("-# 　전구가 꺼진다.", msg[0][1])
        self.assertEqual(msg[0][1].count('"그 손 떼!"'), 1)
        self.assertNotIn('-# 　"', msg[0][1])

    def test_effect_does_not_replace_a_voice(self):
        e, r = duel()
        e.cast["검은 안개"]["info"] = '피격 시 대사: ## "이 팔, 아직 쓸 수 있어!"'
        out = dict(
            OUTPUT,
            narration="",
            roles=[role("검은 안개", "팔이 저려 검을 놓친다.", "〔효과음: 카앙—!〕")],
            extras=[],
            combat_actor="검은 안개",
        )
        body = event_dialogue(e, r, out, False)["messages"][0][1]
        self.assertEqual(body.count("카앙—!"), 1)
        self.assertIn("이 팔, 아직 쓸 수 있어!", body)

    def test_short_change_has_sound_and_voice(self):
        e, r = duel()
        out = dict(
            OUTPUT,
            narration="",
            roles=[role("검은 안개", "빛이 몸을 감싸며 변신한다.")],
            extras=[],
        )
        body = event_dialogue(e, r, out, False)["messages"][0][1]
        self.assertIn("치지직", body)
        self.assertIn('"', body)
        self.assertNotIn('-# 　"', body)

    async def test_timeout_keeps_first_safe_result(self):
        e, r = duel()
        rp = rp_for()
        old = dict(OUTPUT, roles=[], extras=[], narration=WALL)
        rp.free._request = AsyncMock(side_effect=[result(old), TimeoutError()])
        out = await Director(rp).turn(e, r, LINES, False, 500)
        m = event_dialogue(e, r, out, False)["messages"]
        self.assertEqual(rp.free._request.await_count, 2)
        self.assertEqual({n for n, _ in m}, {"검은 안개"})
        self.assertIn("검끝", m[0][1])
        self.assertNotIn("입을 다물었다", event_dialogue(e, r, out, False)["note"])

    def test_attack_intent(self):
        self.assertEqual(
            signals(
                [
                    {"지문": row}
                    for row in (
                        '"참격을 시도한다."',
                        "참격을 시도하지 않는다.",
                        "연격을 준비한다.",
                        "검격을 쏟아낸다.",
                    )
                ]
            )["공격후보_행번호"],
            [4],
        )


class StageDelivery(EventCase):
    async def test_legacy_stage_reaches_webhook_once(self):
        e = await live.LiveFlow.one_room(self)
        r = e.rooms[0]
        self.ch.comments = [comment(sf(START + 5), "가람을 향해 참격을 시도한다.")]
        before = set(self.ch.messages)
        self.rp.free._request = AsyncMock(
            return_value=result(
                dict(
                    OUTPUT,
                    narration="검날이 맞부딪치며 불꽃이 튄다.",
                    roles=[],
                    extras=[],
                )
            )
        )
        self.t = r.deadline - 30
        await self.run_one(e.eid)
        self.hook.send.assert_not_called()
        self.t = r.deadline
        await self.run_one(e.eid)
        self.hook.send.assert_awaited_once()
        call = self.hook.send.await_args
        self.assertEqual(call.kwargs["username"], "가람")
        self.assertIn("검날이", call.args[0])
        self.assertIn("카앙", call.args[0])
        self.assertIn('"', call.args[0])
        self.assertEqual(self.rp.free._request.await_count, 2)
        for mid in set(self.ch.messages) - before:
            self.assertNotIn("검날이", self.ch.messages[mid].content)
