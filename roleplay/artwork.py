"""인증 검색과 장면 사진. 인증 키·토큰은 메모리에만 두고 자동 검색 횟수와 공개 썸네일 번호를 보존한다."""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import random
import re
import time
from typing import Literal
from urllib.parse import urlsplit

import aiohttp
import discord
from discord import app_commands as ac

from ai import Notice, digest

from .event_ai import EFFECTS, PHOTOS, enum, image_url
from .event_discord import scene_embed, search_photos
from .event_store import now
from .scene_fx import framing, action_text, render, scene_effect, strongest

log = logging.getLogger("academy")
API = "https://api.openverse.org/v1/"
DEFAULTS = {"mode": "자동검색", "scope": "전체", "every": 1, "gap": 1, "daily": 10}


_THUMB = re.compile(
    r"https://api\.openverse\.org/v1/images/([a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12})/thumb/"
)
_ALT_QUERY = {
    "파편": "shattered glass",
    "화염": "flames",
    "충돌": "welding sparks",
    "섬광": "light flare",
    "폭발": "fireball",
    "연기": "fog",
    "붕괴": "rubble",
    "물보라": "splash",
    "번개": "lightning",
    "방어": "light waves",
}
EFFECT_CUES = (
    ("파편|파편더미|산산조각|유리.{0,12}(깨|박살|부서)|쨍그랑", "파편"),
    ("폭발|폭음|폭파|콰아앙|화구", "폭발"),
    ("건물.{0,15}무너|붕괴|잔해|지면.{0,9}갈라|쿠르르릉", "붕괴"),
    ("번쩍|섬광|빛줄기|눈부신 빛", "섬광"),
    ("전류|벼락|번개|전격", "번개"),
    ("불길(?![한하했해함])|화염|불꽃|불기둥|화르륵|화르르|청염", "화염"),
    ("물줄기|물보라|파도|급류", "물보라"),
    (
        "충격파|격돌|불똥|불티|스파크|충돌|부딪[히쳐]|맞부딪|박살|칼날.{0,8}튕|검날.{0,10}긁|카아앙",
        "충돌",
    ),
    (
        r"(?:연기(?:가|를|는|로|에|처럼|와| 속|$)|먼지).{0,16}(?:피어|가득|덮|자욱|솟|떨어|번지|흩어|뒤덮|오른)",
        "연기",
    ),
    ("눈밭|눈더미|설원|눈보라|눈송이|폭설", "눈"),
    (
        r"(?:방어막|방패|가드).{0,16}(?:번쩍|막아|받아|파괴|깨지|깨진|내려|펼치|펼친)",
        "방어",
    ),
)


def impact(messages):
    """파편이 흩어지는 환경 묘사와 실제 무기 충돌을 구분한다."""
    strike = strongest(messages)
    if strike and strike.kind == "파편" and not strike.slash:
        body = messages[strike.index][1]
        if not re.search(
            "공격|일격|휘두|발사|던지|부딪|파괴|박살|산산|폭발|붕괴|충돌|검|총|주먹|방어|위력|파고|관통|쏘",
            body,
        ):
            return None
    return strike


def scene_tags(body, suggested):
    # 장소 추천보다 실제로 드러난 효과를 우선한다. 원문은 검색 제공처에 보내지 않는다.
    body = "\n".join(
        sentence
        for sentence in re.split(r"[.!?。\n]", action_text(body))
        if not re.search(
            r"지\s*않|지\s*못|사라[진졌]|잦아[들든]|던\s*(?:때|시절)|기억|상상|비유|가정|준비|다면",
            sentence,
        )
    )
    cues = [tag for pattern, tag in EFFECT_CUES if re.search(pattern, body)]
    if isinstance(suggested, str) and suggested in cues:
        cues.remove(suggested)
        cues.insert(0, suggested)
    elif (
        isinstance(suggested, str)
        and suggested in PHOTOS
        and suggested not in EFFECTS
        and suggested != "눈"
        and suggested in body
        and re.search(
            r"도착|진입|들어[가선서]|펼쳐|보인|바뀌|지나[가간]|올라[선간]", body
        )
    ):
        cues.append(suggested)
    return list(dict.fromkeys(cues))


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


