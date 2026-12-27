"""실제 서비스 호출 없이 지문·시계·게시 위치를 검증한다. 통합 테스트는 TEST_PG_DSN 전용."""

import json
from dataclasses import asdict
from types import SimpleNamespace as NS
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from test_dual import rp_for
from test_events import CFG, OUTPUT, PLOT, START, EventCase, comment, result, sf
from test_model_hotfix import ops_for

from ai import Notice
from operations.models import local_selection
from roleplay.event_ai import Director, cast_of, ranges
from roleplay.event_discord import input_line
from roleplay.event_engine import event_dialogue, new_event
from roleplay.event_scene import public_turn, select_leads
from roleplay.event_store import Event, Room
from roleplay.event_style import format_parts, signals
from roleplay.event_timing import configure_window, room_alarm, seconds
from roleplay.events import SETTINGS, SettingsEditor, actions
from roleplay.providers import FREE_MODEL, READERS


def role(name, action="", speech=""):
    return {"name": name, "action": action, "speech": speech}


def scene():
    e = new_event(CFG, "스탠다드", **PLOT)
    e.state, e.start, e.end = "live", START, START + 3600
    r = Room(
        100, "운동장", list(e.cast), after=sf(START), turns=2, deadline=START + 420
    )
    e.rooms = [r]
    e.panel = False
    return e, r


