"""Admin-only diagnostics. Search previews never trigger generation or Discord history reads."""
from __future__ import annotations
from typing import Literal
import io,json,re
from datetime import datetime,timedelta
import discord
from discord import app_commands as ac
from ai import Notice
from service import NO_PINGS
from .membership import ordinary,admit
from .audience import Audience
from .ledger import report,LABEL
from .indexer import KST
from .executor import preview
from .center import error

async def send(i,text):
    kw={"allowed_mentions":NO_PINGS}
    if len(text.encode("utf-16-le"))>3800:
        kw["attachments"]=[discord.File(io.BytesIO(text.encode("utf-8-sig")),filename="detail.txt")]
        text=text[:750]+"\n전체 내용은 첨부 파일에서 확인해 주세요."
    await i.edit_original_response(content=text,**kw)

class Console:
    def __init__(self,o):
        self.o=o
        for name,desc,commands in [
            ("검색","과거 글 색인과 검색 출처",[
                ("상태","수집한 채널·포스트와 진행 상황",self.status),("색인","누락·신규·지정 기간의 기록 수집",self.collect),
                ("진단","검색어 확장·근거·누락 항목과 마지막 AI 입력 확인",self.trace),
                ("설정","인증 역할, 우선순위, 색인 속도와 조사 범위",self.setup),
                ("갱신","신규 수집, 누락 보완 또는 캐시 비우기",self.refresh)]),
            ("실행","승인과 실제 변경 이력",[
                ("도구","관리자가 요청할 수 있는 실제 변경 종류",self.tools),
                ("상태","승인·실행 단계와 최근 검증 결과",self.listing),
                ("관리","상세 결과, 취소, 실패한 작업 재시도, 복구",self.manage)])]:
            g=ac.Group(name=name,description=desc,default_permissions=discord.Permissions(administrator=True))
            for key,title,fn in commands:
                g.command(name=key,description=title)(fn)
            o.bot.tree.add_command(g,guild=o.bot.server)
    async def start(self,i):
        await self.o.begin(i,shared=False)
        if not self.o.index.ready:raise Notice("검색 DB 설치 상태를 확인해 주세요.")
    async def status(self,i:discord.Interaction):
        await self.start(i)
        o=self.o
        ids=[c.id for c in o.guild.channels if admit(o,c)]
        rooms=await o.pool.fetch("""SELECT room,parent,archived,done,touched FROM academy_events.search_rooms
             WHERE guild=$1 AND NOT removed AND parent=ANY($2::bigint[])""",o.gid,ids)
        meta=await o.pool.fetchrow("""SELECT count(*) n,min(stamp) first FROM academy_events.search_docs d
             JOIN academy_events.search_rooms r USING(guild,room,parent) WHERE guild=$1 AND NOT removed AND parent=ANY($2::bigint[])""",o.gid,ids)
        tasks=await o.pool.fetch("SELECT * FROM academy_events.search_tasks WHERE guild=$1 ORDER BY error DESC,due",o.gid)
        roots={r["parent"] for r in rooms}
        done=sum(r["done"] or isinstance(o.guild.get_channel(r["room"]),discord.ForumChannel) for r in rooms)
        def stamp(t):return t.astimezone(KST).strftime("%Y-%m-%d %H:%M") if t else "없음"
        gaps=[f"<#{x}>" for x in ids if x not in roots]
        lines=[f"**검색 색인** · 자동 {'켜짐' if o.cfg.get('index_auto',True) else '꺼짐'}",
            f"일반 채널·포럼 {len(roots)}/{len(ids)} · 포스트 {sum(r['room']!=r['parent'] for r in rooms)} · 보관 {sum(r['archived'] for r in rooms)}",
            f"메시지 {meta['n']:,}건 · 가장 오래된 기록 {stamp(meta['first'])} KST",
            f"발견한 대상 중 본문 처리 {done}/{len(rooms)} · 보관 목록 포함 대기 {len(tasks)}건",
            "마지막 갱신 "+stamp(max((r["touched"] for r in rooms),default=None))+" KST",
            "미수집 "+(" ".join(gaps) or "없음")]
        lines.extend(f"{r['room']} · {r['kind']} · {r['error'] or '수집 대기'} · 시도 {r['tries']}" for r in tasks[:80])
        await send(i,"\n".join(lines))
    async def collect(self,i:discord.Interaction,대상:discord.TextChannel|discord.ForumChannel|discord.Thread|None=None,
                      방식:Literal["재개","신규","보완"]="재개",시작일:str|None=None,종료일:str|None=None,포스트id:str|None=None):
        await self.start(i)
        o=self.o
        if 대상 and not admit(o,대상):raise Notice("권한이나 검색 제외 설정을 확인하세요.")
        if 포스트id and (not 포스트id.isdecimal() or len(포스트id)>19 or int(포스트id)>=2**63 or 대상):
            raise Notice("포스트 ID 또는 대상 중 하나만 입력해 주세요.")
        rid=int(포스트id) if 포스트id else getattr(대상,"id",None)
        if 포스트id and not await o.pool.fetchval("SELECT 1 FROM academy_events.search_rooms WHERE guild=$1 AND room=$2",o.gid,rid):
            obj=await o.guild.fetch_channel(rid)
            if not isinstance(obj,discord.Thread) or not admit(o,obj):raise Notice("수집 가능한 포스트가 아니에요.")
            await o.index.metadata(obj)
        def snow(s,end=False):
            if not s:return 0
            try:
                t=datetime.strptime(s,"%Y-%m-%d").replace(tzinfo=KST)+timedelta(days=int(end))
                if not 2015<=t.year<=2100:raise ValueError()
                return discord.utils.time_snowflake(t)-(0 if end else 1)
            except ValueError: raise Notice("실제 게시일을 YYYY-MM-DD로 써 주세요.")
        lo,hi=snow(시작일),snow(종료일,True)
        if hi and lo>=hi-1:raise Notice("시작일이 종료일보다 늦어요.")
        count=await o.index.seed(rid,방식,lo,hi)
        if not o.cfg.get("index_auto",True):await o.configure(i.user.id,{"index_manual":True})
        await send(i,f"대조한 수집 작업 {count}건 · 중복은 합쳐요. /검색 상태에서 진행률을 볼 수 있어요.")
    async def refresh(self,i:discord.Interaction,방식:Literal["신규","보완","캐시","재개"]="신규"):
        if 방식!="캐시":return await self.collect(i,방식=방식)
        await self.start(i)
        self.o.index.clear()
        self.o.kb.invalidate()
        await send(i,"검색과 답변 캐시를 비웠어요. 저장된 원문은 유지돼요.")
    async def trace(self,i:discord.Interaction,질문:ac.Range[str,2,480]|None=None,
                    게시채널:discord.TextChannel|discord.Thread|None=None):
        await self.start(i)
        o=self.o
        index=o.index
        if 질문:
            await index.search(질문,"qa",Audience(i.user,게시채널 or i.channel,personal=not 게시채널))
        tr=index.traces.get(i.user.id)
        last=index.last_ai.get(i.user.id)
        if not tr and not last:raise Notice("먼저 질문을 입력해 검색을 시험하세요.")
        lines=["**색인 검색 진단** · 미리보기는 AI를 호출하지 않아요."]
        if tr:
            lines+=["검색어 "+" · ".join(tr["keys"]),"추가 단서 "+" · ".join(tr["expanded"]+tr["dates"]),
                    f"조사 {tr['rounds']}단계 · 후보 {tr['count']}건 · Discord {tr['api']}회 · 캐시 {tr['cache']}",
                    "종료 "+tr["end"],"미확인 "+", ".join(tr["missing"]),"제외·보조 "+str(dict(tr["excluded"])),
                    "수집 대기 "+str(tr.get("gaps",[])),"선별한 근거"]
            lines += [f"{t} · {mid} · {score}점 · {rel}" for t,mid,score,rel in tr["selected"]]
            lines.extend(f"제외 · {t} · {mid} · {score}점 · {why}" for t,mid,score,why in tr.get("dropped",()))
            lines+=["채널 적합도 (★ 우선) "+", ".join(f"{'★' if fav else ''}{name} {weight}" for name,weight,fav in tr.get("routes",()))]
            if tr.get("recovery"):lines+=["자동 보완 "+tr["recovery"]]
            lines+=["탐색 채널 "+", ".join(tr["channels"]),"관련 포스트 "+", ".join(tr["posts"])]
        if last:
            lines+=["마지막 질문 모델 입력에 구성한 출처 · 캐시 적중 시 외부 재전송 없음"]+[
                d["title"]+" · "+d["stamp"]+" · "+str(d["mid"]) for d in last if index.valid(d,Audience(i.user,i.channel,True))]
        await send(i,"\n".join(lines))
    async def setup(self,i:discord.Interaction,인증역할:discord.Role|None=None,역할처리:Literal["추가","제거"]="추가",
                  자동색인:bool|None=None,간격초:ac.Range[int,4,3600]|None=None,과거일수:ac.Range[int,0,36500]|None=None,
                  조사단계:ac.Range[int,2,6]|None=None,후보수:ac.Range[int,32,1600]|None=None,
                  채널:discord.TextChannel|discord.ForumChannel|None=None,우선순위:Literal["기본","우선","제외"]|None=None,
                  별칭:ac.Range[str,2,90]|None=None):
        await self.start(i)
        o=self.o
        patch={k:v for k,v in zip(("index_auto","index_seconds","index_days","index_hops","index_candidates"),(자동색인,간격초,과거일수,조사단계,후보수)) if v is not None}
        if 자동색인 is not None:patch["index_manual"]=False
        if 인증역할:
            ids=set(o.cfg.get("auth_roles",[]))
            if 역할처리=="추가":
                if not ordinary(o,인증역할):raise Notice("관리·봇 역할은 인증 역할로 사용할 수 없어요.")
                ids.add(인증역할.id)
            else:ids.discard(인증역할.id)
            patch["auth_roles"]=sorted(ids)
        if bool(채널)!=bool(우선순위):raise Notice("채널과 우선순위를 함께 선택해 주세요.")
        if 채널:
            prefs=dict(o.cfg.get("discovery_channels",{}))
            if 우선순위=="우선" and not admit(o,채널,base=True):raise Notice("보호 구역 또는 권한을 확인하세요.")
            if 우선순위=="기본":prefs.pop(str(채널.id),None)
            else:prefs[str(채널.id)]=우선순위
            patch["discovery_channels"]=prefs
        if 별칭:
            a,_,b=별칭.partition("=")
            if not _ or not re.fullmatch("[가-힣a-zA-Z0-9 _-]{2,40}",a) or b and not re.fullmatch("[가-힣a-zA-Z0-9 _-]{2,40}",b):
                raise Notice("별칭은 원명=다른이름 형식으로 쓰고 제거할 때는 원명= 만 입력하세요.")
            al=dict(o.cfg.get("aliases",{}))
            if b:al[a.strip()]=b.strip()
            else:al.pop(a.strip(),None)
            patch["aliases"]=al
        if patch:
            await o.configure(i.user.id,patch)
            o.index.traces.clear()
            if 과거일수 is not None:await o.pool.execute("UPDATE academy_events.search_rooms SET done=false WHERE guild=$1",o.gid)
        cfg=o.cfg
        await send(i,"**검색 설정**\n인증 역할 "+(" ".join(f"<@&{x}>" for x in cfg.get("auth_roles",[])) or "일반 역할 자동 판정")+
            f"\n자동 색인 {cfg.get('index_auto',True)} · {cfg.get('index_seconds',12)}초 간격 · 과거 {cfg.get('index_days') or '전체'}"+
            f"\n조사 {cfg.get('index_hops',3)}단계 · 재정렬 후보 {cfg.get('index_candidates',240)}건 · 별칭 {len(cfg.get('aliases',{}))}개"+
            "\n"+" ".join(f"<#{k}> {v}" for k,v in cfg.get("discovery_channels",{}).items()))
    async def tools(self,i:discord.Interaction):
        from .intent import TOOLS
        await self.start(i)
        await send(i,"**관리실 실행 도구**\n"+" · ".join(sorted(TOOLS-{"자동안내"}))+
            "\n/운영 제안 → 실행계획 · 한 줄마다 대상과 작업, 따옴표로 감싼 값을 적어 주세요.\n채널 이동에는 대상 카테고리 이름, 포럼 작성에는 제목과 본문이 필요해요.\n"
            "역할 지급·회수는 멤버 선택과 지급 허용 목록을 확인해요. 공식 Discord 예약 행사는 행사 이름이나 ID로 선택하세요.\n"
            "FAQ·규정·패널·프롬프트·경고·추방·삭제 대기는 기존 /자동화 지시의 작업 선택을 이용하세요. 자동안내는 자율운영 전용이에요.")
    async def listing(self,i:discord.Interaction):
        await self.start(i)
        o=self.o
        parts=["**승인 대기와 실행 기록**"]
        for table,kind in (("jobs","검토"),("auto_plans","운영안")):
            for r in await o.pool.fetch(f"SELECT * FROM academy_events.{table} WHERE guild=$1 AND state IN ('pending','hold','approved','running') ORDER BY updated DESC LIMIT 25",o.gid):
                b=json.loads(r["body"])
                parts.append(f"{kind} #{r['id']} · {r['state']} · {b.get('action')} · "+(preview(b["steps"]) if b.get("frozen") else str(b.get("target",""))+" "+str(b.get("value",""))[:180]))
        if o.steward.ready:
            for a in await o.pool.fetch("""SELECT id,state,channel,data->>'kind' task FROM academy_events.initiatives
                  WHERE guild=$1 AND state IN ('waiting','sending','working') ORDER BY due LIMIT 15""",o.gid):
                parts.append(f"후속 확인 #{a['id']} · {a['state']} · <#{a['channel']}> · {a['task'] or '자율운영'}")
        parts.extend(report(r) for r in await o.pool.fetch("SELECT * FROM academy_events.exec_runs WHERE guild=$1 ORDER BY (state IN ('approved','running','verifying','queued')) DESC,updated DESC LIMIT 20",o.gid))
        await send(i,"\n".join(parts))
    async def manage(self,i:discord.Interaction,번호:int,동작:Literal["상세","재시도","취소","복구"]="상세"):
        await self.start(i)
        row=await self.o.runs.manage(번호,동작,i.user.id)
        body=report(row)
        if 동작=="상세":
            body+="\n"+"\n".join(f"{v['at']} · {LABEL.get(v['state'],v['state'])}" for v in json.loads(row["log"]))
        await send(i,body)
