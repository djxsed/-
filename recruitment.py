"""모집 채널에만 신청을 받는다. signup은 호환을 위해 기존 장소 앵커 ID로 유지한다."""

from __future__ import annotations

import asyncio
import logging
import re

import discord

from ai import Notice
from service import NO_PINGS, plain

from . import event_store
from .event_ai import clean, clip
from .event_timing import PREPARE_SECONDS

CHECK = "✅"
OPEN = ("scheduled", "live", "posting")
STATE = {
    "scheduled": "모집 중",
    "live": "진행 중",
    "waiting": "회차 종료",
    "missed": "일정 재조정",
    "closed": "종료",
    "rejected": "취소",
    "finishing": "마감 중",
}
log = logging.getLogger("academy")


def public_place(value):
    return (
        re.sub(
            r"\s*(?:채널\s*(?:안|내)?에?서?\s*)?(?:새\s*)?(?:포스트|게시글|글)\s*(?:생성|작성|만들기).*?$",
            "",
            value,
        ).strip(" ·-")
        or "진행 장소"
    )


def heading(e, place):
    place = public_place(e.place_label if e.place_label and place == e.place else place)
    return clip(
        f"【{e.kind}】 {clean(e.title, 65)}"
        + (f" · {clean(place, 25)}" if place != e.title else ""),
        96,
    )


def active_room(e):
    rooms = [r for r in e.rooms if r.linked and r.anchor and not r.done]
    return next(
        (r for r in rooms if r.thread == e.active_thread),
        rooms[0] if rooms else (e.rooms[0] if e.rooms else None),
    )


def board(e):
    title = plain(clean(e.title), 105)
    room = active_room(e)
    place = public_place(e.place_label or e.place)
    if room and room is not e.rooms[0]:
        place = room.place
    elif e.auto_scene and not room:
        place = "시작 시 진행 장소와 링크 공개"
    label = STATE.get(e.state, "모집 중")
    limit = f"{len(e.participants)}명" + (
        f" / {e.capacity}명" if e.capacity else " · 인원 제한 없음"
    )
    if e.capacity and len(e.participants) >= e.capacity and e.state in OPEN:
        label = "정원 마감"
    when = f"<t:{e.start}:F> – <t:{e.end}:f>" if e.start else f"승인 후 {e.duration}분"
    if e.state == "waiting":
        when = "다음 일정 협의 중"
    if e.state in ("closed", "rejected"):
        when = "일정 종료"
    body = (
        f"## {title}\n**{e.kind} 이벤트 · {e.episode}화**　{label}\n"
        f"{clean(e.brief, 480 if e.kind == '미니' else 780)}\n\n"
        f"**일정**　{when}\n**장소**　{plain(place, 60)}\n"
        f"**참가**　{limit}\n**조건**　{clean(e.conditions, 125) or '별도 조건 없음'}\n"
        f"**진행**　{clean(e.method, 140) or ('짧은 자유 역극' if e.kind == '미니' else '회차별 스토리 역극')} · 포스트 댓글로 참여\n"
        f"**보상**　{clean(e.reward, 140) or '별도 안내 없음'}"
    )
    if e.state in OPEN:
        body += "\n\n이 글의 ✅ 또는 참가 버튼으로 신청해 주세요. 시작 알림을 받을 수 있어요."
    return clip(body, 1820)


def view(e, guild):
    v = discord.ui.View(timeout=None)
    for op, label, style in (
        ("join", "참가 신청", discord.ButtonStyle.success),
        ("cancel", "신청 취소", discord.ButtonStyle.secondary),
        ("list", "참가자", discord.ButtonStyle.secondary),
        ("info", "소개 전문", discord.ButtonStyle.secondary),
    ):
        if op == "info" and len(e.brief.encode("utf-16-le")) <= (
            960 if e.kind == "미니" else 1560
        ):
            continue
        b = discord.ui.Button(
            label=label,
            custom_id=f"academy-join:{e.eid}:{op}",
            style=style,
            disabled=(op in ("join", "cancel") and e.state not in OPEN)
            or (
                op == "join" and bool(e.capacity and len(e.participants) >= e.capacity)
            ),
        )
        v.add_item(Signup(b, e.eid, op))
    if (room := active_room(e)) and room.anchor:
        v.add_item(
            discord.ui.Button(
                label="진행 장소 열기",
                url=f"https://discord.com/channels/{guild}/{room.thread}/{room.anchor}",
            )
        )
    return v


async def voters(post):
    for rx in post.reactions:
        if str(rx.emoji) == CHECK:
            return [u.id async for u in rx.users(limit=None) if not u.bot]
    return []


def reconcile(e, ids):
    # 버튼 취소 뒤 남은 체크는 새로 누른 체크로 취급하지 않는다.
    before = set(e.checked)
    current = set(ids)
    e.participants = [u for u in e.participants if u not in before - current]
    for uid in ids:
        if (
            uid not in before
            and uid not in e.participants
            and (not e.capacity or len(e.participants) < e.capacity)
        ):
            e.participants.append(uid)
    e.checked = sorted(current)