class LiveUnit(IsolatedAsyncioTestCase):
    def test_clock_ranges_and_migration(self):
        self.assertEqual(
            ranges("1초,0.5,3-50000"), [(1 / 60, 1 / 60), (0.5, 0.5), (3, 50000)]
        )
        self.assertEqual(seconds(ranges("15-30초")[0][1]), 30)
        self.assertEqual(seconds(ranges("0.01")[0][0]), 1)
        self.assertEqual(ranges("0"), [(0, 0)] * 3)
        for bad in ("-1", "0-1-2", "9초-3초", "1,2", "nan"):
            with self.assertRaises(Notice):
                ranges(bad)
        e, r = scene()
        raw = asdict(e)
        for k in (
            "prewrite",
            "speech_lines",
            "action_lines",
            "batch_size",
            "turn_mode",
            "scene_art",
        ):
            raw.pop(k)
        for k in ("cursor", "check_at", "span", "instant", "preview"):
            raw["rooms"][0].pop(k)
        migrated = Event.load(json.dumps(raw))
        self.assertEqual(migrated.turn_mode, "시간")
        self.assertEqual(migrated.alarm(), r.deadline - 30)
        configure_window(e, r, START, 0)
        self.assertTrue(r.instant)
        self.assertGreater(room_alarm(e, r), START)

    def test_image_input_and_intent(self):
        e, _ = scene()
        m = comment(1, "", bot=True, proxy=784)
        m.attachments = [
            NS(filename="sample.png", content_type="image/png", url="private")
        ]
        line = input_line(m, e, 9)
        self.assertEqual(line["이미지"], 1)
        self.assertNotIn("private", str(line))
        m.content = "// 잡담"
        self.assertIsNone(input_line(m, e, 9))
        m.content = "검을 휘두른다."
        m.webhook_id = 9
        self.assertIsNone(input_line(m, e, 9))
        lines = [
            {"화자": str(i), "지문": text}
            for i, text in enumerate(
                (
                    "“사슴을 찌른다!”",
                    "검을 휘두를 준비를 한다.",
                    "검을 휘두른다.",
                    "발사한다. 위력 4",
                    "이선이 손톱으로 찌른다.",
                    "복부를 무릎으로 후려찬다.",
                )
            )
        ]
        self.assertEqual(signals(lines)["공격후보_행번호"], [3, 4, 5, 6])

    def test_same_speaker_and_multiple_support(self):
        e, r = scene()
        allowed = select_leads(
            {
                "focus": "가람",
                "support": "정호,영희,미배정",
                "trigger": "등장: 문이 열린다",
                "beat": "정호와 영희가 들어온다.",
            },
            [*r.leads, "영희"],
            r,
            [],
        )
        self.assertEqual(allowed, ["가람", "정호", "영희"])
        roles = [role("가람", speech=str(i)) for i in range(6)] + [
            role("타인", "안 돼")
        ]
        out = public_turn(e, r, dict(OUTPUT, roles=roles), ["가람"], [], False, True)
        self.assertEqual(len(out["roles"]), 6)
        self.assertEqual(
            [m[1] for m in event_dialogue(e, r, out, False)["messages"] if m[0]],
            [f'\u3000"{i}"' for i in range(6)],
        )

    def test_actions_and_speech_no_truncation(self):
        e, _ = scene()
        e.action_lines = 2
        e.speech_lines = 1
        parts = format_parts(e, "하나\n둘\n셋\n넷", "첫 줄\n두 번째 줄\n막줄")
        self.assertEqual(len(parts), 4)
        self.assertEqual(parts[0], "-# \u3000하나\n-# \u3000둘")
        self.assertEqual(parts[-1], '\u3000"막줄"')
        e.speech_lines = 100000000
        self.assertEqual(len(format_parts(e, "", "말\n" * 300)), 1)
        label = format_parts(e, "팔을 세운다.〔방어 · 위력 4 · 힘 5〕", "**오너라.**")[
            0
        ]
        self.assertIn("\u3000" + chr(96) + "방어 · 위력 4 · 힘 5" + chr(96), label)
        self.assertIn("**오너라.**", label)

    async def test_combined_combat_and_counters(self):
        rp = rp_for()
        e, r = scene()
        rows = [
            {"화자": "선냐", "지문": "주먹을 내리꽂는다. 힘 6", "이미지": 2},
            {"화자": "카케루", "지문": "검을 들고 휘두른다."},
            {"화자": "벨시르", "지문": "정면에서 낫을 휘두른다."},
            {"화자": "율려", "지문": "사각에 물줄기를 발사한다. 위력 4", "이미지": 1},
        ]
        turn = dict(
            OUTPUT,
            roles=[role("가람", speech="**빈틈을 잘 찾았군.**")],
            combat={
                "actor": "가람",
                "state": "반격",
                "impact": "검과 낫을 받쳐 든 순간 사각을 파고든 물줄기에 가드가 무너진다.〔방어 · 힘 5〕",
                "counter": "밀려난 발을 박고 검을 휘두른다.〔반격 · 위력 4〕",
            },
        )
        rp.free._request = AsyncMock(return_value=result(turn))
        out = await Director(rp).turn(e, r, rows, False, 1000)
        received = json.loads(
            rp.free._request.await_args_list[0].args[0]["input"][1]["content"]
        )
        self.assertEqual(received["장면_단서"]["공격후보_행번호"], [1, 2, 3, 4])
        self.assertEqual(received["장면_단서"]["이미지첨부_행번호"], [1, 4])
        self.assertEqual(received["이번_지문"], rows)
        replies = [
            text for name, text in event_dialogue(e, r, out, False)["messages"] if name
        ]
        self.assertEqual(len(replies), 3)
        self.assertIn("물줄기", replies[0])
        self.assertIn("반격", replies[-1])
        self.assertEqual([x.args[0]["text"]["format"]["name"] for x in rp.free._request.await_args_list], ["event_turn", "event_detail"])

    async def test_disabled_shortens_long_timer_only(self):
        e, r = scene()
        rp = rp_for()
        rows = [{"화자": "A", "지문": "검기를 날린다."}]
        turn = dict(
            OUTPUT,
            roles=[role("정호", speech="젠장.")],
            pace="대형",
            minutes=15,
            combat={
                "actor": "가람",
                "state": "반격불가",
                "impact": "충격에 의식을 잃는다.",
                "counter": "",
            },
        )
        rp.free._request = AsyncMock(return_value=result(turn))
        out = await Director(rp).turn(e, r, rows, False, 1000)
        self.assertTrue(out["short_window"])
        self.assertIn(event_dialogue(e, r, out, False)["minutes"], [3, 4, 5])
        e.timers = "30초"
        self.assertEqual(event_dialogue(e, r, out, False)["minutes"], 0.5)

    async def test_stalled_scene_is_rewritten_without_spoiler(self):
        e, r = scene()
        e.plot = "추격자가 등장한다. 비공개 암호는 abcddd"
        e.cast = cast_of("가람,정호")
        r.recent = (
            "시선을 아래로 내리며 장화 밑에 무게를 싣는다. 입술을 떨며 고개를 든다."
        )
        cue = {
            "focus": "가람",
            "support": "정호",
            "trigger": "등장: 추격자가 도착한다",
            "beat": "가람이 정호를 가리킨다. 정호가 개입한다.",
            "voice": "단호하게",
        }
        before = dict(OUTPUT, roles=[role("가람", r.recent, "저기.")])
        after = dict(
            OUTPUT,
            roles=[
                role(
                    "가람",
                    speech="저기, 정호가 길을 막고 있었어요! 정문 쪽에서 절 쫓아왔어요.",
                ),
                role("정호", "정문을 걷어찬다.", "다들 물러서."),
            ],
        )
        rp = rp_for()
        rp.free._request = AsyncMock(
            side_effect=[result(cue), result(before), result(after)]
        )
        out = await Director(rp).turn(
            e,
            r,
            [
                {"화자": "A", "지문": "누가 그랬어?"},
                {"화자": "B", "지문": "어디서 왔어?"},
            ],
            False,
            500,
        )
        self.assertEqual(len(out["roles"]), 2)
        self.assertNotIn("abcddd", str(rp.free._request.await_args))
        self.assertIn("재작성_필수", str(rp.free._request.await_args))

    async def test_reader_timeout_and_pool_fallback(self):
        rp = rp_for()
        rp.free.session = object()
        router = ops_for(rp).router
        router.ask = AsyncMock(
            side_effect=[
                Notice("504 · 응답 시간 초과"),
                Notice("504 · 응답 시간 초과"),
                {"answer": "재시도 성공"},
            ]
        )
        self.assertEqual(await router.read_brief("진단", {}), "재시도 성공")
        self.assertEqual(
            [c.kwargs["exact"] for c in router.ask.await_args_list],
            [READERS[0], FREE_MODEL, READERS[1]],
        )
        router.ask = AsyncMock(
            side_effect=Notice("OpenRouter 504 · 무료 모델 응답 시간 초과예요.")
        )
        source = {"집계": [3, 2], "자료": ["자료" * 700 + str(i) for i in range(26)]}
        source["자료"][14] += "긴급 정정"
        short = await router.organize("요약", source, focus="긴급")
        self.assertEqual(short, local_selection(source, "긴급"))
        self.assertLess(len(short["자료"]), len(source["자료"]))
        self.assertIn(source["자료"][14], short["자료"])
        self.assertEqual(short["집계"], source["집계"])
        self.assertEqual(router.ask.await_count, 4)
        await router.organize("요약", source, focus="긴급")
        self.assertEqual(router.ask.await_count, 4)
        router.ops.warn.assert_not_called()

    async def test_settings_modal_limits(self):
        e, _ = scene()
        self.assertTrue(set(SETTINGS) <= dict(actions(e)).keys())
        for key in SETTINGS:
            editor = SettingsEditor(e, key)
            self.assertLessEqual(len(editor.children), 5)
            self.assertTrue(
                all(len(x.to_component_dict()["label"]) <= 45 for x in editor.children)
            )


