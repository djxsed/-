"""R8 · 접수 변동, 재생 방지, 장기 기억. 외부 요청은 모의 처리한다."""

import json
from dataclasses import asdict
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

import test_event_live
from roleplay.event_ai import Director, cast_of
from roleplay.event_engine import event_dialogue, recent_dialogue, restart
from roleplay.event_memory import (
    intake,
    recall,
    remember_turn,
    review_replay,
    select_text,
    selected_inputs,
)
from roleplay.event_performance import remember_battle
from roleplay.event_store import Event
from roleplay.event_style import signals
from test_dual import rp_for
from test_event_live import role, scene
from test_events import OUTPUT, START, EventCase, comment, result, sf


def turn(parts):
    return dict(OUTPUT, narration="", extras=[], roles=parts)


old = "이 수준에 그치다니, 엘라시온이라더니 허튼소리도 유분수지!"
arm = "팔의 경련이 심해져 검날이 돌바닥을 긁으며 휘청인다."
stuck = "그는 이를 뿌리치고 다시 검을 들어 올리려 하지만, 떨리는 팔이 제대로 잡히지 않아 검끝이 계속 요동친다."
name = "검은 안개"
before = [
    [
        name,
        '# 　"'
        + old
        + '"\n-# 　검은 10m 검날이 보라색 참격과 정면에서 충돌하며 지하실을 진동시킨다.\n-# 　'
        + arm
        + "\n-# 　어깨의 불길이 타오르며 그가 비명을 지르고 반쯤 구부러진다.\n-# 　"
        + stuck,
    ]
]
lines = [
    {
        "화자": "듀란",
        "지문": "이 나이에 받치는 것은, 살짝 부끄럽소- 에릭 밀러\n종족의 화합은 이루어진다.",
    },
    {
        "화자": "에릭",
        "지문": '고도의 참격을 대응해낸 검은 안개를 유심히 살피며, 듀란을 내린다.\n"이건- 쌤 혼자 감당하기 벅차보이네요."',
    },
    {
        "화자": "듀란",
        "지문": "마침내- 둘은 거리를 벌린 채 서서 안개가 흩어지며, 검은 안개를 바라보며-\n각자만의 준비 운동을 마친다.",
    },
]


def setup():
    e, r = scene()
    e.cast = cast_of("검은 안개,노란 안개")
    r.leads = list(e.cast)
    r.focus = name
    e.performed = [name]
    e.cast[name]["info"] = "말투: 냉소적인 반말. 위력 7 · 힘 7"
    e.plot, e.extra, e.auto_scene = "결투", "", False
    r.recent = r.public_log = recent_dialogue(before)
    remember_battle(e, before)
    return e, r


def wrong():
    return turn(
        [
            role(
                name,
                "팔의 경련이 심해져 검은 10m 검날이 돌바닥을 긁으며 휘청인다.\n이를 뿌리치고 다시 검을 들어 올리려 하지만, 떨리는 팔이 제대로 잡히지 않아 검끝이 계속 요동친다.\n무릎이 한 번 꺾이며 체중이 실리지 않고, 검은 검기가 바닥을 따라 흘러내린다.\n〔방어 · 위력 7 · 힘 7〕",
                '# 　**"'
                + old
                + '"**\n"쌤 혼자 감당하기 벅차 보인다니, 참 재미있는 소릴 하는군."',
            )
        ]
    )


rescue = [
    {
        "화자": "배역aabbccdde1(듀란)",
        "지문": "상쇄된 것을 넘어 날아가는 그 인영과 함께, 잔해 속에서 마치 그가 사라진 듯 보인다.",
    },
    {
        "화자": "배역bbbbbbbbb2(에릭)",
        "지문": "안개가 걷히며 듀란을 받치는 실루엣이 나온다.\n“듀란쌤, 괜찮아요? 이번에야말로 구해드렸네요!”",
    },
]


def payload(rp, i):
    return json.loads(
        rp.free._request.await_args_list[i].args[0]["input"][1]["content"]
    )