async def get_post(api, e):
    news = api.guild.get_channel(e.news)
    if not isinstance(news, discord.TextChannel) or not e.recruitment:
        raise Notice("모집 채널이나 원본 공고를 찾을 수 없어요.")
    post = await news.fetch_message(e.recruitment)
    if not api.mine(post) or post.id != e.recruitment:
        raise Notice("봇이 작성한 기존 공고만 수정할 수 있어요.")
    return post


def matches(post, content, buttons):
    if post.content != content:
        return False
    current = [b for row in post.components for b in row.children]
    fields = ("custom_id", "url", "style", "label", "disabled")
    return len(current) == len(buttons.children) and all(
        all(getattr(old, key, None) == getattr(new, key, None) for key in fields)
        for old, new in zip(current, buttons.children)
    )


async def update_board(post, e, guild, *, force=False):
    """내용과 버튼이 같은 공고는 다시 쓰지 않는다."""
    content, buttons = board(e), view(e, guild)
    if force or not matches(post, content, buttons):
        await post.edit(content=content, view=buttons, allowed_mentions=NO_PINGS)


async def restore_board(engine, snapshot):
    """재접속 중 투표를 읽는 동안 이벤트 시작과 턴 진행을 막지 않는다."""
    # 시작·이동 안내 시점에 어차피 refresh에서 투표와 공고를 함께 갱신한다.
    if snapshot.announce or (
        snapshot.state == "scheduled"
        and snapshot.start <= event_store.now() + PREPARE_SECONDS
    ):
        return
    api = engine.api
    post = await get_post(api, snapshot)
    ids = await voters(post)
    if sorted(ids) == snapshot.checked and matches(
        post, board(snapshot), view(snapshot, api.cfg.guild)
    ):
        return
    async with engine.db.claim(snapshot.eid) as (event, save):
        # 조회 중 직접 신청·취소했거나 다른 회차로 바뀐 경우 최신 기록을 덮지 않는다.
        if (
            event.state not in OPEN
            or not event.migrated
            or event.announce
            or any(
                getattr(event, field) != getattr(snapshot, field)
                for field in (
                    "version",
                    "news",
                    "recruitment",
                    "checked",
                    "participants",
                )
            )
        ):
            return
        if sorted(ids) != event.checked:
            reconcile(event, ids)
            await save()
        await update_board(post, event, api.cfg.guild)


async def refresh(api, e, save, *, repair=False):
    post = await get_post(api, e)
    old = None
    if e.rooms and (not e.migrated or repair):
        old = await api.signup(e)
        if not e.migrated:
            e.participants = list(dict.fromkeys(e.participants + await voters(old)))
            e.migrated = True
            await save()
    if e.state in OPEN:
        reconcile(e, await voters(post))
    await save()
    if old:
        # 옛 체크 가입자를 먼저 내구성 있게 저장한다. 재사용 장소의 원글·제목은 보존.
        from .event_discord import caption

        r = e.rooms[0]
        thread = await api.thread(e, r)
        if not thread.archived and not thread.locked:
            await old.edit(content=caption(e), allowed_mentions=NO_PINGS)
            if (
                not r.reused
                and thread.owner_id == api.bot.user.id
                and r.thread == old.id
            ):
                if thread.name != heading(e, r.place):
                    try:
                        await thread.edit(name=heading(e, r.place))
                    except discord.HTTPException:
                        await api.warn(
                            "포스트 제목 수정 권한을 확인해 주세요. 모집 글은 계속 갱신해요."
                        )
            if any(str(x.emoji) == CHECK for x in old.reactions):
                try:
                    if thread.permissions_for(api.guild.me).manage_messages:
                        await old.clear_reaction(CHECK)
                    else:
                        await old.remove_reaction(CHECK, api.bot.user)
                except discord.HTTPException:
                    await api.warn(
                        "이전 체크를 지울 권한이 없어요. 기존 신청자는 보존했어요."
                    )
        elif repair:
            await api.warn(
                "보관 또는 잠금 상태라 진행 포스트는 유지했어요. 잠금 해제 후 공고수정을 다시 실행하세요."
            )
    await update_board(post, e, api.cfg.guild, force=repair)
    if e.state in OPEN and (repair or old):
        await post.add_reaction(CHECK)
    if repair:
        await tidy_receipts(api, e)


