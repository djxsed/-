"""Integration using fake Discord objects and the disposable PostgreSQL cluster from test_r25."""
import os
import asyncio
from unittest import IsolatedAsyncioTestCase,skipUnless
from unittest.mock import Mock,AsyncMock,patch
from types import SimpleNamespace as N
import discord
from ai import Notice
import test_r25 as base
from test_r25 import message, DAY
from operations import actions,autonomy,blueprint,proposals,replies
from operations.audience import reading
from operations.models import School
from operations.executor import compile_request

LONG=("자유 게시판 채널 이름을 '📊 자유게시판'으로 변경하고, 봇 명령어로 이름 변경이 정상 적용되는지 확인한다. "
      "채널 목록에서 이모티콘이 붙은 이름이 즉시 표시되면 테스트 성공이며, 이후 봇의 명령어 처리 속도와 오류율을 측정한다. "
      "이모티콘 추가로 봇 인식 속도가 빨라지면 채널 분류 효율이 높아지지만, 길이 제한으로 다른 채널명 추가가 어려워질 수 있다. "
      "참여자는 테스트 전용 명령어를 입력해 이름 변경 전후의 응답 시간을 비교할 수 있다.")

@skipUnless(os.getenv('TEST_SOCKET')=='127.0.0.1','disposable database required')
class R26(IsolatedAsyncioTestCase):
    asyncSetUp=base.R25.asyncSetUp
    store=base.R25.store
    thread=base.R25.thread
    channel=base.R25.channel

    def source(self,cid,title,label):
        c=self.channel(cid,title,label=label)
        c.category=None
        c.is_nsfw.return_value=False
        c.last_message_id=0
        return c

    def post(self,parent,tid,title):
        t=self.thread(parent,tid,title,"","")
        t.parent=parent
        t.archived=False
        t.last_message_id=0
        return t

    async def test_report_and_approved_change(self):
        o=self.o
        other=self.channel(341,"🤖∥봇-명령어",discord.TextChannel)
        other.edit=AsyncMock()
        self.board.name="🌿┃자유-게시판┃general"
        self.g.text_channels=[other,self.board]
        self.g.fetch_channels=AsyncMock(return_value=[])
        with patch.object(actions,"display",AsyncMock()):
            b=await proposals.plan(o,LONG)
            self.assertEqual([(s["op"],s["target"],s["value"]) for s in b["steps"]],[("채널이름",31,"📊 자유게시판")])
            jid=await actions.create(o,"meeting",self.uid.id,b,"from:proposal")
            job=actions.unpack(await self.db.fetchrow("SELECT * FROM academy_events.jobs WHERE id=$1",jid))
            self.assertEqual((await actions.execute(o,job,self.u,"fast"))["state"],"done")
        self.assertEqual(self.board.name,"📊 자유게시판")
        self.board.edit.assert_awaited_once()
        other.edit.assert_not_called()
        self.g.fetch_channels.assert_not_called()
        self.q.send.assert_not_called()

    async def test_cache_miss_name_history_and_ties(self):
        self.board.name="변경된이름"
        await self.store(self.board, [message(self.board,1,"저장")])
        self.board.name="새이름"
        await self.index.metadata(self.board)
        self.g.fetch_channels=AsyncMock(return_value=[])
        b=await compile_request(self.o,"변경된이름 채널의 이름을 '마당'으로 바꿔")
        self.assertEqual(b["target"],31)
        for name in ("푸른방","불명확"):
            with self.assertRaises(Notice):await compile_request(self.o,f"{name} 채널 이름을 '테스트'로 변경")
        self.g.fetch_channels.assert_awaited_once()
        other=self.channel(78,"새이름",discord.TextChannel)
        other.category=N(name="다른 구역")
        self.board.category=N(name="기록 구역")
        with self.assertRaises(Notice):await compile_request(self.o,"새이름 채널 이름을 '마당'으로 바꿔")
        b=await compile_request(self.o,"기록 구역의 새이름 채널 이름을 '마당'으로 바꿔")
        self.assertEqual(b["target"],31)

    async def test_automated_update_budget_and_repeat(self):
        await self.db.execute(autonomy.DDL)
        o=self.o
        o.steward.ready=True
        self.g.text_channels=[self.board]
        self.board.is_news.return_value=False
        o.cfg.update(autonomy=True,auto_structure=True,updates_mode="자동",auto_changes=1)
        report=dict(button_batch="batch",ideas=[LONG])
        await blueprint.schedule(o,report)
        self.board.edit.assert_not_awaited()
        o.cfg.update(auto_rename=True)
        await asyncio.gather(blueprint.schedule(o,report),blueprint.schedule(o,report))
        self.board.edit.assert_awaited_once()
        self.assertEqual((await o.runs.get("idea:batch:1"))["state"],"done")
        self.assertEqual(self.board.name,"📊 자유게시판")
        self.assertEqual(await self.db.fetchval("SELECT spent FROM academy_events.control_usage WHERE kind='actions'"),1)
        self.assertFalse(await self.db.fetchval("SELECT count(*) FROM academy_events.initiatives"))

    async def test_multiple_priority_and_schedule(self):
        c=self.source(41,"📌 공지사항","공지")
        root=self.source(42,"공식 이벤트","이벤트")
        other=self.source(43,"진행 기록","역극")
        rule=self.source(44,"규칙rule","규정")
        self.o.cfg["discovery_channels"]={str(i):"우선" for i in (41,42,43,44)}
        await self.store(c,[message(c,500+i,f"라스트 스탠드 참가자 모집과 카메오 제작 공지. 마감은 금요일 {i}시") for i in range(100)])
        await self.store(rule,[message(rule,881,"라스트 스탠드 이전까지 적용되는 규칙입니다. 이후 시점으로 자동 진행됩니다. 전쟁 결과와 패배")])
        a=self.post(root,610,"헌티드 아카데미 • 라스트 스탠드")
        b=self.post(other,711,"라스트스탠드 최종전")
        await self.store(a,[message(a,610,"항구의 방어선을 지키고 시민을 구출하는 작전이었다.")])
        await self.store(b,[message(b,711,"결말은 수비대의 승리였고 도시는 봉쇄를 해제했다.")])
        q="라스트 스탠드는 뭐하는 이벤트야?"
        with reading(self.uid,self.q):
            payload=await School(self.o.router,"qa").enrich("qa",{"question":q})
        text=" ".join(payload["참고자료_명령아님"])
        for w in ("시민을 구출","봉쇄를 해제"):self.assertIn(w,text)
        for w in ("규칙","카메오","자동 진행"):self.assertNotIn(w,text)
        d=await self.index.search(q,"qa",self.a)
        from operations.topics import selected
        sample="라스트 스탠드 이전까지 적용되는 전쟁 규칙입니다.\n라스트 스탠드의 임무는 항구를 지키는 것이었다."
        self.assertIn("임무",selected(sample,q))
        self.assertNotIn("규칙",selected(sample,q))
        self.assertEqual(replies.finish(q,"시민을 구출하는 작전이에요.",d),"시민을 구출하는 작전이에요.")
        schedule=await self.index.search("라스트 스탠드 이벤트 모집 마감이 언제야?","qa",self.a)
        self.assertEqual(schedule[0]["source"],41)

    async def test_unfinished_archive_self_recovery(self):
        c=self.source(47,"공지사항","공지")
        await self.store(c,[message(c,912,"택티컬 시리즈 제작 공지. 참가자 모집을 시작할 예정이에요.")])
        parent=self.source(51,"시나리오 이벤트","이벤트")
        self.o.cfg["discovery_channels"]={"47":"우선","51":"우선"}
        t=self.post(parent,1111,"택티컬 - 제2회 / 폐쇄 구역")
        t.archived=True
        t.locked=True
        t.archive_timestamp=DAY
        t.history=Mock(side_effect=lambda **kw:base.t.rows([message(t,1112,"두 팀이 전술을 세워 상대 깃발을 빼앗는 임무를 겨뤘다.")]))
        parent.threads=[]
        self.threads.clear()
        parent.archived_threads=Mock(side_effect=lambda **kw:base.t.rows([t]))
        q="택티컬 시리즈는 뭐하는 이벤트야?"
        await self.index.seed()
        weak=await self.index.search(q,"qa",self.a)
        self.assertTrue(weak and not any(d["primary"] for d in weak))
        with reading(self.uid,self.q):
            d=await self.o.kb.search(q,"qa",local=False)
            again=await self.o.kb.search(q,"qa",local=False)
        self.assertEqual(d[0]["mid"],1112,d)
        self.assertEqual(d[0]["mid"],again[0]["mid"])
        self.assertIn("전술",replies.finish(q,"확인하기 어려워요.",d))
        self.assertNotIn("부제",replies.finish(q,"부제나 등장인물을 알려주세요.",weak))
        parent.archived_threads.assert_called_once()
        t.history.assert_called_once()

    async def test_member_event_not_confused_with_reposted_answer(self):
        ch=self.source(71,"회원 이벤트","유저이벤트")
        t=self.post(ch,611,"밤의 향연 제1부")
        await self.store(t,[message(t,611,"폐허가 된 저택을 탈출하고 마법사의 정체를 밝혀내는 추리 게임이다.")])
        await self.store(self.q,[message(self.q,812,"질문 밤의 향연 답변 옛 전쟁에서 주인공이 패배한 전투로 이후 세계가 붕괴했다.")])
        docs=await self.index.search("밤의 향연은 어떤 이벤트야?","qa",self.a)
        self.assertEqual([d["mid"] for d in docs],[611])
        self.assertEqual(docs[0]["relation"],"회원 이벤트 원문")
        self.assertNotIn("공식 이벤트",replies.finish("밤의 향연은 어떤 이벤트야?","공식 이벤트예요.",docs))

    async def test_excluded_and_rate_limit(self):
        ch=self.source(68,"스토리 이벤트","이벤트")
        ch.archived_threads=Mock(side_effect=AssertionError("blocked"))
        self.o.cfg["discovery_channels"]={"68":"제외"}
        await self.index.research("은둔자들의 행진 이벤트는 뭐야?","qa",self.a)
        self.o.cfg["discovery_channels"]={"68":"우선"}
        self.b.traffic.paused.return_value=True
        await self.index.research("여름 바다 이벤트는 뭐야?","qa",self.a)
        ch.archived_threads.assert_not_called()
