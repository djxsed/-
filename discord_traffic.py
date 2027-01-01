"""Discord 로그인 제한에 대응하고 인증 요청과 명령어 동기화를 관리한다."""

from __future__ import annotations

import asyncio
import os
import re
from datetime import datetime, timedelta, timezone
import json
import logging
import math
import time
from collections import Counter, deque
from email.utils import parsedate_to_datetime

import aiohttp
import discord

from ai import digest

log = logging.getLogger("academy")


def _source_schema(commands):
    """관리 자료 검색과 ID 입력이 모두 문자열로 등록됐는지 확인한다."""
    root = {c["name"]: c for c in commands if c.get("type", 1) == 1}
    ops = root.get("운영", {}).get("options", [])
    source = next((opt for opt in ops if opt["name"] == "자료"), {})
    search = {o["name"]: o for o in source.get("options", [])}.get("검색어", {})
    sync = next((opt for opt in ops if opt["name"] == "갱신"), {})
    direct = root.get("자료등록", {}).get("options", [])
    return (
        any(opt["name"] == "주기" and opt["type"] == 3 for opt in sync.get("options", []))
        and search.get("type") == 3
        and search.get("autocomplete") is True
        and any(o["name"] == "채널id" and o["type"] == 3 for o in direct)
        and all(
            {"유저사례", "유저소통", "기타", "캐릭터", "집단", "종족", "서버정보"} <= {
                choice["value"] for opt in group if opt["name"] == "유형"
                for choice in opt.get("choices", [])
            } and any(
                opt["name"] == "범위"
                and any(c["value"] == "자동" for c in opt.get("choices", []))
                for opt in group
            )
            for group in (source.get("options", []), direct)
        )
    )


def _notice_schema(commands):
    group = next((c for c in commands if c.get("name") == "엘라시온"), {})
    subs = {opt["name"]:opt for opt in group.get("options", ())}
    modes = {opt["name"] for opt in subs.get("질문설정",{}).get("options",())
             if {"허가","부분 자동","자동"} <= {v["value"] for v in opt.get("choices",())}}
    return {"명령어","질문방"} <= modes and any(
        opt["name"] == "역할멘션" and opt["type"] == 8 and not opt.get("required")
        for opt in subs.get("메시지", {}).get("options", ())
    )


def _number(value):
    try:
        seconds = float(value)
        if math.isfinite(seconds) and seconds >= 0:
            return seconds
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def _hint(error, data=None):
    """초 단위의 실제 재시도 지시를 우선한다. 버킷 초기화는 별개의 정보다."""
    headers = getattr(getattr(error, "response", error), "headers", {}) or {}
    hint = headers.get("Retry-After")
    delay = _number(hint)
    if hint and delay is None:
        try:
            date = headers.get("Date")
            try:
                stamp = parsedate_to_datetime(date).timestamp() if date else time.time()
            except (ValueError, TypeError, OverflowError, OSError):
                stamp = time.time()
            delay = max(0, parsedate_to_datetime(str(hint)).timestamp() - stamp)
        except (TypeError, ValueError, OverflowError, OSError):
            pass
    body = data.get("retry_after") if isinstance(data, dict) else None
    candidates = [
        (delay, "Retry-After"),
        (_number(body), "retry_after"),
        (_number(getattr(error, "retry_after", None)), "discord.py retry_after"),
    ]
    given = [v for v in candidates if v[0] is not None]
    if given:
        best = max(given, key=lambda v: v[0])
        return math.ceil(best[0]), best[1]
    reset = _number(headers.get("X-RateLimit-Reset-After"))
    if reset and str(headers.get("X-RateLimit-Remaining", "")) == "0":
        return math.ceil(reset), "버킷 초기화"
    return 0, ""


def retry_seconds(error, data=None):
    return _hint(error, data)[0]


async def _describe_limit(response):
    """실제 오류 한 건만 읽는다. 진단에 필요한 정보 외에는 보관하지 않는다."""
    body = b""
    try:
        async with asyncio.timeout(2):
            async for part in response.content.iter_chunked(4096):
                body += part
                if len(body) >= 16384:
                    break
    except (aiohttp.ClientError, TimeoutError):
        pass
    finally:
        response.release()
    data = None
    if body.lstrip().startswith(b"{"):
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            pass
    provider = (
        "Cloudflare 1015"
        if ((b"cloudflare" in body.lower() or response.headers.get("CF-Ray"))
            and re.search(rb"\b(?:error(?: code)?[:\s]*)?1015\b", body.lower()) and not isinstance(data,dict))
        else "HTTP 429"
    )
    return provider, _hint(response, data)


