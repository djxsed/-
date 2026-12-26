"""인증 검색과 장면 사진. 키·토큰은 메모리에만 두고 자동 검색 횟수만 DB에 저장한다."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import time
from typing import Literal

import aiohttp
import discord
from discord import app_commands as ac

from ai import Notice, digest

from .event_ai import PHOTOS, enum
from .event_discord import photo_embed, search_photos
from .event_store import now

log = logging.getLogger("academy")
API = "https://api.openverse.org/v1/"
DEFAULTS = {"mode": "승인만", "scope": "이벤트", "every": 3, "gap": 10, "daily": 10}


class Openverse:
    def __init__(self, session):
        self.session = session
        self.client = os.getenv("OPENVERSE_CLIENT_ID", "").strip()
        self.secret = os.getenv("OPENVERSE_CLIENT_SECRET", "").strip()
        self.token = ""
        self.expiry = self.pause = 0
        self.lock = asyncio.Lock()

    @property
    def configured(self):
        return bool(self.client and self.secret)

    def ready(self):
        if not self.configured:
            raise Notice(
                "Render에 OPENVERSE_CLIENT_ID와 OPENVERSE_CLIENT_SECRET을 저장하고 이메일을 인증해 주세요. 파일 등록은 키 없이 가능해요."
            )
        if self.pause > now():
            raise Notice(
                f"Openverse 요청 한도로 대기 중이에요. <t:{self.pause}:R> 다시 시도할 수 있어요."
            )

    async def read(self, response, *, issuing=False):
        if response.status == 429:
            try:
                wait = int(response.headers.get("Retry-After", "900"))
            except (ValueError, TypeError):
                wait = 900
            self.pause = now() + max(60, min(86400, wait))
            raise Notice(
                f"Openverse 요청 한도(429)로 검색을 쉬어요. <t:{self.pause}:R> 다시 시도하세요. 이메일 인증도 확인해 주세요."
            )
        if response.status in (401, 403) or (issuing and response.status == 400):
            raise Notice(
                "Openverse 인증이 거절됐어요. ID·Secret 조합과 인증 메일을 확인해 주세요."
            )
        if response.status != 200:
            raise Notice(
                f"Openverse 응답 오류({response.status})예요. 직접 등록한 사진은 계속 쓸 수 있어요."
            )
        data = await response.json(content_type=None)
        if not isinstance(data, dict):
            raise TypeError()
        return data

    async def fetch(self, path, params=None):
        # 인증 헤더는 두 개의 고정된 HTTPS 주소로만 전송한다.
        if path not in ("images/", "rate_limit/"):
            raise ValueError("invalid endpoint")
        headers = {"User-Agent": "AcademyDiscordRP/2.0", "Accept": "application/json"}
        opts = {"timeout": aiohttp.ClientTimeout(total=8), "allow_redirects": False}
        try:
            async with self.lock, asyncio.timeout(16):
                self.ready()
                for attempt in range(2):
                    if not self.token or time.monotonic() >= self.expiry:
                        async with self.session.post(
                            API + "auth_tokens/token/",
                            headers=headers,
                            **opts,
                            data={
                                "grant_type": "client_credentials",
                                "client_id": self.client,
                                "client_secret": self.secret,
                            },
                        ) as response:
                            info = await self.read(response, issuing=True)
                        token = info.get("access_token")
                        if (
                            not isinstance(token, str)
                            or not token
                            or not token.isascii()
                            or not token.isprintable()
                        ):
                            raise ValueError()
                        self.expiry = time.monotonic() + max(
                            1, int(info["expires_in"]) - 60
                        )
                        self.token = token
                    async with self.session.get(
                        API + path,
                        headers={**headers, "Authorization": "Bearer " + self.token},
                        params=params or {},
                        **opts,
                    ) as response:
                        if response.status == 401 and attempt == 0:
                            self.token = ""
                            continue
                        return await self.read(response)
        except (
            aiohttp.ClientError,
            OSError,
            ValueError,
            KeyError,
            TypeError,
            OverflowError,
        ):
            raise Notice(
                "Openverse 연결 또는 응답 형식에 문제가 있어요. 잠시 뒤 /이미지 진단을 실행해 주세요."
            ) from None


class Pictures:
    def __init__(self, events):
        self.events = events
        self.provider = Openverse(events.rp.service.ai.session)
        self.cfg = DEFAULTS.copy()
        self.cache = {}
        self.lock = asyncio.Lock()
        self.last = ""
        group = ac.Group(
            name="이미지",
            description="관리실 · 역극 장면 사진의 간격, 인증과 사용량 관리",
            default_permissions=discord.Permissions(administrator=True),
        )
        for name, desc, fn in (
            (
                "설정",
                "일반 역극·이벤트의 사진 자동 검색, 턴 간격과 서버 공용 예산 설정",
                self.setup,
            ),
            (
                "현황",
                "사진 모드와 오늘 자동 검색 시도 횟수 확인 · 외부 요청 없음",
                self.status,
            ),
            ("진단", "Openverse 키·이메일 인증·제공처 사용량을 확인해요", self.check),
        ):
            group.command(name=name, description=desc)(fn)
        events.bot.tree.add_command(group, guild=events.bot.server)

    def load(self, row):
        self.cfg = {**DEFAULTS, **row["pictures"]}

    def due(self, scope, turn):
        return (
            self.cfg["mode"] != "끄기"
            and self.cfg["scope"] in ("전체", scope)
            and turn > 0
            and turn % self.cfg["every"] == 0
        )

    async def find(self, tag, query="", *, automatic=False):
        key = digest(tag, query.strip().casefold())
        async with self.lock:
            until, rows = self.cache.get(key, (0, []))
            if until <= now():
                if automatic:
                    self.provider.ready()
                    if not await self.events.db.reserve_search(
                        self.cfg["daily"], self.cfg["gap"]
                    ):
                        row = await self.events.db.automation()
                        if not self.cfg["daily"]:
                            raise Notice("하루검색이 0이라 새 자동 검색을 하지 않아요.")
                        if (
                            row["search_day"] == (now() + 32400) // 86400
                            and row["searches"] >= self.cfg["daily"]
                        ):
                            raise Notice(
                                "서버에서 정한 오늘의 자동 검색 횟수를 모두 썼어요. 한국 자정에 초기화돼요."
                            )
                        ready = row["last_search"] + self.cfg["gap"] * 60
                        raise Notice(
                            f"서버에서 설정한 자동 검색 간격을 기다리고 있어요. 다음 검색 가능 시각 <t:{ready}:T>"
                        )
                rows = await search_photos(self.provider, tag, query)
                self.cache[key] = (now() + (86400 if rows else 900), rows)
                self.cache = dict(list(self.cache.items())[-80:])
            if not rows:
                raise Notice(
                    "조건에 맞는 사진이 없어요. 검색어를 바꾸거나 파일을 직접 올려 주세요."
                )
            return [dict(row) for row in rows]

    def tags(self):
        if self.cfg["mode"] == "자동검색":
            return list(PHOTOS)
        return sorted(
            {
                row["tag"]
                for row in self.events.api.photos.values()
                if row["tag"] in PHOTOS
            }
        )

    async def scene(self, ch, tag, scope, turn):
        if tag not in PHOTOS or not self.due(scope, turn):
            return {}
        try:
            if not ch.permissions_for(ch.guild.me).embed_links:
                self.last = "사용할 채널에서 봇의 링크 첨부 권한을 확인하세요."
                return {}
            approved = self.events.api.art(ch, tag)
            if approved or self.cfg["mode"] != "자동검색":
                return approved
            async with asyncio.timeout(12):
                rows = await self.find(tag, automatic=True)
            self.last = f"{tag} 사진 준비 완료 · 캐시 포함"
            return {"embed": photo_embed(random.choice(rows))}
        except Notice as exc:
            self.last = str(exc)
        except Exception as exc:  # noqa: BLE001 - 지문·결제 처리는 사진과 분리한다.
            self.last = "사진을 생략했어요. /이미지 진단으로 확인하세요."
            log.warning("장면 사진 생략 (%s)", type(exc).__name__)
        return {}

    def plan(self, s, payload):
        if not self.due("일반역극", s.turns + 1) or not (tags := self.tags()):
            return
        schema = payload["text"]["format"]["schema"]
        schema["properties"]["picture"] = enum(["없음", *tags])
        schema["required"].append("picture")
        payload["input"][0]["content"] += (
            "\n이번 장면 전환이나 중요한 효과에 어울리는 배경 분류를 picture에서 고른다. 반복 장면, 인물 중심 또는 적합한 사진이 없으면 없음으로 쓴다."
        )

    async def npc(self, s, response):
        if not self.due("일반역극", s.turns + 1):
            return {}
        try:
            text = next(
                p["text"]
                for m in response["output"]
                if m["type"] == "message"
                for p in m["content"]
                if p["type"] == "output_text"
            )
            tag = json.loads(text).get("picture")
            if isinstance(tag, str):
                return await self.scene(s.channel, tag, "일반역극", s.turns + 1)
        except (KeyError, StopIteration, AttributeError, ValueError, TypeError):
            pass
        return {}

    async def summary(self):
        row = await self.events.db.automation()
        used = row["searches"] if row["search_day"] == (now() + 32400) // 86400 else 0
        cfg = self.cfg
        return (
            f"## 역극 장면 사진 · {cfg['mode']}\n"
            f"**{cfg['scope']}** · 장면별 {cfg['every']}번째 AI 답변마다 사진 선택 가능\n"
            f"**서버 자동 검색** 오늘 {used}/{cfg['daily']}회 · 최소 {cfg['gap']}분 간격 · 한국 자정 초기화\n"
            f"**Openverse** {'키 입력됨 · /이미지 진단으로 확인' if self.provider.configured else '키 미설정'}\n"
            "승인 사진 → 캐시 → 자동검색 순이에요. AI가 ‘없음’을 고르면 생략해요.\n"
            "자동검색은 운영진 검수 전 사진도 공개돼요. 초안 후보는 /이벤트 설정의 자동사진에서 따로 켜며 같은 예산을 써요.\n"
            "수동 검색은 서버 예산에서 제외돼요. 모집·장소 개설용 승인 사진은 기존대로 유지돼요."
            + ("\n최근 장면 검색 · " + self.last if self.last else "")
        )

    @ac.describe(
        방식="승인만은 등록 사진만 · 자동검색은 미검수 결과도 채널에 게시 · 끄기는 진행 지문 사진 끄기",
        범위="사진을 넣을 역극 선택",
        턴간격="장소마다 AI 답변을 몇 번 보낸 뒤 사진을 선택할지 · 기본 3",
        대기분="서버 전체 자동 검색 사이 최소 분 · 0이면 대기 생략",
        하루검색="한국 시간 하루 자동 검색 시도 횟수 · 0이면 새 자동 검색 중단",
    )
    async def setup(
        self,
        i: discord.Interaction,
        방식: Literal["끄기", "승인만", "자동검색"] | None = None,
        범위: Literal["일반역극", "이벤트", "전체"] | None = None,
        턴간격: ac.Range[int, 1, 1000] | None = None,
        대기분: ac.Range[int, 0, 1440] | None = None,
        하루검색: ac.Range[int, 0, 10000] | None = None,
    ):
        self.events.admin_room(i)
        await i.response.defer(thinking=True, ephemeral=False)
        opts = {
            "mode": 방식,
            "scope": 범위,
            "every": 턴간격,
            "gap": 대기분,
            "daily": 하루검색,
        }
        if 방식 == "자동검색" and not self.provider.configured:
            self.provider.ready()
        async with self.lock:
            cfg = {**self.cfg, **{k: v for k, v in opts.items() if v is not None}}
            await self.events.db.set_pictures(cfg)
            self.cfg = cfg
        await self.events.ok(i, await self.summary())

    async def status(self, i: discord.Interaction):
        self.events.admin_room(i)
        await i.response.defer(thinking=True, ephemeral=False)
        await self.events.ok(i, await self.summary())

    async def check(self, i: discord.Interaction):
        self.events.admin_room(i)
        await i.response.defer(thinking=True, ephemeral=True)
        data = await self.provider.fetch("rate_limit/")
        verified = {
            True: "인증 완료",
            False: "미인증 · 가입 메일의 인증 링크를 눌러 주세요.",
        }.get(data.get("verified"), "제공처 미표시")

        def count(k):
            return str(data[k]) if type(data.get(k)) is int else "미표시"

        await self.events.ok(
            i,
            f"**Openverse 연결 성공** · 이메일 {verified}\n제공처 집계 · 최근 1분 {count('requests_this_minute')}회 · 오늘 {count('requests_today')}회\n서버에서 지정한 자동 검색 예산은 /이미지 현황으로 확인하세요.",
        )
