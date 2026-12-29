from types import SimpleNamespace as N
from unittest.mock import patch,AsyncMock
from dataclasses import replace
import asyncio,discord,json
from test_dual import rp_for,CONFIG
from bot import AcademyBot
from ai import AI,Notice
from operations.audience import Audience
from discord_traffic import _source_schema
G=1350000000000000000
STAFF=G+80
F=G+85
Q=G+90
P=G+91
R=G+2
V=G+1
A=G+3
def role(r,b=0):return dict(id=str(r),name=str(r),permissions=str(b))
def member(u,rs):return dict(user=dict(id=str(u),username='member'+str(u),avatar=None,discriminator='0',bot=u==11),roles=list(map(str,rs)),flags=0)
def ow(uid,a,d,kind=0):return dict(id=str(uid),allow=str(a),deny=str(d),type=kind)
def channel(n,r=None,typ=0):
 return dict(id=str(n),type=typ,name='유저-이벤트' if typ==15 else '자료',position=1,permission_overwrites=([ow(G,0,1024),ow(r,1024,0)] if r else []))
async def run():
 rp=rp_for(cfg=replace(CONFIG,guild=G,staff=STAFF,qa=Q))
 bot=AcademyBot(rp.service,rp)
 state=bot._connection
 state.user=N(id=11)
 g=discord.Guild(state=state,data=dict(id=str(G),roles=[role(G,1024+65536),role(V),role(R),role(A,8)],channels=[channel(STAFF,A),channel(F,R,15),channel(Q,V),channel(P,R),channel(G+92)],members=[member(11,[A])]))
 bot.get_guild=lambda gid:g
 for uid,roles in [(12,[A]),(13,[V]),(14,[V,R]),(15,[])]:
  g._add_member(discord.Member(data=member(uid,roles),guild=g,state=state))
 admin,v,r,guest=map(g.get_member,[12,13,14,15])
 f,q,p,staff=map(g.get_channel,[F,Q,P,STAFF])
 o=bot.ops
 assert _source_schema([x.to_dict(bot.tree) for x in bot.tree.get_commands(guild=bot.server)])
 assert not f.permissions_for(g.default_role).view_channel and f.permissions_for(g.me).view_channel
 assert o.kb.allowed(f,'public') and o.kb.allowed(p,'public')
 assert not o.kb.allowed(staff,'public')
 i=N(user=admin,guild_id=G,channel_id=STAFF,channel=staff,response=N(defer=AsyncMock()),edit_original_response=AsyncMock())
 from contextlib import asynccontextmanager
 from operations.community import extract
 db=AsyncMock()
 @asynccontextmanager
 async def tx():
  yield db
 db.fetchval.side_effect=lambda *args:json.dumps(o.cfg)
 o.pool=db
 o.db=N(tx=tx)
 o.kb.discovery.find=AsyncMock(return_value=[])
 general=g.get_channel(G+92)
 def msg(mid,text,author=r,**kw):
  return N(id=mid,content=text,webhook_id=None,author=author,edited_at=None,
    created_at=discord.utils.utcnow(),**kw)
 image=N(filename="노을-옥상.png",description="노을진 운동장 배경",content_type="image/png",
    is_spoiler=lambda:False,read=AsyncMock())
 data={P:[msg(42,'질풍회는 독서 모임이래요'),msg(43,'연락처 010-1234-5678'),msg(44,'달맞이회가 모인대요')],
       general.id:[msg(45,'',attachments=[image])]}
 async def history(ch,**kw):
  for m in data.get(ch.id,[]):yield m
 thread=N(id=F+10,parent_id=F,name="관캐 목록",is_private=lambda:False,applied_tags=[],guild=g,parent=f)
 thread.fetch_message=AsyncMock(return_value=msg(thread.id,"레볼이 참여한 달빛축제"))
 with patch.object(o.kb.forums,'threads',AsyncMock(return_value=[thread])), patch.object(discord.TextChannel,'history',history):
  await bot.tree.get_command('자료등록',guild=bot.server)._invoke_with_namespace(i,N(채널id=str(F),유형='유저사례'))
  assert '달빛축제' in db.executemany.await_args.args[1][0][5]
  await o.source(i,str(P),'유저소통')
  assert [m[2] for m in db.executemany.await_args.args[1]]==[42,44]
  await o._save_source(admin,str(general.id),'기타','자동',None,direct=True)
  assert '노을-옥상' in db.executemany.await_args.args[1][0][5]
  image.read.assert_not_awaited()
  assert all(x['scope']=='public' and not x['latest'] for x in o.cfg['sources'].values())
  try:await o.source(i,str(P),'사례','공개')
  except Notice:pass
  else:raise AssertionError("관리실 사례 노출")
  embed=discord.Embed(title="처벌기록",description="대상자: <@123456789012345678>\n징계 사유: 반복 도배")
  case=extract(msg(47,"",N(bot=True),embeds=[embed]),'유저사례')
  assert "반복 도배" in case and "123456" not in case
  print("PASS registration + member forum and chat + case embeds + attachment metadata")
  docs=[dict(zip(('guild','source','mid','scope','label','body','stamp'),row)) for call in db.executemany.await_args_list for row in call.args[1]]
  db.fetch.side_effect=lambda sql,*args:docs if "FROM academy_events.docs" in sql else []
  async def search(question,who=r,dest=p,kind='qa'):
   return await o.kb.search(question,kind,local=False,history=False,audience=Audience(who,dest))
  assert (await search('관캐 레볼'))[0]['forum']
  assert (await search('질풍회'))[0]['mid']==42
  assert not await search('질풍회',guest,general)
  assert not await search('질풍회',r,general)
  assert not await search('질풍회',kind='review')
  async def simulate(self,uid,question,**kw):
   d=await self.enrich('qa',{'question':question})
   assert '노을' in str(d)
   return '배경 자료예요.'
  with patch.object(AI,'answer',simulate),patch.object(discord.TextChannel,'send',new_callable=AsyncMock) as send:
   await bot.service.ask(N(user=r,channel=general,channel_id=general.id,guild_id=G),'노을 옥상 이미지',publish=True,ai=o.router.school_ai('qa'))
   assert f'https://discord.com/channels/{G}/{general.id}/45' in send.await_args.args[0]
  await o.changed(P,new=True)
  batch=o.source_batches[P]
  await o.changed(P,new=True)
  assert batch is o.source_batches[P]
  print("PASS search, viewer and destination restrictions, review exclusion, working source link and batching")
  g._remove_channel(p)
  await bot.on_guild_channel_delete(p)
  assert str(P) not in o.cfg['sources'] and P not in o.pending_sources and not await search('질풍회')
  assert any('SET current=false' in call.args[0] and call.args[2]==P for call in db.execute.await_args_list)
  assert str(F) in o.cfg['sources']
  await bot.on_raw_thread_delete(N(thread_id=thread.id,thread=None,parent_id=F,guild_id=G))
  assert thread.id in o.kb.forums.removed
  assert not await search('관캐 레볼',r,f) and str(F) in o.cfg['sources']
  print("PASS deleted source withdrawn and one removed post keeps parent")
  lost,denied=G+501,G+502
  for cid in (lost,denied):
   o.cfg['sources'][str(cid)]=dict(label='유저사례',scope='public',latest=False)
  async def probe(cid):
   if cid==lost:raise discord.NotFound(N(status=404,reason='unknown'),dict(code=10003,message='channel'))
   raise discord.Forbidden(N(status=403,reason='forbidden'),dict(code=50001,message='denied'))
  with patch.object(discord.Guild,'fetch_channel',new=AsyncMock(side_effect=probe)),patch.object(bot,'is_ready',return_value=True):
   await o.kb.refresh()
  assert str(lost) not in o.cfg['sources'] and str(denied) in o.cfg['sources']
  async def interrupted(ch,**kw):
   if ch.id==general.id:raise discord.NotFound(N(status=404,reason='unknown'),dict(code=10003,message='channel'))
   yield msg(55,'이후 채널 수집')
  o.cfg['sources'][str(Q)]=dict(label='유저소통',scope='public',latest=False)
  with patch.object(discord.TextChannel,'history',interrupted):
   await o.kb.refresh()
  assert str(general.id) not in o.cfg['sources'] and db.executemany.await_args.args[1][0][2]==55
  print("PASS offline deletion, permissions loss retained, mid-refresh 404 isolated")
 await o.close()
 await bot.close()
def test_member_sources():
 asyncio.run(run())

if __name__=='__main__':test_member_sources()
