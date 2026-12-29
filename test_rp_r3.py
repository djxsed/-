"""R3 회귀 검사. Discord와 모델 API는 모의 응답, DB는 TEST_PG_DSN 전용."""

import json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock

from test_dual import RULES, chat, rp_for
from test_event_live import role, scene
from test_event_recovery import payload
from test_events import OUTPUT, START, EventCase, result
from test_npc import make_scene

from ai import AI, Notice
from request_budget import gpt_request, lower_limit
from roleplay.artwork import picture_option
from roleplay.event_ai import Director, world
from roleplay.event_editor import TextEditor, TextPicker, segments
from roleplay.event_scene import available_now, public_turn, select_leads
from roleplay.event_style import format_parts
from roleplay.events import UpdatedPanel
from roleplay.providers import FREE_MODELS


class Regression(IsolatedAsyncioTestCase):
    def test_lore_and_non_overlapping_history(self):
        lore = (
            (Path(__file__).parents[1] / "prompts" / "qa-example.txt")
            .read_text(encoding="utf-8-sig")
            .strip()
        )
        self.assertTrue(lore)
        self.assertIn(lore, world("새 설정"))
        self.assertIn(lore, make_scene().payload([])["input"][0]["content"])

    def test_discord_layout(self):
        e, _ = scene()
        body = format_parts(
            e,
            "〔효과음: 치지직—!〕\n번개가 갈라진다.\n〔방어 · 힘 5〕",
            '## "FORM CHANGE - GOLD"\n이제 **시작**이다!!',
        )[0]
        self.assertIn("-# \u3000번개가 갈라진다.", body)
        self.assertIn('## \u3000"FORM CHANGE - GOLD"', body)
        self.assertIn("**시작**", body)
        for label in ("치지직—!", "방어 · 힘 5"):
            self.assertIn(chr(96) + label + chr(96), body)
        self.assertNotIn(chr(96) * 3, body)
        e.style_mode, e.indent = "직접", 0
        self.assertEqual(
            format_parts(e, "> 벽 너머", "「열려라」"), ["> 벽 너머\n\n「열려라」"]
        )

    def test_scene_12_only_needed_characters(self):
        e, r = scene()
        r.after = r.turns = 0
        names = ["검은 안개", "노란 안개"]
        cue = dict(
            focus=names[0],
            support=names[1],
            trigger="등장: 첫 장면에 모두 모인다",
            beat="검은 안개가 검을 든다. 노란 안개가 고개를 돌린다.",
        )
        self.assertEqual(select_leads(cue, names, r, []), names[:1])
        self.assertEqual(select_leads(dict(cue, support=""), names, r, []), names[:1])
        e.cast["정호"]["info"] = "2화부터 합류"
        self.assertEqual(available_now(e, r), ["가람"])
        e.episode = 2
        self.assertEqual(available_now(e, r), r.leads)
        parts = [
            role("가람", "다가온다."),
            role("정호", "고개를 든다."),
            role("가람", speech="이제 끝이다."),
        ]
        out = public_turn(e, r, dict(OUTPUT, roles=parts), r.leads, [], False, False)
        self.assertEqual([x["name"] for x in out["roles"]], ["가람", "가람"])
        self.assertFalse(out["extras"])

    async def test_gpt_static_prefix_changes_only_on_edit(self):
        e, r = scene()
        e.eid = 12
        rp = rp_for()
        rp.free._request = AsyncMock(return_value=result(OUTPUT))
        actor = Director(rp)

        async def get(turn, text):
            r.turns = turn
            await actor.turn(e, r, [{"화자": "선냐", "지문": text}], False, 600 - turn)
            raw = rp.free._request.await_args.args[0]
            return gpt_request(dict(raw, model="gpt-6-luna"))

        a = await get(2, "선물이요")
        b = await get(3, "돌려주세요")
        self.assertEqual(a["input"][:-1], b["input"][:-1])
        self.assertNotEqual(a["input"][-1], b["input"][-1])
        self.assertEqual(a["prompt_cache_key"], b["prompt_cache_key"])
        self.assertEqual(a["prompt_cache_options"]["ttl"], "30m")
        self.assertEqual(a["input"][1]["role"], "user")
        self.assertIn("prompt_cache_breakpoint", a["input"][1]["content"][0])
        self.assertNotIn("선물이요", str(a["input"][:-1]))
        e.plot = "새 원고"
        c = await get(4, "바뀐 내용")
        self.assertNotEqual(c["input"][1], b["input"][1])

    async def test_beat_writer_no_duplicate_history(self):
        e, r = scene()
        e.plot = "비공개 설정입니다"
        r.recent = "직전에 들린 소리"
        r.public_log = "예전 대사\n" + r.recent
        rp = rp_for()
        cue = dict(
            focus="가람",
            support="",
            trigger="",
            beat="가람이 문을 민다.",
            voice="차분하다.",
        )
        rp.free._request = AsyncMock(side_effect=[result(cue), result(OUTPUT)])
        await Director(rp).turn(e, r, [], False, 120)
        writer = rp.free._request.await_args.args[0]["input"][1]["content"]
        self.assertEqual(writer.count(r.recent), 1)
        self.assertIn("예전 대사", writer)
        self.assertNotIn(e.plot, writer)

    async def test_free_limit_and_retry_including_reasoning(self):
        c = rp_for().free
        glm = "z-ai/glm-5.3:free"
        self.assertIn(glm, FREE_MODELS)
        c.order = (glm,)
        c.session = MagicMock()
        res = c.session.get.return_value.__aenter__.return_value
        res.status = 200
        res.json = AsyncMock(
            return_value={
                "data": [
                    {"id": c.order[0], "top_provider": {"max_completion_tokens": 4100}}
                ]
            }
        )
        c._send_chat = AsyncMock(
            side_effect=[
                (400, {"error": {"message": "max_tokens must be <= 3,072"}}, {}),
                (200, chat(OUTPUT), {}),
            ]
        )
        body = payload()
        await c._request(body)
        self.assertEqual(
            [call.args[0]["max_tokens"] for call in c._send_chat.await_args_list],
            [4100, 3072],
        )
        self.assertEqual(body["max_output_tokens"], 3400)
        self.assertEqual(
            lower_limit(
                {
                    "message": "maximum context length is 8192 tokens (2048 in the messages, 8000 in the completion)"
                },
                8000,
            ),
            6144,
        )
        self.assertIsNone(
            lower_limit({"message": "too many requests after 300 tokens"}, 1000)
        )

    async def test_gpt_cache_fallback_limits_and_unchanged_payload(self):
        p = dict(
            payload(),
            model="gpt-6-luna",
            max_output_tokens=160000,
            prompt_cache_key="evt-test",
        )
        p["input"] = [
            {"role": "developer", "content": "시스템"},
            {"role": "user", "content": json.dumps({"제목": "공터", "이번턴": 5})},
        ]
        session = MagicMock()
        responses = []
        for status, data in [
            (400, {"error": {"param": "prompt_cache_options"}}),
            (200, result(OUTPUT)),
        ]:
            call = MagicMock()
            res = call.__aenter__.return_value
            res.status = status
            res.json = AsyncMock(return_value=data)
            responses.append(call)
        session.post.side_effect = responses
        await AI(session, "fake", p["model"], RULES)._request(p)
        a, b = [x.kwargs["json"] for x in session.post.call_args_list]
        self.assertIn("prompt_cache_options", a)
        self.assertEqual(a["max_output_tokens"], 128000)
        self.assertEqual(b["max_output_tokens"], 128000)
        self.assertNotIn("prompt_cache_options", b)
        self.assertNotIn("prompt_cache_key", b)
        self.assertEqual(b["input"], p["input"])
        self.assertEqual(p["max_output_tokens"], 160000)
        self.assertEqual(
            gpt_request(dict(p, max_output_tokens=3000))["max_output_tokens"], 3000
        )
        m = gpt_request(dict(p, max_output_tokens=3000, _event_max=True))
        self.assertEqual(m["max_output_tokens"], 128000)
        self.assertNotIn("_event_max", m)