class DiscordTraffic:
    def __init__(self, db, guild):
        self.db, self.guild = db, guild
        self.calls = 0
        self.counts = Counter()
        self.sync_task = None
        self.logging_in = False
        self.login_limited = False
        self.background_until = 0.0
        self.edge_until = 0.0
        self.render_id = os.environ.get("RENDER_SERVICE_ID","").strip()
        self.read_slots = deque()
        self.read_lock = asyncio.Lock()
        self.invalid = deque()
        self.gateway_pending = False
        self.created = time.monotonic()
        self.trace = aiohttp.TraceConfig()
        self.trace.on_request_start.append(self.before)
        self.trace.on_request_end.append(self.after)

    async def in_effect(self):
        """실제 1015에서 수신한 절대 만료만 읽는다. 과거 버전의 예약·전역 상태는 읽지 않는다."""
        if not self.db or not self.render_id:
            return False
        try:
            async with self.db.tx() as c:
                if not await c.fetchval("SELECT to_regclass('academy_private.cf1015_response_v1') IS NOT NULL"):
                    return False
                deadline = await c.fetchval(
                    """SELECT expires FROM academy_private.cf1015_response_v1
                       WHERE guild=$1 AND service=$2 AND expires>clock_timestamp()""",
                    self.guild,self.render_id)
            if isinstance(deadline,datetime):
                remaining=(deadline-datetime.now(timezone.utc)).total_seconds()
                if remaining>0:
                    self.edge_until=time.monotonic()+remaining
                    self.login_limited=True
                    log.warning("같은 Render 서비스에서 받은 Cloudflare 1015 유효 · 인증 요청 생략 · 만료 기준 %s",
                                deadline.astimezone(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M:%S KST"))
                    return True
        except Exception as exc:
            log.warning("1015 응답 기록 조회 생략 · %s",type(exc).__name__)
        return False

    async def record_edge(self, seconds):
        # 기존 만료를 재시작 시각 기준으로 다시 계산하지 않는다. 새 서버 응답만 기록 가능.
        if seconds<=0:
            return
        try:
            deadline=datetime.now(timezone.utc)+timedelta(seconds=seconds)
            kst=deadline.astimezone(timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M:%S KST")
        except OverflowError:
            return
        self.edge_until=max(self.edge_until,time.monotonic()+seconds)
        log.warning("Cloudflare 1015 · 서버 응답 만료 기준 %s",kst)
        if not self.db or not self.render_id:
            return
        try:
            async with self.db.tx() as c:
                await c.execute("""CREATE TABLE IF NOT EXISTS academy_private.cf1015_response_v1 (
                      guild bigint NOT NULL, service text NOT NULL, expires timestamptz NOT NULL,
                      PRIMARY KEY (guild,service));
                    REVOKE ALL ON academy_private.cf1015_response_v1 FROM PUBLIC;""")
                await c.execute("""INSERT INTO academy_private.cf1015_response_v1 AS existing
                    (guild,service,expires) VALUES ($1,$2,$3)
                    ON CONFLICT(guild,service) DO UPDATE SET expires=greatest(existing.expires,excluded.expires)""",
                    self.guild,self.render_id,deadline)
        except Exception as exc:
            log.warning("1015 응답 기록은 이번 실행에서만 유지 · %s",type(exc).__name__)

    def check_edge(self):
        left=self.edge_until-time.monotonic()
        if left>0:
            self.counts["차단 중 생략"]+=1
            raise discord.RateLimited(left)

    async def pace_reads(self):
        # 자료 검색·일일 집계·티켓 등이 동시에 시작해도 대량 읽기만 분산한다.
        async with self.read_lock:
            self.check_edge()
            while True:
                now=time.monotonic()
                while self.read_slots and now-self.read_slots[0]>=1:
                    self.read_slots.popleft()
                if len(self.read_slots)<4:
                    self.read_slots.append(now)
                    return
                await asyncio.sleep(max(0,1-(now-self.read_slots[0])))
                self.check_edge()

    def invalid_count(self):
        cutoff=time.monotonic()-600
        while self.invalid and self.invalid[0] <= cutoff:
            self.invalid.popleft()
        return len(self.invalid)

    def report(self, stage):
        # URL·ID·토큰·본문은 남기지 않는다.
        log.info(
            "Discord %s · 인증 REST 누적 %d회 · 회원 조회 %d · 채팅 조회 %d · 쓰기 %d · 429 %d",
            stage,
            self.calls,
            self.counts["members"],
            self.counts["messages"],
            self.counts["writes"],
            self.counts["limits"],
        )

    async def before(self, session, ctx, params):
        # 경로 분류에는 토큰이나 URL을 저장하지 않는다.
        ctx.authenticated = params.headers.get("Authorization", "").startswith("Bot ")
        if not ctx.authenticated:
            path = getattr(getattr(params, "url", None), "path", "")
            if "/interactions/" in path and path.endswith("/callback"):
                ctx.callback_at = time.monotonic()
            return
        self.check_edge()
        path = params.url.path
        ctx.kind = (
            "인증"
            if path.endswith("/users/@me")
            else "앱 정보"
            if path.endswith("/applications/@me")
            else "검색"
            if path.endswith("/messages/search")
            else "회원"
            if "/members/" in path
            else "기록"
            if path.endswith("/messages") and params.method == "GET"
            else "메시지"
            if "/messages/" in path
            else "명령 등록"
            if "/commands" in path
            else "보관 포스트"
            if "/threads/archived/" in path
            else "기타"
        )
        if params.method=="GET" and ctx.kind in ("검색","기록","회원","메시지","보관 포스트"):
            await self.pace_reads()
        self.counts[ctx.kind] += 1
        self.calls += 1
        if params.method != "GET":
            self.counts["writes"] += 1
        elif "/members/" in params.url.path:
            self.counts["members"] += 1
        elif "/messages" in params.url.path:
            self.counts["messages"] += 1

    async def after(self, session, ctx, params):
        if hasattr(ctx, "callback_at"):
            status = params.response.status
            elapsed = time.monotonic() - ctx.callback_at
            if status >= 400 or elapsed >= 2:
                log.warning("Discord 최초 응답 · HTTP %d · %.2f초", status, elapsed)
            return
        if not getattr(ctx,"authenticated",False):
            return
        headers=getattr(params.response,"headers",{}) or {}
        status=params.response.status
        if status in (401,403) or (status==429 and headers.get("X-RateLimit-Scope")!="shared"):
            self.invalid.append(time.monotonic())
            recent=self.invalid_count()
            if recent in (1,10,50) or recent%100==0:
                log.warning("인증 REST · 최근 10분 401/403/429(shared 제외) %d회 · 이번 HTTP %s · %s",
                            recent,status,getattr(ctx,"kind","미분류"))
        if status in (
            401,
            403,
            404,
        ):
            self.counts[str(params.response.status)] += 1
        if getattr(ctx, "authenticated", False) and params.response.status == 429:
            headers = getattr(params.response, "headers", {}) or {}
            self.counts["limits"] += 1
            kind = getattr(ctx, "kind", "기타")
            # 인증·앱 정보·명령 등록이 429면 해당 시작 작업을 한 번으로 끝낸다.
            # Via가 있는 JSON도 discord.py의 내부 반복 요청에 들어가기 전에 반환한다.
            finish = (
                self.logging_in and kind in ("인증", "앱 정보")
            ) or kind == "명령 등록"
            # JSON 버킷 응답은 라이브러리에서 처리한다. HTML/텍스트 차단만 별도 판정한다.
            edge_response=bool(headers.get("CF-Ray") and "json" not in headers.get("Content-Type","").lower()
                               and hasattr(params.response,"content"))
            if finish or edge_response:
                provider, (hint, label) = await _describe_limit(params.response)
                finish=True
                if provider=="Cloudflare 1015" and label=="Retry-After" and hint:
                    await self.record_edge(hint)
            else:
                provider = "Cloudflare 경유" if headers.get("CF-Ray") else "일반 응답"
                hint, label = _hint(params.response)
            if not self.logging_in:
                # 일반 작업의 429로 전체 봇을 잠그지 않는다. 비필수 자동 조회만 쉬게 한다.
                self.background_until = max(
                    self.background_until, time.monotonic() + min(120, hint or 30)
                )
            log.warning(
                "Discord HTTP 429 · %s · 범위 %s · %s · %s",
                kind,
                headers.get("X-RateLimit-Scope", "미표시"),
                f"서버 응답 {label} {hint}초" if label else "시간 정보 없음",
                provider,
            )
            self.report("429 감지")
            if finish:
                raise discord.HTTPException(params.response, provider)

    def summary(self):
        total = self.calls
        n = self.counts
        mins = max(1, (time.monotonic() - self.created) / 60)
        return (
            f"**Discord 인증 요청** · 이번 실행 {total}회 · 분당 평균 {total / mins:.1f}회\n"
            f"로그인 {n['인증']} · 앱 정보 {n['앱 정보']} · 검색 {n['검색']} · 기록 {n['기록']} · 회원 {n['회원']} · 명령 등록 {n['명령 등록']}\n"
            f"쓰기 요청 전체 {n['writes']} · HTTP 401 {n['401']} · 403 {n['403']} · 404 {n['404']} · 429 {n['limits']}\n"
            f"최근 10분 401·403·429(shared 제외) {self.invalid_count()}회 · 1015 중 생략 {n['차단 중 생략']}회\n"
            "봇 인증이 붙은 Discord REST만 집계해요. 상태 확인·게이트웨이·일부 웹훅·AI·DB 요청은 제외돼요."
        )

    def paused(self):
        return max(self.background_until,self.edge_until) > time.monotonic()

    def ready(self, bot):
        self.gateway_pending = False
        # 같은 프로세스에서 게이트웨이만 재연결한 경우에는 다시 등록하지 않는다.
        if self.sync_task is None:
            self.sync_task = asyncio.create_task(self._background_sync(bot))

    async def close(self):
        if self.sync_task is not None:
            self.sync_task.cancel()
            await asyncio.gather(self.sync_task, return_exceptions=True)

    async def _background_sync(self, bot):
        try:
            await self.sync(bot)
        except Exception as exc:
            log.error(
                "Discord 명령어 동기화 실패 · %s · HTTP %s · 코드 %s · 관리실에서 !자료등록 사용 가능",
                type(exc).__name__,
                getattr(exc, "status", "-"),
                getattr(exc, "code", "-"),
            )

    async def sync(self, bot):
        tree, guild = bot.tree, bot.server
        payload = [cmd.to_dict(tree) for cmd in tree.get_commands(guild=guild)]
        patched = _source_schema(payload)
        if not patched:
            log.warning("자료 등록 패치 누락 · operations/commands.py 경로를 확인하세요.")
        else:
            log.info("자료등록 R23.1 로드 · /운영 자료 검색어 · /자료등록 채널id")
        signature = digest(str(bot.application_id), json.dumps(payload, sort_keys=True))
        db = self.db
        previous = None
        recent = False
        if db:
            try:
                # R4.1의 같은 테이블과 호환한다. 예전 차단 시각은 조회하지 않는다.
                async with db.tx() as c:
                    await c.execute("""CREATE TABLE IF NOT EXISTS academy_private.discord_runtime (
                        guild bigint PRIMARY KEY, commands text, synced timestamptz)""")
                    saved = await c.fetchrow(
                        """SELECT commands, synced BETWEEN now()-interval '1 day' AND now() AS recent
                        FROM academy_private.discord_runtime WHERE guild=$1""", self.guild)
                    if saved:
                        previous,recent = saved["commands"],saved["recent"]
            except Exception as exc:  # noqa: BLE001 - 선택적 캐시
                log.warning("명령어 캐시 읽기 생략 · %s", type(exc).__name__)
                db = None
        if db and previous == signature and tree.translator is None:
            # 재초대나 이전 배포로 인한 불일치를 감지한다. 조회 실패 시 반복 쓰지 않는다.
            if not patched:
                return
            if recent and _notice_schema(payload):
                log.info("변경 없는 서버 명령 · 최근 확인 결과 재사용")
                return
            live = await tree.fetch_commands(guild=guild)
            remote = [c.to_dict() for c in live]
            if _source_schema(remote) and _notice_schema(remote):
                await db.pool.execute("""UPDATE academy_private.discord_runtime SET synced=now()
                    WHERE guild=$1 AND commands=$2""", self.guild,signature)
                log.info("자료등록 R23.1 서버 확인 완료 · 재등록 생략")
                return
            log.warning("자료 등록 명령 누락 또는 이전 채널 형식 감지 · 서버 명령 갱신")
        result = await tree.sync(guild=guild)
        if patched:
            saved = [c.to_dict() for c in result]
            if not _source_schema(saved) or not _notice_schema(saved):
                log.error("자료 등록 또는 역할멘션 형식 불일치 · 캐시 저장 생략")
                return
            log.info("자료등록 R23.1 서버 확인 완료 · 인증 역할 채널 지원")
        log.info("Discord 명령어 등록 완료")
        if db:
            try:
                await db.pool.execute(
                    """INSERT INTO academy_private.discord_runtime(guild, commands, synced)
                    VALUES($1,$2,now()) ON CONFLICT(guild) DO UPDATE SET commands=$2, synced=now()""",
                    self.guild,
                    signature,
                    timeout=4,
                )
            except Exception as exc:  # noqa: BLE001 - 선택적 캐시
                log.warning("명령어 캐시 저장 생략 · %s", type(exc).__name__)