def picture_option(value, photos, *, event=False):
    value = str(value).strip()
    if event and value in ("혼합", "허가"):
        return value
    if value.casefold().replace(" ", "") in (
        "pillow",
        "pillow만",
        "필로우",
        "효과만",
        "이펙트만",
    ):
        return "Pillow"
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
        "자동, Pillow, "
        + "없음, 사진 종류 또는 승인된 사진 번호·주소를 입력하세요. 새 사진은 관리실에서 사진검색과 사진관리로 등록해 주세요."
    )


def image_key(photo):
    """동일 파일의 만료 서명·크기·등록 번호 차이는 무시한다. 주소 자체는 진행 기록에 저장하지 않는다."""
    url = urlsplit(photo["url"])
    host = (url.hostname or "").lower()
    if host == "media.discordapp.net":
        host = "cdn.discordapp.com"
    return digest(host, url.path.rstrip("/"))[:24]


def remember_image(history, photo):
    history.append(image_key(photo))
    del history[:-256]


class Pictures:
    def __init__(self, events):
        self.events = events
        self.provider = Openverse(events.rp.service.ai.session)
        self.cfg = DEFAULTS.copy()
        self.cache = {}
        self.source_ids = {}
        self.recent_images = {}
        self.pages = {}
        self.shown_places = {}
        self.alternate = set()
        self.last_failure = ""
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

    async def find(self, tag, query="", *, automatic=False, exclude=()):
        key = (
            digest(tag, query.strip().casefold())
            if automatic
            else digest("manual", tag, query.strip().casefold())
        )
        async with self.lock:
            until, rows = self.cache.get(key, (0, []))
            depleted = (
                automatic and rows and all(image_key(row) in exclude for row in rows)
            )
            # 저장된 썸네일 번호는 관리실용 출처·라이선스 카드로 쓸 수 없다.
            needs_details = not automatic and any(
                row.get("_thumbnail_only") for row in rows
            )
            if until <= now() or depleted or needs_details:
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
                if automatic:
                    page = self.pages.get(key, 0) + 1
                    terms = (
                        _ALT_QUERY.get(tag, "")
                        if key in self.alternate and not query
                        else query
                    )
                    rows = await search_photos(self.provider, tag, terms, page=page)
                    self.pages[key] = page if rows and page < 20 else 0
                    if not rows and not query and tag in _ALT_QUERY:
                        # 다음 허용 턴에 다른 검색어로 한 번 시도한다. 장면마다 연달아 요청하지 않는다.
                        self.alternate.symmetric_difference_update({key})
                    log.info(
                        "장면 사진 검색 · %s · %s쪽 · 필터 통과 %s건",
                        tag,
                        page,
                        len(rows),
                    )
                else:
                    rows = await search_photos(self.provider, tag, query)
                    self.pages.pop(key, None)
                self.cache[key] = (
                    now() + (86400 if rows else (60 if automatic else 900)),
                    rows,
                )
                self.cache = dict(list(self.cache.items())[-80:])
            if not rows:
                raise Notice(
                    "조건에 맞는 사진이 없어요. 검색어를 바꾸거나 파일을 직접 올려 주세요."
                )
            return [dict(row) for row in (rows if automatic else rows[:4])]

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

    def ranked(self, choices, history):
        """효과·배경 각 그룹에서 미사용 캐시, 새 검색어, 직전 빈 검색 순으로 고른다."""

        def rank(tag):
            until, rows = self.cache.get(digest(tag, ""), (0, []))
            if until > now() and any(image_key(row) not in history for row in rows):
                priority = 0
            elif until and not rows:
                priority = 3
            elif until > now() and rows:
                priority = 2
            else:
                priority = 1
            return (tag not in EFFECTS, priority)

        return sorted(choices, key=rank)

    def event_tags(self, e, r, pending):
        """사용 가능한 분류를 장면 효과, 장소, 등록 배경 순으로 고른다."""
        if e.scene_art == "없음":
            return []
        if e.scene_art in PHOTOS:
            return [e.scene_art]
        body = "\n".join(
            action_text(text, name)
            for name, text in pending["messages"]
            if name or not text.startswith("## ")
        )
        choices = scene_tags(body, pending.get("picture"))
        if strike := strongest(pending["messages"]):
            return list(
                dict.fromkeys(
                    [
                        strike.kind,
                        *(
                            k
                            for k in choices
                            if k in EFFECTS and k not in ("회상", "연기")
                        ),
                    ]
                )
            )
        # 장소 배경은 첫 장면이나 실제 이동에만. 효과가 없다고 엉뚱한 장소로 대체하지 않는다.
        same_place = self.shown_places.get(getattr(r, "thread", None)) == (
            getattr(e, "eid", None),
            getattr(e, "episode", None),
            r.place,
        )
        arrival = bool(
            re.search(
                r"도착|들어서|들어선|도시로|진입|발을 들|문을 열고|옮겨[왔온]|에 나타[나난]",
                body,
            )
            or body.strip() == r.place
        )
        if not choices and not (same_place or (r.turns and not arrival)):
            choices += [
                k for k in PHOTOS if k not in EFFECTS and k != "눈" and k in r.place
            ]
            if re.search("도심|번화가|시가지|공터", r.place) and "지하" not in r.place:
                choices.append("도시")
            if re.search("폐허|잔해|부서진 건물", r.place):
                choices.append("폐허")
            if any(w in r.place for w in ("하람고", "정문", "운동장", "학교")):
                choices.append("학교")
            if (
                e.rooms
                and e.rooms[0].thread == r.thread
                and not r.turns
                and not choices
                and "지하" not in r.place
            ):
                choices.append(e.picture)
        if any(tag in EFFECTS for tag in choices):
            choices = [tag for tag in choices if tag in EFFECTS]
        tags = list(dict.fromkeys(x for x in choices if x in PHOTOS))
        return tags

    def message_index(self, e, r, pending):
        """여러 메시지 중 실제 연출이 나오는 곳에 한 번만 붙인다."""
        messages = pending["messages"]
        fallback = next((j for j, (speaker, _) in enumerate(messages) if speaker), 0)
        if not self.due("이벤트", r.turns + 1) or e.scene_art == "없음":
            return fallback
        if strike := self.event_effect(e, pending):
            return strike.index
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
                            if re.search(pattern, action_text(text))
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

    async def render_photo(self, ch, photo):
        """텍스트·링크를 덧붙이지 않는다. 공개 Openverse 썸네일만 파일로 받을 수 있다."""
        perms = ch.permissions_for(ch.guild.me)
        if (
            perms.attach_files
            and _THUMB.fullmatch(photo["url"])
            and self.provider.session is not None
        ):
            try:
                limit = min(ch.guild.filesize_limit, 4 * 1024 * 1024)
                async with (
                    asyncio.timeout(3),
                    self.provider.session.get(
                        photo["url"],
                        allow_redirects=False,
                        headers={"User-Agent": "AcademyDiscordRP/2.0"},
                    ) as response,
                ):
                    if (
                        response.status == 200
                        and (response.content_length or 0) <= limit
                    ):
                        data = bytearray()
                        async for chunk in response.content.iter_chunked(65536):
                            if len(data) + len(chunk) > limit:
                                break
                            data.extend(chunk)
                        else:
                            ext = None
                            if data.startswith(b"\xff\xd8\xff"):
                                ext = "jpg"
                            elif data.startswith(b"\x89PNG\r\n\x1a\n"):
                                ext = "png"
                            elif data.startswith(b"RIFF") and data[8:12] == b"WEBP":
                                ext = "webp"
                            if ext:
                                return {
                                    "file": discord.File(
                                        io.BytesIO(data), filename="scene." + ext
                                    )
                                }
            except (TimeoutError, aiohttp.ClientError, OSError, ValueError):
                log.info("장면 썸네일 수신 실패 · 임베드로 전환")
        if perms.embed_links:
            return {"embed": scene_embed(photo)}
        return {}

    def pool(self, e, choices, *, save=False):
        """재배포 후에도 남은 결과를 재사용한다. 인증값·검색 원문·외부 호스트 주소는 저장하지 않는다."""
        pool = getattr(e, "image_pool", None)
        if pool is None or self.cfg["mode"] != "자동검색":
            return
        for tag in choices:
            key = digest(tag, "")
            until, rows = self.cache.get(key, (0, []))
            if save:
                ids = [
                    m[1] for row in rows if (m := _THUMB.fullmatch(row.get("url", "")))
                ]
                if ids and until > now():
                    pool["r10:" + tag] = [until, self.pages.get(key, 0), ids[:20]]
            elif "r10:" + tag in pool and until <= now():
                expires, page, ids = pool["r10:" + tag]
                if expires <= now():
                    del pool["r10:" + tag]
                    continue
                rows = [
                    {
                        "tag": tag,
                        "url": API + "images/" + uid + "/thumb/",
                        "_thumbnail_only": True,
                    }
                    for uid in ids
                    if _THUMB.fullmatch(API + "images/" + uid + "/thumb/")
                ]
                if rows:
                    self.cache[key] = (expires, rows)
                    self.pages[key] = page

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
                if rendered := await self.render_photo(ch, photo):
                    return rendered
                self.last = "지정한 사진의 파일·링크 첨부 권한과 원본을 확인하세요."
        except Exception as exc:  # noqa: BLE001 - 지정 사진 오류와 지문 발행 분리
            self.last = "지정 사진의 원본과 권한을 확인해 주세요."
            log.info("지정 사진 생략 · %s", type(exc).__name__)
        return {}

    def event_effect(self, e, pending):
        messages = pending["messages"]
        # 장면 선택과 실제 첨부가 같은 컷을 사용한다. 지정한 등록 번호와 끄기는 우선한다.
        if e.scene_art == "Pillow":
            return scene_effect(messages, ambient=True)
        if e.scene_art == "혼합":
            return scene_effect(messages, ambient=bool(pending.get("combat_visual")))
        if self.cfg["mode"] == "자동검색":
            if e.scene_art == "자동":
                if pending.get("combat_visual"):
                    return scene_effect(messages, ambient=True)
                return impact(messages)
            if e.scene_art in EFFECTS or e.scene_art == "눈":
                return scene_effect(messages, forced=e.scene_art)
        return None

    async def effect(self, ch, strike, seed, history=None, *, local=False):
        """로컬 효과는 외부 검색 할당량과 무관하며 별도 Discord 메시지를 만들지 않는다."""
        if self.cfg["mode"] != "자동검색" and not local:
            return {}
        try:
            if not ch.permissions_for(ch.guild.me).attach_files:
                self.last_failure = (
                    "효과를 표시하려면 해당 포럼의 파일 첨부 권한이 필요해요."
                )
                return {}
            data = await asyncio.to_thread(render, strike, seed)
            limit = getattr(ch.guild, "filesize_limit", None)
            if isinstance(limit, int) and len(data) > limit:
                self.last_failure = "전투 효과가 채널의 첨부 크기를 초과했어요."
                return {}
            file = discord.File(io.BytesIO(data), filename="scene.png")
        except Exception as exc:  # noqa: BLE001 - 이미지 처리로 지문을 중단하지 않는다.
            self.last_failure = "전투 효과 준비 실패 · " + type(exc).__name__
            log.warning("%s", self.last_failure)
            return {}
        if history is not None:
            history.append(seed[:24])
            del history[:-256]
        self.last = f"{strike.kind} · 전투 효과 파일 준비 완료"
        return {"file": file}

    async def event(self, ch, e, r, pending):
        if not self.due("이벤트", r.turns + 1) or e.scene_art == "없음":
            self.last = f"이벤트 {r.turns + 1}턴 생략 · 지문 사진 {e.scene_art} · {self.cfg['mode']} / {self.cfg['scope']} / {self.cfg['every']}턴 간격"
            return {}
        if e.scene_art.isdecimal():
            return await self.selected(ch, e.scene_art)
        strike = self.event_effect(e, pending)
        if strike:
            seed = digest(
                "fx",
                str(getattr(e, "eid", 0)),
                str(getattr(e, "episode", 0)),
                str(r.thread),
                str(r.turns + 1),
                pending["messages"][strike.index][1],
            )
            if effect := await self.effect(
                ch,
                framing(strike,r.turns+1,self.cfg["every"]),
                seed,
                getattr(e, "image_history", None),
                local=e.scene_art in ("Pillow", "혼합"),
            ):
                return effect
        if e.scene_art == "Pillow":
            self.last = (
                self.last_failure if strike else "효과를 붙일 배역 지문이 없어요."
            )
            return {}
        # 실제 타격 효과는 검색을 소비하지 않는다. 일반 장면은 범위와 일일 예산, 승인 정책을 따른다.
        choices = [strike.kind] if strike else self.event_tags(e, r, pending)
        hint = pending.get("picture")
        if hint in PHOTOS and hint not in EFFECTS and not strike:
            explicit = any(hint in text for _, text in pending["messages"])
            if (not choices and explicit) or (
                self.cfg["mode"] == "승인만"
                and e.scene_art == "자동"
                and choices
                and not pending.get("combat_visual")
                and not impact(pending["messages"])
            ):
                choices = list(dict.fromkeys([*choices, hint]))
        if not choices:
            self.last = "장면 전환이나 효과가 없어 이번 사진은 생략했어요."
            return {}
        selection = []
        registered = (
            bool(strike) or e.scene_art in ("혼합", "허가") or not self.cfg["daily"]
        )
        if not registered:
            self.pool(e, choices)
        art = await self.pick(
            ch,
            choices,
            "이벤트",
            r.turns + 1,
            history=getattr(e, "image_history", None),
            selection=selection,
            registered_only=registered,
        )
        if not registered:
            self.pool(e, choices, save=True)
        if (
            not art
            and e.scene_art == "자동"
            and self.cfg["mode"] == "자동검색"
            and not strike
        ):
            transient = scene_effect(pending["messages"])
            if transient:
                art = await self.effect(
                    ch,
                    framing(transient,r.turns+1,self.cfg["every"]),
                    digest(
                        "auto", str(r.thread), str(r.turns), str(pending["messages"])
                    ),
                    getattr(e, "image_history", None),
                )
        if not art:
            log.info(
                "이벤트 #%s · %s턴 · 사진 생략 · %s",
                getattr(e, "eid", 0),
                r.turns + 1,
                self.last,
            )
        if art and selection and selection[0] not in EFFECTS and e.scene_art == "자동":
            self.shown_places[r.thread] = (
                getattr(e, "eid", None),
                getattr(e, "episode", None),
                r.place,
            )
            if len(self.shown_places) > 256:
                self.shown_places.pop(next(iter(self.shown_places)))
        return art

    async def scene(self, ch, tag, scope, turn):
        return await self.pick(ch, [tag], scope, turn, bucket=tag)

    async def pick(
        self,
        ch,
        choices,
        scope,
        turn,
        *,
        history=None,
        bucket="",
        selection=None,
        registered_only=False,
    ):
        if not self.due(scope, turn):
            return {}
        choices = [tag for tag in choices if tag in PHOTOS]
        if not choices:
            return {}
        if history is None:
            key = (scope, getattr(ch, "id", None), bucket)
            history = self.recent_images.setdefault(key, [])
            if len(self.recent_images) > 256:
                self.recent_images.pop(next(iter(self.recent_images)))
        automatic = self.cfg["mode"] == "자동검색" and not registered_only
        if automatic:
            choices = self.ranked(choices, history)
        perms = ch.permissions_for(ch.guild.me)
        if not (perms.embed_links or perms.attach_files):
            self.last = "게시할 채널에 링크 첨부와 파일 첨부 권한이 모두 없어요."
            self.last_failure = self.last
            return {}
        self.last = f"{choices[0]} · 새 사진 없음"
        try:
            async with asyncio.timeout(13):
                if automatic:
                    # 효과 우선, 빈 캐시를 만나면 다른 효과를 검색한다. 유효한 캐시와 등록 사진은 별도로 보존.
                    effects = [tag for tag in choices if tag in EFFECTS]
                    primary = effects or choices
                    searched = False
                    for tag in choices:
                        until, rows = self.cache.get(digest(tag, ""), (0, []))
                        if until <= now():
                            rows = []
                        unseen = [row for row in rows if image_key(row) not in history]
                        if (
                            not unseen
                            and tag in primary
                            and not searched
                            and (rows or until <= now())
                        ):
                            searched = True
                            try:
                                async with asyncio.timeout(8):
                                    found = await self.find(
                                        tag,
                                        automatic=True,
                                        **({"exclude": history} if history else {}),
                                    )
                                unseen = [
                                    row
                                    for row in found
                                    if image_key(row) not in history
                                ]
                            except (
                                Notice,
                                TimeoutError,
                                aiohttp.ClientError,
                                OSError,
                            ) as exc:
                                self.last = f"{tag} · " + (
                                    str(exc)
                                    if isinstance(exc, Notice)
                                    else "이미지 검색 지연"
                                )
                                self.last_failure = self.last
                                log.info("자동 사진 검색 보류 · %s", self.last)
                        if not unseen:
                            if not searched and tag in primary:
                                self.last = (
                                    f"{tag} · 직전 검색에서 쓸 수 있는 후보가 없어요."
                                )
                            continue
                        photo = random.choice(unseen)
                        if art := await self.render_photo(ch, photo):
                            if selection is not None:
                                selection.append(tag)
                            remember_image(history, photo)
                            self.last = f"{tag} · 자동검색 사진 준비 완료"
                            return art
                        self.last_failure = self.last = (
                            f"{tag} · 썸네일 수신 실패, 링크 첨부 권한 확인"
                        )
                for tag in choices:
                    ids = [
                        k
                        for k, p in self.events.api.photos.items()
                        if p["tag"] == tag and image_key(p) not in history
                    ]
                    random.shuffle(ids)
                    for key in ids[:3]:
                        photo = self.events.api.photos[key]
                        if art := await self.selected(ch, key):
                            if image_key(photo) in history:
                                continue
                            if selection is not None:
                                selection.append(tag)
                            remember_image(history, photo)
                            self.last = f"{tag} · 등록 사진 준비 완료"
                            return art
                if not automatic:
                    self.last = f"{choices[0]} · 미사용 등록 사진 없음"
        except Exception as exc:  # noqa: BLE001 - 지문·결제 처리는 사진과 분리한다.
            self.last = "사진을 생략했어요. /이미지 진단으로 확인하세요."
            self.last_failure = self.last + " · " + type(exc).__name__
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
            "\npicture에는 지금 보이는 파편·폭발·붕괴·충돌 같은 효과를 장소보다 우선한다. 효과가 없을 때 장면 전환이면 배경을 고르고, 인물 중심이거나 반복되는 평범한 대화라면 없음으로 쓴다."
        )

    async def npc(self, s, response):
        if not self.due("일반역극", s.turns + 1):
            return {}
        key = getattr(s, "scene_art", "자동")
        if key.isdecimal():
            return await self.selected(s.channel, key)
        if key=="없음":
            return {}
        if key not in ("자동","Pillow"):
            return await self.pick(s.channel, [key], "일반역극", s.turns + 1)
        try:
            text = next(
                p["text"]
                for m in response["output"]
                if m["type"] == "message"
                for p in m["content"]
                if p["type"] == "output_text"
            )
            data = json.loads(text)
            body = " ".join(
                line
                for k, v in data.items()
                if k.startswith("npc_") and isinstance(v, dict)
                for line in v.get("act", [])
                if isinstance(line, str)
            )
            if key=="Pillow" and not body.strip():
                body = " ".join(line for k,v in data.items() if k.startswith("npc_") and isinstance(v,dict)
                                for line in v.get("say",[]) if isinstance(line,str))
            strike = scene_effect([("NPC",body)],ambient=True) if key=="Pillow" else impact([("NPC",body)])
            if strike:
                seed = digest("npc", str(s.channel.id), str(s.turns + 1), body)
                if effect := await self.effect(s.channel, framing(strike,s.turns+1,self.cfg["every"]), seed,local=key=="Pillow"):
                    return effect
            if key=="Pillow":
                return {}
            return await self.pick(
                s.channel,
                [strike.kind]
                if strike
                else (
                    scene_tags(body, data.get("picture"))
                    or (
                        [data["picture"]]
                        if data.get("picture") in PHOTOS
                        and data.get("picture") not in EFFECTS
                        else []
                    )
                ),
                "일반역극",
                s.turns + 1,
                registered_only=bool(strike),
            )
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
            "이벤트 자동은 직접 그린 효과와 승인 사진만 사용해요. 승인만 설정에선 승인 사진만 써요. 지문사진 Pillow는 두 방식 모두 직접 그린 컷만 써요. 파일 첨부 권한이 필요해요.\n"
            "일반 역극 자동검색은 미검수 사진도 공개돼요. 초안 후보는 /이벤트 설정의 자동사진에서 따로 켜며 같은 예산을 써요.\n"
            "수동 검색은 서버 예산에서 제외돼요. 모집·장소 개설용 승인 사진은 기존대로 유지돼요."
            + ("\n최근 장면 검색 · " + self.last if self.last else "")
            + (
                "\n마지막 검색·전송 문제 · " + self.last_failure
                if self.last_failure and self.last_failure != self.last
                else ""
            )
        )

    @ac.describe(
        방식="이벤트 자동검색은 로컬 효과와 승인 사진 · 일반 역극은 미검수 검색 포함 · 끄기는 지문 사진 끄기",
        범위="사진을 넣을 역극 선택",
        턴간격="장소마다 AI 답변을 몇 번 보낸 뒤 사진을 선택할지 · 기본 1",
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
