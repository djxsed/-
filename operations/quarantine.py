"""봇이 직접 이동하고 기록한 채널만 삭제한다. 기존 카테고리 내용은 대상이 아니다."""

from __future__ import annotations

import asyncio
import json

import discord
from ai import Notice
from .access import MANAGEMENT_CATEGORY

BIN = 1480156101122199754
TYPES = (
    discord.TextChannel,
    discord.ForumChannel,
    discord.VoiceChannel,
    discord.StageChannel,
)


def private_category(cat):
    if not isinstance(cat, discord.CategoryChannel) or cat.id != BIN:
        return False
    if cat.overwrites_for(cat.guild.default_role).view_channel is not False:
        return False
    for actor, perms in cat.overwrites.items():
        if perms.view_channel is not True:
            continue
        if actor.id == cat.guild.me.id:
            continue
        if isinstance(actor, discord.Role) and actor.permissions.administrator:
            continue
        if isinstance(actor, discord.Member) and actor.guild_permissions.administrator:
            continue
        return False
    return True


def encode(ch):
    return sorted(
        (
            who.id,
            isinstance(who, discord.Role) or getattr(who, "type", None) == discord.Role,
            ov.pair()[0].value,
            ov.pair()[1].value,
        )
        for who, ov in ch.overwrites.items()
    )