async def tidy_receipts(api, e):
    """옛 버전이 남긴 영수증의 글 ID·작성자·끝 표식이 모두 맞을 때에만 정리한다."""
    locations = {r.thread for r in e.rooms}
    for token, receipt in e.receipts.items():
        marker = receipt.get("marker", "")
        cid, _, kind = token.partition(":")
        if (
            not cid.isdigit()
            or int(cid) not in locations | {e.news}
            or not receipt.get("id")
            or receipt["id"] in (e.recruitment, e.signup)
            or not re.fullmatch(rf"-# EV{e.eid} · [0-9a-f]+", marker)
        ):
            continue
        try:
            ch = api.bot.get_channel(int(cid)) or await api.bot.fetch_channel(int(cid))
            if ch.guild.id != api.cfg.guild or getattr(ch, "archived", False):
                continue
            msg = await ch.fetch_message(receipt["id"])
            if not api.mine(msg) or not msg.content.endswith(marker):
                continue
            text = msg.content.removesuffix(marker).strip()
            if kind.startswith("intro-"):
                # 긴 소개가 별도 메시지로 남아 있으면 수정 전 내용이 노출되지 않게 한다.
                text = "최신 소개는 모집 글에서 확인해 주세요."
            if kind.startswith(("news-", "announce-")):
                text = re.sub(r"^## #\d+ ", "**", text, count=1)
                if text.startswith("**"):
                    text = text.replace("\n", "**\n", 1)
                text = text.replace("이벤트 안내", "진행 장소 열기")
            if text:
                await msg.edit(content=text, allowed_mentions=NO_PINGS)
        except discord.HTTPException:
            await api.warn(f"#{e.eid} · 지난 알림 일부는 수정 권한 또는 원본이 없어요.")


class Signup(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"academy-join:(?P<eid>\d+):(?P<op>join|cancel|list|info)",
):
    def __init__(self, item, eid, op):
        super().__init__(item)
        self.eid, self.op = eid, op

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(item, int(match["eid"]), match["op"])

    async def callback(self, i):
        from .event_ai import pages

        await i.response.defer(thinking=True, ephemeral=True)
        en = i.client.events
        try:
            if i.guild_id != en.api.cfg.guild or not en.db or i.user.bot:
                raise Notice("이 서버의 모집 글에서만 신청할 수 있어요.")
            async with en.db.claim(self.eid) as (e, save):
                if (e.news, e.recruitment) != (
                    i.channel_id,
                    i.message.id,
                ) or not en.api.mine(i.message):
                    raise Notice("원본 공고에서만 사용할 수 있어요.")
                if self.op in ("list", "info"):
                    body = (
                        clean(e.brief)
                        if self.op == "info"
                        else f"**참가자 {len(e.participants)}명**\n"
                        + " · ".join(f"<@{u}>" for u in e.participants)
                    )
                    from operations.ui import paginate

                    return await paginate(i, list(pages(body)) or ["소개가 없어요."])
                if e.state not in OPEN:
                    raise Notice("모집이 끝났어요.")
                uid = i.user.id
                post = await get_post(en.api, e)
                reconcile(e, await voters(post))
                if self.op == "join":
                    if uid not in e.participants:
                        if e.capacity and len(e.participants) >= e.capacity:
                            raise Notice("정원이 찼어요.")
                        e.participants.append(uid)
                    body = "참가 신청을 확인했어요."
                else:
                    if uid in e.participants:
                        e.participants.remove(uid)
                    body = "신청을 취소했어요. 남아 있는 체크는 다시 누르기 전까지 반영되지 않아요."
                await save()
                await update_board(post, e, i.guild_id)
        except Notice as exc:
            body = str(exc)
        except Exception as exc:
            log.warning("참가 처리 %s", type(exc).__name__)
            body = "신청 결과를 참가자 목록에서 확인한 뒤 다시 시도해 주세요."
        await i.edit_original_response(content=body, allowed_mentions=NO_PINGS)


async def reaction(en, p):
    if (
        not en.db
        or p.guild_id != en.api.cfg.guild
        or str(p.emoji) != CHECK
        or getattr(p, "user_id", None) == en.bot.user.id
    ):
        return
    if getattr(getattr(p, "member", None), "bot", False):
        return
    if (p.channel_id, p.message_id) not in en.recruit_ids:
        return
    k = ("join", p.message_id)
    en.dirty.add(k)
    if k in en.jobs and not en.jobs[k].done():
        return

    async def sync():
        for n in range(15):
            await asyncio.sleep(min(0.8 + n * 0.5, 5))
            # 대기 중 모인 반응까지 바로 다음 조회에 포함된다.
            en.dirty.discard(k)
            if (p.channel_id, p.message_id) not in en.recruit_ids:
                return
            try:
                async with en.db.claim(en.recruit_ids[p.channel_id, p.message_id]) as (
                    e,
                    save,
                ):
                    if (e.news, e.recruitment) != (
                        p.channel_id,
                        p.message_id,
                    ) or e.state not in OPEN:
                        return
                    await refresh(en.api, e, save)
                if k not in en.dirty:
                    return
            except Notice:
                continue
            except Exception as exc:
                log.warning("신청 동기화 실패 %s", type(exc).__name__)
                break
        await en.api.warn(
            "모집 글 갱신 지연 · /운영 공고수정에서 신청 명단을 다시 동기화할 수 있어요."
        )

    en.jobs[k] = asyncio.create_task(sync())
