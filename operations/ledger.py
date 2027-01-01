"""One approved immutable request per origin. Persist a write fence before each side effect."""
import asyncio, json, aiohttp, discord
from ai import Notice
from . import executor as api

TABLE="academy_events.exec_runs"
LABEL={"approved":"승인 완료","queued":"실행 대기","running":"실행 중","verifying":"결과 검증 중",
       "done":"실행 성공","failed":"실행 실패","partial":"부분 성공","blocked":"실행 불가","cancelled":"취소"}
def unpack(v):
    return json.loads(v) if isinstance(v,str) else v
def report(row):
    parts=[f"#{row['id']} · {LABEL[row['state']]} · {row['origin']}"]
    for i,s in enumerate(unpack(row["steps"]),1):
        parts.append(f"{i}. {s['op']} · {api.address(s)} · {s.get('stage','대기')}\n"
            f"전 {api.shown(s['before'])} → 요청 {api.shown(s['value'])} · 조회 {api.shown(s['actual']) if 'actual' in s else '미확인'}")
        if s.get("error"): parts.append(s["error"]+(" · 재시도 가능" if s.get("retry") else " · 재실행 금지, 현황 확인"))
    return "\n".join(parts)

def failure(exc):
    code=getattr(exc,"status",0)
    message={403:"권한 부족 또는 역할 서열 제한",404:"대상 삭제 또는 접근 불가",429:"호출 제한",400:"Discord 값 제한"}.get(code,"")
    transient=code==429 or code>=500 or isinstance(exc,(discord.RateLimited,aiohttp.ClientError,OSError))
    if isinstance(exc,Notice): message=str(exc)
    return (message or type(exc).__name__)+(f" · HTTP {code}" if code else ""),transient

def delay(exc):
    h=getattr(getattr(exc,"response",None),"headers",{})
    try: return max(float(getattr(exc,"retry_after",0) or h.get("Retry-After",0)),30.)
    except (ValueError,TypeError): return 90.

def adapt(b):
    """Map stored R24 cards, preserving their value, permissions and approval scope."""
    op=b["action"]
    if op not in api.TOOLS|{"FAQ","규정"}:return
    value=b.get("value")
    if op in api.BITS:value={"허용":True,"거부":False,"초기화":None}.get(value,value)
    s={k:b[k] for k in ("target","uid","role","label","ticket") if b.get(k)}
    s.update(op=op,value=value,before=b.get("before"))
    return s

