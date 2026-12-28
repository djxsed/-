"""Discord 로그인 제한에 대응하고 인증 요청과 명령어 동기화를 관리한다."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import aiohttp
import discord

from ai import digest

log = logging.getLogger("academy")
KST = timezone(timedelta(hours=9))


def retry_seconds(error, data=None):
    """Discord가 전달한 재시도 간격만 초 단위로 변환한다."""
    response = getattr(error, "response", error)
    headers = getattr(response, "headers", {})
    hint = headers.get("Retry-After")
    values = [
        hint,
        headers.get("X-RateLimit-Reset-After"),
        getattr(error, "retry_after", None),
        data.get("retry_after") if isinstance(data, dict) else None,
    ]
    delay = 0
    for value in values:
        try:
            seconds = float(value)
            if math.isfinite(seconds):
                delay = max(delay, seconds)
        except (TypeError, ValueError, OverflowError):
            pass
    if hint:
        try:
            delay = max(
                delay, parsedate_to_datetime(str(hint)).timestamp() - time.time()
            )
        except (TypeError, ValueError, OverflowError, OSError):
            pass
    return math.ceil(delay)


async def retry_delay(error, failures):
    """서버가 알려 준 시각보다 일찍 재접속하지 않는다. HTML 1015에는 보통 시각이 없다."""
    body = getattr(error, "text", "") or ""
    cloudflare = "1015" in body and "cloudflare" in body.lower()
    data = None
    response = getattr(error, "response", None)
    if (
        response is not None
        and getattr(response, "content_type", "") == "application/json"
    ):
        # discord.py는 예외를 만들 때 JSON의 message와 code만 남긴다.
        try:
            data = await response.json()
        except (ValueError, aiohttp.ClientError, RuntimeError):
            pass
    hint = retry_seconds(error, data)
    if hint:
        return max(
            5, hint
        ) + 1, "Cloudflare 1015 · 서버 지정" if cloudflare else "서버 지정"
    base = 300 if cloudflare else 60
    return min(1800, base * 2 ** min(failures, 5)), (
        "Cloudflare 1015" if cloudflare else "대기 시간 미제공"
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
        if getattr(ctx, "authenticated", False) and params.response.status == 429:
            self.counts["limits"] += 1
            if self.logging_in:
                # Via가 붙은 JSON 429는 discord.py가 내부에서 기다리기도 한다.
                self.retrying = True
            self.report("429 감지")

    async def _login_record(self, *, save=False):
        # 이전 버전의 공통 차단 시각은 사용하지 않는다. 로그인 429에만 적용한다.
        if not self.db:
            return
        try:
            async with asyncio.timeout(4), self.db.tx() as c:
                if save:
                    await c.execute("""CREATE TABLE IF NOT EXISTS academy_private.discord_login_retry (
                        guild bigint PRIMARY KEY, retry_at timestamptz NOT NULL, failures integer NOT NULL)""")
                    await c.execute(
                        """INSERT INTO academy_private.discord_login_retry
                        (guild,retry_at,failures) VALUES($1,clock_timestamp()+$2::float8*interval '1 second',$3)
                        ON CONFLICT(guild) DO UPDATE SET retry_at=excluded.retry_at,
                        failures=excluded.failures
                        WHERE discord_login_retry.retry_at < excluded.retry_at""",
                        self.guild,
                        max(0, self.login_until - time.monotonic()),
                        self.login_failures,
                    )
                    return
                if not await c.fetchval(
                    "SELECT to_regclass('academy_private.discord_login_retry') IS NOT NULL"
                ):
                    return
                row = await c.fetchrow(
                    """SELECT EXTRACT(EPOCH FROM (retry_at-now()))::float8 AS remaining,
                    failures FROM academy_private.discord_login_retry
                    WHERE guild=$1 AND retry_at > now()""",
                    self.guild,
                )
                if row:
                    self.login_until = time.monotonic() + row["remaining"]
                    self.login_failures = row["failures"]
                    self.retrying = True
        except Exception as exc:
            log.warning(
                "Discord 로그인 대기 기록 생략 · %s · 메모리에서 계속",
                type(exc).__name__,
            )

    async def wait_login(self):
        remaining = self.login_until - time.monotonic()
        if remaining > 0:
            due = datetime.now(KST) + timedelta(seconds=remaining)
            log.warning(
                "Discord 로그인 대기 · %d초 뒤 자동 재시도 · %s KST · 재배포 불필요",
                math.ceil(remaining),
                due.strftime("%m-%d %H:%M:%S"),
            )
            await asyncio.sleep(remaining)

    async def login(self, attempt):
        """로그인만 직렬로 재시도한다. 인증 오류와 잘못된 설정은 즉시 호출자에게 전달한다."""
        await self._login_record()
        self.logging_in = True
        try:
            while True:
                await self.wait_login()
                try:
                    await attempt()
                except (discord.HTTPException, discord.RateLimited) as exc:
                    if isinstance(exc, discord.HTTPException) and exc.status != 429:
                        raise
                    self.retrying = True
                    delay, reason = await retry_delay(exc, self.login_failures)
                    self.login_failures += 1
                    self.login_until = time.monotonic() + delay
                    log.warning(
                        "Discord 로그인 HTTP 429 · %s · 연속 %d회",
                        reason,
                        self.login_failures,
                    )
                    await self._login_record(save=True)
                else:
                    if self.retrying:
                        log.info("Discord 로그인 성공 · 게이트웨이 연결 중")
                    self.login_failures = 0
                    self.login_until = 0.0
                    return
        finally:
            self.logging_in = self.retrying = False

    def ready(self, bot):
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
