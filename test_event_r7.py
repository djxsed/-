"""기본 양식, 사진 순환, 장면 전환. Discord·모델·사진 검색은 각각 모의 처리한다."""

import json
from dataclasses import asdict
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch

from roleplay.artwork import Pictures
from roleplay.event_ai import Director, cast_of
from roleplay.event_engine import event_dialogue, recent_dialogue, restart
from roleplay.event_scene import (
    major_beat,
    performance_profiles,
    safe_fragment,
    scene_rhythm,
)
from roleplay.event_store import Event
from roleplay.event_style import (
    combat_parts,
    format_parts,
    quality_issue,
    signals,
    stage_line,
)
from roleplay.play import actors
from test_dual import rp_for
from test_event_live import role, scene
from test_events import OUTPUT, result
from test_npc import make_scene


def turn(parts, **kw):
    return dict(OUTPUT, narration="", extras=[], roles=parts, **kw)


class Layout(IsolatedAsyncioTestCase):
    def test_nested_discord_markers(self):
        for text in (
            '# 　"## 콰앙—!"',
            r'\# 　"\## 콰앙—!"',
            '## **"### 콰앙—!"**',
            "＃＃ -# 콰앙—!",
            "〔효과음: ## 콰앙—!〕",
        ):
            self.assertEqual(
                stage_line(text, speech=True).strip(), chr(96) + "콰앙—!" + chr(96)
            )
        self.assertEqual(stage_line("-# 　-# 　검을 놓는다."), "-# 　검을 놓는다.")
        self.assertEqual(
            stage_line('## "## 같이 밥 먹자."', speech=True).strip(), '"같이 밥 먹자."'
        )
        self.assertEqual(stage_line("## ## 비켜!!", speech=True), '## 　"비켜!!"')
        self.assertEqual(
            stage_line("# ## 내 자리는 여기야.", speech=True, mode="직접"),
            "# 내 자리는 여기야.",
        )
        self.assertIn("**아니야!**", stage_line("ˋ**아니야!**ˋ", speech=True))
        self.assertNotIn(chr(96), stage_line("ˋ**아니야!**ˋ", speech=True))

    def test_breath_and_npc(self):
        e, _ = scene()
        e.action_lines = 2
        e.speech_lines = 1
        rendered = format_parts(
            e,
            "의자를 당긴다.\n그 옆에 가방을 두고,\n메뉴를 펼친다.",
            "내가 살게.\n대신 다음은 네 차례야.",
        )
        self.assertEqual(len(rendered), 1)
        self.assertNotIn("## ", rendered[0])
        s = make_scene()
        s.cast = actors("정호/3/2", 1, 1)
        response = result(
            {
                "npc_1": {
                    "say": ["# 난 매운 게 좋아.", "너도 한입 먹을래?"],
                    "act": ["수저를 놓는다.", "그릇을 밀고,", "앞접시를 건넨다."],
                }
            }
        )
        text, _ = s.render(response)
        self.assertIn("앞접시", text)
        self.assertNotIn('# 　"난', text)

    def test_double_damage_and_cross_turn(self):
        e, r = scene()
        hurt = "불길이 어깨를 스쳐 타오르며 비명을 지르고 반쯤 구부러졌다."
        again = "보라색 불길의 참격이 어깨를 스쳐 타오르며 그는 비명을 지르고 반쯤 구부러진다."
        repeat = "무릎이 꺾이며 체중이 실리지 않고, 검은 검기가 바닥을 따라 흘러내린다."
        out = turn(
            [
                role("가람", hurt),
                role("가람", again + "\n" + repeat, "전부 내 결정이었어."),
            ]
        )
        first = event_dialogue(e, r, out, False)["messages"]
        self.assertEqual(str(first).count("비명을"), 1)
        r.recent = recent_dialogue(first)
        out = turn(
            [
                role(
                    "가람",
                    repeat + "\n값을 치르듯 남은 손으로 손잡이를 잡았다.",
                    "넌 그날 누굴 지켰지?",
                )
            ]
        )
        text = str(event_dialogue(e, r, out, False)["messages"])
        self.assertNotIn("바닥을 따라", text)
        self.assertIn("남은 손", text)

    def test_unfinished_counter_and_signal(self):
        e, r = scene()
        incoming = [{"지문": "형용할 수 없는 크기의 보라색 참격이 그를 향해 나아간다."}]
        profile = signals(incoming, r.leads)
        self.assertEqual(profile["공격후보_행번호"], [1])
        out = turn(
            [role("가람", "검끝이 흔들린다.", "난 동생에게 돌아가야 해.")],
            combat={
                "actor": "가람",
                "state": "반격",
                "impact": "화염에 방어가 무너진다.",
                "counter": "이를 뿌리치고 다시 검을 들어 올리려 하지만 팔이 떨려 제대로 잡히지 않는다.",
            },
        )
        self.assertIn("반격", quality_issue(out, "", profile))
        combat_parts(out, r.leads, profile, incoming, closing=False, safe=safe_fragment)
        self.assertTrue(out["short_window"])
        posts = str(event_dialogue(e, r, out, False)["messages"])
        self.assertNotIn("반격 ·", posts)
        self.assertIn("틈이", posts)

    async def test_earned_change_all_modes_and_recovery(self):
        e, r = scene()
        e.cast = cast_of("검은 안개,노란 안개")
        r.leads = list(e.cast)
        e.performed = ["검은 안개"]
        e.plot, e.extra, e.auto_scene = "결투", "", False
        lines = [
            {
                "화자": "듀란",
                "지문": "노란 안개는 경계조차 하지 않은 채 결정타를 날린다.",
            }
        ]
        rp = rp_for()
        rp.free._request = AsyncMock(
            return_value=result(
                turn([role("검은 안개", "길을 막는다.", "내가 지킬 사람이야.")])
            )
        )
        for level in ("하", "중", "상", "최상"):
            e.freedom = level
            await Director(rp).turn(e, r, lines, False, 300)
            data = json.loads(
                rp.free._request.await_args.args[0]["input"][1]["content"]
            )
            self.assertIn("전환 기회", data["장면_호흡"])
        self.assertEqual(rp.free._request.await_count, 4)
        self.assertTrue(major_beat(e, r, [["노란 안개", "검을 치켜든다."]]))
        self.assertFalse(major_beat(e, r, [["검은 안개", "그릇을 치운다."]]))
        r.turns += 1
        r.last_twist = r.turns
        saved = Event.load(json.dumps(asdict(e)))
        rr = saved.rooms[0]
        for n in (0, 1):
            rr.turns = rr.last_twist + n
            self.assertIn("여파", scene_rhythm(rr, lines, signals(lines), False))
        rr.turns += 1
        self.assertIn("전환 기회", scene_rhythm(rr, lines, signals(lines), False))
        self.assertIn("마무리", scene_rhythm(rr, lines, signals(lines), True))
        restart(saved)
        self.assertEqual(rr.last_twist, -10)

    def test_personal_answer(self):
        e, _ = scene()
        e.cast["가람"]["info"] = "취향: 매운 국밥\n비공개 목표: 도망"
        prof = performance_profiles(e.cast, ["가람"])
        self.assertIn("매운 국밥", prof["가람"])
        self.assertNotIn("도망", str(prof))
        p = signals([{"지문": "왜 그러시오, 이제야 후회하는 것이오?"}])
        self.assertTrue(
            quality_issue(
                turn(
                    [role("가람", speech="모든 건 불합리한 세계가 강요한 필연일 뿐!")]
                ),
                "",
                p,
            )
        )
        self.assertFalse(
            quality_issue(
                turn(
                    [
                        role(
                            "가람",
                            "검을 놓는다.",
                            "내가 내린 결정이다. 그 아이를 지키고 싶었으니까.",
                        )
                    ]
                ),
                "",
                p,
            )
        )


