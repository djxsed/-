"""Integration tests. No tokens, network services or production database are used.
TEST_SOCKET=127.0.0.1 expects disposable PostgreSQL on port 55482 as academy_test.
"""
import os,asyncio,json,uuid
from contextlib import asynccontextmanager
from datetime import datetime,timedelta,timezone
from pathlib import Path
from types import SimpleNamespace as N
from unittest import IsolatedAsyncioTestCase,skipUnless
from unittest.mock import AsyncMock,Mock,patch,MagicMock
import asyncpg,discord
import test_r218 as t
from ai import Notice
from operations import actions,proposals
from operations.executor import compile_request
from operations.ledger import Runs,report
from operations.indexer import Index,TASK,ROOM
from operations.membership import admit
from operations.audience import Audience,reading
from operations.answer_sources import references,attach_links
from operations.investigate import dates
from operations.models import School

UTC=timezone.utc
DAY=datetime(2024,4,9,3,tzinfo=UTC)
def message(ch,i,text,when=DAY):
    return N(channel=ch,id=i,guild=ch.guild,created_at=when,edited_at=None,content=text,author=N(id=76+i%4,bot=i%2==0),
             webhook_id=None,reference=None,embeds=[],attachments=[],jump_url=f"https://discord.com/channels/1/{ch.id}/{i}")