class Quarantine:
    def __init__(self, o):
        self.o = o
        self.lock = asyncio.Lock()

    def check(self, ch, ticket=False):
        o = self.o
        if (
            not isinstance(ch, TYPES)
            or ch.guild.id != o.gid
            or ch.category_id in (MANAGEMENT_CATEGORY, BIN)
        ):
            raise Notice("현재 서버에서 삭제 대기할 일반 채널을 지정하세요.")
        if ch.id in {
            o.staff,
            o.bot.service.cfg.forum,
            o.bot.service.cfg.qa,
            1358058080926957618,
            1359473034418847744,
            *[o.cfg.get(k) for k in ("logs", "announce", "campaign", "panel_channel")],
        } or str(ch.id) in o.cfg.get("sources", {}):
            raise Notice(
                "운영에 연결된 채널이에요. 먼저 자료나 채널 설정을 변경해 주세요."
            )
        if not ticket and (
            o.tickets.valid(ch) or ch.category_id == 1366194804802715728
        ):
            raise Notice("티켓은 문의 종료와 보관일 설정을 이용해 주세요.")
        if not private_category(o.guild.get_channel(BIN)):
            raise Notice(
                f"삭제 보류 · {BIN} 카테고리에서 @everyone의 채널 보기를 거부하고 관리자 외 열람 허용을 없애 주세요."
            )

    async def stage(self, ch, actor, ticket=False):
        o = self.o
        async with self.lock:
            self.check(ch, ticket)
            cat = await o.guild.fetch_channel(BIN)
            if not private_category(cat):
                raise Notice("삭제 대기 카테고리의 공개 범위를 확인해 주세요.")
            current = await o.guild.fetch_channel(ch.id)
            self.check(current, ticket)
            cached = o.guild.get_channel(BIN)
            if not private_category(cached) or encode(cached) != encode(cat):
                raise Notice(
                    "삭제 대기 카테고리의 권한이 변경 중이에요. 동기화를 확인해 주세요."
                )
            if current.category_id != ch.category_id:
                raise Notice("대상 채널 위치가 바뀌었어요. 다시 확인해 주세요.")
            if ticket:
                row = await o.pool.fetchrow(
                    "SELECT archive_message,pause_reason FROM academy_events.tickets WHERE guild=$1 AND channel=$2",
                    o.gid,
                    ch.id,
                )
                if (
                    not row
                    or row["pause_reason"] != "deleting"
                    or current.last_message_id != row["archive_message"]
                ):
                    raise Notice("종료한 문의에 추가 기록이 있어 이동을 보류해요.")
            days = o.cfg.get("trash_days", 7)
            added = await o.pool.fetchval(
                """INSERT INTO academy_events.channel_bin(guild,channel,parent,perms,actor,ticket,state,due)
                VALUES($1,$2,$3,$4,$5,$6,'moving',now()+make_interval(days=>$7)) ON CONFLICT DO NOTHING RETURNING channel""",
                o.gid,
                ch.id,
                current.category_id,
                json.dumps(encode(current)),
                actor,
                ticket,
                days,
            )
            if not added:
                raise Notice("이미 이동했거나 처리 중인 채널이에요.")
            try:
                moved = await current.edit(
                    category=cat,
                    sync_permissions=True,
                    reason=f"관리자 삭제 대기 · {actor}",
                )
                moved=await o.guild.fetch_channel(ch.id)
                if (
                    not moved
                    or moved.category_id != BIN
                    or encode(moved) != encode(cat)
                ):
                    raise Notice("권한 동기화를 확인할 수 없어 삭제를 중단했어요.")
                due = await o.pool.fetchval(
                    """UPDATE academy_events.channel_bin SET state='waiting',
                   due=now()+make_interval(days=>$3) WHERE guild=$1 AND channel=$2 AND state='moving' RETURNING due""",
                    o.gid,
                    ch.id,
                    days,
                )
                if not due:
                    raise Notice("이동 중 설정이 변경되어 자동 삭제를 취소했어요.")
            except Exception:
                await o.pool.execute(
                    "UPDATE academy_events.channel_bin SET state='held' WHERE guild=$1 AND channel=$2 AND state='moving'",
                    o.gid,
                    ch.id,
                )
                raise
            await o.audit(actor, "채널 삭제 대기", {"채널": ch.id, "보관일": days})
            return f"<#{ch.id}> · <t:{int(due.timestamp())}:f> 이후에도 관리자 카테고리에 그대로 있으면 삭제해요."

    async def forget(self, cid):
        o = self.o
        if not o.pool:
            return
        async with o.db.tx() as c:
            ticket = await c.fetchval(
                "DELETE FROM academy_events.channel_bin WHERE guild=$1 AND channel=$2 RETURNING ticket",
                o.gid,
                cid,
            )
            if ticket:
                await c.execute(
                    """UPDATE academy_events.tickets SET pause_reason='closed',archive_message=NULL
                    WHERE guild=$1 AND channel=$2 AND pause_reason='deleting'""",
                    o.gid,
                    cid,
                )

    async def cancel(self, ch, actor):
        o = self.o
        async with self.lock:
            row = await o.pool.fetchrow(
                """UPDATE academy_events.channel_bin SET state='held'
              WHERE guild=$1 AND channel=$2 AND state!='deleting' RETURNING *""",
                o.gid,
                ch.id,
            )
            if not row:
                raise Notice("대기 목록에 없거나 이미 삭제 처리를 시작했어요.")
            current = await o.guild.fetch_channel(ch.id)
            if current.category_id == BIN:
                cat = o.guild.get_channel(row["parent"]) if row["parent"] else None
                if row["parent"] and not isinstance(cat, discord.CategoryChannel):
                    raise Notice(
                        "삭제를 중지했어요. 원래 카테고리가 없어 직접 옮겨 주세요."
                    )
                perms = {}
                for uid, role, allow, deny in json.loads(row["perms"]):
                    target = o.guild.get_role(uid) if role else o.guild.get_member(uid)
                    if not target and not role:
                        try:
                            target = await o.guild.fetch_member(uid)
                        except discord.NotFound:
                            pass
                    if not target:
                        raise Notice(
                            "삭제를 중지했어요. 원래 권한 대상을 찾지 못해 직접 복구가 필요해요."
                        )
                    perms[target] = discord.PermissionOverwrite.from_pair(
                        discord.Permissions(allow), discord.Permissions(deny)
                    )
                await current.edit(
                    category=cat, overwrites=perms, reason=f"삭제 취소 · {actor}"
                )
            await self.forget(ch.id)
            await o.audit(actor, "채널 삭제 취소", {"채널": ch.id})
            return "삭제 대기를 취소했어요. 원래 위치와 권한을 확인해 주세요."

    async def sweep(self):
        o = self.o
        rows = await o.pool.fetch(
            """SELECT * FROM academy_events.channel_bin WHERE guild=$1 AND state='waiting'
            AND due<=now() ORDER BY due LIMIT 4""",
            o.gid,
        )
        for row in rows:
            cid = row["channel"]
            async with self.lock:
                if not await o.pool.fetchval(
                    """UPDATE academy_events.channel_bin SET state='deleting'
                   WHERE guild=$1 AND channel=$2 AND state='waiting' AND due<=now() RETURNING channel""",
                    o.gid,
                    cid,
                ):
                    continue
                try:
                    cat = await o.guild.fetch_channel(BIN)
                    current = await o.guild.fetch_channel(cid)
                    if current.category_id != BIN:
                        await self.forget(cid)
                        continue
                    if not private_category(cat) or encode(current) != encode(cat):
                        raise Notice("관리자 전용 권한 동기화 확인 필요")
                    if row["ticket"]:
                        mid = await o.pool.fetchval(
                            """SELECT archive_message FROM academy_events.tickets
                            WHERE guild=$1 AND channel=$2 AND pause_reason='deleting'""",
                            o.gid,
                            cid,
                        )
                        if (
                            not mid
                            or current.last_message_id != mid
                            or await o.center.support.pending(cid)
                        ):
                            raise Notice("티켓에 새 기록이 있거나 검토 중")
                    if not await o.pool.fetchval(
                        "SELECT 1 FROM academy_events.channel_bin WHERE guild=$1 AND channel=$2 AND state='deleting'",
                        o.gid,
                        cid,
                    ):
                        continue
                    await current.delete(
                        reason=f"관리자 전용 삭제 대기 만료 · {row['actor']}"
                    )
                    if row["ticket"]:
                        await o.center.support.removed(cid)
                    await self.forget(cid)
                    await o.audit(o.bot.user.id, "채널 삭제 완료", {"채널": cid})
                except Exception as exc:
                    await o.pool.execute(
                        "UPDATE academy_events.channel_bin SET state='held' WHERE guild=$1 AND channel=$2",
                        o.gid,
                        cid,
                    )
                    await o.warn(
                        f"삭제 보류 · {cid} · {str(exc) if isinstance(exc, Notice) else type(exc).__name__} · /자동화 채널정리에서 확인하세요."
                    )
