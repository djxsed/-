"""실제 디스코드와 AI에 연결하지 않고 장면·이미지·채팅 범위 검사."""

from datetime import datetime
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock

import discord

from ai import Notice
from operations.chat_summary import endpoint, summarize
from roleplay.artwork import Pictures
from roleplay.event_ai import KST, Director
from roleplay.event_engine import event_dialogue
from roleplay.event_scene import voice_hints
from roleplay.event_style import format_parts
from roleplay.play import actors, free_scene
from roleplay.providers import FREE_MODEL
from test_dual import chat, rp_for
from test_event_live import role, scene
from test_events import OUTPUT, result
from test_npc import make_scene


class SceneTests(IsolatedAsyncioTestCase):
    def test_order_effect_and_limits(self):
        e, _ = scene()
        e.action_lines = e.speech_lines = 1
        text = "\n".join(
            format_parts(
                e,
                "〔순서:대행대행〕지붕이 무너진다.\n그가 뛰어오른다.",
                "비켜!!\n출구로 가!",
            )
        )
        self.assertNotIn("순서", text)
        self.assertTrue(text.startswith("## "))
        self.assertIn(chr(96) + "쿠르르릉—!" + chr(96), text)
        positions = [text.index(w) for w in ("비켜", "지붕", "출구", "뛰어")]
        self.assertEqual(sorted(positions), positions)
        e.style_mode = "직접"
        self.assertNotIn("쿠르르", str(format_parts(e, "지붕이 무너진다.", "비켜!!")))

    def test_hints_do_not_copy_unreleased_profile(self):
        e, _ = scene()
        e.cast["가람"]["info"] = "말투는 반말, 능글맞은 성격. 비공개 목표는 비밀."
        self.assertEqual(voice_hints(e.cast, ["가람"]), {"가람": ["반말", "능글"]})

    async def test_extra_stays_between_originals(self):
        e, r = scene()
        rp = rp_for()
        turn = dict(
            OUTPUT,
            roles=[
                role("가람", "그가 손잡이를 잡아챈다."),
                role("가람", speech="같이 가!"),
            ],
        )
        second = {
            "additions": [
                {"after": 1, "action": "〔순서:대행〕문이 열린다.", "speech": "비켜!!"},
                {"after": 2, "action": "비공개 목표는 비밀이다.", "speech": ""},
            ]
        }
        rp.free._post = AsyncMock(
            side_effect=[(200, chat(turn), {}), (200, chat(second), {})]
        )
        out = await Director(rp).turn(
            e, r, [{"화자": "A", "지문": "따라간다."}], False, 300
        )
        self.assertEqual(
            [x["speech"] for x in out["roles"]], ["", "비켜!!", "같이 가!"]
        )
        self.assertNotIn("비공개", str(out))
        self.assertNotIn("순서", str(event_dialogue(e, r, out, False)))
        self.assertEqual(rp.free._post.await_count, 2)
        self.assertTrue(
            all(c.args[0]["model"] == FREE_MODEL for c in rp.free._post.await_args_list)
        )

    async def test_extra_error_preserves_first(self):
        rp = rp_for()
        e, r = scene()
        roles = [role("가람", "문이 열린다."), role("가람", speech="같이 가!")]
        rp.free._request = AsyncMock(
            side_effect=[result(dict(OUTPUT, roles=roles)), TimeoutError()]
        )
        out = await Director(rp).turn(e, r, [], False, 600)
        self.assertEqual(out["roles"], roles)
        self.assertEqual(rp.free._request.await_count, 2)

    async def test_long_npc_split(self):
        s = make_scene()
        s.model = FREE_MODEL
        s.cast = actors("가람/2/1,정호/1/2", 1, 1)
        ask = AsyncMock(
            side_effect=[
                result(
                    {
                        "npc_1": {
                            "act": ["〔순서:대행대〕철문을 민다."],
                            "say": ["비켜!", "열렸어!"],
                        },
                        "note": "문 앞",
                    }
                ),
                result(
                    {
                        "npc_2": {
                            "act": ["달려온다.", "문 안으로 비킨다."],
                            "say": ["왜?"],
                        },
                        "note": "문 개방",
                    }
                ),
            ]
        )
        response = await free_scene(s, s.payload("서둘러."), ask)
        text, note = s.render(response)
        self.assertLess(text.index("비켜!"), text.index("철문"))
        self.assertLess(text.index("철문"), text.index("열렸어!"))
        self.assertIn("정호", text)
        self.assertIn("같은_턴_앞부분", ask.await_args.args[0]["input"][1]["content"])
        self.assertEqual(note, "문 개방")

    async def test_effect_wins_over_saved_city(self):
        e, r = scene()
        ch = Mock()
        bot = NS(tree=Mock(), server=Mock())
        p = Pictures(
            NS(
                bot=bot,
                rp=rp_for(),
                api=NS(
                    photos={
                        "12": {"tag": "도시", "url": "https://example.org/city.jpg"}
                    }
                ),
            )
        )
        url = "https://example.org/shards.jpg"
        p.find = AsyncMock(return_value=[{"tag": "파편", "url": url}])
        pending = {
            "picture": "도시",
            "messages": [["", "거리다."], ["가람", "파편이 날아든다."]],
        }
        self.assertEqual(p.message_index(e, r, pending), 1)
        self.assertEqual((await p.event(ch, e, r, pending))["embed"].image.url, url)
        p.find.assert_awaited_once_with("파편", automatic=True)
        s = make_scene()
        response = result(
            {"npc_1": {"say": [], "act": ["파편이 튄다."]}, "picture": "도시"}
        )
        self.assertEqual((await p.npc(s, response))["embed"].image.url, url)
        p.cfg["mode"] = "승인만"
        self.assertEqual(
            (await p.event(ch, e, r, pending))["embed"].image.url,
            "https://example.org/city.jpg",
        )
        self.assertEqual(p.find.await_count, 2)


