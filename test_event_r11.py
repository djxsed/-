"""회차 연결, 화자 혼동, 명시적으로 변하는 전투 상태. 네트워크는 모의 처리한다."""

import json
from dataclasses import asdict
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from test_event_r7 import turn
from test_event_r8 import payload, setup

from roleplay.event_ai import Director
from roleplay.event_continuity import Continuity, snapshot
from roleplay.event_engine import event_dialogue, recent_dialogue, restart
from roleplay.event_memory import intake, participants, remember_turn
from roleplay.event_performance import remember_battle
from roleplay.event_store import Event
from roleplay.event_style import is_attack, signals
from test_dual import rp_for
from test_event_live import role
from test_events import result

name = "검은 안개"
last = """-# 박힌 검자루를 움켜쥔 손에 힘이 풀리지만, 그는 끝내 손을 떼지 않는다.
-# 검끝은 돌바닥에 박힌 채 통로를 가로막지 못한다.
"하하…! 무가 나를 버린 게 아니야. 내가 끝까지 붙들고 있었을 뿐이지!"
"너희가 서로를 붙들어 살아남는다면, 그 손이 놓이는 순간을 보겠다. 그때까지 이 검은 칼날은 여기서 너희를 기다릴 거다."
-# 열린 길 너머 노란빛은 흔들림 없이 남고, 검은 안개는 그 자리에서 노란빛을 노려본다."""
row = {
    "화자": "배역0a1b2c3d4e(듀란)",
    "지문": "후우웅-!\n다시금 그를 향해 참격이 날아가며, 안개가 걷힌다.\n어째선지 듀란 단 한 명만 보이며- 연쇄적인 보라색 불의 참격이 연이어 시야를 차단한다.\n타다닥-!\n이내 저 너머에서 익숙한 달려가는 듯한 소음이 들려온다.",
}
op = role(
    name,
    "불에 탄 오른팔이 뼈소리 내며 꺾인다.\n검은 10m 검날이 돌바닥을 긁으며 다시 툭, 떨어진다.\n그는 이를 악물고, 떨리는 왼손을 검 끝에 얹어 간신히 들어 올린다.\n검 끝이 바닥에서 겨우 10cm쯤 뜨자, 지하실 천장에서 먼지가 툭툭 떨어진다.\n입술을 깨물고 피를 삼키며, 비틀거리는 무릎에 힘을 준다.\n어깨의 연기가 코를 찌르지만, 그는 눈을 감지 않는다.",
    '"통로를 피로 물들이지 마?"\n"그게 네 정의냐, 아니면 네 안도의 거짓말이냐?"',
)
act = role(
    name,
    "꺾인 오른팔에서 뼈소리가 나고, 불에 탄 어깨에서 연기가 피어오른다.\n왼손으로 검은 10m 검자루를 움켜쥐고, 비틀거리는 무릎을 간신히 펴며 일어선다.\n보라색 불길의 참격을 검날로 쳐내며, 통로를 끝까지 막겠다고 다짐한다.",
    '"후우웅-!"\n"그 빛, 네 안도의 거짓말이냐?"\n"통로를 피로 물들이지 마? 네가 정의라고 믿는 이 거짓말을, 나는 단 한 번도 믿어 본 적 없다."',
)


def publish(e, r, p):
    remember_turn(e, r, p)
    remember_battle(e, p["messages"])
    r.recent = recent_dialogue(p["messages"])
    r.after = 1
    r.turns += 1


def resumed():
    e, r = setup()
    e.battle[name] = {"상태변화": ["불에 탄 오른팔이 뼈소리 내며 꺾인다."]}
    r.recent = recent_dialogue([[name, last]])
    r.public_log = r.recent
    publish(e, r, {"messages": [[name, last]]})
    restart(e)
    return e, r


