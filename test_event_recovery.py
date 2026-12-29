"""실제 Discord·AI를 호출하지 않는다. 통합 시험은 격리된 TEST_PG_DSN에서만 실행한다."""

import json
from dataclasses import asdict
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, patch

import discord
from test_dual import chat, rp_for
from test_events import CFG, OUTPUT, PLOT, START, EventCase, comment, result, sf

from ai import Notice
from roleplay.event_ai import TURN, routed
from roleplay.event_engine import PAUSED, new_event
from roleplay.event_routes import auto_forum_name
from roleplay.event_scene import public_turn, select_leads
from roleplay.event_store import Event, Room
from roleplay.providers import FREE_MODEL, FREE_MODELS, FREE_ROUTER, normalize

PLACE = "헌티드-아카데미 채널 안에서 포스트 생성"
REAL = "하람고등학교 운동장"
CUE = dict(
    focus="가람",
    support="정호",
    trigger="",
    beat="바닥에 손을 짚는다.",
    voice="가쁜 숨",
)
SECRET = "아직 드러나지 않은 장치의 암호는 밤하늘"


def payload():
    return {
        "model": FREE_MODEL,
        "input": [{"content": "장면"}, {"content": "{}"}],
        "text": {"format": {"name": "event_turn", "schema": TURN}},
        "max_output_tokens": 3400,
    }


