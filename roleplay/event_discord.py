"""포럼 입출력. 신청은 알림을 보낼 때 ✅ 명단을 조회하고, 지문은 각 마감 구간에 한해 조회한다."""

from __future__ import annotations

import asyncio
import logging
import os
import random
import re
import secrets
import unicodedata
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import aiohttp
import discord

from ai import Notice, digest
from service import NO_PINGS, plain

from .event_ai import PHOTOS, clean, clip
from .event_routes import Routing, check_access, key
from .event_store import Room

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
    return (
        f"# {plain(e.title, 75)}\n**{e.kind} · {e.episode}화**  {schedule(e)}\n"
        f"{clean(e.brief, 350)}\n\n"
        "이 안내의 ✅를 누르면 시작과 다음 일정 알림을 받아요. 반응을 빼면 알림이 꺼져요.\n"
        "신청 없이도 중간 참여할 수 있어요. **접수 시작 공지 다음부터 마감까지** 댓글로 지문을 남겨 주세요.\n"
        "-# 일반 댓글·Tupperbox 지문은 OpenRouter 또는 OpenAI로 전송되고 요약이 저장돼요. "
        "제외할 글은 // 또는 (( 로 시작해 주세요."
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
            x.description for x in getattr(m, "embeds", ()) if x.description
        ).strip()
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
    return {"화자": who, "지문": body}


async def collect(thread, e, r, cutoff, bot_id):
    if not r.after:
        return []
    # 초 단위 마감의 정확한 밀리초까지 포함. 3초 유예는 Tupperbox가 원문을 지우도록 기다릴 뿐이다.
    end = (
        discord.utils.time_snowflake(datetime.fromtimestamp(cutoff, UTC), high=True) + 1
    )
    if r.after >= end:
        return []
    rows = []
    async for m in thread.history(
        after=discord.Object(id=r.after),
        before=discord.Object(id=end),
        oldest_first=True,
        limit=None,
    ):
        if not r.after < m.id < end:
            continue
        if getattr(m, "edited_at", None) and m.edited_at.timestamp() > cutoff:
            continue
        if item := input_line(m, e, bot_id):
            rows.append(item)
    return rows


def photo_embed(photo):
    return discord.Embed(
        title=f"{photo['tag']}  ·  {photo['id']}",
        description=f"[Photo by {plain(photo['artist'], 65)} on Pexels]({photo['page']})",
        colour=0x2D696D,
    ).set_image(url=photo["url"])


