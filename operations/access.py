"""Discord 관리 명령의 실행 장소만 검사한다. 명령별 기존 역할 검사는 별도로 유지한다."""

import discord

MANAGEMENT_CATEGORY = 1358060110085230693


def in_management(i, cfg):
    if i.guild_id != cfg.guild:
        return False
    if i.channel_id == cfg.staff:
        return True
    ch = getattr(i, "channel", None)
    if ch is None or ch.id != i.channel_id:
        return False
    if isinstance(ch, discord.Thread):
        ch = ch.parent
    return bool(
        ch
        and ch.guild.id == cfg.guild
        and getattr(ch, "category_id", None) == MANAGEMENT_CATEGORY
    )
