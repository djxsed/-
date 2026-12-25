"""포럼 입출력. 신청은 알림을 보낼 때 ✅ 명단을 조회하고, 지문은 각 마감 구간에 한해 조회한다."""

from __future__ import annotations

import logging
import os
import random
import re
import unicodedata
from datetime import UTC, datetime
from urllib.parse import urlsplit

import aiohttp
import discord

from ai import Notice, digest
from service import NO_PINGS, plain

from .event_ai import PHOTOS, clean, clip
from .event_store import Room

log = logging.getLogger("academy")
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


def location_forum(guild, forum_id, category_id):
    ch = guild.get_channel(forum_id)
    if not isinstance(ch, discord.ForumChannel) or ch.category_id != category_id:
        raise Notice(
            "설정된 카테고리의 포럼을 확인해 주세요. 이동된 포럼에는 글을 올리지 않아요."
        )
    return ch


def check_posting(guild, forum, news, role, mini=False):
    if not role or role.is_default() or not isinstance(news, discord.TextChannel):
        raise Notice(
            "일반 공지 채널과 알림 역할을 다시 확인해 주세요. @everyone은 선택할 수 없어요."
        )
    f = forum.permissions_for(guild.me)
    n = news.permissions_for(guild.me)
    if not (
        f.view_channel
        and f.send_messages
        and f.send_messages_in_threads
        and f.read_message_history
        and f.add_reactions
        and n.view_channel
        and n.send_messages
        and n.read_message_history
    ):
        raise Notice(
            "포럼의 보기·메시지 전송·스레드 전송·기록 보기·반응 추가와 공지 채널 전송·기록 보기 권한을 확인해 주세요."
        )
    if not role.mentionable and not (f if mini else n).mention_everyone:
        raise Notice(
            "알림 역할의 멘션을 허용하거나 해당 채널에서 봇에 역할 멘션 권한을 주세요."
        )
    return f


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
        "첫 글의 ✅를 누르면 시작과 다음 일정 알림을 받아요. 반응을 빼면 알림이 꺼져요.\n"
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