class LiveFlow(EventCase):
    async def one_room(self):
        e = await self.draft()
        await self.en.click(self.i, e.eid, e.version, "accept")
        await self.run_one(e.eid)
        self.t = START
        self.rp.free._request = AsyncMock(
            return_value=result(
                dict(
                    OUTPUT, roles=[role("가람", "문을 연다.", "여기로 와.")], extras=[]
                )
            )
        )
        e = await self.run_one(e.eid)
        self.rp.free._request.reset_mock()
        self.hook.send.reset_mock()
        self.ch = self.chans[e.rooms[0].thread]
        return e

    async def test_prewrite_reuses_after_restart_without_early_posting(self):
        e = await self.one_room()
        r = e.rooms[0]
        self.ch.comments = [comment(sf(START + 3), "관리실로 달려간다.")]
        self.t = r.deadline - 31
        self.assertNotIn(e.eid, await self.db.due())
        self.t += 1
        self.assertIn(e.eid, await self.db.due())
        n = await self.run_one(e.eid)
        self.assertIn("result", n.rooms[0].preview)
        self.assertNotIn(
            "관리실로 달려간다", json.dumps(n.rooms[0].preview, ensure_ascii=False)
        )
        self.assertEqual(n.alarm(), r.deadline)
        self.hook.send.assert_not_called()
        self.rp.free._request.assert_awaited_once()
        await self.en.open()
        self.t = r.deadline
        n = await self.run_one(e.eid)
        self.hook.send.assert_awaited_once()
        self.rp.free._request.assert_awaited_once()
        self.assertEqual(n.rooms[0].turns, 2)
        self.assertFalse(n.rooms[0].preview)

    async def test_prewrite_validates_last_inputs(self):
        e = await self.one_room()
        r = e.rooms[0]
        self.ch.comments = [
            comment(sf(START + 1), "삭제할 댓글"),
            comment(sf(START + 4), "수정 전"),
        ]
        self.t = r.deadline - 30
        await self.run_one(e.eid)
        self.ch.comments = [
            comment(sf(START + 4), "수정 후"),
            comment(sf(r.deadline), "막판 지문"),
            comment(sf(r.deadline + 1), "마감 뒤"),
        ]
        self.t = r.deadline + 3
        n = await self.run_one(e.eid)
        self.assertEqual(self.rp.free._request.await_count, 2)
        data = json.loads(
            self.rp.free._request.await_args.args[0]["input"][1]["content"]
        )
        self.assertEqual(
            [row["지문"] for row in data["이번_지문"]], ["수정 후", "막판 지문"]
        )
        self.hook.send.assert_awaited_once()
        self.assertEqual(n.checks, 2)

    async def test_early_failure_preserves_current_window(self):
        e = await self.one_room()
        r = e.rooms[0]
        self.ch.comments = [comment(sf(START + 1), "진행")]
        self.rp.free._request.side_effect = [Notice("일시 문제"), result(OUTPUT)]
        self.t = r.deadline - 30
        n = await self.run_one(e.eid)
        self.assertEqual(n.rooms[0].after, r.after)
        self.assertEqual(n.rooms[0].retry, 0)
        self.t = r.deadline
        n = await self.run_one(e.eid)
        self.assertEqual(n.rooms[0].turns, 2)
        self.assertEqual(self.rp.free._request.await_count, 2)

    async def test_live_change_after_preview(self):
        e = await self.one_room()
        r = e.rooms[0]
        self.ch.comments = [comment(sf(START + 20), "어디로 가요?")]
        self.t = r.deadline - 30
        await self.run_one(e.eid)
        await self.en.revise(
            self.i,
            e.eid,
            유동성="최상",
            접수시간="90초",
            장소수=0,
            턴방식="시간",
            대사줄=200,
            행동줄=2,
            지문사진="학교",
            선작성=False,
        )
        n = await self.run_one(e.eid)
        self.assertEqual(
            (n.freedom, n.cap, n.speech_lines, n.action_lines), ("최상", 0, 200, 2)
        )
        self.assertFalse(n.rooms[0].preview)
        self.assertEqual(n.rooms[0].after, r.after)
        self.assertEqual(n.rooms[0].deadline, self.t + 90)
        self.assertEqual(n.alarm(), self.t + 90)
        self.assertFalse(n.suspended_at)
        self.assertEqual(n.participants, e.participants)
        self.ch.messages[r.after].edit.assert_awaited_once()
        self.hook.send.assert_not_called()
        self.t += 90
        n = await self.run_one(e.eid)
        self.assertEqual(n.checks, 1)
        self.hook.send.assert_awaited_once()
        self.assertEqual(self.news.send.await_count, 1)

    async def test_message_mode_and_mid_generation_input(self):
        e = await self.one_room()
        await self.en.revise(self.i, e.eid, 턴방식="지문")
        n = await self.run_one(e.eid)
        self.assertEqual(n.rooms[0].deadline, n.end)
        self.rp.free._request.assert_not_called()
        self.t += 20
        first = comment(sf(self.t), "첫 참가")
        first.channel = self.ch
        self.ch.comments.append(first)
        self.en.signal(first)
        self.t += 3
        n = await self.run_one(e.eid)
        self.assertEqual(n.checks, 1)
        # 모델 작성 중, 다음 안내가 게시되기 직전에 온 댓글
        later = comment(sf(self.t) + 1 + (1 << 22), "두 번째 참가")
        later.channel = self.ch
        self.ch.comments.append(later)
        self.t += 4
        n = await self.run_one(e.eid)
        data = json.loads(
            self.rp.free._request.await_args.args[0]["input"][1]["content"]
        )
        self.assertEqual([row["지문"] for row in data["이번_지문"]], ["두 번째 참가"])
        self.assertEqual(n.checks, 2)
        self.t += 50
        await self.run_one(e.eid)
        self.assertEqual(self.rp.free._request.await_count, 2)

    async def test_hybrid_threshold_and_time(self):
        e = await self.one_room()
        self.t += 1
        await self.en.revise(self.i, e.eid, 턴방식="혼합", 묶음수=2, 접수시간="1")
        await self.run_one(e.eid)
        for i in range(2):
            self.t += 5
            m = comment(sf(self.t), "안녕" + str(i))
            m.channel = self.ch
            self.ch.comments.append(m)
            self.en.signal(m)
            self.t += 3
            n = await self.run_one(e.eid)
            self.assertEqual(n.rooms[0].turns, 1 + i)
        self.assertEqual(n.checks, 2)
        self.ch.comments.append(comment(sf(self.t + 20), "시간에 맞춰"))
        self.t = n.rooms[0].deadline
        n = await self.run_one(e.eid)
        self.assertEqual(n.checks, 3)
        self.assertEqual(n.rooms[0].turns, 3)

    async def test_quiet_recruitment_and_live_modal(self):
        e = await self.one_room()
        await self.en.click(self.i, e.eid, e.version, "timing")
        ui = self.i.response.send_modal.await_args.args[0]
        ui.children[0]._value = "상"
        ui.children[1]._value = "30초"
        await ui.on_submit(self.i)
        n = await self.run_one(e.eid)
        self.assertEqual((n.timers, n.freedom), ("30초", "상"))
        await self.en.pause(self.i, e.eid)
        self.t += 60
        await self.en.resume(self.i, e.eid)
        n = await self.run_one(e.eid)
        self.assertEqual(n.rooms[0].after, e.rooms[0].after)
        text = [m.content for m in self.ch.messages.values()]
        self.assertEqual(sum("일시정지" in s for s in text), 1)
        self.assertEqual(sum("진행 재개" in s for s in text), 1)
        self.assertEqual(self.news.send.await_count, 1)
        self.assertNotIn("<@177>", text[-1])

    async def test_registered_image_and_none_tag(self):
        e = await self.one_room()
        r = e.rooms[0]
        self.en.pictures.cfg["every"] = 1
        origin = await self.staff.send("원본")
        self.g.filesize_limit = 12000
        file = NS(
            url="https://cdn.discordapp.com/attachments/3/456/img.png?ex=123",
            size=4433,
            to_file=AsyncMock(return_value="file"),
        )
        origin.attachments = [file]
        self.en.api.photos = {
            "5": {
                "tag": "학교",
                "source": "직접 등록",
                "url": file.url.split("?")[0],
                "artist": "운영진",
                "id": 5,
                "channel": self.staff.id,
                "message": origin.id,
            }
        }
        pending = {"picture": "없음", "messages": [["", "정문에 나타난다."]]}
        self.assertEqual(
            (await self.en.pictures.event(self.ch, e, r, pending))["file"], "file"
        )
        file.to_file.assert_awaited_once()
        e.scene_art = "없음"
        self.assertEqual(await self.en.pictures.event(self.ch, e, r, pending), {})
        e.scene_art = "학교"
        self.en.pictures.cfg["mode"] = "끄기"
        self.assertEqual(await self.en.pictures.event(self.ch, e, r, pending), {})

    async def test_legacy_photo_uses_the_approved_original_only(self):
        e = await self.one_room()
        origin = await self.staff.send("**학교 사진 원본**")
        url = "https://cdn.discordapp.com/attachments/3/42/img.png"
        file = NS(
            url=url + "?ex=updated", size=55, to_file=AsyncMock(return_value="fresh")
        )
        other = NS(
            url="https://cdn.discordapp.com/attachments/3/43/other.png",
            size=10,
            to_file=AsyncMock(),
        )
        origin.attachments = [other, file]
        self.g.filesize_limit = 5120
        self.en.api.photos = {
            "1": {
                "source": "직접 등록",
                "artist": "관리자",
                "id": 1,
                "tag": "학교",
                "url": url,
            }
        }
        self.en.pictures.cfg["every"] = 1
        art = await self.en.pictures.event(
            self.ch, e, e.rooms[0], {"picture": "없음", "messages": [["가람", "정문"]]}
        )
        self.assertEqual(art, {"file": "fresh"})
        other.to_file.assert_not_called()

    async def test_multiple_timed_messages_do_not_overlap_new_opener(self):
        e = await self.one_room()
        await self.en.revise(self.i, e.eid, 턴방식="지문")
        await self.run_one(e.eid)
        notice_count = sum("지문 접수" in m.content for m in self.ch.messages.values())
        for i in range(2):
            self.t += 10
            m = comment(sf(self.t), "지문" + str(i))
            m.channel = self.ch
            self.ch.comments.append(m)
            self.en.signal(m)
            self.t += 3
            n = await self.run_one(e.eid)
            self.assertEqual(n.checks, i + 1)
        self.assertEqual(
            sum("지문 접수" in m.content for m in self.ch.messages.values()),
            notice_count,
        )
        self.assertEqual(self.hook.send.await_count, 2)

    async def test_zero_seconds_is_not_an_infinite_loop(self):
        e = await self.one_room()
        await self.en.revise(self.i, e.eid, 접수시간="0")
        n = await self.run_one(e.eid)
        self.assertGreater(n.alarm(), self.t)
        self.t += 50
        n = await self.run_one(e.eid)
        self.assertGreater(n.alarm(), self.t)
        self.rp.free._request.assert_not_called()

    async def test_manuscript_and_live_commands_registered(self):
        cmd = self.bot.tree.get_command("이벤트", guild=self.bot.server).to_dict(
            self.bot.tree
        )
        for opt in cmd["options"]:
            if opt["name"] in ("스탠다드", "수정"):
                keys = [x["name"] for x in opt["options"]]
                self.assertLessEqual(len(keys), 25)
                self.assertTrue(
                    {"턴방식", "묶음수", "대사줄", "행동줄", "지문사진", "선작성"}
                    <= set(keys)
                )
        body = """[소개] 구조 요청
[시작] 2027-01-01 19:00
[종료] 2027-01-01 20:00
[장소] 학교 정문
[등장인물] 가람,정호
[스토리] 구조한다.
[턴방식] 혼합
[묶음수] 4
[대사줄] 12
[행동줄] 25
[접수시간] 10초,0.5,1200
[지문사진] 섬광
[선작성] 끄기
[장소수] 0""".encode()
        self.g.filesize_limit = 5000
        await self.en.file_event(
            self.i,
            "사건",
            NS(filename="case.txt", size=len(body), read=AsyncMock(return_value=body)),
        )
        e = (await self.db.active())[0]
        self.assertEqual(
            (
                e.turn_mode,
                e.batch_size,
                e.speech_lines,
                e.action_lines,
                e.scene_art,
                e.prewrite,
                e.cap,
            ),
            ("혼합", 4, 12, 25, "섬광", False, 0),
        )