def pictures():
    db = NS(reserve_search=AsyncMock(return_value=True))
    p = Pictures(
        NS(rp=rp_for(), bot=NS(tree=Mock(), server=None), api=NS(photos={}), db=db)
    )
    p.provider.ready = Mock()
    return p


class Photos(IsolatedAsyncioTestCase):
    async def test_next_page_and_reload(self):
        p = pictures()
        ch = Mock()
        e, r = scene()
        data = {"messages": [["가람", "불길이 번진다."]], "picture": "화염"}
        rows = [
            {"tag": "화염", "url": f"https://example.org/{i}.jpg"} for i in range(6)
        ]
        with patch(
            "roleplay.artwork.search_photos",
            AsyncMock(side_effect=[rows[:5], rows[5:]]),
        ) as fetch:
            urls = set()
            for i in range(6):
                r.turns = i + 1
                image = await p.event(ch, e, r, data)
                urls.add(image["embed"].image.url)
            self.assertEqual(len(urls), 6)
            self.assertEqual(fetch.await_count, 2)
            self.assertEqual(fetch.await_args.kwargs["page"], 2)
        saved = Event.load(json.dumps(asdict(e)))
        p = pictures()
        p.cfg["mode"] = "승인만"
        p.events.api.photos = {"10": dict(rows[0], url=rows[0]["url"] + "?ex=222")}
        self.assertEqual(await p.event(ch, saved, saved.rooms[0], data), {})
        saved.scene_art = "10"
        self.assertIn("embed", await p.event(ch, saved, saved.rooms[0], data))

    async def test_registered_cross_tag_and_npc(self):
        p = pictures()
        p.cfg["mode"] = "승인만"
        p.events.api.photos = {
            "001": {"tag": "화염", "url": "https://example.org/a.png"},
            "002": {"tag": "파편", "url": "https://example.org/a.png?size=400"},
        }
        e, r = scene()
        ch = Mock()
        self.assertTrue(
            await p.event(ch, e, r, {"messages": [["가람", "불길이 일렁인다."]]})
        )
        self.assertFalse(
            await p.event(ch, e, r, {"messages": [["가람", "파편이 튄다."]]})
        )
        s = make_scene()
        resp = result({"npc_1": {"act": ["화염이 솟는다."], "say": []}})
        self.assertTrue(await p.npc(s, resp))
        self.assertFalse(await p.npc(s, resp))