class Forum:
    def __init__(self, bot):
        self.bot = bot
        self.cfg = bot.service.cfg
        self.hooks = {}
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
        except (Notice, discord.HTTPException, OSError):
            log.warning("이벤트 관리실 안내 실패 · STAFF_CHANNEL_ID 및 권한 확인")

    def targets(self, e):
        f = location_forum(self.guild, e.forum, e.category)
        n = self.guild.get_channel(e.news)
        role = self.guild.get_role(e.notify)
        check_posting(self.guild, f, n, role, e.kind == MINI)
        return f, n, role

    async def thread(self, e, r):
        location_forum(self.guild, e.forum, e.category)
        ch = self.bot.get_channel(r.thread) or await self.bot.fetch_channel(r.thread)
        if ch.guild.id != self.cfg.guild or ch.parent_id != e.forum or ch.locked:
            raise Notice(
                "장소가 다른 포럼에 있거나 잠겼어요. 포럼과 스레드 잠금을 확인해 주세요."
            )
        if ch.archived:
            ch = await ch.edit(archived=False)
        return ch

    def art(self, channel, tag):
        choices = [x for x in self.photos.values() if x["tag"] == tag]
        if choices and channel.permissions_for(self.guild.me).embed_links:
            return {"embed": photo_embed(random.choice(choices))}
        return {}

    async def create(self, e, place, leads, picture, intro="", parent=None):
        forum = location_forum(self.guild, e.forum, e.category)
        opts = {"allowed_mentions": NO_PINGS}
        if parent is None:
            _, _, role = self.targets(e)
            text = caption(e)
            if e.kind == MINI:
                text = f"{role.mention}\n" + text
                opts["allowed_mentions"] = role_pings(role)
        else:
            text = (
                f"# {plain(place, 64)}\n**{plain(e.title, 70)} · {e.episode}화**\n{clean(intro, 420)}\n"
                f"[출발 장소]({link(self.cfg.guild, parent.thread)}) · [알림 신청]({link(self.cfg.guild, e.rooms[0].thread, e.signup)})\n"
                "-# 신청 없이 참여 가능 · 접수 공지 다음 댓글부터 AI 전송 및 요약 저장 · 잡담은 //"
            )
        # 태그 필수 포럼에서는 운영 전용이 아닌 첫 태그를 사용한다.
        if forum.flags.require_tag:
            tag = next((t for t in forum.available_tags if not t.moderated), None)
            if not tag:
                raise Notice(
                    "해당 포럼은 태그가 필수예요. 일반 태그를 하나 이상 만들어 주세요."
                )
            opts["applied_tags"] = [tag]
        post = await forum.create_thread(
            name=clip(f"〔{e.kind} {e.eid}〕 {e.title} · {place}", 98),
            content=text,
            **opts,
            **self.art(forum, picture),
        )
        self.bot.rp.event_threads.add(post.thread.id)
        room = Room(post.thread.id, place, list(leads))
        e.rooms.append(room)
        if parent is None:
            e.signup = post.message.id
        else:
            room.note = clean(intro, 420)
        return room

    async def signup(self, e):
        return await (await self.thread(e, e.rooms[0])).fetch_message(e.signup)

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
        if not e.rooms:
            await self.create(e, e.place, e.cast, e.picture)
            await save()
        post = await self.signup(e)
        await post.add_reaction(CHECK)
        if not e.recruitment:
            text = (
                f"# {plain(e.title, 75)}\n**{e.kind} 모집** · {schedule(e)}\n{clean(e.brief, 350)}\n"
                f"[포스트 열기 · 첫 글의 ✅로 알림 신청]({post.jump_url})\n"
                "-# 미신청자도 중간 참여 가능 · 지문은 외부 AI에 전송되며 요약 저장"
            )
            if e.kind == STANDARD:
                msg = await news.send(
                    f"{role.mention}\n" + text, allowed_mentions=role_pings(role)
                )
            else:
                msg = await news.send(text, allowed_mentions=NO_PINGS)
            e.recruitment = msg.id
            await save()
        e.change("scheduled")
        await save()

    async def announce(self, e, save):
        reason = e.announce
        main = await self.thread(e, e.rooms[0])
        news = self.guild.get_channel(e.news)
        if not isinstance(news, discord.TextChannel):
            raise Notice("공지 채널을 확인해 주세요.")
        target = link(self.cfg.guild, main.id, e.signup)
        text = f"## {plain(e.title, 70)} · {e.episode}화 {reason}\n[이벤트 포스트]({target})"
        if reason not in ("종료", "모집 취소"):
            text += f"\n{schedule(e)}"
        if reason in ("일정 확정", "설정 변경", "일정 변경", "종료", "모집 취소"):
            first = await self.signup(e)
            body = (
                caption(e)
                if reason not in ("종료", "모집 취소")
                else f"# {reason} · {plain(e.title, 75)}\n{clean(e.brief, 350)}"
            )
            await first.edit(content=body, allowed_mentions=NO_PINGS)
            if e.recruitment:
                try:
                    msg = await news.fetch_message(e.recruitment)
                    await msg.edit(
                        content=text
                        + "\n"
                        + clean(e.brief, 350)
                        + (
                            ""
                            if reason in ("종료", "모집 취소")
                            else "\n-# 포스트 첫 글에 ✅로 알림 신청"
                        ),
                        allowed_mentions=NO_PINGS,
                    )
                except discord.NotFound:
                    pass
        if reason in ("시작", "일정 확정", "일정 변경", "모집 취소"):
            ids = await self.roster(e)
            # 첫 모집 외에는 역할을 사용하지 않는다. 신청자는 원문에서 반응을 빼면 제외된다.
            chunks = [ids[i : i + 50] for i in range(0, len(ids), 50)] or [[]]
            for index, group in enumerate(chunks):
                if index < e.sent:
                    continue
                await news.send(
                    text + "\n" + " ".join(f"<@{u}>" for u in group),
                    allowed_mentions=user_pings(group),
                )
                e.sent = index + 1
                await save()
        for room in e.rooms:
            if room.thread != main.id and reason == "설정 변경":
                continue
            try:
                ch = main if room.thread == main.id else await self.thread(e, room)
                await ch.send(text, allowed_mentions=NO_PINGS)
            except (discord.NotFound, Notice):
                if room.thread == main.id:
                    raise
        e.announce = ""
        e.sent = 0
        await save()

    async def actor(self, e, ch, name, body):
        f = location_forum(self.guild, e.forum, e.category)
        try:
            if not f.permissions_for(self.guild.me).manage_webhooks:
                raise Notice("웹훅 권한 없음")
            hook = self.hooks.get(e.forum)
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
                self.hooks[e.forum] = hook
            e.hook = hook.id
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
            self.hooks.pop(e.forum, None)
            if not e.warned_hook:
                await self.warn(
                    f"**이벤트 {e.eid}** · 웹훅 전송 실패로 주연을 봇 메시지로 구분해요. 웹훅 관리 권한, 이름·프로필 URL을 확인해 주세요."
                )
                e.warned_hook = True
            await ch.send(f"### {plain(name, 48)}\n" + body, allowed_mentions=NO_PINGS)