class RangeTests(IsolatedAsyncioTestCase):
    def test_time_and_id(self):
        value = "2026-12-27 06:00"
        self.assertEqual(
            endpoint(value, 1, 2, end=True) - endpoint(value, 1, 2) + 1, 60000 << 22
        )
        self.assertEqual(
            endpoint("2026-12-27", 1, 2, end=True) - endpoint("2026-12-27", 1, 2) + 1,
            86400000 << 22,
        )
        with self.assertRaises(Notice):
            endpoint("https://discord.com/channels/1/3/1586457637271376019", 1, 2)

    async def test_range_privacy_and_inclusive_limits(self):
        reader = AsyncMock(return_value="두 사람이 이동한다.")
        ops = NS(gid=1, router=NS(read_brief=reader))
        i = NS(guild_id=1, user=NS(id=42))
        allowed = NS(view_channel=True, read_message_history=True)
        origin = 1586457637271376019

        async def history(**kw):
            self.assertEqual(kw["after"].id, origin - 1)
            self.assertEqual(kw["before"].id, origin + 3)
            for j, text in enumerate(
                ["제외", "입장", "비밀번호 secret", "퇴장", "제외"]
            ):
                yield NS(
                    id=origin + j - 1,
                    content=text,
                    type=discord.MessageType.default,
                    webhook_id=None,
                    author=NS(id=502, bot=False),
                    created_at=datetime.now(KST),
                )

        ch = NS(
            guild=NS(id=1, me=NS(id=13)),
            id=2,
            permissions_for=lambda m: allowed,
            history=history,
        )
        report = await summarize(ops, i, ch, str(origin), str(origin + 2))
        self.assertIn("2/3건", report)
        self.assertNotIn("secret", str(reader.await_args))
        self.assertNotIn("제외", str(reader.await_args.args[1]))
        self.assertEqual(reader.await_args.kwargs["model"], FREE_MODEL)
        allowed.view_channel = False
        with self.assertRaises(Notice):
            await summarize(ops, i, ch)
        reader.assert_awaited_once()
