"""인증 REST 요청을 집계하고 동일한 명령의 재등록을 생략한다. 로그인 경로는 건드리지 않는다."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections import Counter
from email.utils import parsedate_to_datetime

import aiohttp

from ai import digest

log = logging.getLogger("academy")


def retry_seconds(error):
    """Discord가 전달한 재시도 간격만 초 단위로 변환한다."""
    response = getattr(error, "response", error)
    headers = getattr(response, "headers", {})
    hint = headers.get("Retry-After")
    values = [
        hint,
        headers.get("X-RateLimit-Reset-After"),
        getattr(error, "retry_after", None),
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


class DiscordTraffic:
    def __init__(self, db, guild):
        self.db, self.guild = db, guild
        self.calls = 0
        self.counts = Counter()
        self.sync_task = None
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
            return
        self.calls += 1
        if params.method != "GET":
            self.counts["writes"] += 1
        elif "/members/" in params.url.path:
            self.counts["members"] += 1
        elif "/messages" in params.url.path:
            self.counts["messages"] += 1

    async def after(self, session, ctx, params):
        if getattr(ctx, "authenticated", False) and params.response.status == 429:
            self.counts["limits"] += 1
            self.report("429 감지")

    def ready(self, bot):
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
        except Exception as exc:  # noqa: BLE001 - 명령 등록 장애가 이벤트 진행을 막지 않게 분리한다.
            log.error(
                "Discord 명령어 동기화 실패 · %s · HTTP %s · 자동 재등록 없음",
                type(exc).__name__,
                getattr(exc, "status", "-"),
            )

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
