"""포럼에서 지문을 읽고 모집 채널의 버튼·체크 신청자를 동기화한다."""

from __future__ import annotations

import asyncio
import logging
import random
import re
import unicodedata
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit
from uuid import UUID

import aiohttp
import discord

from ai import Notice, digest
from service import NO_PINGS, plain

from . import event_store
from . import recruitment as signup_board
from .event_ai import PHOTOS, clean, clip, pages
from .event_routes import (
    CREATE,
    REUSE,
    AccessIssue,
    Routing,
    auto_forum_name,
    check_access,
    key,
)
from .event_store import Room
from .event_timing import window_text
from .play import send_scene

log = logging.getLogger("academy")
DELIVERY_ERRORS = (
    Notice,
    discord.HTTPException,
    discord.ClientException,
    aiohttp.ClientError,
    OSError,
)
CHECK = "✅"
HOOK_NAME = "Academy Event Cast"
STANDARD = "스탠다드"
MINI = "미니"


def link(guild, thread, msg=None):
    return f"https://discord.com/channels/{guild}/{thread}/{msg or thread}"


def schedule(e):
    return (
        f"<t:{e.start}:F> ~ <t:{e.end}:F>" if e.start else f"승인 즉시 · {e.duration}분"
    )


def check_news(guild, news, role):
    if not role or role.is_default() or role.guild.id != guild.id:
        raise Notice(
            "같은 서버의 알림 역할을 선택해 주세요. @everyone은 사용할 수 없어요."
        )
    if not (
        isinstance(news, discord.TextChannel)
        and news.type in (discord.ChannelType.text, discord.ChannelType.news)
        and news.guild.id == guild.id
    ):
        raise Notice("같은 서버의 텍스트 또는 발표 채널을 선택해 주세요.")
    p = news.permissions_for(guild.me)
    if not (p.view_channel and p.send_messages and p.read_message_history):
        raise Notice("공지 채널의 보기·메시지 보내기·기록 보기 권한을 확인해 주세요.")
    if not p.add_reactions:
        raise Notice("모집 채널에서 봇의 반응 추가 권한을 확인해 주세요.")
    return p


def can_ping(channel, guild, role):
    return bool(role.mentionable or channel.permissions_for(guild.me).mention_everyone)


def role_pings(role):
    return discord.AllowedMentions(
        everyone=False, users=False, roles=[role], replied_user=False
    )


def user_pings(ids):
    return discord.AllowedMentions(
        everyone=False,
        users=[discord.Object(id=x) for x in ids],
        roles=False,
        replied_user=False,
    )


def caption(e):
    if e.state in ("closed", "rejected"):
        state = "종료" if e.state == "closed" else "취소"
        return f"**{plain(e.title, 100)} · {e.episode}화 {state}**"
    return (
        f"**{plain(e.title, 100)} · {e.episode}화**\n"
        "접수 시작 뒤 댓글로 지문을 남겨 주세요. 잡담은 // 로 시작해 주세요.\n"
        "-# 참여 지문은 AI로 처리되며 회차 요약에 반영될 수 있어요."
    )


def input_line(m, e, bot_id):
    proxy = getattr(m, "webhook_id", None)
    if (
        m.type not in (discord.MessageType.default, discord.MessageType.reply)
        or m.author.id == bot_id
        or proxy in (bot_id, e.hook)
        or (proxy and any(x.hook == proxy for x in e.rooms))
        or getattr(m, "application_id", None) == bot_id
        or getattr(m, "interaction_metadata", None)
        or (m.author.bot and not proxy)
    ):
        return
    body = (m.content or "").strip()
    if proxy and not body:
        body = "\n".join(
            x.description
            for x in getattr(m, "embeds", ())
            if getattr(x, "description", None)
        ).strip()
    count = sum(
        (getattr(x, "content_type", "") or "").startswith("image/")
        or (
            not getattr(x, "content_type", None)
            and bool(getattr(x, "width", None) and getattr(x, "height", None))
        )
        or str(getattr(x, "filename", ""))
        .lower()
        .endswith((".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif"))
        for x in getattr(m, "attachments", ())
    )
    count += sum(
        bool(getattr(getattr(x, "image", None), "url", None))
        or getattr(x, "type", "") == "image"
        for x in getattr(m, "embeds", ())
    )
    if count and not body:
        body = "[이미지 첨부]"
    if not body or body.lower().startswith(("/", "((", "tul!", "tul;")):
        return
    if proxy:
        name = " ".join(unicodedata.normalize("NFC", m.author.name).split())
        avatar = getattr(getattr(m.author, "avatar", None), "key", "")
        ident = digest(str(e.eid), str(proxy), name, str(avatar))[:10]
        who = (
            "배역"
            + ident
            + "("
            + re.sub(r"[\[\](){}<>]|\d{15,}", "", clean(name, 48))
            + ")"
        )
    else:
        who = "참여자" + digest(str(e.eid), str(m.author.id))[:10]
    body = re.sub(r"<(?:@!?|@&|#)\d+>", "[멘션]", body)
    return {"화자": who, "지문": body, **({"이미지": count} if count else {})}


