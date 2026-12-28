"""모델·검색 서비스·Discord 연결 없이 장면 선택과 실제 첨부용 파일을 검증한다."""

import io
import json
from dataclasses import asdict
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

from PIL import Image
from test_event_r7 import pictures, turn

from roleplay.event_ai import Director, cast_of
from roleplay.event_discord import matches_subject
from roleplay.event_engine import event_dialogue
from roleplay.event_scene import (
    available_now,
    major_beat,
    safe_fragment,
    scene_rhythm,
    select_leads,
)
from roleplay.event_store import Event
from roleplay.event_style import combat_parts, signals
from roleplay.scene_fx import strongest
from test_dual import rp_for
from test_event_live import role, scene
from test_events import result

B, Y = "검은 안개", "노란 안개"
CLASH = "보라색 불길의 참격이 비스듬히 댄 검날에 충돌해 갈라졌다. 불길이 검날을 타고 번져 이미 탄 어깨를 다시 태우고, 충격이 무릎을 꺾어 검날을 돌바닥에 박았다."
ENTRY = [{"화자": "듀란", "지문": "통로가 비었다. 유물을 들고 탈출한다."}]


def stage():
    e, r = scene()
    e.cast = cast_of(B + "," + Y)
    r.leads = list(e.cast)
    r.focus = B
    e.performed = [B]
    r.turns = 5
    r.story = {
        "timeline": [
            {"시점": str(i), "결과": [B + " · 통로를 막는다."]} for i in range(3)
        ]
    }
    return e, r


