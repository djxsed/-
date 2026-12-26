"""인증 검색과 장면 사진. 키·토큰은 메모리에만 두고 자동 검색 횟수만 DB에 저장한다."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import time
from typing import Literal

import aiohttp
import discord
from discord import app_commands as ac

from ai import Notice, digest

from .event_ai import PHOTOS, enum, image_url
from .event_discord import scene_embed, search_photos
from .event_store import now

log = logging.getLogger("academy")
API = "https://api.openverse.org/v1/"
DEFAULTS = {"mode": "승인만", "scope": "이벤트", "every": 3, "gap": 10, "daily": 10}


EFFECT_CUES = (
    ("폭발|폭음|번쩍|섬광", "섬광"),
    ("전류|벼락|번개|전격", "번개"),
    ("불길|화염|불꽃", "화염"),
    ("물줄기|물보라|파도|급류", "물보라"),
    ("파편|깨지|부서|박살", "파편"),
    ("연기|먼지|흙먼지", "연기"),
    ("눈밭|눈더미|설원|눈보라|눈송이|폭설", "눈"),
    ("방어|가드|방패", "방어"),
)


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


def picture_option(value, photos):
    value = str(value).strip()
    if value in ("자동", "없음", *PHOTOS):
        return value
    key = value.removeprefix("#")
    if key.isdecimal() and key in photos:
        return key
    if value.startswith("https://"):
        url = image_url(value)
        for key, row in photos.items():
            if row["url"] == url:
                return str(key)
    raise Notice(
        "자동, 없음, 사진 종류 또는 승인된 사진 번호·주소를 입력하세요. 새 사진은 관리실에서 사진검색과 사진관리로 등록해 주세요."
    )


class Pictures:
    def __init__(self, events):
        self.events = events
        self.provider = Openverse(events.rp.service.ai.session)
        self.cfg = DEFAULTS.copy()
        self.cache = {}
        self.source_ids = {}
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

    def event_tags(self, e, r, pending):
        """사용 가능한 분류를 장면 효과, 장소, 등록 배경 순으로 고른다."""
        if e.scene_art == "없음":
            return []
        if e.scene_art in PHOTOS:
            return [e.scene_art]
        body = " ".join(text for _, text in pending["messages"])
        choices = [pending.get("picture")]
        for pattern, tag in EFFECT_CUES:
            if re.search(pattern, body):
                choices.append(tag)
        choices += [k for k in PHOTOS if k in r.place]
        if any(w in r.place for w in ("하람고", "정문", "운동장", "학교")):
            choices.append("학교")
        if e.rooms and e.rooms[0].thread == r.thread:
            choices.append(e.picture)
        choices += [k for k in PHOTOS if k != "눈" and k in body]
        return list(dict.fromkeys(x for x in choices if x in PHOTOS))

    def message_index(self, e, r, pending):
        """여러 메시지 중 실제 연출이 나오는 곳에 한 번만 붙인다."""
        messages = pending["messages"]
        fallback = next((j for j, (speaker, _) in enumerate(messages) if speaker), 0)
        if not self.due("이벤트", r.turns + 1) or e.scene_art == "없음":
            return fallback
        if e.scene_art.isdecimal():
            tags = [self.events.api.photos.get(e.scene_art, {}).get("tag")]
        else:
            tags = self.event_tags(e, r, pending)
            approved = set(self.tags())
            tags = [tag for tag in tags if tag in approved]
        if tags:
            for pattern, tag in EFFECT_CUES:
                if tags[0] == tag:
                    return next(
                        (
                            j
                            for j, (_, text) in enumerate(messages)
                            if re.search(pattern, text)
                        ),
                        fallback,
                    )
        return fallback

    async def source_for(self, ch, photo):
        """구 등록 건은 첨부 ID의 생성 시각 부근에서 봇의 동일한 원본만 찾는다."""
        if photo.get("message") and photo.get("channel"):
            return photo["channel"], photo["message"]
        canonical = photo["url"]
        if canonical in self.source_ids:
            return self.source_ids[canonical]
        match = re.fullmatch(
            r"https://cdn\.discordapp\.com/attachments/(\d{1,20})/(\d{1,20})/[^/?]+",
            canonical,
        )
        if not match:
            return None, None
        origin, aid = map(int, match.groups())
        source = self.events.bot.get_channel(origin)
        if not source or source.guild.id != ch.guild.id:
            return None, None
        async for msg in source.history(around=discord.Object(id=aid), limit=50):
            if (
                self.events.api.mine(msg)
                and "사진 원본" in msg.content
                and any(
                    image_url(a.url) == canonical
                    for a in getattr(msg, "attachments", ())
                )
            ):
                self.source_ids[canonical] = (origin, msg.id)
                return origin, msg.id
        return None, None

    async def registered(self, ch, photo):
        """직접 등록한 원본 메시지에서 서명된 주소를 갱신하고 가능하면 실제 파일로 전송한다."""
        origin, mid = await self.source_for(ch, photo)
        if not origin or not mid:
            # 구버전 등록 자료의 원본을 못 찾은 경우 기존 링크 방식도 시도한다.
            if ch.permissions_for(ch.guild.me).embed_links:
                return {"embed": scene_embed(photo)}
            raise Notice("기존 사진의 원본을 찾지 못했어요. 다시 등록해 주세요.")
        source = self.events.bot.get_channel(origin)
        if not source or source.guild.id != ch.guild.id:
            raise Notice("등록 사진의 관리실 원본을 찾지 못했어요. 다시 등록해 주세요.")
        msg = await source.fetch_message(mid)
        if not self.events.api.mine(msg):
            raise Notice("관리실에 저장된 봇의 원본만 사용할 수 있어요.")
        file = next(
            (a for a in msg.attachments if image_url(a.url) == photo["url"]), None
        )
        if not file:
            raise Notice("등록한 사진의 원본이 사라졌어요. 다시 등록해 주세요.")
        permissions = ch.permissions_for(ch.guild.me)
        if permissions.attach_files and file.size <= ch.guild.filesize_limit:
            try:
                attachment = await file.to_file()
                if isinstance(attachment, discord.File):
                    ext = {
                        "image/png": "png",
                        "image/jpeg": "jpg",
                        "image/webp": "webp",
                    }.get(file.content_type)
                    if ext:
                        attachment.filename = "scene." + ext
                return {"file": attachment}
            except (discord.HTTPException, aiohttp.ClientError, OSError):
                pass
        if permissions.embed_links:
            return {"embed": scene_embed(dict(photo, url=file.url))}
        raise Notice("진행 포스트의 파일 첨부 또는 링크 첨부 권한을 확인하세요.")

    async def selected(self, ch, key):
        # 취소된 번호를 다른 사진이나 검색 결과로 대체하지 않는다.
        photo = self.events.api.photos.get(key)
        if not photo:
            self.last = "지정한 사진의 승인이 취소됐어요."
            return {}
        try:
            async with asyncio.timeout(12):
                if photo.get("source") == "직접 등록":
                    return await self.registered(ch, photo)
                if ch.permissions_for(ch.guild.me).embed_links:
                    return {"embed": scene_embed(photo)}
                self.last = "지정한 사진을 보내려면 링크 첨부 권한이 필요해요."
        except Exception as exc:  # noqa: BLE001 - 지정 사진 오류와 지문 발행 분리
            self.last = "지정 사진의 원본과 권한을 확인해 주세요."
            log.info("지정 사진 생략 · %s", type(exc).__name__)
        return {}

    async def event(self, ch, e, r, pending):
        if not self.due("이벤트", r.turns + 1) or e.scene_art == "없음":
            return {}
        if e.scene_art.isdecimal():
            return await self.selected(ch, e.scene_art)
        choices = self.event_tags(e, r, pending)
        if not choices:
            self.last = (
                "대응하는 장면 분류가 없어요. 지문사진에서 원하는 종류를 지정하세요."
            )
            return {}
        # 이미지 하나 때문에 마감 전송이 중단되거나 자동 검색 예산을 여러 번 쓰지 않도록 한다.
        try:
            async with asyncio.timeout(13):
                for tag in choices:
                    matches = [
                        p for p in self.events.api.photos.values() if p["tag"] == tag
                    ]
                    random.shuffle(matches)
                    for photo in matches:
                        try:
                            if photo.get("source") == "직접 등록":
                                output = await self.registered(ch, photo)
                            elif ch.permissions_for(ch.guild.me).embed_links:
                                output = {"embed": scene_embed(photo)}
                            else:
                                self.last = "진행 포스트의 링크 첨부 권한을 확인하세요."
                                continue
                            if output:
                                self.last = f"{tag} · 승인 사진 준비 완료"
                                return output
                        except (
                            Notice,
                            discord.HTTPException,
                            OSError,
                            ValueError,
                            KeyError,
                        ):
                            self.last = (
                                f"{tag} · 등록된 원본이나 첨부 권한을 확인하세요."
                            )
                if self.cfg["mode"] == "자동검색":
                    # 표준 분류 검색 캐시가 있으면 새 API 호출 전에 사용한다.
                    for tag in choices:
                        until, rows = self.cache.get(digest(tag, ""), (0, []))
                        if (
                            until > now()
                            and rows
                            and ch.permissions_for(ch.guild.me).embed_links
                        ):
                            self.last = f"{tag} · 캐시 사진 준비 완료"
                            return {"embed": scene_embed(random.choice(rows))}
                    return await self.scene(
                        ch,
                        choices[0],
                        "이벤트",
                        r.turns + 1,
                        approved_only_checked=True,
                    )
                if not any(
                    x["tag"] in choices for x in self.events.api.photos.values()
                ):
                    self.last = f"{choices[0]} 등 해당 장면의 승인 사진이 없어요. /이벤트 사진검색 후 사진관리에서 승인하세요."
        except Exception as exc:  # noqa: BLE001 - 외부 사진 공급 오류가 지문 전송을 중단하지 않는다.
            self.last = f"장면 사진 생략 · {type(exc).__name__} · /이미지 진단"
            log.warning("이벤트 사진 전송 준비 실패 (%s)", type(exc).__name__)
        return {}

    async def scene(self, ch, tag, scope, turn, *, approved_only_checked=False):
        if tag not in PHOTOS or not self.due(scope, turn):
            return {}
        try:
            if not approved_only_checked:
                ids = [k for k, p in self.events.api.photos.items() if p["tag"] == tag]
                random.shuffle(ids)
                for key in ids[:3]:
                    if art := await self.selected(ch, key):
                        return art
            if not ch.permissions_for(ch.guild.me).embed_links:
                self.last = "사용할 채널에서 봇의 링크 첨부 권한을 확인하세요."
                return {}
            if self.cfg["mode"] != "자동검색":
                return {}
            async with asyncio.timeout(12):
                rows = await self.find(tag, automatic=True)
            self.last = f"{tag} 사진 준비 완료 · 캐시 포함"
            return {"embed": scene_embed(random.choice(rows))}
        except Notice as exc:
            self.last = str(exc)
        except Exception as exc:  # noqa: BLE001 - 지문·결제 처리는 사진과 분리한다.
            self.last = "사진을 생략했어요. /이미지 진단으로 확인하세요."
            log.warning("장면 사진 생략 (%s)", type(exc).__name__)
        return {}

    def plan(self, s, payload):
        if getattr(s, "scene_art", "자동") != "자동":
            return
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
        key = getattr(s, "scene_art", "자동")
        if key.isdecimal():
            return await self.selected(s.channel, key)
        if key != "자동":
            return await self.scene(s.channel, key, "일반역극", s.turns + 1)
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
            "승인 사진 → 캐시 → 자동검색 순이에요. 이벤트는 AI가 ‘없음’을 골라도 효과·장소에 맞춰 찾아요.\n"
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