class ContinuityTest(IsolatedAsyncioTestCase):
    def test_attack_attempts_speech_and_noise(self):
        self.assertEqual(signals([row])["공격후보_행번호"], [1])
        for text in (
            '"참격이 날아가며 사라졌지.\n내가 그걸 어떻게 막았는지 알아?"',
            "참격이 날아오던 때를 기억한다.",
            "참격이 날아오면 피할 생각이다.",
            "참격이 날아오지 않는다.",
            "검을 휘두를 준비를 한다.",
        ):
            self.assertFalse(is_attack(text), text)
        idx = intake([row], signals([row]))
        self.assertTrue(
            {"시야 제한", "한 명만 관찰", "소리 단서", "새 공격 후보"}.issubset(
                idx[0]["변화"]
            )
        )
        self.assertEqual(idx[0]["화자"], "듀란")
        self.assertEqual(
            participants(
                [
                    {"화자": "참여자0000000002"},
                    {"화자": "참여자0000000001"},
                    {"화자": "참여자0000000002"},
                ]
            ),
            ["참가자1", "참가자2", "참가자1"],
        )

    def test_state_release_must_be_observed(self):
        e, r = resumed()
        r.story.pop("physical")
        for line in (
            '"내 검을 뽑아냈다."',
            "검을 뽑아내지 못했다.",
            "칼을 뽑아내려다 멈춘다.",
            "검을 뽑으려 한다.",
            "노란 안개의 칼이 빠졌다.",
        ):
            self.assertIn("무기", snapshot(e, r, [[name, line]])[name], line)
        state = snapshot(
            e,
            r,
            [[name, "박힌 검을 뽑아낸 뒤 휘두른다. 오른팔의 화상이 완전히 나았다."]],
        )
        self.assertNotIn("무기", state[name])
        self.assertNotIn("오른팔", state[name])
        self.assertNotIn("physical", r.story)

    async def test_free_five_turns(self):
        e, r = resumed()
        turns = [
            ([], op, "자루에 주던 힘"),
            ([row], act, "참격의 궤도"),
            (
                [
                    {"화자": "듀란", "지문": '"나는 유물을 가져가지 않았소."'},
                    {"화자": "에릭", "지문": '"제가 책임질게요, 선생님."'},
                ],
                role(
                    name,
                    "검자루를 손끝으로 두드린다.",
                    '"나는 유물을 가져가지 않았소."\n"그럼 난 여기서 네 결정을 기다리지."',
                ),
                "네 결정을 기다리지",
            ),
            (
                [{"화자": "듀란", "지문": "바닥의 틈을 더 넓힌다."}],
                role(
                    name,
                    "검날 옆 돌조각을 밀어내고 박힌 검을 뽑아낸다.",
                    "이제 내 손이 자유로워졌군.",
                ),
                "뽑아낸다",
            ),
            (
                [{"화자": "에릭", "지문": "어느 쪽으로 갈 거야?"}],
                role(
                    name,
                    "왼손으로 검을 들어 올리고 출구를 가리킨다.",
                    "난 저쪽으로 가겠어. 네가 지키려는 건 저 문 너머니까.",
                ),
                "들어 올리고",
            ),
        ]
        for i, (lines, answer, expected) in enumerate(turns):
            rp = rp_for()
            rp.free._request = AsyncMock(return_value=result(turn([answer], clue="")))
            initial = json.dumps(r.story, sort_keys=True)
            out = await Director(rp).turn(e, r, lines, False, 600)
            request = payload(rp, 0)
            self.assertEqual(json.dumps(r.story, sort_keys=True), initial)
            self.assertLessEqual(rp.free._request.await_count, 2)
            if i == 0:
                self.assertFalse(request["첫_장면"])
                self.assertIn("회차 연결", request["장면_호흡"])
                self.assertIn(name, request["공개된_배역"])
                self.assertNotIn("뼈소리", str(request.get("전투_이력")))
                self.assertEqual(request["확정_제약"][name]["경로"], "통과 가능")
            if i == 1:
                self.assertEqual(
                    request["화자_구분"]["접수_순서"][0]["효과음_줄"], [1, 4]
                )
            if i < 2:
                self.assertIn("재작성_필수", payload(rp, 1))
            if i == 2:
                self.assertEqual(
                    [v["참가자"] for v in request["화자_구분"]["접수_순서"]],
                    ["듀란", "에릭"],
                )
            self.assertEqual("무기" in request["확정_제약"][name], i < 4)
            p = event_dialogue(e, r, out, False)
            msg = "\n".join(body for n, body in p["messages"] if n)
            self.assertIn(expected, msg)
            for wrong in [
                "후우웅",
                "타다닥",
                "안도의 거짓말",
                "통로를 피로",
                "뼈소리",
                "10cm",
                "가져가지 않았소",
            ]:
                self.assertNotIn(wrong, msg)
            if i == 1:
                self.assertNotIn("쳐내며", msg)
                self.assertIn("소리", msg)
            publish(e, r, p)
            e = Event.load(json.dumps(asdict(e)))
            r = e.rooms[0]
            self.assertNotIn("배역0a1", str(r.story))

    async def test_already_posted_legacy_confused_turn(self):
        e, r = resumed()
        publish(e, r, {"messages": [[name, op["speech"] + "\n" + op["action"]]]})
        r.story.pop("physical")
        r.story["timeline"][-1]["결과"].append(
            name + " · 발언 요지 통로를 피로 물들이지 마?"
        )
        rp = rp_for()
        e.model = "gpt-6-luna"
        e.model_locked = True
        rp.account_free = AsyncMock()
        client = AsyncMock(return_value=result(turn([act])))
        rp.clients[e.model] = NS(_request=client)
        out = await Director(rp).turn(e, r, [row], False, 600)
        client.assert_awaited_once()
        msg = str(event_dialogue(e, r, out, False)["messages"])
        self.assertNotRegex(msg, r"후우웅|뼈소리|안도의 거짓말|통로를 피로|쳐내며")
        self.assertIn("소리", msg)
        request = json.loads(client.await_args.args[0]["input"][1]["content"])
        self.assertNotIn("물들이지 마", str(request))
        self.assertIn("무기", request["확정_제약"][name])

    async def test_directed_revision(self):
        e, r = resumed()
        e.auto_scene = True
        rp = rp_for()
        cue = {
            "focus": name,
            "support": "",
            "beat": "검은 안개가 박힌 검을 엄폐물로 삼는다.",
            "voice": "반말",
            "trigger": "",
        }
        good = turn(
            [
                role(
                    name,
                    "고정된 칼날에 등을 대고, 돌 틈으로 통로를 살핀다.",
                    "이제 칼이 아니라 방패로 써야겠네.",
                )
            ]
        )
        rp.free._request = AsyncMock(
            side_effect=[result(cue), result(turn([op])), result(good)]
        )
        out = await Director(rp).turn(e, r, [], False, 600)
        self.assertEqual(rp.free._request.await_count, 3)
        for i in range(3):
            request = payload(rp, i)
            self.assertIn("무기", request["확정_제약"][name])
            self.assertIn("새 참가자 발화·공격 없음", request["화자_구분"]["지금"])
        msg = str(event_dialogue(e, r, out, False)["messages"])
        self.assertIn("방패로", msg)
        self.assertNotIn("물들이지", msg)

    def test_combat_fields_and_mixed_reply(self):
        e, r = resumed()
        lines = [row, {"화자": "에릭", "지문": '"내가 책임지겠어."'}]
        guard = Continuity(
            e, r, lines, r.leads, participants(lines), intake(lines, signals(lines))
        )
        draft = turn(
            [
                role(
                    name,
                    "감각을 발소리에 집중한다.",
                    '"내가 책임지겠어." "너한테 맡길 마음은 없어."',
                )
            ],
            combat={
                "actor": name,
                "state": "반격",
                "impact": "검을 휘둘러 막는다.",
                "counter": "검을 들어 올린다.",
            },
        )
        self.assertIn("고정", guard.inspect(draft))
        self.assertIn("책임지겠어", draft["roles"][0]["speech"])
        guard.inspect(draft, apply=True)
        self.assertNotIn("책임지겠어", draft["roles"][0]["speech"])
        self.assertIn("맡길 마음", draft["roles"][0]["speech"])

    def test_foreign_actor_and_equipment(self):
        e, r = resumed()
        r.story["physical"] = {}
        state = snapshot(
            e, r, [[name, "듀란의 오른팔이 꺾인다. 노란 안개의 검이 바닥에 박혔다."]]
        )
        self.assertNotIn(name, state)
        state = snapshot(
            e,
            r,
            [
                [
                    name,
                    "불에 탄 오른팔을 감싸고 왼팔로 벽을 짚는다. 무릎을 꿇은 자리에서 손을 떼지 않는다.",
                ]
            ],
        )
        self.assertIn("오른팔", state[name])
        self.assertNotIn("왼팔", state[name])
        self.assertIn("자세", state[name])
        lines = [
            {"화자": "에릭", "지문": '"듀란, 괜찮아요?"'},
            {"화자": "듀란", "지문": "에릭을 향해 검을 휘두른다."},
        ]
        data = signals(lines, r.leads)
        self.assertEqual(data["참가자간_행동"], [2])
        guard = Continuity(
            e, r, lines, r.leads, participants(lines), intake(lines, data)
        )
        self.assertEqual(
            guard.context(r.leads)["화자_구분"]["접수_순서"][0]["직접_호명"], ["듀란"]
        )
        valid = turn([role(name, "나는 검을 쥔다.", '…\n\n"지금 길을 열겠어."')])
        self.assertFalse(guard.inspect(valid))

    def test_restored_sight_and_unquoted_speech(self):
        e, r = resumed()
        lines = [
            row,
            {
                "화자": "에릭",
                "지문": "연기가 걷히며 시야가 트였다.\n내가 먼저 갈 거야.",
            },
        ]
        guard = Continuity(
            e, r, lines, r.leads, participants(lines), intake(lines, signals(lines))
        )
        self.assertNotIn("시야 제한", guard.tags)
        self.assertFalse(guard.no_talk)
        self.assertIn("화상", guard.states[name]["오른팔"])
        draft = turn(
            [
                role(
                    name,
                    "열린 길 너머를 똑똑히 본다.",
                    '"내가 먼저 갈 거야. 넌 여기 남아."',
                )
            ]
        )
        guard.inspect(draft, apply=True)
        self.assertIn("똑똑히", draft["roles"][0]["action"])
        self.assertNotIn("먼저 갈", draft["roles"][0]["speech"])
        self.assertIn("넌 여기 남아", draft["roles"][0]["speech"])