class Validation(IsolatedAsyncioTestCase):
    def test_old_json_and_place_instructions(self):
        e = new_event(CFG, "스탠다드", **PLOT)
        e.rooms = [Room(417, "정문", ["가람"], after=511, failures=3, retry=PAUSED)]
        raw = asdict(e)
        for k in (
            "suspended_at",
            "model_locked",
            "relocation",
            "auto_scene",
            "paused_seconds",
            "active_thread",
        ):
            raw.pop(k)
        for k in ("source", "failed_at", "focus", "cue", "public_log"):
            raw["rooms"][0].pop(k)
        old = Event.load(json.dumps(raw))
        self.assertEqual((old.rooms[0].after, old.rooms[0].retry), (511, PAUSED))
        self.assertEqual(auto_forum_name(PLACE), "헌티드-아카데미")
        self.assertIsNone(auto_forum_name(REAL))

    async def test_repair_only_event_and_zero_price_rotation(self):
        rp = rp_for()
        c = rp.free
        ok = {
            "roles": [{"name": "가람", "action": "팔을 든다."}],
            "minutes": "7분",
            "finished": "false",
        }
        with self.assertRaises(ValueError):
            normalize(chat(ok), TURN)
        c._post = AsyncMock(
            side_effect=[
                (200, chat({"roles": "잘못된 값"}), {}),
                (200, chat(ok), {}),
            ]
        )
        res = await c._request(payload())
        self.assertEqual(res["_model"], FREE_MODELS[1])
        body = json.loads(res["output"][0]["content"][0]["text"])
        self.assertFalse(body["finished"])
        self.assertEqual(body["minutes"], 7)
        self.assertEqual(body["branches"], [])
        self.assertEqual(body["roles"][0]["speech"], "")
        self.assertTrue(
            all(call.args[1].endswith(":free") for call in c._post.await_args_list)
        )

    async def test_cutoff_refusal_and_bad_json_never_post(self):
        c = rp_for().free
        duplicate = chat({})
        duplicate["choices"][0]["message"]["content"] = (
            '{"narration":"a","narration":"b"}'
        )
        c._post = AsyncMock(
            side_effect=[
                (200, chat(OUTPUT, "length"), {}),
                (200, duplicate, {}),
                (200, chat({"roles": SECRET}), {}),
            ]
        )
        with self.assertRaisesRegex(Notice, "roles") as err:
            await c._request(payload())
        self.assertNotIn(SECRET, str(err.exception))
        self.assertEqual(c._post.await_count, 3)
        c._post = AsyncMock(return_value=(200, chat(OUTPUT), {}))
        # 세 정상 후보를 모두 시도했어도 다음 요청은 예비 모델부터 시작하지 않는다.
        self.assertEqual((await c._request(payload()))["_model"], FREE_MODELS[0])

    async def test_global_rate_limit_and_exact_model(self):
        c = rp_for().free
        c._post = AsyncMock(
            return_value=(
                429,
                {"error": {"metadata": {"limit_source": "openrouter_free_tier_daily"}}},
                {},
            )
        )
        with self.assertRaisesRegex(Notice, "한도"):
            await c._request(payload())
        c._post.assert_awaited_once()
        c.order = (FREE_MODELS[3],)
        c._post = AsyncMock(return_value=(200, chat({"roles": "잘못"}), {}))
        with self.assertRaisesRegex(Notice, "검증"):
            await c._request(payload())
        c._post.assert_awaited_once()

    async def test_no_routing_guess(self):
        c = rp_for().free
        p = payload()
        p["text"]["format"]["schema"] = routed(TURN, {"F1": 1, "F2": 2})
        c._post = AsyncMock(
            return_value=(
                200,
                chat(dict(OUTPUT, branches=[dict(place="정문", leads=[], intro="길")])),
                {},
            )
        )
        result = await c._request(p)
        turn = json.loads(result["output"][0]["content"][0]["text"])
        self.assertEqual(turn["branches"], [])
        self.assertEqual(turn["roles"], OUTPUT["roles"])
        self.assertFalse(turn["finished"])
        c._post.assert_awaited_once()

    def test_actor_trigger_and_public_filter(self):
        e = new_event(CFG, "스탠다드", **PLOT)
        r = Room(17, REAL, list(e.cast), after=3, turns=1)
        lines = [{"지문": "정호 쪽으로 창이 날아든다."}]
        self.assertEqual(select_leads(CUE, r.leads, r, lines), ["가람"])
        pair = select_leads(
            dict(CUE, trigger="정호 쪽으로 창이 날아든다."), r.leads, r, lines
        )
        self.assertEqual(pair, r.leads)
        output = public_turn(
            e,
            r,
            dict(OUTPUT, narration="최종 목적은 세계 독재다."),
            pair,
            lines,
            False,
            True,
        )
        self.assertEqual([role["name"] for role in output["roles"]], pair)
        self.assertFalse(output["extras"] or output["narration"])
        filtered = public_turn(
            e,
            r,
            dict(
                OUTPUT,
                roles=[dict(name="가람", action="최종 목적은 비공개", speech="")],
            ),
            pair,
            lines,
            False,
            True,
        )
        self.assertFalse(filtered["roles"])
        self.assertEqual(filtered["narration"], OUTPUT["narration"])
        self.assertNotIn("비공개", str(filtered))

    async def test_event_12_late_actor_and_moves(self):
        from test_event_live import scene

        from roleplay.event_ai import Director, cast_of
        from roleplay.event_engine import event_dialogue

        e, r = scene()
        e.eid, e.model_locked, e.plot = 12, True, "비공개 연출"
        e.cast = cast_of("검은 안개,노란 안개")
        r.leads = list(e.cast)
        r.forum = 17
        catalog = {"F1": NS(id=17, name="도시"), "F2": NS(id=19, name="학교")}
        rp = rp_for()
        rp.free._post = AsyncMock(
            side_effect=[
                (200, chat(dict(focus="검은 안개", beat="검은 안개가 문을 연다.")), {}),
                (
                    200,
                    chat(
                        dict(
                            roles=[
                                {
                                    "name": "노란안개",
                                    "action": ["계단에서 뛰어든다.", "길을 막는다."],
                                }
                            ],
                            branches=[
                                dict(
                                    place="옥상",
                                    leads=["노란안개", "노란 안개", "다른 방"],
                                ),
                                dict(place="정문", leads=["노란 안개"]),
                                dict(place="옥상", leads="검은 안개"),
                                dict(place="운동장", leads=["검은 안개"]),
                                dict(place="<#1234>", leads=[]),
                                dict(place="지하", leads=[], forum="F100"),
                            ],
                            finished=True,
                            picture="모름",
                            pace="기타",
                            extra="무시",
                        )
                    ),
                    {},
                ),
            ]
        )
        out = await Director(rp).turn(
            e, r, [{"화자": "학생", "지문": "문을 연다."}], False, 500, catalog
        )
        pending = event_dialogue(e, r, out, False)
        self.assertEqual(pending["messages"][0][0], "노란 안개")
        self.assertEqual(len(pending["branches"]), 1)
        self.assertEqual(pending["branches"][0]["leads"], ["노란 안개", "검은 안개"])
        self.assertEqual(pending["branches"][0]["target_forum"], 17)
        self.assertFalse(pending["done"])
        self.assertEqual(rp.free._post.await_count, 2)

    async def test_free_compact_turn_and_npc(self):
        from test_npc import make_scene

        from roleplay.providers import chat_request

        p = payload()
        p["input"][1]["content"] = json.dumps(
            {"현재_장소": "도심 공터", "현재_주연": ["검은 안개"]}
        )
        c = rp_for().free
        c._post = AsyncMock(
            side_effect=[
                (200, chat(OUTPUT, "length"), {}),
                (200, chat({}), {}),
                (200, chat({"roles": "오류"}), {}),
                (200, chat({"narration": "지하실 문이 열렸다."}), {}),
            ]
        )
        out = await c._request(p)
        self.assertIn("지하실 문이 열렸다.", out["output"][0]["content"][0]["text"])
        compact, mid = c._post.await_args.args
        self.assertNotIn(
            "branches", chat_request(compact, mid)["messages"][0]["content"]
        )
        self.assertEqual(
            [call.args[1] for call in c._post.await_args_list],
            [*FREE_MODELS[:3], FREE_ROUTER],
        )
        for call in c._post.await_args_list:
            body = chat_request(*call.args)
            self.assertEqual(set(body["provider"]["max_price"].values()), {0})
        s = make_scene()
        s.model = FREE_MODEL
        c._post = AsyncMock(
            side_effect=[
                (200, chat({}), {}),
                (200, chat({"npc_1": {"say": "문이 열렸어."}}), {}),
            ]
        )
        answer, note = s.render(await c._request(s.payload("열어 줘.")))
        self.assertIn("문이 열렸어.", answer)
        self.assertTrue(note)


