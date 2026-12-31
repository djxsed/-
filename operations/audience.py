"""등록 자료의 열람자와 답변을 받는 채널의 권한을 별도로 확인한다."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

import discord


def _reads(ch, target):
    p = ch.permissions_for(target)
    return p.view_channel and p.read_message_history


def _restricted(ch):
    """기본 역할이 읽어도 별도로 열람을 막은 역할이나 회원이 있으면 구분한다."""
    if not _reads(ch, ch.guild.default_role):
        return True
    overrides = getattr(ch, "overwrites", {})
    return isinstance(overrides, dict) and any(
        p.view_channel is False or p.read_message_history is False
        for p in overrides.values()
    )


def _shared(source, dest, user):
    """대상 채널에 들어올 수 있는 모든 역할과 개별 허용 대상을 확인한다."""
    if isinstance(dest, discord.Thread):
        dest = dest.parent
    if not dest or dest.guild.id != source.guild.id:
        return False
    guild = source.guild
    if dest.id == source.id:
        return True
    # 현재 연결된 회원 목록만으로 전체 열람자를 판단하지 않는다.
    if dest.overwrites_for(guild.default_role).view_channel is not False:
        return False
    granted = False
    for target, perm in dest.overwrites.items():
        if target.id in (guild.id, guild.me.id) or perm.view_channel is not True:
            continue
        if target.id == user.id:
            granted = True
            continue
        if isinstance(target, discord.Role):
            if target.permissions.administrator:
                continue
            # 다른 역할·개인 거부가 겹칠 수 있다. 해당 권한이 직접 허용되지 않으면
            # 더 넓은 채널에 보내지 않고 개인 답변으로 전환한다.
            if not _reads(source, target):
                return False
            explicit = source.overwrites_for(target)
            for actor, rule in source.overwrites.items():
                if actor.id == guild.id:
                    continue
                for bit in ("view_channel", "read_message_history"):
                    if getattr(rule, bit) is False and (
                        not isinstance(actor, discord.Role) or getattr(explicit, bit) is not True
                    ):
                        return False
        elif not isinstance(target, discord.Member) or not _reads(source, target):
            return False
        granted = True
    return granted or user.guild_permissions.administrator


@dataclass
class Audience:
    member: discord.Member
    channel: object
    personal: bool = False
    private_reply: bool = False
    links: tuple = ()
    evidence: tuple = ()
    uncertain: bool = False


def readable(ch, audience=None, *, final=False):
    if not ch:
        return False
    if not _restricted(ch):
        return True
    if audience is None:
        return False
    user = audience.member
    if not isinstance(user, discord.Member) or user.guild.id != ch.guild.id:
        return False
    if not _reads(ch, user):
        return False
    if audience.personal and not final:
        return True
    dest = audience.channel
    if isinstance(dest, discord.Thread):
        dest = dest.parent
    if dest:
        dest = ch.guild.get_channel(dest.id)
    if _shared(ch, dest, user):
        return True
    if audience.personal:
        audience.private_reply = True
        return True
    return False


# School 모델은 여러 요청에서 재사용한다. 사용자별 권한을 인스턴스에 저장하지 않는다.
current = ContextVar("academy_material_audience", default=None)


@contextmanager
def reading(member, channel, *, personal=False):
    audience = Audience(member, channel, personal)
    token = current.set(audience)
    try:
        yield audience
    finally:
        current.reset(token)
