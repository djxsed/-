"""Discord 로그인 대기 및 봇 REST 트래픽 관리. 외부 AI 호출과 별개다."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import time
from collections import Counter
from email.utils import parsedate_to_datetime

import aiohttp
import discord

from ai import digest

log = logging.getLogger("academy")
# 프로세스별 인증 REST 요청 시작 간격. 경로별 제한은 discord.py가 처리한다.
SPACING = 0.10


def retry_seconds(error, body=None):
    """초 단위, HTTP-date 및 Discord JSON을 모두 읽고 더 긴 대기를 택한다."""
    response = getattr(error, "response", error)
    headers = getattr(response, "headers", {})
    hint = headers.get("Retry-After")
    values = [
        hint,
        headers.get("X-RateLimit-Reset-After"),
        getattr(error, "retry_after", None),
    ]
    if isinstance(body, dict):
        values.append(body.get("retry_after"))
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


class DiscordTraffic:
    def __init__(self, db, guild):
        self.db, self.guild = db, guild
        self.lock = asyncio.Lock()
        self.until = self.next_slot = 0.0
        self.failures = self.calls = 0
        self.counts = Counter()
        self.recovering = False
        self.synced = None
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

    async def restore(self):
        # Render가 대기 중 다시 배포되더라도 이미 통보된 만료 시각을 존중한다.
        if not self.db:
            return
        try:
            async with self.db.tx() as c:
                await c.execute("""CREATE TABLE IF NOT EXISTS academy_private.discord_runtime (
                    guild bigint PRIMARY KEY, pause_until timestamptz, failures int DEFAULT 0,
                    commands text, synced timestamptz)""")
                row = await c.fetchrow(
                    """SELECT EXTRACT(EPOCH FROM pause_until-now())::float8 AS delay,
                    failures, CASE WHEN synced > now()-interval '24 hours' THEN commands END AS signature
                    FROM academy_private.discord_runtime WHERE guild=$1""",
                    self.guild,
                )
            if row:
                self.synced = row["signature"]
                if (row["delay"] or 0) > 0:
                    self.until = time.monotonic() + row["delay"]
                    self.failures = row["failures"]
                    self.recovering = True
                    log.warning(
                        "Discord 429 · 이전 배포의 대기 시간 %d초 유지",
                        math.ceil(row["delay"]),
                    )
        except Exception as exc:  # noqa: BLE001 - 선택적 저장소 장애는 로그인과 분리한다.
            log.warning("Discord 대기 정보 읽기 생략 · %s", type(exc).__name__)
            self.db = None

    async def save(self, sql, *args):
        if self.db:
            try:
                await self.db.pool.execute(sql, self.guild, *args, timeout=4)
            except Exception as exc:  # noqa: BLE001 - 선택적 저장소 장애는 로그인과 분리한다.
                log.warning("Discord 대기 정보 저장 생략 · %s", type(exc).__name__)

    async def pause(self, hint, *, persist=True):
        now = time.monotonic()
        if self.until > now and now + hint <= self.until:
            return
        self.failures += 1
        delay = (
            hint or min(900, 60 * 2 ** min(self.failures - 1, 4))
        ) + random.uniform(1, 4)
        self.until = max(self.until, now + delay)
        log.warning(
            "Discord 429 · %s · %d초 대기 후 자동 재시도 · 인증 REST 누적 %d회",
            "서버 지정" if hint else "대기 시간 미제공",
            math.ceil(delay),
            self.calls,
        )
        if persist:
            await self.save(
                """INSERT INTO academy_private.discord_runtime(guild, pause_until, failures)
                VALUES($1, now()+$2::float8*interval '1 second',$3)
                ON CONFLICT(guild) DO UPDATE SET pause_until=EXCLUDED.pause_until, failures=EXCLUDED.failures
                WHERE discord_runtime.pause_until IS NULL OR discord_runtime.pause_until < EXCLUDED.pause_until""",
                delay,
                self.failures,
            )

    async def wait(self):
        while (left := self.until - time.monotonic()) > 0:
            await asyncio.sleep(left)

    async def before(self, session, ctx, params):
        # 응답 시간 제한이 짧은 interaction/webhook 요청은 별도 경로다.
        ctx.authenticated = params.headers.get("Authorization", "").startswith("Bot ")
        if not ctx.authenticated:
            return
        async with self.lock:
            while (left := max(self.until, self.next_slot) - time.monotonic()) > 0:
                await asyncio.sleep(left)
            self.next_slot = time.monotonic() + SPACING
            self.calls += 1
            if params.method != "GET":
                self.counts["writes"] += 1
            elif "/members/" in params.url.path:
                self.counts["members"] += 1
            elif "/messages" in params.url.path:
                self.counts["messages"] += 1

    async def after(self, session, ctx, params):
        if not getattr(ctx, "authenticated", False):
            return
        resp = params.response
        if resp.status != 429:
            if resp.status < 400 and time.monotonic() >= self.until:
                self.failures = 0
            return
        self.counts["limits"] += 1
        self.report("429 감지")
        # aiohttp가 본문을 캐시하므로 discord.py도 동일한 응답을 읽는다.
        try:
            body = await resp.json(content_type=None)
        except (ValueError, LookupError, aiohttp.ClientError, TimeoutError):
            body = None
        hint = retry_seconds(resp, body)
        global_limit = resp.headers.get("X-RateLimit-Global", "").lower() == "true" or (
            isinstance(body, dict) and body.get("global")
        )
        # 정상적인 경로별 429는 라이브러리의 해당 버킷만 기다린다.
        handled = (
            resp.headers.get("Via") and isinstance(body, dict) and "retry_after" in body
        )
        if not handled or global_limit:
            await self.pause(hint, persist=not handled or hint >= 30)

    async def retry(self, action, *, login_http=None):
        """로그인·명령 동기화에만 사용한다. 채팅 POST를 임의로 재전송하지 않는다."""
        while True:
            await self.wait()
            try:
                return await action()
            except (discord.HTTPException, discord.RateLimited, KeyError) as exc:
                # Via가 있으면서 retry_after가 없는 429 JSON도 discord.py 2.7에서 올라올 수 있다.
                if isinstance(exc, KeyError) and (
                    exc.args != ("retry_after",) or self.until <= time.monotonic()
                ):
                    raise
                if isinstance(exc, discord.HTTPException) and exc.status != 429:
                    raise
                self.recovering = True
                if login_http is not None:
                    # discord.py 2.7 static_login은 매번 새 세션을 만든다. 닫힌 커넥터 재사용 방지.
                    await login_http.close()
                    login_http.connector = discord.utils.MISSING
                if self.until <= time.monotonic():
                    await self.pause(retry_seconds(exc))

    async def sync(self, bot):
        tree, guild = bot.tree, bot.server
        payload = [cmd.to_dict(tree) for cmd in tree.get_commands(guild=guild)]
        signature = digest(str(bot.application_id), json.dumps(payload, sort_keys=True))
        if signature == self.synced and tree.translator is None:
            log.info("Discord 명령어 변경 없음 · 등록 요청 생략")
            return
        await self.retry(lambda: tree.sync(guild=guild))
        self.synced = signature
        await self.save(
            """INSERT INTO academy_private.discord_runtime(guild, commands, synced)
            VALUES($1,$2,now()) ON CONFLICT(guild) DO UPDATE SET commands=$2, synced=now()""",
            signature,
        )

    async def start(self, bot, token):
        log.info("Discord 요청 보호 R4.1 · 로그인 준비")
        await self.restore()
        await self.retry(lambda: bot.login(token), login_http=bot.http)
        self.recovering = False
        self.report("로그인 준비 완료")
        await bot.connect(reconnect=True)