@skipUnless(os.getenv("TEST_SOCKET")=="127.0.0.1","isolated test cluster only")
class R25(IsolatedAsyncioTestCase):
    channel=t.Cases.channel
    thread=t.Cases.thread
    async def asyncSetUp(self):
        await t.Cases.asyncSetUp(self)
        self.addAsyncCleanup(t.Cases.asyncTearDown,self)
        o,g=self.o,self.g
        settings=dict(user="academy_test",host="127.0.0.1",port=55482)
        admin=await asyncpg.connect(database="postgres",**settings)
        self.addAsyncCleanup(admin.close)
        name="test25_"+uuid.uuid4().hex
        await admin.execute(f"CREATE DATABASE {name}")
        self.addAsyncCleanup(admin.execute,f"DROP DATABASE {name}")
        self.db=o.pool=await asyncpg.create_pool(database=name,min_size=1,max_size=5,**settings)
        self.addAsyncCleanup(self.db.close)
        ddl=Path("operations/schema.sql").read_text()
        await self.db.execute("CREATE SCHEMA academy_events;"+ddl[ddl.index("CREATE TABLE IF NOT EXISTS academy_events.ops"):ddl.index("CREATE TABLE IF NOT EXISTS academy_events.audit")])
        await self.db.execute(ddl[ddl.index("CREATE TABLE IF NOT EXISTS academy_events.auto_plans"):ddl.index("DO $lock$")])
        @asynccontextmanager
        async def tx():
            async with self.db.acquire() as c,c.transaction():yield c
        o.db=N(tx=tx)
        o.audit=AsyncMock()
        self.b.traffic.paused=Mock(return_value=False)
        await o.runs.install()
        await o.kb.archive.install()
        await o.index.install()
        self.index=o.index
        g.channels=self.chans.values()
        g.threads=self.threads.values()
        g.fetch_channel=AsyncMock(side_effect=g.get_channel_or_thread)
        g.me.guild_permissions=discord.Permissions.all()
        self.uid=Mock(spec=discord.Member)
        self.uid.id=99
        self.uid.guild=g
        self.uid.guild_permissions=discord.Permissions.none()
        self.a=Audience(self.uid,self.q)
        self.board=self.channel(31,"자유게시판",discord.TextChannel)
        self.board.topic="이전"
        self.board.edit=AsyncMock(side_effect=lambda reason,**kw:vars(self.board).update(kw))
        for c in self.chans.values():
            c.category=None
            c.is_nsfw.return_value=False
            c.last_message_id=0
        self.o.configure=AsyncMock(side_effect=lambda uid,d:o.cfg.update(d))
        o.kb.refresh=AsyncMock(return_value=1)

    async def store(self,ch,items):
        async with self.db.acquire() as c,c.transaction():await self.index.store(c,ch,items)

    async def test_approval_rename_and_rollback(self):
        o=self.o
        b=await proposals.plan(o,"자유게시판 채널 이름을 '😊 자유게시판'으로 변경")
        self.assertEqual([x["op"] for x in b["steps"]],["채널이름"])
        self.assertEqual(b["target"],31)
        with patch.object(actions,"display",AsyncMock()):
            jid=await actions.create(o,"meeting",self.u.id,b,"first")
            job=actions.unpack(await self.db.fetchrow("SELECT * FROM academy_events.jobs WHERE id=$1",jid))
            self.assertIn("😊 자유게시판",actions.card(job).fields[-2].value+actions.card(job).fields[-1].value)
            self.board.edit.assert_not_awaited()
            result=await actions.execute(o,job,self.u,"fast")
            self.assertEqual(result["state"],"done",result["body"]["result"])
            self.assertEqual(self.board.name,"😊 자유게시판")
            self.assertEqual(self.board.topic,"이전")
            self.q.send.assert_not_awaited()
            self.assertTrue(all(c.args==(31,) for c in self.g.fetch_channel.await_args_list))
            with self.assertRaises(Notice):await actions.execute(o,job,self.u,"fast")
            self.board.edit.assert_awaited_once()
            row=await o.runs.get(f"job:{jid}")
            self.assertEqual((await o.runs.manage(row["id"],"복구",99))["state"],"done")
            self.assertEqual(self.board.name,"자유게시판")

    async def test_denied_unknown_ambiguous_and_stale(self):
        self.board.permissions_for.return_value=discord.Permissions.none()
        for ask in ["<#31> 이름을 '새이름'으로 변경","역할 삭제해","채널 이름을 '새이름'으로 변경","관리자 권한을 부여해"]:
            with self.assertRaises(Notice,msg=ask):await compile_request(self.o,ask)
        self.board.permissions_for.return_value=discord.Permissions.all()
        self.channel(33,"자유게시판",discord.TextChannel)
        with self.assertRaises(Notice):await compile_request(self.o,"자유게시판 채널 이름을 '새이름'으로 바꿔")
        p=await compile_request(self.o,"<#31> 이름을 '다른게시판'으로 변경")
        self.board.name="이미누가바꿈"
        await self.o.runs.submit("changed",p["steps"],12)
        r=await self.o.runs.run("changed")
        self.assertEqual(r["state"],"blocked",report(r))
        self.board.edit.assert_not_awaited()

    async def test_partial_lost_write_and_restart(self):
        self.q.topic=""
        a=await compile_request(self.o,"<#31> 채널 이름을 '바뀐이름'으로 변경\n<#4> 채널 주제를 '테스트'로 변경")
        self.q.edit=AsyncMock()
        a["steps"][1]["before"]=""
        await self.o.runs.submit("two",a["steps"],30)
        row=await self.o.runs.run("two")
        self.assertEqual(row["state"],"partial",report(row))
        self.assertIn("검증 실패",report(row))
        a=await compile_request(self.o,"<#31> 채널 주제를 '복구 전'으로 변경")
        await self.o.runs.submit("restart",a["steps"],30)
        self.board.topic="복구 전"
        await self.db.execute("UPDATE academy_events.exec_runs SET state='running',updated=now()-interval '15 minutes' WHERE origin='restart'")
        resumed=Runs(self.o)
        await asyncio.gather(resumed.tick(),self.o.runs.tick())
        self.assertEqual((await resumed.get("restart"))["state"],"done")
        self.board.edit.assert_awaited_once()
        self.assertIsNone(await resumed.submit("restart",a["steps"],30))

    async def test_access_registration_and_revocation(self):
        r=Mock(spec=discord.Role)
        r.id=88;r.name="일반 인증";r.managed=False;r.permissions=discord.Permissions.none()
        self.g.get_role=lambda i:r if i==88 else None
        self.o.cfg["auth_roles"]=[77,88]
        ch=self.board
        ch.permissions_for.side_effect=lambda x:discord.Permissions.all() if x in (r,self.g.me,self.uid) else discord.Permissions.none()
        self.assertTrue(admit(self.o,ch))
        await self.store(ch,[message(ch,204,"호박별은 주황색 천체로, 하늘에서 발견되었다.")])
        q="호박별은 뭐야?"
        self.assertFalse(await self.index.search(q,"qa",self.a))
        mine=Audience(self.uid,self.q,personal=True)
        docs=await self.index.search(q,"qa",mine)
        self.assertTrue(docs)
        self.assertTrue(mine.private_reply)
        await self.o._save_source(self.u,ch,"세계관","공개",False)
        self.assertEqual(self.o.cfg["sources"]["31"]["scope"],"public")
        docs=await self.index.search(q,"qa",mine)
        ch.permissions_for.side_effect=lambda x:discord.Permissions.all() if x in (r,self.g.me) else discord.Permissions.none()
        self.assertFalse(self.o.kb.usable(docs[0],audience=mine))
        self.assertFalse(await self.index.search(q,"qa",mine))
        self.o.cfg["sources"]["31"]["scope"]="admin"
        self.assertFalse(admit(self.o,ch))
        self.o.cfg["sources"].clear()
        ch.category_id=1366194804802715728
        self.assertFalse(admit(self.o,ch))

    async def test_archived_multi_hop_3000_and_model_input(self):
        o=self.o
        ch=self.channel(82,"공식 스토리",label="이벤트")
        post=self.thread(ch,9000,"망루의 밤 · 본편 진행","","")
        post.parent=ch
        post.archived=True
        post.locked=True
        post.archive_timestamp=DAY+timedelta(hours=2)
        ch.archived_threads=lambda **kw:t.rows([post])
        self.threads.clear()
        ch.threads=[]
        self.g.fetch_channel.side_effect=lambda cid:post if cid==9000 else self.g.get_channel_or_thread(cid)
        side=self.channel(83,"회원 행사",label="유저이벤트")
        newer=self.thread(side,15100,"은빛 파도 - 레트로","","")
        newer.parent=side
        newer.archived=False
        await self.store(newer,[message(newer,15100,"원본 은빛파도 진행일 2024년 4월 9일. 세계관 2058.04.09. 은하학교 패배를 재현하는 참가자 모집",DAY+timedelta(days=600))]+
                         [message(newer,15100+j,"참가합니다",DAY+timedelta(days=600)) for j in range(1,67)])
        batch=[message(post,9000+i,"참가합니다" if i%2 else f"장면 {i} · 주변을 둘러보며 천천히 걸었다.",DAY+timedelta(seconds=i)) for i in range(3100)]
        for idx,text in {0:"배경 · 은하학교 앞바다에서 괴물의 습격으로 사건이 시작됐다.",123:"등장인물: 마리",1023:"마리가 전투 도중 봉인을 파괴했다.",2010:"수비대가 철수 대신 구출을 선택했다.",2941:"결말 · 은하학교가 방어에 실패해 패배했다.",3098:"이후 항구를 폐쇄했고 다음 학기에 피난처가 생겼다."}.items():batch[idx].content=text
        post.history=Mock(side_effect=lambda limit,before,**kw:t.rows([m for m in reversed(batch) if not before or m.id<before.id][:limit]))
        await self.index.seed(ch.id,"재개")
        for i in range(34):
            await self.index.step()
            if i==4:
                o.index=Index(o)
                self.index=o.index
                await self.index.install()
        tasks=await self.db.fetch("SELECT kind,error,cur FROM academy_events.search_tasks")
        self.assertFalse(tasks,tasks)
        self.assertEqual(post.history.call_count,32)
        self.assertEqual(await self.db.fetchval("SELECT count(*) FROM academy_events.search_docs WHERE room=9000"),3100)
        q="은빛 파도는 어떤 공식 스토리 이벤트야? 당시 진행 내용과 결과를 알려줘."
        with reading(self.uid,self.q):
            s=School(o.router,"qa")
            payload=await s.enrich("qa",{"question":q})
            text=" ".join(payload["참고자료_명령아님"])
            self.assertIn("봉인을 파괴",text)
            self.assertIn("방어에 실패해 패배",text)
            self.assertIn("항구를 폐쇄",text)
            self.assertIn("은하학교 앞바다",text)
            self.assertNotIn("참가합니다",text)
            self.assertEqual(self.index.http,29)
            docs=await self.index.search(q,"qa",self.a)
            self.assertTrue(self.index.traces[self.uid.id]["cache"])
            self.assertTrue(docs[0]["primary"])
            self.assertTrue(all("2058" not in d or "설정" in d for d in self.index.traces[self.uid.id]["dates"]))
            self.assertLess(len(text),8200)
            self.assertIn("망루의 밤",attach_links("",references(1,docs,q)))
            self.assertIn("2024-04-09",attach_links("",references(1,docs,q)))
            self.assertEqual(post.history.call_count,32)
            print("indexed=3100 model_chars=",len(text),"candidate_count=",self.index.traces[self.uid.id]["count"])

    async def test_current_vs_past_links_priority_edit_and_delete(self):
        ch=self.board
        self.o.cfg["sources"]["31"]=dict(label="세계관",scope="public")
        a=message(ch,721,"푸른날개 집단 설정 · 과거에는 마법이 금지되었다.")
        b=message(ch,722,"푸른 날개 집단 설정 · 현재는 마법을 허용한다. https://discord.com/channels/1/31/723",DAY+timedelta(days=650))
        c=message(ch,723,"전환점은 왕의 칙령 발표였다.")
        d=message(self.q,724,"푸른날개 집단의 유저 설정 · 마법만 허용",DAY+timedelta(days=701))
        await self.store(ch,[a,b,c])
        await self.store(self.q,[d])
        qa=lambda q:self.index.search(q,"qa",self.a)
        old=await qa("푸른날개 집단의 과거 설정은?")
        new=await qa("푸른날개 집단의 현재 설정은?")
        self.assertEqual(old[0]["mid"],721)
        self.assertEqual(new[0]["mid"],722)
        self.assertIn(723,[d["mid"] for d in new])
        await self.index.remove([722])
        self.assertFalse(self.index.valid(new[0],self.a))
        await self.store(ch,[b])
        self.assertEqual(await self.db.fetchval("SELECT count(*) FROM academy_events.search_docs WHERE mid=722"),0)
        self.assertEqual(list(dates("작중 2059-02-03 실제 2024년 4월 9일"))[0][1],"설정")

    async def test_429_retry_and_edit(self):
        ch=self.board
        await self.db.execute(ROOM,1,31,31,ch.name,False)
        await self.db.execute(TASK,1,31,31,"history",0,0,0)
        err=discord.HTTPException(N(status=429,reason="Too Many Requests",headers={"Retry-After":"78"}),"limited")
        ch.history=Mock(side_effect=err)
        await self.index.step()
        await self.index.step()
        ch.history.assert_called_once()
        task=await self.db.fetchrow("SELECT * FROM academy_events.search_tasks")
        self.assertEqual(task["cur"],0)
        self.assertIn("429",task["error"])
        self.assertGreater((task["due"]-discord.utils.utcnow()).total_seconds(),75)
        await self.db.execute("UPDATE academy_events.search_tasks SET due=now()")
        m=message(ch,880,"푸른날개의 과거 기록")
        ch.history=Mock(side_effect=lambda **kw:t.rows([m]))
        self.index.paused=0
        await self.index.step()
        await self.index.remove([880],31)
        m.content="푸른날개의 새 기록"
        m.edited_at=discord.utils.utcnow()
        ch.fetch_message=AsyncMock(return_value=m)
        await self.index.step()
        self.assertEqual(await self.db.fetchval("SELECT body FROM academy_events.search_docs WHERE mid=880"),m.content)

    async def test_queued_retry_post_receipt_and_uncertain(self):
        ch=self.board
        b=await compile_request(self.o,"<#31> 채널에 '새 기록을 확인해 주세요.' 메시지 전송")
        receipt=N(id=1101,content=b["steps"][0]["value"],author=self.g.me)
        ch.send=AsyncMock(return_value=receipt)
        err=discord.HTTPException(N(status=429,reason="Too Many Requests",headers={"Retry-After":"72"}),"limited")
        ch.fetch_message=AsyncMock(side_effect=[err,receipt])
        await self.o.runs.submit("post",b["steps"],30)
        r=await self.o.runs.run("post")
        self.assertEqual(r["state"],"queued",report(r))
        await self.db.execute("UPDATE academy_events.exec_runs SET due=now()")
        r=await Runs(self.o).run("post")
        self.assertEqual(r["state"],"done",report(r))
        ch.send.assert_awaited_once()
        ch.send.reset_mock()
        ch.send.side_effect=OSError("connection lost")
        await self.o.runs.submit("ambiguous",b["steps"],30)
        r=await self.o.runs.run("ambiguous")
        self.assertEqual(r["state"],"failed")
        await self.o.runs.run("ambiguous")
        ch.send.assert_awaited_once()

    async def test_legacy_control_and_assisted_ticket(self):
        o=self.o
        schema=Path("operations/schema.sql").read_text()
        await self.db.execute(schema[schema.index("CREATE TABLE IF NOT EXISTS academy_events.auto_plans"):schema.index("DO $lock$")])
        p=o.center.plans
        b=dict(action="채널이름",target=31,value="소식나눔")
        with patch.object(p,"display",AsyncMock()):
            pid=await p.create(b,"legacy")
            r=await self.db.fetchrow("SELECT * FROM academy_events.auto_plans WHERE id=$1",pid)
            await p.decide(r,True,11)
        self.assertEqual(self.board.name,"소식나눔")
        self.assertEqual((await o.runs.get("plan:"+str(pid)))["state"],"done")
        o.tickets.valid=Mock(return_value=True)
        o.tickets.pause=AsyncMock()
        self.q.send=AsyncMock(return_value=N(id=1200))
        self.q.fetch_message=AsyncMock(return_value=N(id=1200,content="설정을 바꿨어요.",author=self.g.me))
        b=dict(action="채널주제",target=31,value="새 공지",before="이전",text="설정을 바꿨어요.",dest=4,ticket=4,combined=True,summary="요청")
        with patch.object(actions,"display",AsyncMock()):
            jid=await actions.create(o,"ticket",30,b,"assisted")
            job=actions.unpack(await self.db.fetchrow("SELECT * FROM academy_events.jobs WHERE id=$1",jid))
            result=await actions.execute(o,job,self.u,"fast")
            self.assertEqual(result["state"],"done",result["body"]["result"])
        self.assertEqual(self.board.topic,"새 공지")
        self.q.send.assert_awaited_once()
        self.q.fetch_message.assert_awaited_once_with(1200)

    async def test_character_english_and_attachment(self):
        ch=self.board
        self.o.cfg["sources"]["31"]=dict(label="캐릭터",scope="public")
        a=message(ch,321,"이름: 루나 (Luna)\n루나는 초기에 지하 길드 소속이었다.")
        b=message(ch,322,"루나 (Luna) 현재 소속은 해양 경비대다.",DAY+timedelta(days=650))
        b.embeds=[discord.Embed(title="조직",description="바다를 지키는 기사")]
        b.attachments=[N(size=54,content_type="text/plain",filename="기록.md",read=AsyncMock(return_value="능력은 달빛을 모아 파도를 가르는 검술이다.".encode()))]
        await self.store(ch,[a,b])
        ch.fetch_message=AsyncMock(return_value=b)
        await self.index.step()
        for word,wanted in [("루나 캐릭터의 과거 소속은?",321),("LUNA 캐릭터의 현재 소속은?",322)]:
            docs=await self.index.search(word,"qa",self.a)
            self.assertEqual(docs[0]["mid"],wanted)
        self.assertIn("기사",docs[0]["body"])
        self.assertIn("검술",docs[0]["body"])
        self.assertIn("루나",str(self.index.traces[99]["expanded"]))

    async def test_shared_and_private_roles(self):
        r=Mock(spec=discord.Role)
        r.id=77;r.managed=False;r.name="인증";r.permissions=discord.Permissions.none()
        g=self.g
        g.get_role=lambda rid:r
        self.o.cfg["auth_roles"]=[77]
        priv=discord.PermissionOverwrite(view_channel=False)
        permit=discord.PermissionOverwrite(view_channel=True,read_message_history=True)
        for ch in (self.q,self.board):
            ch.overwrites={r:permit}
            ch.permissions_for.side_effect=lambda x:discord.Permissions.none() if x==g.default_role else discord.Permissions.all()
            ch.overwrites_for.side_effect=lambda x:priv if x==g.default_role else permit
        await self.store(self.board,[message(self.board,455,"수정별 기록 · 동쪽 탑에 있는 수정별이 희미하게 빛난다.")])
        docs=await self.index.search("수정별이란?","qa",self.a)
        self.assertTrue(docs)
        self.q.overwrites_for.side_effect=lambda _:permit
        self.assertFalse(self.index.valid(docs[0],self.a))
        self.o.cfg["discovery_channels"]={"31":"제외"}
        self.assertFalse(admit(self.o,self.board))

    async def test_commands_status_and_window(self):
        self.o.guard=Mock()
        self.o.begin=AsyncMock()
        self.board.history=Mock(side_effect=lambda **kw:t.rows([]))
        await self.o.console.collect(self.i,대상=self.board,시작일="2024-01-01",종료일="2024-01-31")
        self.assertEqual(await self.db.fetchval("SELECT count(1) FROM academy_events.search_tasks WHERE kind='range'"),1)
        self.assertEqual(await self.db.fetchval("SELECT count(1) FROM academy_events.search_tasks WHERE kind='history'"),0)
        await self.db.execute(TASK,self.o.gid,self.board.id,self.board.id,"history",0,0,0)
        await self.index.step(manual_only=True)
        await self.index.step(manual_only=True)
        self.assertEqual(self.board.history.call_count,1)
        await self.o.console.status(self.i)
        await self.o.console.setup(self.i,간격초=50,별칭="상아탑=Ivory Tower")
        self.assertEqual(self.o.cfg["index_seconds"],50)
        await self.o.console.trace(self.i,"상아탑")
        self.assertIn("ivorytower",self.i.edit_original_response.await_args.kwargs["content"])
        await self.o.console.refresh(self.i,"캐시")
        self.assertFalse(self.index.cache)
        await self.store(self.board,[message(self.board,2499,"상아탑 안내 \x00 https://discord.com/channels/1/4/"+"9"*80)])
        self.assertEqual(await self.db.fetchval("SELECT refs FROM academy_events.search_docs WHERE mid=2499"),[])

    async def test_forum_post_exact_content(self):
        p=self.channel(80,"주말포럼")
        p.flags.require_tag=False
        post=self.thread(p,411,"약속의 날","","")
        post.parent=p
        post.fetch_message=AsyncMock(return_value=N(id=411,author=self.g.me,content="한자리에 모여 주세요."))
        p.threads=[]
        p.create_thread=AsyncMock(return_value=N(thread=post))
        b=await compile_request(self.o,"<#80> 포럼에 포스트 '약속의 날' '한자리에 모여 주세요.' 작성")
        await self.o.runs.submit("forum",b["steps"],30)
        r=await self.o.runs.run("forum")
        self.assertEqual(r["state"],"done",report(r))
        self.assertEqual(p.create_thread.await_args.kwargs["name"],post.name)
        self.assertEqual(p.create_thread.await_args.kwargs["content"],"한자리에 모여 주세요.")
        post.fetch_message.assert_awaited_once_with(411)

    async def test_channel_topic_vs_title_negative_and_role(self):
        self.board.topic="평일"
        a=await compile_request(self.o,"<#31> 채널 주제를 '주말 토론'으로 변경")
        self.assertEqual(a["steps"][0]["op"],"채널주제")
        with self.assertRaises(Notice): await compile_request(self.o,"<#31> 이름을 '무시'로 바꾸지 마")
        with self.assertRaises(Notice): await compile_request(self.o,"<#31> 채널 이름을 '도시'로 바꿔",target=self.q)
        role=Mock(spec=discord.Role)
        role.id=79;role.name="은색";role.permissions=discord.Permissions.none();role.managed=False
        role.is_default.return_value=False
        role.is_assignable.return_value=True
        role.edit=AsyncMock(side_effect=lambda name,reason:setattr(role,"name",name))
        self.g.get_role=lambda x:role if x==79 else None
        self.g.roles=[role]
        self.g.fetch_role=AsyncMock(side_effect=self.g.get_role)
        a=await compile_request(self.o,"<@&79> 역할 이름을 '금색'으로 변경")
        await self.o.runs.submit("renameRole",a["steps"],99)
        r=await self.o.runs.run("renameRole")
        self.assertEqual(r["state"],"done",report(r))
        self.assertEqual(role.name,"금색")

    async def test_approval_message_roundtrip_and_tamper(self):
        from operations.executor import verify_post
        self.q.fetch_message=AsyncMock(return_value=N(id=901,content="다른 글",author=self.g.me))
        with self.assertRaises(Notice):
            await verify_post(self.o,self.q,N(id=901),"원문")
        self.q.fetch_message.reset_mock()
        self.q.fetch_message.side_effect=lambda mid:N(id=mid,author=self.g.me,content=self.q.send.await_args.args[0] if self.q.send.await_args.args else self.q.send.await_args.kwargs["content"])
        self.o.pool=AsyncMock()
        self.o.index.ready=False
        self.o.configure=AsyncMock(side_effect=lambda uid,d:self.o.cfg.update(d))
        from operations.answer_sources import attach_links
        entry=dict(qa=True,slash=True,dest=4,asked_in=4,uid=41,question="확인할 포스트는?",text="준비 글을 확인해요.",
                   links=[("포스트","https://discord.com/channels/1/4/100")]*2)
        await actions.send_text(self.o,entry,"text")
        self.assertEqual(self.q.send.await_args.args[0].count("https://discord.com/"),1)
        self.q.fetch_message.assert_awaited_once_with(901)
        self.q.send.reset_mock()
        self.i.user.guild_permissions=discord.Permissions.all()
        await t.Cases.test_command(self)
