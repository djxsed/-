"""Discord 로그인 제한에 대응하고 인증 요청과 명령어 동기화를 관리한다."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import secrets
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import aiohttp
import discord

from ai import digest

log = logging.getLogger("academy")
KST = timezone(timedelta(hours=9))


def _number(value):
    try:
        seconds = float(value)
        if math.isfinite(seconds) and seconds >= 0:
            return seconds
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def _hint(error, data=None, *, headers=None):
    """초 단위의 실제 재시도 지시를 우선한다. 버킷 초기화는 별개의 정보다."""
    if headers is None:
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


async def retry_delay(error, failures, *, headers=None):
    body = getattr(error, "text", "") or ""
    cloudflare = "1015" in body and "cloudflare" in body.lower()
    response = getattr(error, "response", None)
    data = None
    if (
        response is not None
        and getattr(response, "content_type", "") == "application/json"
    ):
        try:
            data = await response.json()
        except (ValueError, aiohttp.ClientError, RuntimeError, AttributeError):
            pass
    hint, source = _hint(error, data, headers=headers)
    if source:
        return max(1, hint) + 1, ("Cloudflare 1015 · " if cloudflare else "") + source
    # 대기 시간이 없는 429에만 지수 백오프를 쓴다. 배포 횟수로 늘리지 않는다.
    base = 300 if cloudflare else 60
    return min(1800, base * 2 ** min(max(0, failures), 5)), (
        "Cloudflare 1015 · 자체 대기" if cloudflare else "시간 미제공 · 자체 대기"
    )


class DiscordTraffic:
    def __init__(self, db, guild):
        self.db, self.guild = db, guild
        self.calls = 0
        self.counts = Counter()
        self.sync_task = None
        self.logging_in = False
        self.retrying = False
        self.login_until = 0.0
        self.login_failures = 0
        self.basis = ""
        self.last_headers = None
        self.claimant = secrets.token_hex(12)
        self.reserved = False
        self.start_lock = asyncio.Lock()
        self.background_until = 0.0
        self.gateway_pending = False
        self.created = time.monotonic()
        self.trace = aiohttp.TraceConfig()
        self.trace.on_request_start.append(self.before)
        self.trace.on_request_end.append(self.after)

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
        # TraceConfig는 관측만 한다. 대기열, 응답 본문 읽기, 별도 재시도 없음.
        ctx.authenticated = params.headers.get("Authorization", "").startswith("Bot ")
        if not ctx.authenticated:
            path = getattr(getattr(params, "url", None), "path", "")
            if "/interactions/" in path and path.endswith("/callback"):
                ctx.callback_at = time.monotonic()
            return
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
            else "기타"
        )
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
        if getattr(ctx, "authenticated", False) and params.response.status in (
            401,
            403,
            404,
        ):
            self.counts[str(params.response.status)] += 1
        if getattr(ctx, "authenticated", False) and params.response.status == 429:
            headers = getattr(params.response, "headers", {}) or {}
            self.counts["limits"] += 1
            hint, label = _hint(params.response)
            if self.logging_in:
                self.last_headers = {
                    k: headers[k]
                    for k in (
                        "Retry-After",
                        "Date",
                        "X-RateLimit-Reset-After",
                        "X-RateLimit-Remaining",
                    )
                    if k in headers
                }
            else:
                # 일반 작업의 429로 전체 봇을 잠그지 않는다. 비필수 자동 조회만 쉬게 한다.
                self.background_until = max(
                    self.background_until, time.monotonic() + min(120, hint or 30)
                )
            log.warning(
                "Discord HTTP 429 · %s · 범위 %s · %s · %s",
                getattr(ctx, "kind", "기타"),
                headers.get("X-RateLimit-Scope", "미표시"),
                f"{label} {hint}초" if label else "헤더에 시간 없음",
                "Cloudflare 경유" if headers.get("CF-Ray") else "일반 응답",
            )
            if self.logging_in:
                # Via가 붙은 JSON 429는 discord.py가 내부에서 기다리기도 한다.
                self.retrying = True
            self.report("429 감지")

    def summary(self):
        total = self.calls
        n = self.counts
        mins = max(1, (time.monotonic() - self.created) / 60)
        return (
            f"**Discord 인증 요청** · 이번 실행 {total}회 · 분당 평균 {total / mins:.1f}회\n"
            f"로그인 {n['인증']} · 앱 정보 {n['앱 정보']} · 검색 {n['검색']} · 기록 {n['기록']} · 회원 {n['회원']} · 명령 등록 {n['명령 등록']}\n"
            f"쓰기 요청 전체 {n['writes']} · HTTP 401 {n['401']} · 403 {n['403']} · 404 {n['404']} · 429 {n['limits']}\n"
            "봇 인증이 붙은 Discord REST만 집계해요. 상태 확인·게이트웨이·일부 웹훅·AI·DB 요청은 제외돼요."
        )

    def paused(self):
        return self.background_until > time.monotonic()

    def remaining(self):
        return max(0, math.ceil(self.login_until - time.monotonic()))

    async def _claim(self):
        """로그인 시도 직전에만 잠깐 행을 잡는다. 대기 중인 DB 세션은 없다."""
        if not self.db:
            return True
        try:
            async with asyncio.timeout(5), self.db.tx() as c:
                await c.execute(
                    """INSERT INTO academy_private.discord_login_retry(guild,retry_at,failures,basis)
                    VALUES($1,clock_timestamp(),0,'초기') ON CONFLICT DO NOTHING""",
                    self.guild,
                )
                r = await c.fetchrow(
                    """SELECT basis, failures, claimant,
                    extract(epoch FROM retry_at-clock_timestamp())::float8 AS remaining
                    FROM academy_private.discord_login_retry WHERE guild=$1 FOR UPDATE""",
                    self.guild,
                )
                if not r:
                    return True
                remaining = r["remaining"]
                basis = r["basis"]
                self.login_failures = max(self.login_failures, r["failures"])
                if remaining > 1800 and basis is None:
                    # 구버전은 Reset-After와 Retry-After 중 큰 숫자만 보관했다.
                    # 출처 없는 비정상 장기 예약에 한해 1회만 유예 후 통상 로그인을 시도한다.
                    # 전환을 DB에 먼저 확정하므로 반복 배포해도 시간이 초기화되지 않는다.
                    basis = "R15·R16 출처 미상 · 최초 확인"
                    log.warning(
                        "구버전 DB 대기 %d초 · 원래 헤더 정보 없음 · 5분 후 정상 로그인 1회로 재확인",
                        math.ceil(remaining),
                    )
                    remaining = 300
                    await c.execute(
                        """UPDATE academy_private.discord_login_retry SET
                        basis=$2,observed_at=clock_timestamp(),seconds=300,
                        retry_at=clock_timestamp()+interval '300 seconds' WHERE guild=$1""",
                        self.guild,
                        basis,
                    )
                if remaining > 0:
                    self.login_until = time.monotonic() + remaining
                    self.basis = basis or "구버전 DB 대기"
                    self.retrying = True
                    return False
                # 동시에 깨어난 두 프로세스가 같은 로그인 요청을 쏘지 않게 한다.
                await c.execute(
                    """UPDATE academy_private.discord_login_retry SET claimant=$2,
                    retry_at=clock_timestamp()+interval '45 seconds',basis='다른 실행의 로그인 진행 중',
                    observed_at=clock_timestamp(),seconds=45 WHERE guild=$1""",
                    self.guild,
                    self.claimant,
                )
                self.reserved = True
                return True
        except Exception as exc:
            log.warning(
                "로그인 기록 확인 생략 · %s · 프로세스 내부 대기로 전환",
                type(exc).__name__,
            )
            return True

    async def _record(self, success=False):
        if not self.db:
            return
        try:
            async with asyncio.timeout(5), self.db.tx() as c:
                if success:
                    await c.execute(
                        """DELETE FROM academy_private.discord_login_retry
                     WHERE guild=$1 AND claimant=$2""",
                        self.guild,
                        self.claimant,
                    )
                else:
                    await c.execute(
                        """INSERT INTO academy_private.discord_login_retry AS t
                        (guild,retry_at,failures,basis,observed_at,seconds,claimant)
                        VALUES($1,clock_timestamp()+$2::float8*interval '1 second',$3,$4,clock_timestamp(),$2,NULL)
                        ON CONFLICT(guild) DO UPDATE SET retry_at=excluded.retry_at,failures=excluded.failures,
                        basis=excluded.basis,observed_at=excluded.observed_at,seconds=excluded.seconds,claimant=NULL
                        WHERE t.claimant=$5 OR t.retry_at<excluded.retry_at""",
                        self.guild,
                        max(0, self.login_until - time.monotonic()),
                        self.login_failures,
                        self.basis,
                        self.claimant,
                    )
        except Exception as exc:
            log.warning(
                "로그인 상태 저장 생략 · %s · 메모리에서 계속", type(exc).__name__
            )
        finally:
            self.reserved = False

    async def wait_login(self):
        remaining = self.login_until - time.monotonic()
        if remaining <= 0:
            return
        try:
            due = (datetime.now(KST) + timedelta(seconds=remaining)).strftime(
                "%m-%d %H:%M:%S"
            )
        except OverflowError:
            due = "시각 범위 초과"
        log.warning(
            "Discord 로그인 대기 · %s · 남은 %d초 · %s KST 자동 재시도 · 대기 중 Discord 요청 없음",
            self.basis,
            math.ceil(remaining),
            due,
        )
        await asyncio.sleep(remaining)
        self.login_until = 0

    async def _step(self, attempt, phase):
        while True:
            self.last_headers = None
            try:
                return await attempt()
            except (
                discord.HTTPException,
                discord.RateLimited,
                asyncio.TimeoutError,
                aiohttp.ClientError,
            ) as exc:
                status = getattr(exc, "status", None)
                if isinstance(exc, discord.RateLimited) or status == 429:
                    delay, source = await retry_delay(
                        exc,
                        self.login_failures,
                        headers=self.last_headers
                        if isinstance(exc, discord.RateLimited)
                        else None,
                    )
                    reason = "HTTP 429 · " + source
                elif status in (500, 502, 503, 504) or isinstance(
                    exc, (TimeoutError, aiohttp.ClientConnectionError)
                ):
                    delay = min(180, 10 * 2 ** min(5, self.login_failures))
                    reason = "일시적 통신 오류 · " + type(exc).__name__
                else:
                    raise
                self.retrying = True
                self.login_failures += 1
                self.basis = f"{phase} · {reason}"
                self.login_until = time.monotonic() + delay
                log.warning("Discord %s · 연속 %d회", self.basis, self.login_failures)
                await self._record()
            await self._acquire()

    async def _acquire(self):
        await self.wait_login()
        while not await self._claim():
            await self.wait_login()

    async def login(self, attempt):
        async with self.start_lock:
            self.logging_in = True
            try:
                await self._acquire()
                await self._step(attempt, "로그인")
                if self.retrying:
                    log.info("Discord 로그인 성공 · 게이트웨이 연결 중")
                self.gateway_pending = True
                self.login_failures = 0
                self.login_until = 0
                self.basis = ""
            finally:
                self.logging_in = self.retrying = False
                if self.reserved:
                    await self._record(success=True)

    async def application(self, attempt):
        # 인증된 세션은 그대로 유지하고 실패한 앱 정보만 다시 읽는다.
        if self.logging_in:
            return await self._step(attempt, "앱 정보")
        return await attempt()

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
        failures = 0
        while True:
            try:
                await self.sync(bot)
                return
            except Exception as exc:
                # 이미 연결됐으므로 명령 등록만 다시 한다. 로그인과 이벤트는 계속 유지한다.
                if isinstance(exc, discord.RateLimited) or (
                    isinstance(exc, discord.HTTPException) and exc.status == 429
                ):
                    delay, reason = await retry_delay(exc, failures)
                else:
                    log.error(
                        "Discord 명령어 동기화 실패 · %s · HTTP %s",
                        type(exc).__name__,
                        getattr(exc, "status", "-"),
                    )
                    return
            failures += 1
            log.warning("Discord 명령 등록 429 · %s · %d초 뒤 재시도", reason, delay)
            await asyncio.sleep(delay)

    async def sync(self, bot):
        tree, guild = bot.tree, bot.server
        payload = [cmd.to_dict(tree) for cmd in tree.get_commands(guild=guild)]
        signature = digest(str(bot.application_id), json.dumps(payload, sort_keys=True))
        db = self.db
        if db:
            try:
                # R4.1의 같은 테이블과 호환한다. 예전 차단 시각은 조회하지 않는다.
                async with db.tx() as c:
                    await c.execute("""CREATE TABLE IF NOT EXISTS academy_private.discord_runtime (
                        guild bigint PRIMARY KEY, commands text, synced timestamptz)""")
                    previous = await c.fetchval(
                        "SELECT commands FROM academy_private.discord_runtime WHERE guild=$1",
                        self.guild,
                    )
                if previous == signature and tree.translator is None:
                    log.info("Discord 명령어 변경 없음 · 등록 요청 생략")
                    return
            except Exception as exc:  # noqa: BLE001 - 선택적 캐시
                log.warning("명령어 캐시 읽기 생략 · %s", type(exc).__name__)
                db = None
        await tree.sync(guild=guild)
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