async def collect(thread, e, r, cutoff, bot_id):
    if not r.after:
        return []
    # 초 단위 마감 시각과 같은 밀리초까지 포함한다.
    end = (
        discord.utils.time_snowflake(datetime.fromtimestamp(cutoff, UTC), high=True) + 1
    )
    start = r.cursor or r.after
    if start >= end:
        return []
    rows = []
    async for m in thread.history(
        after=discord.Object(id=start),
        before=discord.Object(id=end),
        oldest_first=True,
        limit=None,
    ):
        if not start < m.id < end:
            continue
        if getattr(m, "edited_at", None) and m.edited_at.timestamp() > cutoff:
            continue
        if item := input_line(m, e, bot_id):
            rows.append(item)
    return rows


def scene_embed(photo):
    """참가자용 그림. 번호·검색 결과·출처는 관리실 카드에만 남긴다."""
    return discord.Embed().set_image(url=photo["url"])


def photo_embed(photo):
    artist = plain(photo["artist"], 65)
    source = photo.get("source", "Pexels")  # 기존 승인 사진 유지
    if source == "Openverse":
        credit = (
            f"{plain(photo['title'], 75)} · {artist}\n"
            f"[원본 · Openverse 검색]({photo['page']}) · "
            f"[{photo['license']}]({photo['terms']})"
        )
    elif source in ("직접 등록", "주소 등록"):
        credit = "운영진 등록 이미지"
    else:
        credit = f"[Photo by {artist} on Pexels]({photo['page']})"
    return discord.Embed(
        title=f"{photo['tag']}  ·  {photo['id']}",
        description=credit,
        colour=0x2D696D,
    ).set_image(url=photo["url"])


LICENSES = {
    "cc0": ("CC0", "https://creativecommons.org/publicdomain/zero/1.0/"),
    "pdm": ("Public Domain Mark", "https://creativecommons.org/publicdomain/mark/1.0/"),
}
PEOPLE = re.compile(
    r"\b(person|people|man|woman|men|women|girls?|boys?|kids?|children|child|face|model|portrait|crowd|human|character|cosplay|anime|cartoon|statue|painting|illustration|drawing|figure|silhouette|students?|doll|warrior|nude|nsfw)\b",
    re.IGNORECASE,
)


def openverse_photo(item, tag):
    if (
        not isinstance(item, dict)
        or item.get("mature") is not False
        or item.get("unstable__sensitivity")
    ):
        return
    try:
        uid = str(UUID(str(item["id"])))
        license_name, terms = LICENSES[item["license"]]
    except (ValueError, TypeError, KeyError):
        return
    title = clean(str(item.get("title") or ""), 150)
    tags = item.get("tags") or []
    if (
        not title
        or not isinstance(tags, list)
        or PEOPLE.search(
            " ".join(
                [title, *(str(t.get("name", "")) for t in tags if isinstance(t, dict))]
            )
        )
    ):
        return
    # 원본 설명 페이지는 링크로만 표시한다. 썸네일은 Openverse 호스트로 한정한다.
    page = item.get("foreign_landing_url")
    if (
        not isinstance(page, str)
        or len(page) > 700
        or re.search(r"[\s<>\[\]()\\]", page)
    ):
        return
    try:
        url = urlsplit(page)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.password
            or url.port not in (None, 443)
        ):
            return
    except ValueError:
        return
    return {
        "tag": tag,
        "id": 100000000 + int(digest(uid, tag)[:10], 16) % 900000000,
        "source": "Openverse",
        "title": title,
        "artist": clean(str(item.get("creator") or "작자 미상"), 95),
        "license": license_name,
        "terms": terms,
        "page": page,
        "url": f"https://api.openverse.org/v1/images/{uid}/thumb/",
    }


