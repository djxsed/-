"""같은 장소에서 5턴을 이어 가며 두 모델 경로, 사진과 공개 웹훅까지 확인한다."""

import json
from dataclasses import asdict
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, Mock, patch
from uuid import UUID

from roleplay.event_ai import cast_of
from roleplay.event_engine import Engine, event_dialogue
from roleplay.event_store import Event
from test_dual import rp_for
from test_event_live import role, scene
from test_events import OUTPUT, START, result

BLACK, YELLOW = "검은 안개", "노란 안개"
LUNA = "gpt-6-luna"


class FiveTurns(IsolatedAsyncioTestCase):
    async def test_basement(self):
        rp = rp_for()
        bot = Mock(rp=rp, service=rp.service)
        en = Engine(bot)
        e, r = scene()
        e.cast = cast_of(BLACK + "," + YELLOW)
        e.cast[BLACK]["info"] = "말투: 거친 반말\n힘 7 · 위력 7"
        e.cast[YELLOW]["info"] = (
            "말투: 존댓말\n등장 조건: 피해자의 생명을 논할 때 증거를 드러낸다."
        )
        e.auto_scene = True
        e.picture = "도시"
        e.performed = [BLACK]
        r.place = "도심 공터, 엘라시온 본부 지하실"
        r.leads = list(e.cast)
        r.focus = BLACK
        r.recent = r.public_log = BLACK + " -# 검을 놓쳐 오른팔에 화상을 입었다."
        ch = Mock(id=r.thread, parent_id=e.forum)
        perms = NS(embed_links=True, attach_files=False)
        ch.guild.filesize_limit = 5000000
        ch.permissions_for.return_value = perms
        hook = NS(id=21, send=AsyncMock())
        en.api.hooks[e.forum] = hook
        en.api.thread = AsyncMock(return_value=ch)
        en.api.forum = Mock(return_value=Mock(id=e.forum))
        en.api.once = AsyncMock(return_value=999)
        en.db = NS(reserve_search=AsyncMock(return_value=True))
        en.api.photos = {"1": {"tag": "도시", "url": "https://example.org/city.png"}}
        pics = en.pictures
        pics.provider.ready = Mock()
        calls = []

        async def fetch(path, params):
            self.assertEqual(path, "images/")
            calls.append(params["q"])
            if "glass" in params["q"]:
                return {"results": []}
            return {
                "results": [
                    {
                        "title": "Smoke",
                        "foreign_landing_url": "https://example.org/image",
                        "license": "cc0",
                        "mature": False,
                        "id": str(UUID(int=len(calls) * 10 + i)),
                    }
                    for i in range(2)
                ]
            }

        pics.provider.fetch = fetch
        sess = pics.provider.session = MagicMock()
        img = sess.get.return_value.__aenter__.return_value
        img.status = 200
        img.content_length = None

        async def chunks(_):
            yield b"\x89PNG\r\n\x1a\nmock"

        img.content.iter_chunked = chunks
        lines = [
            ("듀란", '"왜 대학살이라는 참극을 벌인 것이오? 목적을 말해 보시오."'),
            ("에릭", '"그 경찰들이 위선적이었다는 말인가?"'),
            (
                "듀란",
                '## *"생명을- 대체 뭐라고 생각하는 것이오.?!"*\n검에 담긴 푸른 불길이 격렬하게 일렁인다.',
            ),
            ("듀란", "검은 안개에게 푸른 참격을 날린다."),
            ("에릭", '"그렇다면 증거를 내게 넘겨줘. 이제 더는 싸우지 말자."'),
        ]
        answers = [
            [
                role(
                    BLACK,
                    "검은 검기가 흘러내리고 어깨에서 연기가 피어오른다.",
                    "내 목적은 그 명부였어. 그걸 빼앗으러 왔지.",
                )
            ],
            [
                role(
                    BLACK,
                    "오른팔이 뼈소리를 내며 꺾인다. 천장에서 먼지가 떨어진다.〔방어 · 위력 7 · 힘 7〕",
                    "아니. 그 경찰들은 내가 죽였어. 나도 그중 하나를 알았지.",
                )
            ],
            [
                role(
                    BLACK,
                    "그는 왼손으로 검을 크게 휘두른다. 파편이 불길 사이로 튄다.",
                    "내가 죽인 자들의 이름을 아직도 외우고 있어.",
                ),
                role(
                    YELLOW,
                    "피 묻은 증거를 꺼내 펼친다.",
                    "그 명부에 제 이름도 있습니다.",
                ),
            ],
            [
                role(
                    BLACK,
                    "어깨의 불길 탓에 검을 왼쪽으로 돌린다.",
                    "이젠 명부까지 태울 셈이냐!",
                )
            ],
            [
                role(
                    BLACK,
                    "검을 내려놓고 접힌 명부를 탁자 위로 밀어 놓는다.",
                    "마지막 장부터 읽어. 내가 남겨 둔 이름이야.",
                )
            ],
        ]

        async def reply(payload):
            kind = payload["text"]["format"]["name"]
            data = json.loads(payload["input"][1]["content"])
            if kind == "event_beat":
                return result(
                    {
                        "focus": BLACK,
                        "support": YELLOW if t == 2 else "",
                        "beat": YELLOW + "가 증거를 꺼낸다."
                        if t == 2
                        else "검은 안개가 답한다.",
                        "trigger": "생명을 대체 뭐라고 생각하는 것이오"
                        if t == 2
                        else "",
                        "voice": "반말",
                    }
                )
            self.assertEqual(kind, "event_turn")
            self.assertEqual(YELLOW in data["현재_주연"], t == 2)
            if t in (3, 4):
                self.assertIn("여파", data["장면_호흡"])
            self.assertEqual(data["이번_지문"][0]["지문"], lines[t][1])
            scene_out = dict(
                OUTPUT,
                narration="",
                extras=[],
                roles=answers[t],
                clue="",
                note="새 장면 " + str(t),
            )
            if t == 3:
                scene_out["combat"] = {
                    "actor": BLACK,
                    "state": "반격",
                    "impact": "검으로 참격을 받아낸다. 푸른 불길과 파편이 튄다.〔방어 · 힘 7〕",
                    "counter": "왼손으로 듀란의 발아래를 향해 검을 휘두른다.〔반격 · 위력 7 · 힘 7〕",
                }
            return result(scene_out)

        rp.account_free = AsyncMock()
        rp.free._request = AsyncMock(side_effect=reply)
        rp.clients[LUNA] = NS(_request=AsyncMock(side_effect=reply))
        posts = []
        for t, (speaker, text) in enumerate(lines):
            if t == 1:
                e = Event.load(json.dumps(asdict(e)))
                r = e.rooms[0]
                pics.cache.clear()
                pics.pages.clear()
            if t == 2:
                e.model = LUNA
                e.model_locked = True
            if t == 3:
                perms.embed_links, perms.attach_files = False, True
            if t == 4:
                perms.embed_links, perms.attach_files = True, False
            hook.send.reset_mock()
            at = START + 120 * t
            with (
                patch("roleplay.event_engine.now", return_value=at),
                patch("roleplay.artwork.now", return_value=at),
            ):
                out = await en.ai.turn(
                    e, r, [{"화자": speaker, "지문": text}], False, e.end - at
                )
                r.pending = event_dialogue(e, r, out, False)
                await en.deliver(e, r, AsyncMock())
                r.pending = {}
            messages = hook.send.await_args_list
            body = "\n".join(x.args[0] for x in messages)
            attachments = [
                x.kwargs
                for x in messages
                if x.kwargs.get("file") or x.kwargs.get("embed")
            ]
            actors = [x.kwargs["username"] for x in messages]
            posts.append((body, attachments, actors))
            self.assertTrue(body)
        self.assertEqual(len(e.rooms[0].story["timeline"][-5:]), 5)
        for n in (0, 1, 4):
            self.assertNotIn("위력", posts[n][0])
            self.assertNotIn("방어 ·", posts[n][0])
        self.assertTrue(
            all("미상" not in body and "https://" not in body for body, _, _ in posts)
        )
        self.assertIn("공격 · 위력 7", posts[2][0])
        self.assertIn("반격 · 위력 7", posts[3][0])
        self.assertEqual(
            [n for n, (_, _, names) in enumerate(posts) if YELLOW in names], [2]
        )
        self.assertEqual([len(x[1]) for x in posts], [1, 1, 1, 1, 0])
        self.assertNotEqual(
            posts[0][1][0]["embed"].image.url, posts[1][1][0]["embed"].image.url
        )
        self.assertEqual(
            posts[2][1][0]["embed"].image.url, "https://example.org/city.png"
        )
        self.assertEqual(posts[3][1][0]["file"].filename, "scene.png")
        self.assertEqual(calls, ["smoke", "broken glass", "fire sparks"])
        self.assertEqual(len(e.image_history), 4)
        self.assertEqual(rp.free._request.await_count, 4)
        self.assertEqual(rp.clients[LUNA]._request.await_count, 6)
