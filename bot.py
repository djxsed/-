"""Render Web Service에서 python bot.py 로 시작한다."""

from __future__ import annotations

import asyncio
import logging
import sys

import aiohttp
import discord
from aiohttp import web
from discord import app_commands

from ai import AI, Notice
from rules import TIERS, Rules
from service import NO_PINGS, Config, Service, author_comment

log = logging.getLogger("academy")


def error_text(exc: Exception) -> str:
    if isinstance(exc, Notice):
        return str(exc)
    log.warning("요청 처리 실패 (%s, 코드 %s)", type(exc).__name__, getattr(exc, "code", "-"))
    if isinstance(exc, discord.Forbidden):
        return "디스코드 채널 권한이 부족해요. 운영진이 채널 보기, 메시지 기록 보기, 반응 추가, 관리실 전송 권한을 확인해 주세요."
    if isinstance(exc, discord.NotFound):
        return "게시글 또는 첫 메시지를 찾을 수 없어요. 글이 삭제되었는지 확인해 주세요."
    return "요청을 완료하지 못했어요. 다시 시도하거나 운영진에게 알려 주세요."


async def private(interaction, message):
    if interaction.response.is_done():
        await interaction.followup.send(message, ephemeral=True, allowed_mentions=NO_PINGS)
    else:
        await interaction.response.send_message(message, ephemeral=True, allowed_mentions=NO_PINGS)


class LevelButton(discord.ui.Button):
    def __init__(self, tier: str):
        super().__init__(
            label=tier,
            style=discord.ButtonStyle.secondary
            if tier == "오리진"
            else discord.ButtonStyle.primary,
        )

    async def callback(self, interaction: discord.Interaction):
        await self.view.choose(interaction, self.label)


class LevelView(discord.ui.View):
    def __init__(self, service: Service, command: discord.Interaction):
        super().__init__(timeout=120)
        self.service, self.command = service, command
        self.used = False
        for tier in TIERS:
            self.add_item(LevelButton(tier))

    async def interaction_check(self, interaction):
        if (
            interaction.user.id != self.command.user.id
            or interaction.channel_id != self.command.channel_id
            or interaction.guild_id != self.command.guild_id
        ):
            await private(interaction, "검사를 신청한 사용자만 이 버튼을 쓸 수 있어요.")
            return False
        return True

    async def choose(self, interaction, tier):
        if self.used:
            await private(interaction, "이미 선택한 요청이에요. 새 검사는 `/검사`로 시작해 주세요.")
            return
        self.used = True
        self.stop()
        status = (
            "관리실로 전달하고 있어요…"
            if tier == "오리진"
            else f"{tier} 신청서의 본문과 작성자 댓글을 함께 검사하고 있어요…"
        )
        await interaction.response.edit_message(content=status, view=None)
        try:
            result = await self.service.review(interaction, tier, publish=True)
        except (Notice, discord.HTTPException, OSError) as exc:
            result = error_text(exc)
        await interaction.edit_original_response(
            content=result, view=None, allowed_mentions=NO_PINGS
        )

    async def on_timeout(self):
        if not self.used:
            try:
                await self.command.edit_original_response(
                    content="선택 시간이 끝났어요. 다시 `/검사`를 입력해 주세요.", view=None
                )
            except discord.HTTPException:
                pass

    async def on_error(self, interaction, error, item):
        await private(interaction, error_text(error))