_OFF_TOPIC = re.compile(
    r"\b(?:smokers?|smoking|cigarettes?|tobacco|vaping|vape|cigars?|selfie|hair|headphones|fashion|ladies|lady|models|faces|couple|marlboro|nicotine|ashtray|earphones|lipstick|lips|makeup)\b|흡연|담배|인물사진",
    re.IGNORECASE,
)
_SUBJECTS = {
    "번개": "lightning|thunderbolt",
    "화염": "fire|flames?|embers?|sparks?|bonfire|blaze",
    "연기": "smoke|fog|mist|dust|haze",
    "물보라": "splash|spray|waves?|water",
    "파편": "broken|shattered|shards?|debris|fragments?",
    "폭발": "explosion|blast|fireball",
    "방어": "shield|barrier|light",
    "충돌": "sparks?|collision|impact",
    "붕괴": "rubble|demolition|collapse|ruins?",
    "회상": "bokeh",
    "섬광": "light|flash|flare",
    "학교": "school|campus|corridor",
    "교실": "classroom",
    "도시": "city|urban|street|skyline|cityscape",
    "밤거리": "night|nightscape",
    "폐허": "abandoned|ruins?|derelict",
    "숲": "woods?|forest|trees?|woodland",
    "연구소": "lab|laboratory",
    "옥상": "roof|rooftop|skyline",
    "해변": "beach|shore|coast",
    "눈": "snow|snowy|winter",
    "하늘": "sky|clouds?|cloudy",
}


def matches_subject(item, tag):
    caption = " ".join(
        [
            str(item.get("title") or ""),
            *(
                str(t.get("name", ""))
                for t in item.get("tags") or []
                if isinstance(t, dict)
            ),
        ]
    )
    caption = re.sub(r"[_-]", " ", caption)
    return (
        not PEOPLE.search(caption)
        and not _OFF_TOPIC.search(caption)
        and bool(
            re.search(
                r"\b(?:" + _SUBJECTS.get(tag, "(?!)") + r")\b", caption, re.IGNORECASE
            )
        )
    )


async def search_photos(client, tag, query="", *, page=0):
    if tag not in PHOTOS:
        raise Notice("목록에서 사진 종류를 선택해 주세요.")
    data = await client.fetch(
        "images/",
        {
            "q": query.strip() or PHOTOS[tag],
            "license": "cc0,pdm",
            "mature": "false",
            "page_size": 20,
            **({"page": page} if page else {}),
        },
    )
    if not isinstance(data.get("results"), list):
        raise Notice("사진 목록을 읽지 못했어요. 잠시 후 다시 시도해 주세요.")
    found = {}
    for item in data["results"]:
        if (row := openverse_photo(item, tag)) and (
            not page or matches_subject(item, tag)
        ):
            found[row["url"]] = row
    # 관리실 카드는 네 장만, 자동 연출은 안전 필터를 통과한 한 페이지 전체를 보관한다.
    if page:
        return list(found.values())
    return random.sample(list(found.values()), min(4, len(found)))


def check_record_channel(guild, channel):
    if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild.id:
        raise Notice("이 서버의 기록용 텍스트 채널을 선택해 주세요.")
    p = channel.permissions_for(guild.me)
    if not (p.view_channel and p.send_messages and p.read_message_history):
        raise Notice(
            "기록 채널에서 봇의 채널 보기·메시지 보내기·메시지 기록 보기 권한이 필요해요."
        )


def roster_text(names, guests):
    cast = " · ".join(f"{i}. {plain(name, 100)}" for i, name in enumerate(names, 1))
    text = "**캐릭터**  " + (cast or "저장된 명단 없음")
    if guests:
        text += "\n**참여 캐릭터**  " + " · ".join(plain(n, 65) for n in guests)
    return text