class ExtraChecks(IsolatedAsyncioTestCase):
    def test_photo_impact_uses_environment_without_deciding_player_damage(self):
        from roleplay.event_scene import safe_fragment
        from roleplay.event_style import combat_parts, labeled_move

        rows = [{"화자": "A", "지문": "주먹을 내리꽂는다. 힘 6", "이미지": 1}]
        v = {
            "roles": [role("가람", speech="어림없지.")],
            "combat": {
                "actor": "가람",
                "state": "반격",
                "impact": "반 발 밀린다.",
                "counter": "날을 휘두른다.",
            },
        }
        combat_parts(
            v, ["가람"], signals(rows), rows, closing=False, safe=safe_fragment
        )
        self.assertIn("압력", v["roles"][0]["action"])
        self.assertIn("휘두른다", v["roles"][-1]["action"])
        self.assertIn(
            "〔방어 · 힘 5〕", labeled_move("위력 4의 일격을 막아낸다.", "힘 5")
        )
        self.assertNotIn("위력 6", labeled_move("날을 휘두른다.", "비공개 위력 6"))
        self.assertIn("위력 3", labeled_move("날을 휘두른다.", "힘 5 위력 3"))

    async def test_missing_impact_precedes_the_same_turn_counter(self):
        e, r = scene()
        rp = rp_for()
        rows = [{"화자": "A", "지문": "주먹을 내리꽂는다.", "이미지": 1}]
        combat = {
            "actor": "가람",
            "state": "반격",
            "impact": "",
            "counter": "곧장 검을 휘두른다.",
        }
        turn = {**OUTPUT, "roles": [role("가람", speech="아직이다.")], "combat": combat}
        rp.free._request = AsyncMock(return_value=result(turn))
        out = await Director(rp).turn(e, r, rows, False, 1000)
        self.assertIn("충격", out["roles"][0]["action"])
        self.assertEqual(out["roles"][-1]["action"], combat["counter"])
        self.assertEqual(len(out["roles"]), 3)

    def test_impact_without_a_dialogue_is_valid(self):
        from ai import obj
        from roleplay.event_ai import STR, TURN
        from roleplay.event_format import validate_event

        combat = {
            "actor": "가람",
            "state": "반격불가",
            "impact": "충격에 의식을 잃었다.",
            "counter": "",
        }
        schema = {
            **TURN,
            "properties": {
                **TURN["properties"],
                "combat": obj(**dict.fromkeys(combat, STR)),
            },
            "required": [*TURN["required"], "combat"],
        }
        validate_event(
            {**OUTPUT, "narration": "", "roles": [], "extras": [], "combat": combat},
            {"name": "event_turn", "schema": schema},
            {"현재_주연": ["가람"], "이번_장면의_진행": "결과"},
        )