class AcademyBot(discord.Client):
    def __init__(self, service: Service):
        intents = discord.Intents.none()
        intents.guilds = intents.guild_messages = intents.message_content = True
        super().__init__(intents=intents, allowed_mentions=NO_PINGS, max_messages=None)
        self.service = service
        self.server = discord.Object(id=service.cfg.guild)
        self.connected = False
        self.tree = app_commands.CommandTree(self)
        self.tree.command(
            name="검사", description="검사 등급을 선택합니다. 자동 검사 결과는 이 게시글에 공개됩니다", guild=self.server
        )(self.inspect_post)
        self.tree.command(
            name="질문",
            description="세계관에 대해 질문합니다. 답변은 질의응답방에 공개됩니다",
            guild=self.server,
        )(self.ask)
        self.tree.error(self.report_error)

    async def setup_hook(self):
        await self.tree.sync(guild=self.server)
        log.info("서버에 /검사, /질문 등록 완료")

    async def on_ready(self):
        self.connected = True
        log.info("디스코드 연결 완료")
        cfg = self.service.cfg
        for name, cid, expected in (
            ("FORUM_CHANNEL_ID", cfg.forum, discord.ForumChannel),
            ("STAFF_CHANNEL_ID", cfg.staff, discord.TextChannel),
            ("QA_CHANNEL_ID", cfg.qa, discord.TextChannel),
        ):
            channel = self.get_channel(cid)
            if not isinstance(channel, expected) or channel.guild.id != cfg.guild:
                log.warning("%s 값, 채널 유형, 봇의 채널 보기 권한을 확인하세요.", name)

    async def on_disconnect(self):
        self.connected = False

    async def on_resumed(self):
        self.connected = True

    async def check_post_change(self, thread):
        try:
            await self.service.edited(thread, self.user)
        except discord.HTTPException as exc:
            log.warning("수정된 글의 반응 확인 실패 (%s)", exc.code)

    def forum_thread(self, guild_id, channel_id):
        if guild_id != self.service.cfg.guild:
            return None
        thread = self.get_channel(channel_id)
        if isinstance(thread, discord.Thread) and thread.parent_id == self.service.cfg.forum:
            return thread
        return None

    async def on_message(self, message):
        # 새 댓글은 이미 통과한 글에서만 확인한다. 자동으로 AI를 호출하지 않는다.
        approved = self.service.passed.get(message.channel.id)
        if not approved or approved.end_id is not None or not message.guild:
            return
        thread = self.forum_thread(message.guild.id, message.channel.id)
        if thread and message.id != thread.id and author_comment(message, thread.owner_id):
            await self.check_post_change(thread)

    async def on_raw_message_edit(self, payload):
        if "content" not in payload.data:
            return
        thread = self.forum_thread(payload.guild_id, payload.channel_id)
        if not thread:
            return
        if payload.message_id != thread.id:
            approved = self.service.passed.get(thread.id)
            if not approved or (approved.end_id is not None and payload.message_id > approved.end_id):
                return
            author_id = payload.data.get("author", {}).get("id")
            if author_id is not None and str(author_id) != str(thread.owner_id):
                return
        await self.check_post_change(thread)

    async def check_post_deletion(self, payload, deleted):
        if payload.guild_id != self.service.cfg.guild:
            return
        approved = self.service.passed.get(payload.channel_id)
        if not approved or approved.message_ids.isdisjoint(deleted):
            return
        if payload.channel_id in deleted:
            self.service.passed.pop(payload.channel_id, None)
            return
        thread = self.forum_thread(payload.guild_id, payload.channel_id)
        if thread:
            await self.check_post_change(thread)

    async def on_raw_message_delete(self, payload):
        await self.check_post_deletion(payload, {payload.message_id})

    async def on_raw_bulk_message_delete(self, payload):
        await self.check_post_deletion(payload, payload.message_ids)

    async def inspect_post(self, interaction: discord.Interaction):
        try:
            self.service.eligible(interaction)
            self.service.quota.check(interaction.user.id, "review")
        except Notice as exc:
            return await private(interaction, str(exc))
        note = (
            "**어느 등급으로 검사할까요?**\n"
            "하위·중위·상위는 본문과 **원글 작성자의 댓글**을 순서대로 합쳐 OpenAI에 보내요.\n"
            "**통과 결과와 수정 요청은 이 게시글에 공개돼요.**\n"
            "뒷부분 대화를 빼려면 캐신 마지막에 `[캐신끝]`을 한 줄로 적어 주세요.\n"
            "오리진은 관리실에 링크만 보내요. 2분 안에 등급을 선택해 주세요."
        )
        if not self.service.ai.rules.review:
            note += "\n**캐검 기준 미등록** · 기본 양식만 확인하고 통과하면 ✅를 달아요."
        await interaction.response.send_message(
            note, view=LevelView(self.service, interaction), ephemeral=True
        )

    @app_commands.rename(question="내용")
    @app_commands.describe(question="공개할 질문을 입력해 주세요. 질문은 OpenAI에 전송됩니다")
    async def ask(
        self, interaction: discord.Interaction, question: app_commands.Range[str, 1, 1000]
    ):
        if interaction.channel_id != self.service.cfg.qa or interaction.guild_id != self.server.id:
            return await private(interaction, "질의응답방에서 `/질문`을 사용해 주세요.")
        if not self.service.ai.rules.qa:
            return await private(
                interaction, "질문 기준표가 아직 준비 중이에요. 운영진에게 문의해 주세요."
            )
        if not question.strip():
            return await private(interaction, "질문 내용을 입력해 주세요.")
        try:
            self.service.quota.check(interaction.user.id, "qa")
        except Notice as exc:
            return await private(interaction, str(exc))
        await interaction.response.defer(thinking=True)
        try:
            text = await self.service.ask(interaction, question)
        except (Notice, discord.HTTPException, OSError) as exc:
            text = error_text(exc)
        await interaction.edit_original_response(content=text, allowed_mentions=NO_PINGS)

    async def report_error(self, interaction, error):
        await private(interaction, error_text(getattr(error, "original", error)))


def make_web(bot):
    async def live(_request):
        return web.Response(text="alive")

    async def ready(_request):
        ok = bot.connected and bot.is_ready() and not bot.is_closed()
        return web.Response(
            status=200 if ok else 503,
            text="ready" if ok else "offline",
            headers={"Cache-Control": "no-store"},
        )

    app = web.Application()
    app.router.add_get("/", ready)
    app.router.add_get("/healthz", ready)
    app.router.add_get("/livez", live)
    return app


async def main():
    cfg = Config.load()
    rules = Rules.load()
    if not rules.review:
        log.warning("캐검 기준이 비어 있어 기본 양식만 검사합니다.")
    if not rules.qa:
        log.warning("질문 기준이 비어 있어 /질문은 준비 중으로 응답합니다.")
    async with aiohttp.ClientSession() as session:
        service = Service(cfg, AI(session, cfg.api_key, cfg.model, rules))
        async with AcademyBot(service) as bot:
            runner = web.AppRunner(make_web(bot), access_log=None)
            await runner.setup()
            try:
                await web.TCPSite(runner, "0.0.0.0", cfg.port).start()
                await bot.start(cfg.token)
            finally:
                await runner.cleanup()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    logging.getLogger("discord").setLevel(logging.WARNING)
    try:
        asyncio.run(main())
    except (ValueError, FileNotFoundError) as exc:
        sys.exit(f"설정 확인 · {exc}")
    except discord.LoginFailure:
        sys.exit("DISCORD_TOKEN을 확인하세요. Discord Bot 메뉴의 토큰이 필요합니다.")
    except discord.PrivilegedIntentsRequired:
        sys.exit("Discord Bot 메뉴에서 MESSAGE CONTENT INTENT를 켜고 저장하세요.")
    except discord.Forbidden:
        sys.exit("GUILD_ID, 서버 초대 상태와 applications.commands 권한을 확인하세요.")
    except discord.HTTPException as exc:
        sys.exit(f"Discord 연결 오류 {exc.code} · 서버 ID와 권한을 확인하세요.")
    except KeyboardInterrupt:
        pass