async def search_photos(session, tag):
    key = os.getenv("PEXELS_API_KEY", "").strip()
    if not key:
        raise Notice(
            "사진 검색에만 PEXELS_API_KEY가 필요해요. 사진 없이도 이벤트가 진행돼요."
        )
    try:
        async with session.get(
            "https://api.pexels.com/v1/search",
            headers={"Authorization": key},
            params={"query": PHOTOS[tag], "per_page": 24, "locale": "en-US"},
            timeout=aiohttp.ClientTimeout(total=10),
            allow_redirects=False,
        ) as res:
            if res.status != 200:
                raise Notice("Pexels API 키와 검색 한도를 확인해 주세요.")
            data = await res.json(content_type=None)
        found = []
        for p in data.get("photos", []):
            desc = p.get("alt", "").strip()
            if not desc or re.search(
                r"\b(person|people|man|woman|men|women|girl|boy|kids?|children|child|face|model|portrait|crowd|human|character|cosplay|anime|cartoon|statue|painting|illustration|drawing|figure|silhouette|student|students|doll|warrior)\b",
                desc,
                re.IGNORECASE,
            ):
                continue
            url = urlsplit(p["src"]["original"])
            if (
                url.scheme != "https"
                or url.netloc != "images.pexels.com"
                or not re.fullmatch(r"/photos/\d+/[\w.-]+", url.path)
                or not re.fullmatch(
                    r"https://www\.pexels\.com/photo/[\w-]+/?", p["url"]
                )
            ):
                continue
            found.append(
                {
                    "tag": tag,
                    "id": int(p["id"]),
                    "artist": p["photographer"],
                    "page": p["url"],
                    "url": url._replace(
                        query="auto=compress&cs=tinysrgb&fit=crop&w=768&h=768"
                    ).geturl(),
                }
            )
        random.shuffle(found)
        return found[:4]
    except (
        aiohttp.ClientError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ):
        raise Notice("사진 제공처에서 후보를 가져오지 못했어요.") from None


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
            return {"embed": photo_embed(random.choice(choices))}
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
                if self.mine(m) and m.content.endswith(rec["marker"]):
                    rec["id"] = m.id
                    await save()
                    return m.id
        else:
            rec = {
                "marker": f"-# EV{e.eid} · {secrets.token_hex(5)}",
                "after": discord.utils.time_snowflake(
                    discord.utils.utcnow() - timedelta(seconds=10)
                ),
            }
            e.receipts[token] = rec
            await save()
        msg = await ch.send(content + "\n" + rec["marker"], **opts)
        rec["id"] = msg.id
        await save()
        return msg.id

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
        primary = parent is None
        k = key(place)
        if not k:
            raise Notice("장소 이름에 문자나 숫자를 포함해 주세요.")
        room = next((r for r in e.rooms if key(r.place) == k), None)
        if room and room.anchor:
            return room
        ticket = e.openings.get(k)
        if room:
            f = self.forum(room.forum, main=primary)
            existing = await self.thread(e, room)
        elif ticket:
            f = self.forum(ticket["forum"], main=primary)
            existing = None
        else:
            f, mode, pinned = self.route(e, place, parent=parent, hint=hint)
            existing = await self.find(e, f, place, mode, pinned)
        opts = {"allowed_mentions": NO_PINGS}
        ping = False
        if primary:
            _, _, role = self.targets(e)
            text = caption(e)
            if e.kind == MINI and can_ping(f, self.guild, role):
                text = role.mention + "\n" + text
                opts["allowed_mentions"] = role_pings(role)
                ping = True
        else:
            text = (
                f"# {plain(place, 64)}\n**{plain(e.title, 70)} · {e.episode}화**\n{clean(intro, 420)}\n"
                f"[출발 장소]({link(self.cfg.guild, parent.thread, parent.anchor)}) · [알림 신청]({link(self.cfg.guild, e.rooms[0].thread, e.signup)})\n"
                "-# 신청 없이 참여 가능 · 접수 공지 다음 댓글부터 AI 전송 및 요약 저장 · 잡담은 //"
            )
        if existing:
            if not room:
                room = Room(
                    existing.id,
                    place,
                    list(leads),
                    forum=f.id,
                    reused=True,
                    linked=primary,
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
                        t.name.startswith(ticket["prefix"])
                        and t.owner_id == self.bot.user.id
                    ),
                )
                if len(matches) != 1:
                    raise Notice(
                        f"생성 결과가 불확실해요. <#{f.id}>에서 {ticket['prefix']} 글을 확인한 뒤 /이벤트 재시도 또는 /이벤트 장소지정을 사용하세요."
                    )
                thread = matches[0]
                first = await thread.fetch_message(thread.id)
                if not self.mine(first) or ticket["prefix"] not in first.content:
                    raise Notice("복구 대상의 봇 작성자와 생성 표식이 일치하지 않아요.")
                ping = ticket["ping"]
            else:
                check_access(self.guild, f, main=primary, new=True)
                if f.flags.require_tag:
                    tag = next((t for t in f.available_tags if not t.moderated), None)
                    if not tag:
                        raise Notice(
                            f"<#{f.id}>에서 사용할 수 있는 일반 태그가 없어요."
                        )
                    opts["applied_tags"] = [tag]
                prefix = f"〔이벤트 {e.eid}·{secrets.token_hex(4)}〕"
                e.openings[k] = {"prefix": prefix, "forum": f.id, "ping": ping}
                await save()
                try:
                    post = await f.create_thread(
                        name=clip(f"{prefix} {place} · {e.title}", 98),
                        content=text + f"\n-# {prefix}",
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
                linked=primary,
            )
            await self.reserve(e, room, save)
        e.openings.pop(k, None)
        if primary:
            e.signup = room.anchor
            e.role_alerted = ping
        else:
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
        post = await self.signup(e)
        ids = set()
        for rx in post.reactions:
            if str(rx.emoji) == CHECK:
                async for user in rx.users(limit=None):
                    if not user.bot:
                        ids.add(user.id)
        return sorted(ids)

    async def publish(self, e, save):
        _, news, role = self.targets(e)
        if not e.rooms or not e.rooms[0].anchor:
            await self.create(e, e.place, e.cast, e.picture, save)
        if not e.signup:
            # 이벤트 전용 글이 DB에 들어간 직후 중단된 경우.
            e.signup = e.rooms[0].anchor
            ticket = e.openings.pop(key(e.place), {})
            e.role_alerted = ticket.get("ping", False)
            await save()
        post = await self.signup(e)
        await post.add_reaction(CHECK)
        if not e.recruitment:
            text = (
                f"# {plain(e.title, 75)}\n**{e.kind} 모집** · {schedule(e)}\n{clean(e.brief, 350)}\n"
                f"[장소 열기 · 이 안내 댓글에 ✅로 알림 신청]({post.jump_url})\n"
                "-# 미신청자도 중간 참여 가능 · 지문은 외부 AI에 전송되며 요약 저장"
            )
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
                e, news, "recruit", text, save, allowed_mentions=pings
            )
            await save()
        e.change("scheduled")
        await save()

    async def announce(self, e, save):
        reason = e.announce
        terminal = reason in ("종료", "모집 취소")
        if not e.rooms:
            e.announce = ""
            await save()
            return
        main = e.rooms[0]
        news = self.guild.get_channel(e.news)
        target = link(self.cfg.guild, main.thread, e.signup)
        text = (
            f"## {plain(e.title, 70)} · {e.episode}화 {reason}\n[이벤트 안내]({target})"
        )
        if not terminal:
            text += f"\n{schedule(e)}"
        if reason in ("일정 확정", "설정 변경", "일정 변경", "종료", "모집 취소"):
            try:
                ch = await self.thread(e, main)
                if e.signup and not ch.archived:
                    first = await self.signup(e)
                    body = (
                        caption(e)
                        if not terminal
                        else f"# {reason} · {plain(e.title, 75)}\n{clean(e.brief, 350)}"
                    )
                    await first.edit(content=body, allowed_mentions=NO_PINGS)
                if e.recruitment and isinstance(news, discord.TextChannel):
                    msg = await news.fetch_message(e.recruitment)
                    if self.mine(msg):
                        await msg.edit(
                            content=text
                            + "\n"
                            + clean(e.brief, 350)
                            + ("" if terminal else "\n-# 링크한 안내에 ✅로 알림 신청"),
                            allowed_mentions=NO_PINGS,
                        )
            except DELIVERY_ERRORS:
                await self.warn(
                    f"이벤트 #{e.eid} · 기존 안내를 갱신하지 못했어요. 원래 장소 글은 그대로 유지돼요."
                )
        if reason in ("시작", "일정 확정", "일정 변경", "모집 취소") and e.signup:
            try:
                if not isinstance(news, discord.TextChannel):
                    raise Notice("공지 채널을 확인해 주세요.")
                ids = await self.roster(e)
                chunks = [ids[i : i + 50] for i in range(0, len(ids), 50)] or [[]]
                for index, group in enumerate(chunks):
                    if index < e.sent:
                        continue
                    await self.once(
                        e,
                        news,
                        f"news-{e.version}-{index}",
                        text + "\n" + " ".join(f"<@{u}>" for u in group),
                        save,
                        allowed_mentions=user_pings(group),
                    )
                    e.sent = index + 1
                    await save()
            except (discord.Forbidden, discord.NotFound, Notice):
                # 신청 댓글 또는 공지 채널의 권한이 사라져도 다른 장소와 회차의 진행은 계속한다.
                await self.warn(
                    f"이벤트 #{e.eid} · {reason} 신청자 공지를 전달하지 못했어요. 공지 채널과 신청 댓글의 권한을 확인해 주세요."
                )
        for room in e.rooms:
            if (
                not room.linked
                or not room.anchor
                or (room.thread != main.thread and reason == "설정 변경")
            ):
                continue
            try:
                ch = await self.thread(e, room)
                # 이미 보관된 장소를 종료 안내만 보내기 위해 다시 열지 않는다.
                if terminal and ch.archived:
                    continue
                await self.once(
                    e,
                    ch,
                    f"announce-{e.version}",
                    text,
                    save,
                    allowed_mentions=NO_PINGS,
                )
            except DELIVERY_ERRORS:
                await self.warn(
                    f"이벤트 #{e.eid} · <#{room.thread}>에 {reason} 안내를 보내지 못했어요."
                )
        e.announce = ""
        e.sent = 0
        await save()

    async def actor(self, e, r, ch, name, body):
        f = self.forum(r.forum or e.forum)
        if ch.parent_id != f.id:
            raise Notice("주연의 목적지 포럼과 게시글이 일치하지 않아요.")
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
            opts = {"avatar_url": e.cast[name]["url"]} if e.cast[name]["url"] else {}
            await hook.send(
                body,
                thread=ch,
                username=name,
                allowed_mentions=NO_PINGS,
                wait=True,
                **opts,
            )
        except (discord.HTTPException, Notice, ValueError):
            self.hooks.pop(f.id, None)
            if not r.warned_hook:
                await self.warn(
                    f"**이벤트 {e.eid} · <#{f.id}>** 웹훅을 쓸 수 없어 봇 메시지로 주연을 구분해요. 권한 변경은 하지 않아요."
                )
                r.warned_hook = True
            await ch.send(f"### {plain(name, 48)}\n" + body, allowed_mentions=NO_PINGS)