class Runs:
    def __init__(self,o):
        self.o=o
        self.lock=asyncio.Lock()
        self.ready=False
    async def install(self):
        await self.o.pool.execute(f"""CREATE TABLE IF NOT EXISTS {TABLE}(
            id bigserial PRIMARY KEY,guild bigint NOT NULL,origin text NOT NULL,actor bigint NOT NULL,
            steps jsonb NOT NULL,state text NOT NULL DEFAULT 'approved',rev int DEFAULT 0,
            log jsonb DEFAULT '[]',due timestamptz DEFAULT now(),updated timestamptz DEFAULT now(),
            UNIQUE(guild,origin)); ALTER TABLE {TABLE} ENABLE ROW LEVEL SECURITY; REVOKE ALL ON {TABLE} FROM PUBLIC""")
        self.ready=True
    async def submit(self,origin,steps,actor,conn=None):
        return await (conn or self.o.pool).fetchval(f"""INSERT INTO {TABLE}(guild,origin,steps,actor)
              VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING RETURNING id""",self.o.gid,origin,json.dumps(steps),actor)
    async def get(self,origin):
        return await self.o.pool.fetchrow(f"SELECT * FROM {TABLE} WHERE guild=$1 AND origin=$2",self.o.gid,origin)
    async def persist(self,row,steps,state,seconds=0):
        saved=await self.o.pool.fetchrow(f"""UPDATE {TABLE} SET rev=rev+1,state=$3,steps=$4,updated=now(),
            due=now()+$5::double precision*interval '1 second',
            log=log||jsonb_build_array(jsonb_build_object('at',now(),'state',$3::text,'steps',$4::jsonb))
            WHERE id=$1 AND rev=$2 RETURNING *""",row["id"],row["rev"],state,json.dumps(steps),seconds)
        if not saved: raise Notice("다른 실행자가 처리 중이에요.")
        return saved
    async def run(self,origin):
        o=self.o
        async with self.lock,o.action_lock:
            row=await o.pool.fetchrow(f"""UPDATE {TABLE} SET state='running',rev=rev+1,updated=now()
             WHERE guild=$1 AND origin=$2 AND ((state IN ('approved','queued') AND due<=now()) OR
             (state IN ('running','verifying') AND updated<now()-interval '10 minutes')) RETURNING *""",o.gid,origin)
            if not row: return await self.get(origin)
            steps=unpack(row["steps"])
            seconds=0
            for s in steps:
                if s.get("verified") or s.get("terminal"): continue
                if s.get("depends") and not steps[0].get("verified"):
                    if steps[0].get("terminal"):
                        s.update(terminal=True,error="선행 작업 실패로 중단",stage="실행 불가",retry=False)
                    continue
                s["key"]=f"run:{row['id']}:{steps.index(s)}"
                create=s["op"] in api.NEW|api.POST
                s.update(tries=s.get("tries",0)+1,error="",retry=False,stage="사전 조회")
                s.pop("actual",None)
                try:
                    if create and s.get("writing") and not s.get("receipt"):
                        raise Notice("전송 결과 불명, 중복 방지를 위해 재전송하지 않아요.")
                    actual,obj=await api.inspect(o,s,verify=bool(s.get("receipt")))
                    s["actual"]=actual
                    if actual!=s["value"]:
                        if s.get("receipt") or actual!=s["before"]:
                            raise Notice("승인 뒤 실제 값이 달라졌어요. 새 계획이 필요해요.")
                        s.update(stage="요청",writing=True)
                        row=await self.persist(row,steps,"running")
                        await api.write(o,s,obj,row["actor"])
                        s.update(stage="결과 검증")
                        s.pop("actual",None)
                        row=await self.persist(row,steps,"verifying")
                        s["actual"],_=await api.inspect(o,s,verify=True)
                        if s["actual"]!=s["value"]:
                            raise Notice("재조회한 값이 요청과 일치하지 않아요.")
                    s.update(verified=True,stage="검증 성공",writing=False)
                except Exception as exc:
                    msg,transient=failure(exc)
                    if getattr(exc,"status",0) in (400,403,404,429) and not s.get("receipt"): s["writing"]=False
                    unsafe=create and s.get("writing") and not s.get("receipt")
                    if s["stage"]=="요청":
                        s.pop("actual",None)
                        if not transient and not unsafe and not create:
                            try: s["actual"],_=await api.inspect(o,s,verify=True)
                            except Exception: pass
                    s.update(error=msg,stage=s["stage"]+" 실패",retry=not unsafe and not isinstance(exc,Notice))
                    if transient and not unsafe and s["tries"]<3:
                        seconds=delay(exc)*s["tries"]
                        break
                    s["terminal"]=True
                    if getattr(exc,"status",0)==429 or isinstance(exc,discord.RateLimited):
                        if any(not t.get("terminal") and not t.get("verified") for t in steps): seconds=delay(exc)
                        break
                row=await self.persist(row,steps,"running")
            n=sum(bool(s.get("verified")) for s in steps)
            final="queued" if seconds else "done" if n==len(steps) else "partial" if n else (
                "blocked" if all(s["stage"].startswith("사전") for s in steps) else "failed")
            row=await self.persist(row,steps,final,seconds)
            await self.sync(row)
            return row
    async def sync(self,row):
        if row["origin"].startswith("idea:"):
            await self.o.audit(row["actor"],"자동 업데이트 "+LABEL[row["state"]],{"실행":row["id"],"결과":report(row)[:900]})
            return
        if row["origin"].startswith("plan:"):
            pid=int(row["origin"].split(":")[1])
            plan=await self.o.pool.fetchrow("""UPDATE academy_events.auto_plans SET state=$3,outcome=$4,
              updated=now(),rev=rev+1 WHERE guild=$1 AND id=$2 AND state IS DISTINCT FROM $3 RETURNING *""",
              self.o.gid,pid,row["state"],report(row)[:650])
            if plan:
                await self.o.audit(row["actor"],"운영안 "+row["state"],{"번호":pid,"실행":row["id"]})
                try: await self.o.center.plans.display(plan)
                except discord.HTTPException:pass
            return
        if not row["origin"].startswith("job:"): return
        from . import actions
        jid=int(row["origin"].split(":")[1])
        receipt=next((s["receipt"] for s in unpack(row["steps"]) if s.get("delivery") and s.get("verified")),None)
        job=await self.o.pool.fetchrow("""UPDATE academy_events.jobs SET state=$3,updated=now(),rev=rev+1,
            body=jsonb_set(body,'{result}',to_jsonb($4::text)) || $5::jsonb WHERE guild=$1 AND id=$2
            AND state IS DISTINCT FROM $3 RETURNING *""",self.o.gid,jid,row["state"],report(row),json.dumps({"update_id":receipt} if receipt else {}))
        if job:
            b=unpack(job["body"])
            await self.o.audit(row["actor"],"실행 "+row["state"],{"번호":row["id"]},job=jid)
            if receipt and b.get("ticket"):
                await self.o.tickets.pause(b["ticket"],False,row["actor"])
        if job and job["message"]:
            try: await actions.display(self.o,actions.unpack(job))
            except discord.HTTPException: pass
    async def tick(self):
        if not self.ready or self.lock.locked(): return
        for r in await self.o.pool.fetch(f"""SELECT r.* FROM {TABLE} r WHERE guild=$1 AND (
            (state IN ('approved','queued') AND due<=now()) OR
            (state IN ('running','verifying') AND updated<now()-interval '10 minutes')
            OR (state NOT IN ('approved','running','verifying') AND EXISTS(SELECT 1 FROM academy_events.auto_plans p
                WHERE p.guild=r.guild AND r.origin='plan:'||p.id AND p.state IN ('running','queued') AND p.state<>r.state))
            OR (state NOT IN ('approved','running','verifying') AND EXISTS(SELECT 1 FROM academy_events.jobs j
                WHERE j.guild=r.guild AND r.origin='job:'||j.id AND j.state IN ('running','queued','uncertain') AND j.state<>r.state))) ORDER BY due LIMIT 4""",self.o.gid):
            if r["state"] in ("approved","running","verifying","queued"):
                await self.run(r["origin"])
            else: await self.sync(r)
    async def manage(self,idx,op,actor):
        r=await self.o.pool.fetchrow(f"SELECT * FROM {TABLE} WHERE guild=$1 AND id=$2",self.o.gid,idx)
        if not r: raise Notice("해당 실행 기록이 없어요.")
        if op=="상세": return r
        steps=unpack(r["steps"])
        if op=="취소" and r["state"] in ("approved","queued"):
            row=await self.persist(r,steps,"cancelled")
            await self.sync(row)
            return row
        if op=="재시도" and r["state"] in ("partial","failed","blocked"):
            if not any(s.get("retry") for s in steps): raise Notice("새 실행안 또는 현황 확인이 필요해요.")
            for s in steps:
                if s.get("depends") and s.get("stage")=="실행 불가": s.update(terminal=False)
                if s.get("retry"): s.update(terminal=False,tries=0)
            await self.persist(r,steps,"queued")
            return await self.run(r["origin"])
        if op=="복구" and r["state"] in ("partial","done","cancelled"):
            rev=[]
            for s in reversed(steps):
                if not s.get("verified") or s["before"]==s["value"]: continue
                if s["op"] not in api.REVERSIBLE: raise Notice("되돌릴 수 없는 단계가 있어요. 개별 변경을 요청해 주세요.")
                x={k:s[k] for k in ("target","op","role","mid","event","uid","name","role_name","label","ticket") if k in s}
                x.update(before=s["value"],value=s["before"],rollback=True)
                rev.append(x)
            if not rev: raise Notice("복구할 변경이 없어요.")
            key=f"undo:{idx}"
            await self.submit(key,rev,actor)
            return await self.run(key)
        raise Notice("현재 상태에서는 요청한 작업을 할 수 없어요.")