class Effects(IsolatedAsyncioTestCase):
    async def test_dialogue_and_unrelated_suggestions(self):
        e, r = stage()
        ch = Mock()
        pictures_service = pictures()
        out = turn(
            [
                role(
                    B,
                    "검은 안개는 통로를 막으려 몸을 던지지 않고, 무릎을 꿇은 자리에 남아 검자루를 놓지 않는다.",
                    "네가 내민 손이 내 검보다 먼저 길을 열었지. 연기와 폭발은 기억에서 잊어.",
                )
            ]
        )
        pending = event_dialogue(e, r, out, False)
        pending["picture"] = "연기"
        self.assertNotIn("카앙", str(pending["messages"]))
        self.assertIsNone(strongest(pending["messages"]))
        self.assertEqual(await pictures_service.event(ch, e, r, pending), {})
        pictures_service.events.db.reserve_search.assert_not_awaited()
        self.assertFalse(
            matches_subject(
                {"title": "Smoke", "tags": [{"name": "smoking_cigarette"}]}, "연기"
            )
        )
        self.assertFalse(matches_subject({"title": "A city square"}, "화염"))
        self.assertTrue(matches_subject({"title": "Forest trail"}, "숲"))

    async def test_long_fight_no_search_or_quota_and_controls(self):
        e, r = stage()
        ch = Mock()
        perms = NS(attach_files=True, embed_links=True)
        ch.permissions_for.return_value = perms
        ch.guild.filesize_limit = 1_000_000
        pics = pictures()
        pics.cfg["daily"] = 0
        e.image_history = ["old"] * 256
        data = {"messages": [[B, '"조심해!"'], [Y, CLASH]], "picture": "도시"}
        self.assertEqual(pics.message_index(e, r, data), 1)
        strike = strongest(data["messages"])
        self.assertEqual(
            (strike.kind, strike.color, strike.slash, strike.rubble),
            ("화염", "violet", True, True),
        )
        contents = set()
        for i in range(5):
            if i == 3:
                e = Event.load(json.dumps(asdict(e)))
                r = e.rooms[0]
            art = await pics.event(ch, e, r, data)
            self.assertEqual(list(art), ["file"])
            blob = art["file"].fp.read()
            art["file"].close()
            with Image.open(io.BytesIO(blob)) as image:
                self.assertEqual(image.size, (960, 480))
                image.verify()
            contents.add(blob)
            r.turns += 1
        self.assertEqual(len(contents), 5)
        self.assertEqual(len(e.image_history), 256)
        self.assertEqual(len(set(e.image_history[-5:])), 5)
        pics.cfg["every"] = 2
        self.assertEqual(await pics.event(ch, e, r, data), {})
        pics.cfg["every"] = 1
        perms.attach_files = False
        pics.events.api.photos = {
            "1": {"tag": "도시", "url": "https://example.org/a.png"}
        }
        self.assertEqual(await pics.event(ch, e, r, data), {})
        perms.attach_files = True
        pics.cfg["mode"] = "승인만"
        self.assertEqual(await pics.event(ch, e, r, data), {})
        e.scene_art = "1"
        self.assertIn("embed", await pics.event(ch, e, r, data))
        e.scene_art = "없음"
        self.assertEqual(await pics.event(ch, e, r, data), {})
        pics.events.db.reserve_search.assert_not_awaited()

    def test_impact_and_cold_voice(self):
        e, r = stage()
        lines = [{"화자": "듀란", "지문": "불길의 참격을 날린다."}]

        def simulate():
            out = turn(
                [
                    role(
                        B,
                        "충격에 무릎이 바닥으로 꺾이고, 검날이 돌바닥을 깊게 파고들며 갈라진 참격이 옆으로 튄다.\n왼손으로 통로를 가로지른다.",
                        "네 차례는 끝났다.",
                    )
                ],
                combat={
                    "actor": B,
                    "state": "반격",
                    "impact": CLASH + " [충돌 · 참격이 검날에 부딪혀 갈라진다.]",
                    "counter": "주먹을 앞으로 내지른다.",
                },
            )
            combat_parts(
                out,
                r.leads,
                signals(lines, r.leads),
                lines,
                closing=False,
                safe=safe_fragment,
            )
            return "\n".join(x[1] for x in event_dialogue(e, r, out, False)["messages"])

        body = simulate()
        self.assertEqual(body.count("무릎"), 1)
        self.assertNotIn("[충돌", body)
        self.assertIn("왼손", body)
        self.assertIn("주먹", body)
        self.assertIn("화르르", body)
        self.assertIn("끄윽", body)
        e.cast[B]["info"] = "극도로 냉정한 성격"
        self.assertNotIn("끄윽", simulate())

    async def test_intervention_and_recovery(self):
        e, r = stage()
        e.auto_scene = True
        self.assertFalse(
            major_beat(
                e,
                r,
                [[B, "검을 휘두른다.\n" + chr(96) + "반격 · 위력 7 · 힘 7" + chr(96)]],
            )
        )
        cue = {
            "focus": B,
            "support": "",
            "beat": "검은 안개가 길을 비킨다. 노란 안개가 유물을 가로챈다.",
            "voice": "반말",
            "trigger": "틈이 생겼다.",
        }
        rp = rp_for()
        rp.account_free = AsyncMock()

        async def reply(payload):
            data = json.loads(payload["input"][1]["content"])
            if payload["text"]["format"]["name"] == "event_beat":
                self.assertEqual(data["개입_검토"]["다른_후보"], [Y])
                return result(cue)
            self.assertEqual(data["개입_연기"]["개입"], [Y])
            self.assertNotIn("개입_검토", data)
            return result(
                turn(
                    [
                        role(B, "칼을 거둔다.", "젠장, 내 손이 안 움직여."),
                        role(Y, "유물을 가로챈다.", "그건 제 몫이거든요."),
                    ],
                    note="유물을 놓고 다툰다.",
                )
            )

        e.model = "gpt-6-luna"
        e.model_locked = True
        rp.clients[e.model] = NS(_request=AsyncMock(side_effect=reply))
        out = await Director(rp).turn(e, r, ENTRY, False, 600)
        sent = event_dialogue(e, r, out, False)["messages"]
        self.assertEqual({n for n, _ in sent}, {B, Y})
        self.assertTrue(major_beat(e, r, sent))
        self.assertEqual(
            select_leads(cue, r.leads, r, [{"지문": "밥 먹으러 가자."}]), [B]
        )
        self.assertEqual(select_leads(cue, r.leads, r, ENTRY, closing=True), [B])
        e.cast[Y]["info"] = "99화부터 첫 등장"
        self.assertEqual(available_now(e, r), [B])
        r.last_twist = r.turns
        self.assertEqual(select_leads(cue, r.leads, r, ENTRY), [B])
        self.assertIn("여파", scene_rhythm(r, ENTRY, signals(ENTRY), False))
