"""한 서버의 운영 주기와 상태. 외부 API 장애와 재연결 시 중복 실행을 제한한다."""

from __future__ import annotations
import asyncio
import weakref
import json
import logging
import time
from collections import Counter
from dataclasses import asdict

import discord
from ai import Notice
from service import NO_PINGS, PublishedAnswer
from .visibility import sensitive_options
from roleplay.event_store import dump
from roleplay.play import Actor, Scene
from roleplay import recruitment
from .access import in_management, MANAGEMENT_CATEGORY
from .commands import Commands
from .models import Router
from .knowledge import Knowledge
from .tickets import Tickets
from . import actions, community, interval

log = logging.getLogger("academy")
BUMP = 1360220346942226465


class Operations(Commands):
    def __init__(self, bot):
        self.bot = bot
        self.gid = bot.server.id
        self.staff = bot.service.cfg.staff
        self.cfg = {}
        self.db = self.pool = self.worker = None
        self.action_lock = asyncio.Lock()
        self.plan_locks = weakref.WeakValueDictionary()
        self.config_lock = asyncio.Lock()
        self.router = Router(self)
        self.kb = Knowledge(self)
        self.source_batches = {}
        self.pending_sources = set()
        self.tickets = Tickets(self)
        self.hits = Counter()
        self.warnings = {}
        self.interval_changed = asyncio.Event()
        self.interval_worker = None
        self.install()
        from .center import Center

        self.center = Center(self)
        from .autonomy import Steward
        self.steward = Steward(self)
        from .ledger import Runs
        from .indexer import Index
        from .console import Console
        self.runs, self.index = Runs(self), Index(self)
        self.console = Console(self)
        bot.rp.ops = self
        bot.rp.engine.ops = self

    @property
    def guild(self):
        return self.bot.get_guild(self.gid)

    def staff_channel(self):
        ch = self.guild.get_channel(self.staff)
        if (
            not isinstance(ch, discord.TextChannel)
            or ch.guild.id != self.gid
            or (
                hasattr(self.guild, "default_role")
                and ch.permissions_for(self.guild.default_role).view_channel
            )
        ):
            raise Notice(
                "STAFF_CHANNEL_ID는 일반 유저가 볼 수 없는 관리실로 지정해 주세요."
            )
        return ch

    def is_admin(self, i):
        return (
            i.guild_id == self.gid
            and in_management(i, self.bot.service.cfg)
            and i.user.guild_permissions.administrator
        )

    def guard(self, i, scope=None):
        if not in_management(i, self.bot.service.cfg):
            raise Notice("관리실 또는 관리 카테고리 안에서 실행하세요.")
        if not self.is_admin(i):
            allowed = self.cfg.get("managers", {}).get(scope)
            if not allowed or not any(r.id == allowed for r in i.user.roles):
                raise Notice("지정한 담당자 또는 서버 관리자만 사용할 수 있어요.")
        self.staff_channel()
        if not self.pool:
            raise Notice(
                "운영 DB가 잠겨 있어요. DATABASE_URL과 시작 로그를 확인하세요."
            )

    async def begin(self, i, scope=None, *, shared=True):
        self.guard(i, scope)
        await i.response.defer(ephemeral=not shared or sensitive_options(i), thinking=True)

    async def open(self):
        if self.bot.events.db:
            try:
                db = self.bot.rp.db
                cfg = await db.pool.fetchval(
                    "SELECT config FROM academy_events.ops WHERE guild=$1", self.gid
                )
                self.cfg = json.loads(cfg or "{}")
                self.db, self.pool = db, db.pool
                await self.steward.install()
                await self.kb.archive.install()
                await self.runs.install()
                await self.index.install()
            except Exception as exc:
                self.pool=None
                log.error("운영 설정 로드 보류 · %s", type(exc).__name__)
                return
            self.kb.invalidate()

    def ready(self):
        if self.bot.rp.db and (not self.worker or self.worker.done()):
            self.worker = asyncio.create_task(self.run())

    async def close(self):
        tasks = [
            t
            for t in [
                self.worker,
                self.interval_worker,
                self.index.worker,
                *self.center.tasks,
                *self.tickets.work.values(),
                *self.source_batches.values(),
            ]
            if t
        ]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self.pool:
            try:
                await self.flush()
                if self.index.ready: await self.index.flush()
            except Exception:
                log.warning("종료 집계 저장 실패")

    async def warn(self, msg):
        if self.warnings.get(msg, 0) > time.monotonic():
            return
        self.warnings[msg] = time.monotonic() + 900
        log.warning("운영 경고 · %s", msg[:50].split("FAQ")[0])
        try:
            await self.staff_channel().send(msg[:1550], allowed_mentions=NO_PINGS)
        except Exception:
            log.warning("관리실 전송 권한 확인")

    async def audit(self, actor, action, detail, job=None, conn=None):
        await (conn or self.pool).execute(
            "INSERT INTO academy_events.audit(guild,actor,job,action,detail) VALUES($1,$2,$3,$4,$5)",
            self.gid,
            actor,
            job,
            action,
            dump(detail),
        )

    async def configure(self, actor, patch):
        if not patch:
            return
        if patch.get("category") in (MANAGEMENT_CATEGORY, 1480156101122199754):
            raise Notice("관리 카테고리와 티켓 전용 카테고리를 구분하세요.")
        previous_sources = self.cfg.get("sources", {})
        async with self.config_lock:
            async with self.db.tx() as c:
                raw = await c.fetchval(
                    "SELECT config FROM academy_events.ops WHERE guild=$1 FOR UPDATE",
                    self.gid,
                )
                current = json.loads(raw)
                if (("sources" in patch and previous_sources != current.get("sources", {}))
                        or any(self.cfg.get(k) != current.get(k) for k in patch)):
                    self.cfg = current
                    raise Notice("다른 관리자가 설정을 바꿨어요. 최신 값을 확인하세요.")
                result = {**current, **patch}
                if "sources" in patch:
                    # 등록 해제와 문서 비활성화를 같은 트랜잭션에서 처리한다.
                    removed = set(current.get("sources", {})) - set(result["sources"])
                    for cid in removed:
                        await c.execute(
                            "UPDATE academy_events.docs SET current=false WHERE guild=$1 AND source=$2 AND current",
                            self.gid, int(cid),
                        )
                await c.execute(
                    "UPDATE academy_events.ops SET config=$2,bump_due=CASE WHEN $3 THEN $4 ELSE bump_due END WHERE guild=$1",
                    self.gid,
                    dump(result),
                    "bump" in patch,
                    int(time.time()) + 7200,
                )
                await self.audit(
                    actor,
                    "설정 변경",
                    {"전": {k: current.get(k) for k in patch}, "후": patch},
                    conn=c,
                )
            self.cfg = result
            self.index.last_seed=0
            if "category" in patch and patch["category"]:
                await self.baseline()
            self.kb.invalidate()
            if "refresh" in patch or "refresh_seconds" in patch:
                self.interval_changed.set()

    async def application(self, tid, status, applicant=None):
        if self.pool:
            await self.pool.execute(
                """INSERT INTO academy_events.applications AS a(guild,tid,status,applicant) VALUES($1,$2,$3,$4)
               ON CONFLICT(guild,tid) DO UPDATE SET status=$3,applicant=coalesce($4,a.applicant),updated=now()""",
                self.gid,
                tid,
                status,
                applicant,
            )

    async def school(
        self, i, *, tier=None, question=None, attachment=None, publish=True
    ):
        f = "review" if tier else "qa"
        if tier:
            await i.response.edit_message(
                content="신청서를 확인하고 있어요…",
                view=None,
                allowed_mentions=NO_PINGS,
            )
        else:
            await i.response.defer(thinking=True, ephemeral=True)
        try:
            client = self.router.school_ai(f)
            if tier:
                text = await self.bot.service.review(i, tier, publish=True, ai=client)
                await self.application(
                    i.channel_id,
                    "passed" if i.channel_id in self.bot.service.passed else "pending",
                    i.user.id,
                )
            else:
                if attachment and (
                    self.tickets.valid(i.channel)
                    or getattr(i.channel, "category_id", None)
                    == (self.cfg.get("category") or 1366194804802715728)
                ):
                    if (
                        not self.pool
                        or await self.pool.fetchval(
                            "SELECT kind FROM academy_events.tickets WHERE guild=$1 AND channel=$2",
                            self.gid,
                            i.channel_id,
                        )
                        != "general"
                    ):
                        raise Notice(
                            "사건·외부 문의방에서는 증거 사진을 AI에 보내지 않아요. 메시지에 첨부하면 운영진이 확인할게요."
                        )
                # 티켓도 질문을 받은 채널 안에서만 공유한다.
                text = await self.bot.service.ask(
                    i,
                    question,
                    publish=publish,
                    ai=client,
                    review=self.center.support.review_command,
                    **({"attachment": attachment} if attachment else {}),
                )
        except Notice as exc:
            if any(
                k in str(exc)
                for k in (
                    "OpenAI",
                    "OpenRouter",
                    "API_KEY",
                    "GPT",
                    "모델",
                    "응답 검증",
                    "연결 지연",
                    "허용 목록",
                    "운영자 API",
                )
            ):
                await self.warn(f"{f} 자동 응답 실패 · {exc}")
                text = "지금 응답할 수 없어요. 운영진에게 알렸어요."
            else:
                text = str(exc)
        except Exception as exc:
            await self.warn(f"{f} · {type(exc).__name__} · 채널 및 DB 권한 확인")
            text = "처리 결과를 확인할 수 없어요. 운영진에게 알렸어요."
        if isinstance(text, PublishedAnswer) and hasattr(i, "delete_original_response"):
            # 채널에 답변을 한 번만 게시한다. 내용 검사에 쓴 개인 대기 표시는 남기지 않는다.
            try:
                await i.delete_original_response()
                return
            except discord.NotFound:
                return
            except (discord.HTTPException, OSError):
                pass
        await i.edit_original_response(
            content=text, view=None, allowed_mentions=NO_PINGS
        )

    async def message(self, m):
        if (
            m.channel.id == self.staff
            and m.guild and m.guild.id == self.gid
            and not m.author.bot and not m.webhook_id
            and m.content.startswith("!자료등록")
            and m.content.split(maxsplit=1)[0] == "!자료등록"
            and isinstance(m.author, discord.Member)
            and m.author.guild_permissions.administrator
        ):
            # Discord에 이전 명령이 남아 있어도 지정 관리실의 관리자만 직접 등록할 수 있다.
            try:
                self.staff_channel()
                if not self.pool:
                    raise Notice("운영 DB에 연결되지 않았어요. 시작 로그를 확인해 주세요.")
                parts = m.content.split()
                scope = parts.pop() if parts[-1] in ("자동", "공개", "관리실") else "자동"
                if len(parts) < 3:
                    raise Notice(
                        "사용법 · `!자료등록 채널ID 유형` 또는 `!자료등록 채널ID 유형 관리실`\n"
                        "채널ID 자리에 채널 링크도 가능해요. 유형 예시 · 이벤트, 유저이벤트, 캐릭터, 집단, 종족, 세계관, 서버정보, 역극, 공지, 신청서, 유저사례, 유저소통, 기타"
                    )
                label = "".join(parts[2:])
                if label == "제외":
                    raise Notice("자료 제외는 /운영 자료에서 처리해 주세요.")
                text = await self._save_source(
                    m.author, parts[1], label, scope, None, direct=True
                )
            except Notice as exc:
                text = str(exc)
            except Exception as exc:
                log.warning("자료 등록 처리 확인 필요 · %s", type(exc).__name__)
                text = "자료 등록 상태를 확인하지 못했어요. 시작 로그와 운영 자료 목록을 확인해 주세요."
            await m.channel.send(text, allowed_mentions=NO_PINGS)
            return True
        if not self.pool:
            return False
        if isinstance(m.channel, discord.Thread):
            self.kb.history.thread_change(m.channel.id, parent=m.channel.parent_id)
        self.kb.discovery.observe(m)
        self.steward.observe(m)
        if await self.center.observe(m):
            self.hits[m.channel.id] += 1
            return True
        if await self.tickets.accept(m):
            return True
        if m.author.bot or m.webhook_id:
            if m.author.bot and not m.webhook_id and self.cfg.get("sources", {}).get(
                str(m.channel.id), {}
            ).get("label") == "유저사례":
                await self.changed(m.channel.id, new=True)
            return False
        if (
            m.channel.id != self.staff
            and getattr(m.channel, "category_id", None) != MANAGEMENT_CATEGORY
        ):
            self.hits[m.channel.id] += 1
        if (
            m.channel.id == m.id
            and getattr(m.channel, "parent_id", None) == self.bot.service.cfg.forum
        ):
            await self.application(m.id, "pending", m.author.id)
            await self.center.mod.application(m)
        if isinstance(m.channel, discord.Thread) and m.channel.id == m.id:
            await self.changed(m.channel.parent_id, new=True)
        else:
            await self.changed(m.channel.id, new=True)
        return False

    async def changed(self, cid, *, new=False, mids=None):
        if mids:
            self.kb.reader.drop(cid)
        if self.pool and str(cid) in self.cfg.get("sources", {}):
            self.kb.checked.pop(cid, None)
            # 메시지마다 예약하지 않는다. 수정·삭제된 내용은 주기와 무관하게 즉시 제외한다.
            if new or mids or isinstance(self.guild.get_channel(cid), discord.ForumChannel):
                if mids:
                    # 앞서 읽기 시작한 갱신이 수정·삭제 이전 본문을 다시 활성화하지 못하게 한다.
                    self.kb.invalidate()
                    async with self.kb.lock:
                        await self.pool.execute(
                            "UPDATE academy_events.docs SET current=false WHERE guild=$1 AND source=$2 AND current AND mid=ANY($3::bigint[])",
                            self.gid, cid, list(mids),
                        )
                        self.kb.checked.pop(cid, None)
                        self.kb.invalidate()
                self.pending_sources.add(cid)
                return
            if cid in self.pending_sources:
                return
            await self.pool.execute(
                "UPDATE academy_events.docs SET current=false WHERE guild=$1 AND source=$2 AND current",
                self.gid,
                cid,
            )
            self.kb.invalidate()
            # 연속 편집·삭제는 한 번만 읽는다. 조회 도중의 변경은 다음 묶음으로 받는다.
            self.pending_sources.add(cid)
            if cid not in self.source_batches:
                self.source_batches[cid] = asyncio.create_task(self.refresh_batch(cid))
            await asyncio.shield(self.source_batches[cid])

    async def refresh_batch(self, cid, delay=0.8):
        try:
            while cid in self.pending_sources:
                await asyncio.sleep(delay)
                if cid not in self.pending_sources:
                    break
                self.pending_sources.discard(cid)
                try:
                    await self.kb.refresh(cid)
                except Exception as exc:
                    if delay < 1:
                        raise
                    log.warning("운영 자료 갱신 보류 · %s · %s", cid, type(exc).__name__)
        finally:
            self.source_batches.pop(cid, None)

    async def flush(self):
        await self.center.flush()
        data = self.hits
        self.hits = Counter()
        if data:
            try:
                await self.pool.executemany(
                    """INSERT INTO academy_events.activity AS a(guild,channel,hits) VALUES($1,$2,$3)
                 ON CONFLICT(guild,channel,day) DO UPDATE SET hits=a.hits+excluded.hits""",
                    [(self.gid, k, v) for k, v in data.items()],
                )
            except Exception:
                self.hits.update(data)
                raise

    async def auto_review(self):
        if not self.cfg.get("review"):
            return
        row = await self.pool.fetchrow(
            """SELECT p.eid,p.episode FROM academy_events.episodes p
           WHERE p.guild=$1 AND p.saved_at>=now()-interval '1 day'
           AND NOT EXISTS(SELECT FROM academy_events.audit a WHERE a.guild=p.guild AND a.action='자동 회고 시작'
               AND a.detail->>'번호'=p.eid::text AND a.detail->>'회차'=p.episode::text)
           ORDER BY p.saved_at LIMIT 1""",
            self.gid,
        )
        if row:
            from .records import review
            from roleplay.event_ai import clip

            eid, ep = row["eid"], row["episode"]
            key = f"recap:{eid}:{ep}"
            if not await self.pool.fetchval(
                """INSERT INTO academy_events.tasks(guild,job) VALUES($1,$2)
                     ON CONFLICT DO NOTHING RETURNING job""",
                self.gid,
                key,
            ):
                return
            await self.audit(
                self.bot.user.id, "자동 회고 시작", {"번호": eid, "회차": ep}
            )
            try:
                body = await review(self, eid)
                await self.staff_channel().send(
                    clip(f"**#{eid} · {ep}화 회고 · 정사 미확정**\n{body}", 1900),
                    allowed_mentions=NO_PINGS,
                )
            except Exception as exc:
                await self.warn(
                    f"#{eid} 회고 실패 · {type(exc).__name__} · /운영 회고로 다시 확인하세요."
                )

    async def bump(self):
        if not self.cfg.get("bump"):
            return
        now = int(time.time())
        ch = self.guild.get_channel(BUMP)
        if not isinstance(ch, discord.TextChannel):
            return
        due = await self.pool.fetchval(
            """UPDATE academy_events.ops SET bump_due=$2+7200 WHERE guild=$1 AND bump_due<=$2 RETURNING bump_due""",
            self.gid,
            now,
        )
        if due:
            await ch.send(
                "**홍보 시간이에요.** 디코리스트의 /bump 와 홍보서버의 /up 을 직접 실행해 주세요.",
                allowed_mentions=NO_PINGS,
            )

    async def save_scene(self, s):
        if not self.pool or not s.active:
            return
        data = {
            k: getattr(s, k)
            for k in (
                "owner",
                "start",
                "model",
                "place",
                "setting",
                "scene_art",
                "style_mode",
                "indent",
                "group",
                "length",
                "note",
                "pinned",
                "spent",
                "turns",
                "last_id",
                "batch",
                "distinct",
                "revision",
                "rid",
                "record_channel",
                "performed",
                "guests",
                "automatic",
            )
        }
        data["participants"] = [[list(k), v] for k, v in s.participants.items()]
        data["cast"] = [asdict(a) for a in s.cast]
        data["bot_ids"] = list(s.bot_ids)
        await self.pool.execute(
            """INSERT INTO academy_events.scenes(guild,tid,body) VALUES($1,$2,$3)
          ON CONFLICT(guild,tid) DO UPDATE SET body=$3,updated=now()""",
            self.gid,
            s.channel.id,
            dump(data),
        )

    async def forget(self, s):
        if self.pool:
            await self.pool.execute(
                "DELETE FROM academy_events.scenes WHERE guild=$1 AND tid=$2 AND body->>'rid'=$3",
                self.gid,
                s.channel.id,
                str(s.rid),
            )

    async def recover_scenes(self):
        rp = self.bot.rp
        for r in await self.pool.fetch(
            "SELECT tid,body FROM academy_events.scenes WHERE guild=$1", self.gid
        ):
            try:
                tid = r["tid"]
                if tid in rp.engine.scenes or tid in rp.event_threads:
                    continue
                ch = self.bot.get_channel(tid) or await self.bot.fetch_channel(tid)
                if (
                    not isinstance(ch, discord.Thread)
                    or ch.guild.id != self.gid
                    or ch.parent_id not in rp.opts.forums
                ):
                    continue
                attrs = json.loads(r["body"])
                attrs["cast"] = [Actor(**a) for a in attrs["cast"]]
                attrs["bot_ids"] = set(attrs["bot_ids"])
                attrs["participants"] = {tuple(k): v for k, v in attrs["participants"]}
                s = Scene(ch, **attrs)
                if tid in rp.engine.scenes or tid in rp.event_threads:
                    continue
                if ch.archived or ch.locked:
                    await rp.engine.end(s, rp.event_archive)
                else:
                    rp.engine.scenes[tid] = s
            except Exception as exc:
                await self.warn(f"역극 {r['tid']} 복원 보류 · {type(exc).__name__}")

    async def baseline(self):
        channels = [
            (
                self.gid,
                ch.id,
                ch.last_message_id if type(ch.last_message_id) is int else 0,
            )
            for ch in self.guild.text_channels
            if self.tickets.valid(ch)
        ]
        if channels:
            await self.pool.executemany(
                "INSERT INTO academy_events.tickets(guild,channel,seen) VALUES($1,$2,$3) ON CONFLICT DO NOTHING",
                channels,
            )

    async def startup(self):
        await self.recover_scenes()
        for e in await self.bot.events.db.active():
            if e.recruitment and e.migrated and e.state in recruitment.OPEN:
                try:
                    await recruitment.restore_board(self.bot.events, e)
                except Notice:
                    pass
                except Exception as exc:
                    await self.warn(f"#{e.eid} 모집 갱신 보류 · {type(exc).__name__}")
        # 최초 연결에서도 읽기 실패한 채널의 구 규정으로 답하지 않는다.
        if self.cfg.get("sources"):
            await self.pool.execute(
                "UPDATE academy_events.docs SET current=false WHERE guild=$1 AND source>0 AND current",
                self.gid,
            )
            self.kb.invalidate()
            await self.kb.refresh()
        if self.interval_worker is None or self.interval_worker.done():
            self.interval_worker = asyncio.create_task(interval.run(self))

        if self.cfg.get("category") and not self.cfg.get("ticket_bootstrapped"):
            # 신규 설치 시 과거 메시지 재응답 금지. 기존 추적 중인 티켓은 미처리분만 복구한다.
            await self.baseline()
            await self.configure(self.bot.user.id, {"ticket_bootstrapped": True})
        await self.tickets.recover(scan=True)
        self.bot.traffic.report("초기 동기화 완료")

    async def run(self):
        first = True
        while not self.bot.is_closed():
            if self.bot.is_ready():
                try:
                    if not self.bot.events.db:
                        await self.bot.events.open()
                        self.bot.events.ready()
                    if not self.pool:
                        await self.open()
                    if not self.pool:
                        await asyncio.sleep(60)
                        continue
                    if first:
                        await self.startup()
                        first = False
                    else:
                        await self.tickets.recover()
                    await self.flush()
                    self.center.tick()
                    self.steward.tick()
                    self.index.tick()
                    self.center.spawn(self.runs.tick())
                    await self.bump()
                    await self.auto_review()
                    stale = await self.pool.fetch(
                        """UPDATE academy_events.jobs SET state='uncertain',rev=rev+1
                        WHERE guild=$1 AND state='running' AND NOT (body ? 'frozen' OR body ? 'ledger_apply') AND updated<now()-interval '10 minutes' RETURNING *""",
                        self.gid,
                    )
                    for j in stale:
                        await actions.display(self, actions.unpack(j))
                    missing = await self.pool.fetch(
                        """SELECT * FROM academy_events.jobs WHERE guild=$1 AND message IS NULL AND updated<now()-interval '2 minutes' LIMIT 3""",
                        self.gid,
                    )
                    for j in missing:
                        await actions.display(self, actions.unpack(j))
                except Exception as exc:
                    await self.warn(
                        f"운영 동기화 보류 · {type(exc).__name__} · 60초 후 재시도"
                    )
            await asyncio.sleep(60)