class TurnRecall(IsolatedAsyncioTestCase):
    async def test_erik_rescues_and_then_puts_down(self):
        e, r = setup()
        rp = rp_for()
        rp.free._request = AsyncMock(side_effect=lambda *a: result(wrong()))
        out = await Director(rp).turn(e, r, lines, False, 1000)
        self.assertEqual(rp.free._request.await_count, 2)
        first = payload(rp, 0)
        self.assertEqual(first["이번_지문"], lines)
        self.assertEqual(first["접수_공격후보"], [])
        self.assertEqual(first["이번_변화"][1]["언급"], ["듀란"])
        self.assertIn("내려놓음", first["이번_변화"][1]["변화"])
        self.assertIn("거리 벌림", first["이번_변화"][-1]["변화"])
        self.assertNotIn(old, str(first))
        self.assertEqual(str(first).count(arm), 1)
        self.assertIn("재작성_필수", payload(rp, 1))
        p = event_dialogue(e, r, out, False)
        self.assertFalse(r.story)
        text = str(p["messages"])
        for bad in (old, "요동친다", "휘청인다", "방어 ·", "참 재미있는"):
            self.assertNotIn(bad, text)
        self.assertIn("두 사람", text)
        remember_turn(e, r, p)
        self.assertIn("에릭 → 듀란", str(recall(r, "에릭")))
        self.assertNotIn("기록", str(r.story.get("timeline")[-1].get("연출용", "")))

    async def test_rescue_revision_preserves_new_choice(self):
        e, r = setup()
        rp = rp_for()
        reply = turn(
            [
                role(
                    name,
                    "방금 끼어든 이에게 검끝을 돌려 길을 내준다.",
                    "그 사람을 데리고 나가. 내가 길을 열 테니.",
                )
            ]
        )
        rp.free._request = AsyncMock(side_effect=[result(wrong()), result(reply)])
        out = await Director(rp).turn(e, r, rescue, False, 800)
        p = event_dialogue(e, r, out, False)
        self.assertIn("구조·받침", str(p["changes"]))
        self.assertIn("에릭", str(p["changes"]))
        self.assertNotIn("aabbccdde1", str(p))
        self.assertNotIn("듀란쌤", str(p))
        self.assertNotIn(old, str(p))
        self.assertIn("내가 길을", str(p))
        self.assertFalse(r.story)

    def test_new_attack_new_actor_or_state_change(self):
        e, r = setup()
        rows = [{"화자": "듀란", "지문": "다시 한번 검을 휘두른다."}]
        profile = signals(rows)
        self.assertTrue(profile["공격후보_행번호"])
        out = turn([role(name, arm + "〔방어 · 위력 7〕", "새로운 검로군!")])
        self.assertFalse(review_replay(e, r, out, profile, intake(rows, profile)))
        out = turn([role("노란 안개", arm, old)])
        self.assertFalse(
            review_replay(e, r, out, signals(lines), intake(lines, signals(lines)))
        )
        change = turn(
            [
                role(
                    name,
                    "팔의 경련이 심해져 검날이 돌바닥을 긁으며 휘청이지 않는다.",
                    "다른 수가 있어.",
                )
            ]
        )
        self.assertFalse(review_replay(e, r, change, signals(lines), []))

    def test_different_markup_same_actor_after_intervening_turn(self):
        e, r = setup()
        remember_turn(e, r, {"messages": before})
        r.turns += 1
        r.recent = "검은 안개 -# 문을 연다."
        remember_turn(e, r, {"messages": [[name, "-# 문을 연다."]]})
        v = turn(
            [
                role(
                    name,
                    "거리를 두고 뒷문을 가로지른다.",
                    "## **“" + old + '”**\n"선생을 두고 가라."',
                )
            ]
        )
        profile = signals(lines)
        self.assertTrue(review_replay(e, r, v, profile, intake(lines, profile)))
        review_replay(e, r, v, profile, intake(lines, profile), apply=True)
        self.assertNotIn(old, str(v))
        self.assertIn("선생을", str(v))
        self.assertIn("뒷문", str(v))

    def test_markers_survive_long_turn_without_persisting_comments(self):
        rows = [
            {"화자": "배역aabbccdde1(듀란)", "지문": "기다린다."},
            {
                "화자": "배역bbbbbbbbb2(에릭)",
                "지문": "바람이 분다. " * 850
                + "듀란을 부축한다. "
                + "불이 꺼진다. " * 700,
            },
        ]
        indexed = intake(rows, signals(rows))
        self.assertIn("듀란을 부축한다", str(selected_inputs(rows, indexed)))
        self.assertNotIn("바람이 분다", str(indexed))
        self.assertNotIn("aabbccdde1", str(indexed))

    def test_old_event_restart_and_fact_recall(self):
        e, r = scene()
        data = asdict(e)
        data["rooms"][0].pop("story")
        e = Event.load(json.dumps(data))
        r = e.rooms[0]
        self.assertFalse(r.story)
        for i in range(96):
            text = (
                "-# 청동 열쇠를 에릭에게 건넸다."
                if not i
                else f"-# 골목 {i}번 출구에 도착했다."
            )
            p = {"messages": [["가람", text]], "note": "연출전용메모" + str(i)}
            remember_turn(e, r, p)
            snapshot = json.dumps(r.story)
            remember_turn(e, r, p)
            self.assertEqual(snapshot, json.dumps(r.story))
            r.turns += 1
        self.assertLessEqual(len(r.story["timeline"]), 12)
        self.assertEqual(len(r.story["said"]), 4)
        restart(e)
        r = Event.load(json.dumps(asdict(e))).rooms[0]
        visible = recall(r, "에릭이 청동 열쇠를 쥔다")
        self.assertIn("에릭에게 건넸다", str(visible))
        self.assertIn("95번", str(visible))
        self.assertLessEqual(len(r.story["anchors"]), 72)
        self.assertNotIn("연출전용메모", str(visible))
        self.assertIn("연출전용메모", str(recall(r, "에릭", private=True)))
        self.assertEqual(recall(scene()[1], "에릭"), {})

    async def test_cast_selection_and_separate_writer(self):
        e, r = setup()
        secret = "뒷이야기미공개자료"
        e.cast = cast_of("검은 안개,노란 안개,가람,하늘,아라,정호,청수")
        r.leads = list(e.cast)
        for d in e.cast.values():
            d["info"] = "역할: 문지기\n등장 조건: 종을 두 번 칠 때\n" + "\n".join(
                "과거 거주지 옛집" + str(i) for i in range(140)
            )
        e.cast[name]["info"] = (
            "말투: 쾌활한 반말\n대사 예시: “내가 길을 열겠어.”\n감정 변화: 아군이 다치면 당황한다.\n비공개: "
            + secret
        )
        e.cast["아라"]["info"] = "말투: 무뚝뚝하게\n후반부에만 등장"
        e.cast["청수"]["info"] = "9화부터 첫 등장"
        e.plot = (
            "\n".join("지역 풍습과 고대어 문헌 " + str(i) for i in range(900))
            + "\n[유물]\n에릭의 목걸이는 청동 열쇠다.\n단 혼자서는 사용 불가."
        )
        remember_turn(
            e,
            r,
            {
                "messages": before,
                "changes": intake(rescue, signals(rescue)),
                "note": secret,
            },
        )
        r.turns += 1
        r.note = secret
        rp = rp_for()
        cue = {
            "focus": name,
            "support": "",
            "trigger": "",
            "beat": "검을 거둔다.",
            "voice": "차분",
        }
        rp.free._request = AsyncMock(
            side_effect=[
                result(cue),
                result(
                    turn(
                        [
                            role(
                                name,
                                "양쪽을 번갈아 살피며 뒷문을 연다.",
                                "에릭, 네가 구한 사람이 먼저 지나가도 좋아.",
                            )
                        ]
                    )
                ),
            ]
        )
        await Director(rp).turn(e, r, lines, False, 700)
        planner, writer = payload(rp, 0), payload(rp, 1)
        self.assertIn("목걸이", planner["큰_이야기"])
        self.assertIn("사용 불가", planner["큰_이야기"])
        self.assertLess(len(planner["큰_이야기"]), 1500)
        self.assertLess(len(planner["주연"]["가람"]), 100)
        self.assertIn("종을 두 번", planner["주연"]["가람"])
        self.assertNotIn("청수", planner["주연"])
        self.assertIn("구조·받침", str(writer["진행_요약"]))
        self.assertNotIn(secret, str(writer))
        self.assertNotIn("거주지", str(writer))
        self.assertIn("아군이 다치면", str(writer["최신_연기원문"]))
        self.assertIn("내가 길을 열겠어", str(writer["최신_연기원문"]))
        self.assertEqual(writer["이번_지문"], lines)
        self.assertEqual(rp.free._request.await_count, 2)
        self.assertIn("거주지", e.cast["가람"]["info"])

    def test_uncertain_selection_keeps_original(self):
        plot = "이야기의 복잡한 전제\n" * 200
        self.assertEqual(select_text(plot, "학생회장", 100), plot)

    def test_pauses_and_blank_lines_do_not_cause_retry(self):
        e, r = setup()
        v = turn(
            [
                role(
                    name,
                    "방향을 틀어 두 사람의 앞을 가로지른다.",
                    "…\n\n그래, 그렇게 나올 줄 알았어.",
                )
            ]
        )
        self.assertFalse(
            review_replay(e, r, v, signals(lines), intake(lines, signals(lines)))
        )

    def test_uncertain_outcomes_do_not_replace_actual_positions(self):
        tags = intake(rescue, signals(rescue))
        self.assertIn("미확정", str(tags[0]))
        self.assertNotIn("퇴장·이동", str(tags[0]))
        self.assertIn("구조·받침", str(tags[1]))
        attempt = [
            rescue[0],
            {
                "화자": "에릭",
                "지문": "듀란을 부축하려다 실패했다. 열쇠를 건네지 못했다.",
            },
        ]
        tags = intake(attempt, signals(attempt))
        self.assertNotIn("구조·받침", str(tags))
        self.assertNotIn("인계·소유", str(tags))

    def test_old_clash_without_identical_quote(self):
        e, r = setup()
        v = turn(
            [
                role(
                    name,
                    "검날이 보라색 참격과 정면에서 충돌하며 지하실을 흔든다.〔방어 · 위력 7〕",
                    "침입자 따위가!",
                )
            ]
        )
        profile = signals(rescue)
        changes = intake(rescue, profile)
        self.assertTrue(review_replay(e, r, v, profile, changes))
        review_replay(e, r, v, profile, changes, apply=True)
        self.assertNotIn("참격", str(v))
        self.assertIn("부축", str(v))


class Commit(EventCase):
    one_room = test_event_live.LiveFlow.one_room

    async def test_no_memory_commit_on_preview(self):
        e = await self.one_room()
        r = e.rooms[0]
        self.assertEqual(r.story["last"], f"{e.episode}화 1턴")
        self.ch.comments = [
            comment(sf(START + 3), "철로 된 문을 두드리며 한 걸음 뒤로 물러난다.")
        ]
        self.t = r.deadline - 30
        saved = (await self.run_one(e.eid)).rooms[0]
        self.assertIn("result", saved.preview)
        self.assertEqual(saved.story, r.story)
        self.assertNotIn("철로 된 문", str(saved.preview))
        await self.en.open()
        self.t = r.deadline
        saved = (await self.run_one(e.eid)).rooms[0]
        self.assertEqual(len(saved.story["timeline"]), 2)
        self.assertIn("거리 벌림", str(saved.story["timeline"][-1]))
        self.assertNotIn("철로 된 문", str(saved.story))
        self.rp.free._request.assert_awaited_once()