def report_text(row):
    num = f"역극 #{row['eid']}"
    kind = row["kind"]
    if kind != "NPC":
        num += f" · {row['episode']}화"
    return (
        f"## {num}  |  {plain(row['title'], 140)}\n"
        f"{kind} · <t:{int(row['saved_at'].timestamp())}:d> 마감\n"
        f"{roster_text(row['names'], row['guests'])}\n\n"
        f"**줄거리**\n{clean(row['public_text']) or '기록된 사건이 없어요.'}"
    )


class Forum(Routing):
    def __init__(self, bot):
        self.bot = bot
        self.cfg = bot.service.cfg
        self.hooks = {}
        self.hook_locks = {}
        self.policies = {}
        self.photos = {}

    @property
    def guild(self):
        g = self.bot.get_guild(self.cfg.guild)
        if not g:
            raise Notice("서버에 연결할 수 없어요.")
        return g

    def staff(self):
        staff = self.guild.get_channel(self.cfg.staff)
        if not staff:
            raise Notice("관리실 채널을 확인해 주세요.")
        if (
            hasattr(self.guild, "default_role")
            and staff.permissions_for(self.guild.default_role).view_channel
        ):
            raise Notice("관리실이 공개되어 있어요. 비공개 채널을 지정하세요.")
        return staff

    async def warn(self, text):
        try:
            await self.staff().send(clip(text, 1800), allowed_mentions=NO_PINGS)
        except DELIVERY_ERRORS:
            log.warning("이벤트 관리실 안내 실패 · STAFF_CHANNEL_ID 및 권한 확인")

    def targets(self, e):
        f = self.forum(e.rooms[0].forum if e.rooms else e.forum, main=True)
        n = self.guild.get_channel(e.news)
        role = self.guild.get_role(e.notify)
        check_news(self.guild, n, role)
        return f, n, role

    async def thread(self, e, r):
        f = self.forum(r.forum or e.forum)
        return await self.fetch(f, r.thread)

    def art(self, channel, tag):
        choices = [x for x in self.photos.values() if x["tag"] == tag]
        if choices and channel.permissions_for(self.guild.me).embed_links:
            return {"embed": scene_embed(random.choice(choices))}
        return {}

    def mine(self, msg):
        return msg.author.id == self.bot.user.id and not getattr(
            msg, "webhook_id", None
        )

    async def once(self, e, ch, kind, content, save, **opts):
        """전송 응답이 끊긴 경우 해당 작업의 봇 메시지만 복구한다."""
        token = f"{ch.id}:{kind}"
        rec = e.receipts.get(token)
        if rec:
            if rec.get("id"):
                return rec["id"]
            after = discord.Object(id=rec["after"])
            async for m in ch.history(after=after, oldest_first=False, limit=None):
                if self.mine(m) and (
                    (rec.get("marker") and m.content.endswith(rec["marker"]))
                    or (
                        digest(m.content.strip()) == rec.get("fingerprint")
                        and (
                            kind != "recruit"
                            or any(
                                getattr(btn, "custom_id", "")
                                == f"academy-join:{e.eid}:join"
                                for row in getattr(m, "components", [])
                                for btn in row.children
                            )
                        )
                    )
                ):
                    rec["id"] = m.id
                    await save()
                    return m.id
        else:
            rec = {
                "fingerprint": digest(content.strip()),
                "after": discord.utils.time_snowflake(
                    discord.utils.utcnow() - timedelta(seconds=10)
                ),
            }
            e.receipts[token] = rec
            await save()
        # 이전 버전의 미확정 전송을 이어받을 때도 새 전송에는 표식을 붙이지 않는다.
        if rec.get("fingerprint") != digest(content.strip()):
            rec["fingerprint"] = digest(content.strip())
            await save()
        msg = await ch.send(content, **opts)
        rec["id"] = msg.id
        await save()
        return msg.id

    async def long_intro(self, e, ch, kind, value, save, preview):
        """대표 메시지에는 안내와 미리보기, 긴 소개는 바로 아래에 전부 게재한다."""
        body = clean(value)
        if body == clip(body, preview):
            return
        for j, page in enumerate(pages("**소개 전문**\n" + body)):
            await self.once(e, ch, f"{kind}-{j}", page, save, allowed_mentions=NO_PINGS)

    async def reserve(self, e, room, save):
        # 같은 프로세스의 /역극 시작을 먼저 막고, DB에서 이벤트 간 점유를 확정한다.
        rp = self.bot.rp
        tid = room.thread
        if tid in rp.opening or tid in rp.engine.scenes or tid in rp.event_threads:
            raise Notice(f"<#{tid}>은 이미 다른 역극이나 이벤트가 진행 중이에요.")
        rp.event_threads.add(tid)
        e.rooms.append(room)
        try:
            await save()
        except BaseException:
            e.rooms.remove(room)
            rp.event_threads.discard(tid)
            raise

    async def create(
        self, e, place, leads, picture, save, *, intro="", parent=None, hint=0
    ):
        k = key(place)
        if parent is None or k in e.openings or any(key(r.place) == k for r in e.rooms):
            return await self._create(
                e, place, leads, picture, save, intro=intro, parent=parent, hint=hint
            )
        selected = None
        try:
            selected = self.route(e, place, parent=parent, hint=hint)
            return await self._create(
                e,
                place,
                leads,
                picture,
                save,
                intro=intro,
                parent=parent,
                hint=hint,
                selected=selected,
            )
        except (AccessIssue, discord.Forbidden, discord.NotFound):
            # 거부가 확정된 경우만 대체한다. 성공 여부가 모호한 POST·전송은 기존 복구 경로를 유지한다.
            if k in e.openings:
                raise
            partial = next((r for r in e.rooms if key(r.place) == k), None)
            if partial:
                if partial.linked or partial.anchor or not partial.reused:
                    raise
                e.rooms.remove(partial)
                self.bot.rp.event_threads.discard(partial.thread)
                e.receipts.pop(f"{partial.thread}:anchor", None)
                await save()
            preferred = selected[0].id if selected else parent.forum
            if selected and selected[1] == REUSE:
                raise
            for f in self.alternatives(e, parent, place, preferred):
                if selected and f.id == preferred and selected[1] == CREATE:
                    continue
                try:
                    room = await self._create(
                        e,
                        place,
                        leads,
                        picture,
                        save,
                        intro=intro,
                        parent=parent,
                        hint=hint,
                        selected=(f, CREATE, 0),
                        alternative=True,
                    )
                    log.info(
                        "이벤트 %s · 이동 권한 부족으로 대체 장소 개설 · 포럼 %s",
                        e.eid,
                        f.id,
                    )
                    return room
                except (AccessIssue, discord.Forbidden, discord.NotFound):
                    if k in e.openings or any(key(r.place) == k for r in e.rooms):
                        raise
            raise

    async def _create(
        self,
        e,
        place,
        leads,
        picture,
        save,
        *,
        intro="",
        parent=None,
        hint=0,
        selected=None,
        alternative=False,
    ):
        primary = parent is None
        k = key(place)
        if not k:
            raise Notice("장소 이름에 문자나 숫자를 포함해 주세요.")
        replacing = bool(primary and e.relocation)
        room = next(
            (
                r
                for r in e.rooms
                if key(r.place) == k
                and (not replacing or r.thread != e.relocation["old"])
            ),
            None,
        )
        if room and room.anchor:
            return room
        ticket = e.openings.get(k)
        if room:
            f = self.forum(room.forum, main=primary)
            existing = await self.thread(e, room)
        elif ticket:
            alternative = ticket.get("alternative", False)
            f = self.forum(ticket["forum"], main=primary)
            existing = None
        else:
            f, mode, pinned = selected or self.route(e, place, parent=parent, hint=hint)
            if replacing and f.id != e.relocation["forum"]:
                raise Notice(
                    "등록 경로와 재개 포럼이 달라요. 장소지정을 확인해 주세요."
                )
            existing = await self.find(e, f, place, mode, pinned)
        opts = {"allowed_mentions": NO_PINGS}
        ping = False
        if primary:
            if not replacing:
                self.targets(e)
            text = caption(e)
        else:
            text = f"**{plain(place, 64)} · {e.episode}화**\n{clean(intro, 420)}"
        if existing:
            if not room:
                room = Room(
                    existing.id,
                    place,
                    list(leads),
                    forum=f.id,
                    reused=True,
                    linked=primary and not replacing,
                )
                await self.reserve(e, room, save)
            # 원글·과거 댓글·제목·태그를 건드리지 않는다. 이 안내 댓글만 가입/수정 대상으로 삼는다.
            room.anchor = await self.once(
                e, existing, "anchor", text, save, **opts, **self.art(existing, picture)
            )
            if room.anchor == existing.id:
                raise Notice("장소의 첫 글은 이벤트 안내로 지정할 수 없어요.")
        else:
            if ticket:
                # POST 성공 후 DB 저장 전에 중단된 경우, 봇이 만든 정확한 작업 표식으로만 복구한다.
                matches = await self.candidates(
                    f,
                    lambda t: (
                        (
                            t.name == ticket["prefix"]
                            if "fingerprint" in ticket
                            else t.name.startswith(ticket["prefix"])
                        )
                        and t.id > ticket.get("after", 0)
                        and t.owner_id == self.bot.user.id
                    ),
                )
                if len(matches) != 1:
                    raise Notice(
                        f"생성 결과가 불확실해요. <#{f.id}>에서 {ticket['prefix']} 글을 확인한 뒤 /이벤트 재시도 또는 /이벤트 장소지정을 사용하세요."
                    )
                thread = matches[0]
                first = await thread.fetch_message(thread.id)
                if not self.mine(first) or (
                    digest(first.content.strip()) != ticket["fingerprint"]
                    if "fingerprint" in ticket
                    else ticket["prefix"] not in first.content
                ):
                    raise Notice("복구 대상의 봇 작성자와 생성 표식이 일치하지 않아요.")
                ping = ticket["ping"]
            else:
                check_access(self.guild, f, main=primary, new=True)
                if f.flags.require_tag:
                    tag = next((t for t in f.available_tags if not t.moderated), None)
                    if not tag:
                        raise AccessIssue(
                            f"<#{f.id}>에서 사용할 수 있는 일반 태그가 없어요."
                        )
                    opts["applied_tags"] = [tag]
                prefix = signup_board.heading(e, place)
                e.openings[k] = {
                    "prefix": prefix,
                    "alternative": alternative,
                    "forum": f.id,
                    "ping": ping,
                    "fingerprint": digest(text.strip()),
                    "after": discord.utils.time_snowflake(
                        discord.utils.utcnow() - timedelta(minutes=2)
                    ),
                }
                await save()
                try:
                    post = await f.create_thread(
                        name=prefix,
                        content=text,
                        **opts,
                        **self.art(f, picture),
                    )
                except discord.HTTPException as exc:
                    if 400 <= exc.status < 500 and exc.status != 408:
                        e.openings.pop(k, None)
                        await save()
                    raise
                thread, first = post.thread, post.message
            if (
                thread.guild.id != self.guild.id
                or thread.parent_id != f.id
                or thread.type != discord.ChannelType.public_thread
                or not self.mine(first)
            ):
                raise Notice("생성 결과의 서버·포럼 또는 작성자가 일치하지 않아요.")
            room = Room(
                thread.id,
                place,
                list(leads),
                forum=f.id,
                anchor=first.id,
                alternative=alternative,
                linked=primary and not replacing,
            )
            await self.reserve(e, room, save)
        e.openings.pop(k, None)
        if primary and not replacing:
            e.signup = room.anchor
            e.role_alerted = ping
        elif not primary:
            room.note = clean(intro, 420)
        await save()
        return room

    async def signup(self, e):
        r = e.rooms[0]
        receipt = e.receipts.get(f"{r.thread}:anchor", {})
        if (
            not e.signup
            or e.signup != r.anchor
            or (r.reused and (e.signup == r.thread or receipt.get("id") != e.signup))
        ):
            raise Notice(
                "이벤트 전용 안내 댓글 ID를 확인해 주세요. 기존 글은 수정하지 않아요."
            )
        post = await (await self.thread(e, r)).fetch_message(e.signup)
        if post.id != e.signup or not self.mine(post):
            raise Notice("봇이 작성한 이벤트 안내만 사용할 수 있어요.")
        return post

    async def roster(self, e):
        post = await signup_board.get_post(self, e)
        signup_board.reconcile(e, await signup_board.voters(post))
        return sorted(e.participants)

    async def ensure_primary(self, e, save):
        if not e.rooms or not e.rooms[0].anchor:
            await self.create(e, e.place, e.cast, e.picture, save)
        if not e.signup:
            # 이벤트 전용 글이 DB에 들어간 직후 중단된 경우.
            e.signup = e.rooms[0].anchor
            ticket = e.openings.pop(key(e.place), {})
            e.role_alerted = ticket.get("ping", False)
            await save()
        await self.signup(e)

    async def publish(self, e, save):
        _, news, role = self.targets(e)
        if not e.rooms and auto_forum_name(e.place) is not None:
            e.auto_scene = True
        if not e.auto_scene or e.rooms:
            await self.ensure_primary(e, save)
        if not e.recruitment:
            text = signup_board.board(e)
            pings = NO_PINGS
            if not e.role_alerted and can_ping(news, self.guild, role):
                text = role.mention + "\n" + text
                pings = role_pings(role)
            elif not e.role_alerted:
                text = f"**{plain(role.name, 92)} · 모집 안내**\n" + text
                if not e.no_ping:
                    e.no_ping = True
                    await self.warn(
                        f"이벤트 #{e.eid} · 알림 역할을 멘션할 수 없어 역할 알림 없이 공지만 게시해요. 역할 및 채널 권한은 그대로 유지해요."
                    )
            e.recruitment = await self.once(
                e,
                news,
                "recruit",
                text,
                save,
                allowed_mentions=pings,
                view=signup_board.view(e, self.cfg.guild),
            )
            await save()
        post = await signup_board.get_post(self, e)
        await post.add_reaction(CHECK)
        e.migrated = True
        e.change("scheduled")
        await save()

    async def announce(self, e, save):
        reason = e.announce
        terminal = reason in ("종료", "모집 취소")
        if not e.rooms:
            if e.recruitment:
                await signup_board.refresh(self, e, save)
            e.announce = ""
            await save()
            return
        main = e.rooms[0]
        current = signup_board.active_room(e) or main
        try:
            await signup_board.refresh(self, e, save)
            if reason in ("일정 확정", "설정 변경", "모집 취소", "종료"):
                ch = await self.thread(e, main)
                if not ch.archived:
                    first = await self.signup(e)
                    await first.edit(
                        content=caption(e)
                        if not terminal
                        else f"**{plain(e.title, 100)} · {reason}**",
                        allowed_mentions=NO_PINGS,
                    )
        except DELIVERY_ERRORS as exc:
            if isinstance(exc, discord.HTTPException) and exc.status == 429:
                raise
            await self.warn(
                f"이벤트 #{e.eid} · 공고 갱신 실패. /운영 공고수정으로 복구하세요."
            )
        # 모집판은 기존 글만 갱신한다. 진행 소식은 해당 장소의 댓글이다.
        if reason not in ("설정 변경", "장소 이동"):
            rooms = [r for r in e.rooms if r.linked and not r.done]
            if not rooms and terminal:
                rooms = [
                    next((r for r in e.rooms if r.thread == e.active_thread), current)
                ]
            for room in rooms:
                try:
                    ch = await self.thread(e, room)
                    if terminal and ch.archived:
                        continue
                    text = f"**{plain(e.title, 85)} · {e.episode}화 {reason}**"
                    if (
                        reason == "재개"
                        and room.after
                        and not room.pending
                        and not room.source
                        and room.deadline > event_store.now()
                    ):
                        text = window_text(e, room, resume=True) + " · 기존 지문 유지"
                    elif not terminal:
                        text += " · " + schedule(e)
                    # 시작 알림은 대표 진행 글 한 곳에서만 신청자에게 전달한다.
                    ids = (
                        sorted(e.participants)
                        if reason == "시작" and room is current
                        else []
                    )
                    for index in range(0, max(1, len(ids)), 50):
                        group = ids[index : index + 50]
                        body = text if not index else f"**{e.episode}화 시작**"
                        if group:
                            body += "\n" + " ".join(f"<@{uid}>" for uid in group)
                        await self.once(
                            e,
                            ch,
                            f"episode-{e.episode}-{e.version}-{reason}-{index}",
                            body,
                            save,
                            allowed_mentions=user_pings(group) if group else NO_PINGS,
                        )
                except DELIVERY_ERRORS as exc:
                    if isinstance(exc, discord.HTTPException) and exc.status == 429:
                        raise
                    await self.warn(
                        f"#{e.eid} · <#{room.thread}>에 {reason} 안내를 보낼 수 없어요. 다른 장소는 계속 진행해요."
                    )
        e.announce = ""
        e.sent = 0
        await save()

    async def refresh_windows(self, e, save):
        for r in e.rooms:
            if (
                not r.linked
                or r.done
                or not r.after
                or r.source
                or r.pending
                or r.failures
                or r.deadline <= event_store.now()
            ):
                continue
            try:
                ch = await self.thread(e, r)
                try:
                    msg = await ch.fetch_message(r.after)
                    if self.mine(msg) and r.after != r.anchor and "접수" in msg.content:
                        updated = window_text(e, r)
                        if msg.content != updated:
                            await msg.edit(content=updated, allowed_mentions=NO_PINGS)
                        continue
                except (discord.NotFound, KeyError):
                    pass
                await self.once(
                    e,
                    ch,
                    f"window-{e.version}",
                    window_text(e, r),
                    save,
                    allowed_mentions=NO_PINGS,
                )
            except DELIVERY_ERRORS as exc:
                if isinstance(exc, discord.HTTPException) and exc.status == 429:
                    raise
                await self.warn(
                    f"#{e.eid} · <#{r.thread}>의 접수 시간 표시는 갱신하지 못했어요."
                )
        e.window_update = False
        await save()

    @staticmethod
    def remember_post(r, sent):
        mid = getattr(sent, "id", None)
        if isinstance(mid, int) and "index" in r.pending:
            r.pending.setdefault("posted", {})[str(r.pending["index"])] = mid

    async def actor(self, e, r, ch, name, body, art=None, *, save=None):
        f = self.forum(r.forum or e.forum)
        if ch.parent_id != f.id:
            raise Notice("주연의 목적지 포럼과 게시글이 일치하지 않아요.")
        saving = False
        try:
            if not f.permissions_for(self.guild.me).manage_webhooks:
                raise Notice("웹훅 권한 없음")
            async with self.hook_locks.setdefault(f.id, asyncio.Lock()):
                hook = self.hooks.get(f.id)
                if not hook:
                    hook = next(
                        (
                            x
                            for x in await f.webhooks()
                            if x.name == HOOK_NAME
                            and x.token
                            and getattr(x.user, "id", None) == self.bot.user.id
                        ),
                        None,
                    )
                    if not hook:
                        hook = await f.create_webhook(
                            name=HOOK_NAME, reason="이벤트 주연 전용"
                        )
                    self.hooks[f.id] = hook
            r.hook = hook.id
            if save:
                saving = True
                r.pending.setdefault(
                    "sending", discord.utils.time_snowflake(discord.utils.utcnow())
                )
                await save()
                saving = False
            opts = {"avatar_url": e.cast[name]["url"]} if e.cast[name]["url"] else {}
            try:
                sent = await hook.send(
                    body,
                    thread=ch,
                    username=name,
                    allowed_mentions=NO_PINGS,
                    wait=True,
                    **opts,
                    **(art or {}),
                )
                self.remember_post(r, sent)
                return not art or sent is None or bool(sent.attachments or sent.embeds)
            except discord.HTTPException as exc:
                if not art or exc.status not in (400, 403):
                    raise
                log.warning(
                    "이벤트 #%s · 사진 전송 HTTP %s · 본문만 게시", e.eid, exc.status
                )
                sent = await hook.send(
                    body,
                    thread=ch,
                    username=name,
                    allowed_mentions=NO_PINGS,
                    wait=True,
                    **opts,
                )
                self.remember_post(r, sent)
                return False
        except (discord.HTTPException, Notice, ValueError) as exc:
            if saving:
                raise
            if isinstance(exc, discord.HTTPException) and (
                exc.status >= 500 or exc.status in (408, 429)
            ):
                raise
            self.hooks.pop(f.id, None)
            if save and "sending" not in r.pending:
                r.pending["sending"] = discord.utils.time_snowflake(
                    discord.utils.utcnow()
                )
                await save()
            if not r.warned_hook:
                await self.warn(
                    f"**이벤트 {e.eid} · <#{f.id}>** 웹훅을 쓸 수 없어 봇 메시지로 주연을 구분해요. 권한 변경은 하지 않아요."
                )
                r.warned_hook = True
            sent = await send_scene(ch, f"### {plain(name, 100)}\n" + body, art or {})
            self.remember_post(r, sent)
            return not art or bool(sent.attachments or sent.embeds)