class Recovery(EventCase):
    def scene(self, p):
        kind = p["text"]["format"]["name"]
        data = json.loads(p["input"][1]["content"])
        self.payloads.append((kind, data))
        if kind == "event_location":
            return result({"place": REAL})
        if kind == "event_beat":
            return result(CUE)
        if kind == "event_turn":
            return result(
                dict(
                    OUTPUT,
                    narration="최종 목적은 세계 독재라고 밝힌다.",
                    extras=[{"name": "엑스트라", "body": "응답"}],
                )
            )
        raise AssertionError(kind)

    async def legacy(self):
        e = await self.draft()
        await self.en.click(self.i, e.eid, e.version, "accept")
        e = await self.run_one(e.eid)
        self.forum.name = "헌티드-아카데미"
        async with self.db.claim(e.eid) as (e, save):
            e.state = "live"
            e.place = PLACE
            e.plot = SECRET
            e.panel = False
            e.participants = [177, 192]
            e.checked = [177]
            e.performed = ["가람"]
            r = e.rooms[0]
            r.place = PLACE
            r.recent = "가람 손을 내민다."
            r.note = "기억 " + SECRET
            r.turns = 1
            r.after = sf(START)
            r.deadline = START + 420
            r.retry = PAUSED
            r.failures = 3
            self.chans[r.thread].comments = [
                comment(sf(START + 15), "손을 잡는다."),
                comment(sf(START + 430), "늦은 댓글"),
            ]
            await save()
        self.rp.free._request.side_effect = self.scene
        self.payloads = []
        self.t = START + 4500
        await self.en.open()
        return e

    async def test_resume_legacy_move_across_restart_same_signup(self):
        e = await self.legacy()
        old = e.rooms[0]
        self.assertNotIn(e.eid, await self.db.due())
        await self.en.resume(self.i, e.eid, 모델="무료")
        await self.en.open()
        n = await self.run_one(e.eid)
        self.assertEqual(
            (n.eid, n.episode, n.recruitment, n.participants),
            (e.eid, 1, e.recruitment, [177, 192]),
        )
        self.assertEqual(n.end - self.t, e.end - old.deadline)
        self.assertEqual(n.state, "live")
        self.assertEqual(len(n.rooms), 1)
        r = n.rooms[0]
        self.assertNotEqual(r.thread, old.thread)
        self.assertEqual((r.place, r.turns, n.checks, r.source), (REAL, 2, 1, {}))
        self.assertEqual(n.signup, r.anchor)
        self.assertEqual(await self.db.owner(r.thread), n.eid)
        self.assertIsNone(await self.db.owner(old.thread))
        orig = " ".join(m.content for m in self.chans[old.thread].messages.values())
        self.assertIn(f"/{r.thread}/{r.anchor}", orig)
        board = self.news.messages[n.recruitment].edit.await_args.kwargs
        self.assertTrue(
            any(
                f"/{r.thread}/{r.anchor}" in (getattr(b, "url", "") or "")
                for b in board["view"].children
            )
        )
        self.assertEqual(
            [x[0] for x in self.payloads],
            ["event_location", "event_beat", "event_turn"],
        )
        plan, writing = self.payloads[-2][1], self.payloads[-1][1]
        self.assertIn(SECRET, plan["큰_이야기"])
        self.assertNotIn(SECRET, json.dumps(writing, ensure_ascii=False))
        self.assertEqual(writing["현재_주연"], ["가람"])
        self.assertEqual([m["지문"] for m in writing["이번_지문"]], ["손을 잡는다."])
        self.assertEqual(
            [m.kwargs["username"] for m in self.hook.send.await_args_list], ["가람"]
        )
        self.assertNotIn(
            "독재", str([m.content for m in self.chans[r.thread].messages.values()])
        )
        await self.run_one(e.eid)
        self.hook.send.assert_awaited_once()

    async def test_pinned_free_overrides_paid_router_without_unpausing(self):
        e = await self.legacy()
        self.bot.ops.cfg["model_event"] = {
            "auto": True,
            "main": "gpt-6-luna",
            "backup": "gpt-6-luna",
        }
        paid = self.rp.clients["gpt-6-luna"]
        paid._request = AsyncMock(side_effect=AssertionError("paid"))
        await self.en.change_model(self.i, e.eid, "무료")
        n = await self.db.get(e.eid)
        self.assertEqual(n.rooms[0].retry, PAUSED)
        self.assertTrue(n.model_locked)
        await self.en.resume(self.i, e.eid, 남은분=120, 장소=REAL, 포럼=self.forum)
        n = await self.run_one(e.eid)
        self.assertEqual(n.end, self.t + 7200)
        self.assertEqual(n.rooms[0].turns, 2)
        paid._request.assert_not_awaited()
        self.assertEqual(self.bot.ops.cfg["model_event"]["main"], "gpt-6-luna")

    async def test_no_placeholder_until_start(self):
        self.forum.name = "헌티드-아카데미"
        await self.en.standard(
            self.i,
            "겨울",
            "흰 눈이 쌓였다.",
            "2027-01-01 19:00",
            "2027-01-01 21:30",
            PLACE,
            "가람,정호",
            SECRET,
        )
        e = (await self.db.active())[0]
        await self.en.click(self.i, e.eid, e.version, "accept")
        n = await self.run_one(e.eid)
        self.assertEqual(n.rooms, [])
        self.assertTrue(n.recruitment)
        self.forum.create_thread.assert_not_awaited()
        self.assertNotIn("포스트 생성", self.news.messages[n.recruitment].content)
        self.rp.free._request.side_effect = self.scene
        self.t = START
        n = await self.run_one(e.eid)
        self.assertEqual(n.rooms[0].place, REAL)
        self.assertEqual(n.rooms[0].turns, 1)
        self.assertEqual(n.performed, ["가람"])
        self.assertIn(REAL, self.forum.create_thread.await_args.kwargs["name"])
        self.assertEqual(self.news.send.await_count, 1)

    async def test_pause_resume_preserves_open_window(self):
        e = await self.begin()
        self.t += 30
        await self.en.pause(self.i, e.eid)
        self.assertIsNone((await self.db.get(e.eid)).alarm())
        self.t += 7200
        await self.en.open()
        self.assertNotIn(e.eid, await self.db.due())
        await self.en.resume(self.i, e.eid)
        new = await self.run_one(e.eid)
        self.assertEqual(new.end, e.end + 7200)
        for a, b in zip(e.rooms, new.rooms):
            self.assertEqual(b.deadline, a.deadline + 7200)
            self.assertEqual(a.after, b.after)
        with self.assertRaises(Notice):
            await self.en.resume(self.i, e.eid)

    async def test_relocation_network_failure_uses_one_post(self):
        e = await self.legacy()
        source = self.chans[e.rooms[0].thread]
        send = source.send.side_effect

        async def lost(content, **opts):
            await send(content, **opts)
            source.send.side_effect = send
            raise OSError()

        source.send.side_effect = lost
        await self.en.resume(self.i, e.eid, 장소=REAL)
        await self.en.run(e.eid)
        n = await self.db.get(e.eid)
        self.assertTrue(n.retry and n.relocation)
        self.assertEqual(n.signup, e.signup)
        self.assertFalse(n.rooms[-1].linked)
        self.t += 61
        await self.en.open()
        n = await self.run_one(e.eid)
        self.assertEqual(self.forum.create_thread.await_count, 2)
        self.assertEqual(
            sum("이어서 진행" in m.content for m in source.messages.values()), 1
        )
        self.assertEqual(n.rooms[0].turns, 2)
        self.assertEqual(n.recruitment, e.recruitment)

    async def test_legacy_deleted_post_preserves_signups(self):
        e = await self.legacy()
        old = e.rooms[0]
        self.chans.pop(old.thread)
        self.bot.fetch_channel = AsyncMock(
            side_effect=discord.NotFound(NS(status=404, reason="gone"), "gone")
        )
        await self.en.resume(self.i, e.eid, 장소=REAL, 삭제확인=True, 남은분=60)
        n = await self.run_one(e.eid)
        self.assertFalse(n.relocation)
        self.assertEqual(n.participants, e.participants)
        self.assertEqual(n.recruitment, e.recruitment)
        self.assertEqual(n.rooms[0].turns, 2)

    async def test_resume_denies_nonadmin_and_paid_choice_preserves_room(self):
        e = await self.legacy()
        self.i.user.guild_permissions.administrator = False
        with self.assertRaises(Notice):
            await self.en.resume(self.i, e.eid)
        self.i.user.guild_permissions.administrator = True
        with patch.dict("os.environ", {"EVENT_ALLOW_PAID": "0"}):
            await self.en.change_model(self.i, e.eid, "하위")
            updated = await self.db.get(e.eid)
            self.assertEqual(updated.model, "gpt-6-luna")
            self.assertTrue(updated.model_locked)
        self.assertEqual(e.rooms, (await self.db.get(e.eid)).rooms)

    async def test_failed_generation_cache_and_move_next_turn(self):
        e = await self.legacy()
        await self.en.resume(self.i, e.eid, 장소=REAL)
        await self.run_one(e.eid)
        n = await self.db.get(e.eid)
        origin = n.rooms[0]
        self.chans[origin.thread].comments = [
            comment(sf(self.t + 30), "정문으로 달려간다.")
        ]
        self.t = origin.deadline + 5
        self.payloads = []

        def respond(p):
            if p["text"]["format"]["name"] == "event_turn":
                raise Notice("무료 응답 검증 실패")
            return self.scene(p)

        self.rp.free._request.side_effect = respond
        await self.en.run(e.eid)
        n = await self.db.get(e.eid)
        self.assertTrue(n.rooms[0].cue)
        self.assertEqual(n.rooms[0].after, origin.after)
        before = len(self.payloads)
        await self.en.open()

        def move(p):
            if p["text"]["format"]["name"] == "event_turn":
                return result(
                    dict(
                        OUTPUT,
                        branches=[
                            dict(
                                place="정문",
                                leads=["가람"],
                                picture="없음",
                                forum="F1",
                                intro="정문으로 달려간다.",
                            )
                        ],
                        finished=True,
                    )
                )
            return self.scene(p)

        self.rp.free._request.side_effect = move
        self.t += 61
        n = await self.run_one(e.eid)
        self.assertEqual(len(self.payloads), before)
        self.assertEqual(len(n.rooms), 2)
        first, second = n.rooms
        self.assertTrue(first.done)
        self.assertTrue(second.linked)
        self.assertEqual(n.active_thread, second.thread)
        self.assertTrue(second.entry)
        self.assertIn("가람", second.leads)
        self.assertIn("정호", second.leads)
        self.assertNotIn(
            "정호",
            " ".join(m.content for m in self.chans[second.thread].messages.values()),
        )
        self.rp.free._request.side_effect = self.scene
        n = await self.run_one(e.eid)
        self.assertEqual(n.rooms[1].turns, 1)
        self.assertFalse(self.payloads[-1][1]["첫_장면"])
        self.assertIn("정문", self.payloads[-1][1]["장소_진입"])

    async def test_lost_webhook_ack_no_duplicate(self):
        e = await self.legacy()

        async def lost(body, **opts):
            thread = opts["thread"]
            message = comment(sf(self.t) + 200, body, proxy=self.hook.id, bot=True)
            message.author.name = opts["username"]
            thread.messages[message.id] = message
            raise OSError()

        self.hook.send.side_effect = lost
        await self.en.resume(self.i, e.eid, 장소=REAL)
        n = await self.run_one(e.eid)
        self.assertIn("sending", n.rooms[0].pending)
        self.t += 61
        await self.en.open()
        n = await self.run_one(e.eid)
        self.hook.send.assert_awaited_once()
        self.assertFalse(n.rooms[0].pending)
        self.assertEqual(n.rooms[0].turns, 2)

    async def test_failed_location_can_be_replaced_manually(self):
        e = await self.legacy()
        await self.en.resume(self.i, e.eid, 모델="무료")
        self.en.ai.location = AsyncMock(side_effect=Notice("장소명 오류"))
        await self.en.run(e.eid)
        failed = await self.db.get(e.eid)
        self.assertTrue(failed.relocation)
        self.assertEqual(failed.signup, e.signup)
        await self.en.resume(self.i, e.eid, 장소=REAL, 남은분=100)
        n = await self.run_one(e.eid)
        self.assertEqual(n.place, REAL)
        self.assertEqual(n.rooms[0].turns, 2)
        self.assertEqual(n.recruitment, e.recruitment)

    async def test_individual_model_only_and_queued_delivery_preserved(self):
        e = await self.legacy()
        async with self.db.claim(e.eid) as (stored, save):
            stored.rooms[0].pending = {"index": 1, "messages": [["가람", "발행 완료"]]}
            await save()
        await self.en.change_model(self.i, e.eid, FREE_MODELS[-1])
        saved = await self.db.get(e.eid)
        self.assertTrue(saved.model_locked)
        self.assertEqual(saved.rooms[0].pending["index"], 1)
        self.assertEqual(saved.rooms[0].retry, PAUSED)
        self.assertEqual(
            self.bot.ops.router.client("event", saved.model).order, (FREE_MODELS[-1],)
        )
        self.rp.free._request.assert_not_awaited()
