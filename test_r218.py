"""Discord·AI·DB 대신 모의 채널과 가상 설정만 사용한다."""
from types import SimpleNamespace as N
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock, patch
import discord
from test_dual import rp_for
from bot import AcademyBot
from operations import actions
from operations.audience import Audience
from operations.history import Evidence
from operations.knowledge import link
from operations.answer_sources import attach_links,references
from operations.support import grounded
from ai import AI, Notice

questions = ["택티컬 시리즈라는 이벤트는 뭔지 알려줘","콘크라토라는 종족은 어떤 종족인가요?",
             "헌티드 아카데미 : 퍼스트 오더는 어떤 이벤트인가요?"]


async def rows(items):
    for item in items:
        yield item


class Cases(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        rp=rp_for()
        self.b=AcademyBot(rp.service,rp)
        self.o=o=self.b.ops
        o.pool=AsyncMock()
        o.pool.fetch.return_value=[]
        self.chans={}
        self.threads={}
        self.u=N(id=41,bot=False,guild_permissions=discord.Permissions.all())
        self.g=N(id=1,me=N(id=100), default_role=N(id=1), get_channel=self.chans.get,
            get_thread=self.threads.get, get_channel_or_thread=lambda i:self.threads.get(i) or self.chans.get(i),
            get_member=lambda i:self.u,filesize_limit=10_000_000)
        self.u.guild=self.g
        self.b.get_guild=lambda _:self.g
        self.b._connection.user=self.g.me
        self.o.kb.discovery.find=AsyncMock(return_value=[])
        self.o.kb.discovery.page=AsyncMock(return_value={"messages":[]})
        self.o.kb._records=AsyncMock(return_value=[])
        self.o.cfg={"sources":{}}
        self.q=self.channel(4,"질의응답",discord.TextChannel)
        self.i=N(id=98,guild_id=1,user=self.u,channel_id=4,channel=self.q,response=N(defer=AsyncMock()),
                 edit_original_response=AsyncMock(),delete_original_response=AsyncMock())
        self.o.staff_channel=Mock(return_value=self.channel(3,"관리실",discord.TextChannel))

    async def asyncTearDown(self):
        await self.b.close()

    def channel(self,cid,name,cls=discord.ForumChannel,label=None):
        ch=Mock(spec=cls)
        ch.id=cid
        ch.name=name
        ch.threads=[]
        ch.guild=self.g
        ch.category_id=54
        ch.nsfw=False
        ch.overwrites={}
        ch.archived_threads=lambda **kwargs:rows([])
        ch.permissions_for.return_value=discord.Permissions.all()
        # A sent message must be read back through the channel, just like on Discord.
        ch.messages={}
        async def send(content=None,**kw):
            sent=N(id=901,content=content,author=self.g.me,jump_url=f"https://discord.com/channels/1/{cid}/901")
            ch.messages[sent.id]=sent
            return sent
        ch.send=AsyncMock(side_effect=send)
        ch.fetch_message=AsyncMock(side_effect=ch.messages.__getitem__)
        self.chans[cid]=ch
        if label:
            self.o.cfg["sources"][str(cid)]=dict(scope="public",label=label,latest=False)
        return ch

    def thread(self,ch,tid,name,body,reply):
        t=Mock(spec=discord.Thread)
        t.id=tid
        t.parent_id=ch.id
        t.guild=self.g
        t.name=name
        t.is_private.return_value=False
        t.nsfw=False
        t.applied_tags=[]
        t.owner_id=self.u.id
        t.last_message_id=tid+1
        def msg(mid,text):
            return N(channel=t,id=mid,author=self.u,webhook_id=None,content=text,embeds=[],
                     edited_at=None,created_at=discord.utils.utcnow())
        t.starter_message=msg(tid,body)
        comment=msg(tid+1,reply)
        t.history=Mock(side_effect=lambda **kw:rows([comment,t.starter_message]))
        t.fetch_message=AsyncMock(side_effect=lambda mid:comment if mid==tid+1 else t.starter_message)
        ch.threads.append(t)
        self.threads[tid]=t
        return t

    async def search(self,q):
        return await self.o.kb.search(q,"qa",local=False,audience=Audience(self.u,self.q))

    async def test_examples(self):
        c=self.channel(10,"이벤트 자료",label="이벤트")
        r=self.channel(11,"종족 설정",label="유저사례")
        a=self.thread(c,100,"택티컬-시리즈","자세한 내용은 아래에","두 팀이 훈련 구역에서 깃발을 두고 겨루는 행사예요.")
        b=self.thread(r,200,"콘크라토","설정 정리","밤에만 빛나는 날개가 특징인 종족이에요.")
        z=self.thread(c,300,"퍼스트 오더","본문","낡은 등대의 비밀을 추적하는 이야기예요.")
        self.o.kb._records.return_value=[dict(source=0,mid=0,label="질문 기준",body="참고 순서표 : 퍼스트 오더 → 어반 어썰트")]
        for q,t,keyword in zip(questions,[a,b,z],["깃발","날개","등대"]):
            docs=await self.search(q)
            self.assertTrue(docs, (q,Evidence(q).words))
            d=docs[0]
            self.assertIn(keyword,d['body'],(q,docs))
            self.assertTrue(self.o.kb.usable(d,audience=Audience(self.u,self.q)))
            self.assertEqual(link(1,d),f"https://discord.com/channels/1/{t.id}/{t.id+1}")
            out=dict(answer=d["body"].splitlines()[-1],quote=d["body"].splitlines()[-1],confident=True,source=1)
            self.assertTrue(grounded(out,docs,q))
            self.o.kb.history.thread_change(t.id,modified=True)
            self.assertFalse(self.o.kb.usable(d,audience=Audience(self.u,self.q)))
        self.assertEqual(Evidence(questions[1]).words,["콘크라토"])
        self.assertEqual(Evidence(questions[2]).words,["퍼스트","오더"])
        self.assertFalse(await self.o.kb.forums.lookup("봇의 질문 기능에 관한 정확도가 떨어지는데 개선안 추천해줘","qa",3))
        self.assertEqual(self.o.kb.discovery.page.await_count,0)

    async def test_inside(self):
        ch=self.channel(12,"설정 잡담",discord.TextChannel,"유저소통")
        t=self.thread(ch,400,"작년 기록","지난 설정","콘크라토의 특징은 돌로 만들어진 큰 뿔이에요.")
        private=self.thread(ch,500,"콘크라토","외부 금지","비밀")
        private.is_private.return_value=True
        ch.threads.remove(t)
        ch.archived_threads=lambda **kw:rows([t])
        async def page(word,group,cursor):
            return {"messages":[[dict(id="401",channel_id="400",content="콘크라토의 특징")]]} if 400 in group else {}
        self.o.kb.discovery.page.side_effect=page
        docs=await self.search(questions[1])
        self.assertTrue(docs)
        self.assertEqual(docs[0]['mid'],401)
        private.history.assert_not_called()
        self.assertIn("[댓글 1](https://discord.com/channels/1/400/401)",attach_links("답",references(1,docs)))
        self.o.cfg["sources"]["12"]["scope"]="admin"
        self.assertFalse(self.o.kb.usable(docs[0],audience=Audience(self.u,self.q)))

    async def test_approval_and_links(self):
        o=self.o
        i=self.i
        doc=dict(source=10,mid=11,forum=True,label="신청서",scope="public",body="소나기는 학교의 친구예요.",priority=True)
        self.channel(10,"신청",label="신청서")
        o.kb.search=AsyncMock(return_value=[doc])
        async def answer(client,uid,question,**kw):
            await client.enrich("qa",dict(question=question))
            return "학교의 친구예요."
        with patch.object(AI,"answer",answer),patch.object(actions,"create",new_callable=AsyncMock) as create:
            await o.school(i,question="소나기 캐릭터가 누구야?")
            self.assertIn("[신청서 1](https://discord.com/channels/1/11/11)",self.q.send.await_args.args[0])
            self.assertNotIn("https∶",self.q.send.await_args.args[0])
            self.q.send.reset_mock()
            o.cfg["qa_command_approve"]=True
            await o.school(i,question="소나기 캐릭터가 누구야?")
            create.assert_awaited_once()
            self.q.send.assert_not_awaited()
            b=create.await_args.args[3]
            await actions.send_text(o,b,"text")
            self.q.send.assert_awaited_once()
            await o.school(i,question="개인 질문",publish=False)
            create.assert_awaited_once()
            # In R24 the explicit automatic setting replies without waiting for review.
            for mode in ("허가","부분 자동","자동"):
                o.cfg["qa_mode"]=mode
                m=N(channel=self.q,id=91,author=self.u,content="어떤 행사인가요?",attachments=[],reply=AsyncMock(),jump_url="local")
                o.center.support.queue[41]=[m]
                o.router.ask=AsyncMock(return_value=dict(confident=False,answer="추가 확인이 필요해요.",source=0,quote=""))
                with patch('operations.support.asyncio.sleep',new_callable=AsyncMock):
                    await o.center.support.answer(41)
                if mode=="자동":
                    m.reply.assert_awaited_once()
                else:
                    m.reply.assert_not_awaited()
            self.assertEqual(create.await_count,3)

    async def test_command(self):
        o=self.o
        i=self.i
        i.channel_id=3
        i.channel=self.chans[3]
        o.cfg.update(announce=12,ticket_approve=True)
        o.router.ask=AsyncMock(return_value={"answer":"얘들아, 이제 댓글도 찾아볼 수 있어요!"})
        f=Mock(content_type="image/png",size=154,to_file=AsyncMock(return_value="image"))
        await o.center.announce_ai(i,"업데이트",self.q,첨부=f)
        self.q.send.assert_awaited_once()
        self.assertEqual(self.q.send.await_args.kwargs["file"],"image")
        self.assertEqual(o.cfg["announce"],12)
        async def update(uid,patch):
            o.cfg.update(patch)
        o.configure=update
        await o.center.qa_options(i,"허가","자동")
        self.assertTrue(o.cfg["qa_command_approve"] and not o.cfg["qa_approve"] and o.cfg["ticket_approve"])
        i.user.guild_permissions=discord.Permissions.none()
        with self.assertRaises(Notice):
            await o.center.announce_ai(i,"내용",self.q)
        self.q.send.assert_awaited_once()