class LiveEdits(EventCase):
    async def test_paused_live_and_paged_text_edit(self):
        e = await self.draft()
        await self.en.click(self.i, e.eid, e.version, "accept")
        await self.run_one(e.eid)
        self.t = START
        self.rp.free._request = AsyncMock(return_value=result(OUTPUT))
        e = await self.run_one(e.eid)
        await self.en.revise(self.i, e.eid)
        panel = self.i.edit_original_response.await_args.kwargs["view"]
        self.assertIn("fields", [x.action for x in panel.children])
        await self.en.pause(self.i, e.eid)
        panel = self.i.edit_original_response.await_args.kwargs["view"]
        self.assertIn("layout", [x.action for x in panel.children])
        await self.en.click(self.i, e.eid, 0, "edit")
        m = self.i.response.send_modal.await_args.args[0]
        self.assertEqual(m.children[3].default, e.plot)
        body = ("한😀글" * 3000) + "끝"
        await self.en.revise(self.i, e.eid, 스토리=body)
        n = await self.db.get(e.eid)
        self.assertTrue(n.suspended_at)
        chunks = segments(body)
        self.assertGreater(len(chunks), 2)
        self.assertEqual("".join(chunks), body)
        await self.en.click(self.i, e.eid, 0, "fields")
        self.assertIsInstance(
            self.i.response.send_message.await_args.kwargs["view"], TextPicker
        )
        m = TextEditor(n, "스토리", page=1)
        self.assertEqual(m.children[0].default, chunks[1])
        other = TextEditor(n, "스토리", page=0)
        await self.en.revise(self.i, e.eid, 대사줄=5)
        m.children[0]._value = "바꾼 부분"
        await m.on_submit(self.i)
        updated = await self.db.get(e.eid)
        self.assertEqual(updated.plot, chunks[0] + "바꾼 부분" + "".join(chunks[2:]))
        self.assertEqual(updated.speech_lines, 5)
        other.children[0]._value = "옛 창"
        with self.assertRaises(UpdatedPanel):
            await other.on_submit(self.i)
        await self.en.click(self.i, e.eid, 0, "layout")
        m = self.i.response.send_modal.await_args.args[0]
        for box, value in zip(m.children, ["자동", "0", "최대"], strict=True):
            box._value = value
        await m.on_submit(self.i)
        n = await self.db.get(e.eid)
        self.assertEqual((n.indent, n.style_mode, n.output_tokens), (0, "자동", -1))
        self.assertTrue(n.suspended_at)
        await self.en.resume(self.i, e.eid)
        self.assertIn(
            "edit",
            [
                x.action
                for x in self.i.edit_original_response.await_args.kwargs[
                    "view"
                ].children
            ],
        )

    async def test_registered_address_is_image_only_in_both_flows(self):
        e = await self.draft()
        url = "https://example.org/night.jpg"
        await self.en.photos(self.i, "도시", 주소=url)
        key = next(iter(self.en.candidates))
        with self.assertRaises(Notice):
            picture_option(url, self.en.api.photos)
        await self.en.photo_manage(self.i, "인물 없는 사진 승인", int(key))
        await self.en.revise(self.i, e.eid, 지문사진=url)
        e = await self.db.get(e.eid)
        self.assertEqual(e.scene_art, key)
        self.assertEqual(picture_option("#" + key, self.en.api.photos), key)
        pics = self.en.pictures
        pics.cfg.update(scope="전체", every=1)
        r = NS(turns=2)
        s = NS(turns=2, channel=self.forum, scene_art=key)
        for args in (
            await pics.event(self.forum, e, r, {}),
            await pics.npc(s, {}),
            self.en.api.art(self.forum, "도시"),
        ):
            d = args["embed"].to_dict()
            self.assertEqual(d["image"]["url"], url)
            self.assertFalse(
                {"description", "title", "url", "author", "footer", "fields"} & d.keys()
            )
        pending = {
            "picture": "번개",
            "messages": [("가람", "고개를 숙인다."), ("가람", "번개가 내려친다.")],
        }
        self.en.api.photos["11"] = {"tag": "번개", "url": url, "source": "주소 등록"}
        e.scene_art = "11"
        self.assertEqual(pics.message_index(e, r, pending), 1)
        e.scene_art = key
        await self.en.photo_manage(self.i, "승인 취소", int(key))
        self.assertEqual(await pics.npc(s, {}), {})
        self.assertEqual(await pics.event(self.forum, e, r, {}), {})
