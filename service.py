"""검사와 질문의 접근 범위, 쿨다운, 포스트 최신본 검증."""

from __future__ import annotations

import math
import os
import time
from collections import OrderedDict
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field

import discord

from ai import AI, Notice, Verdict, digest
from rules import CHECK, TIERS

NO_PINGS = discord.AllowedMentions.none()


@dataclass(frozen=True)
class Config:
    token: str = field(repr=False)
    api_key: str = field(repr=False)
    guild: int
    forum: int
    staff: int
    qa: int
    model: str = "gpt-5.4-mini"
    port: int = 10000

    @classmethod
    def load(cls, env=None):
        env = os.environ if env is None else env

        def need(name):
            value = env.get(name, "").strip()
            if not value:
                raise ValueError(f"환경 변수 {name} 값이 비어 있어요.")
            return value

        def snowflake(name):
            val = need(name)
            if not val.isascii() or not val.isdigit() or not 15 <= len(val) <= 20:
                raise ValueError(f"{name} 값에는 ID 숫자만 붙여 넣으세요.")
            return int(val)

        ids = [
            snowflake(name)
            for name in (
                "GUILD_ID",
                "FORUM_CHANNEL_ID",
                "STAFF_CHANNEL_ID",
                "QA_CHANNEL_ID",
            )
        ]

        if len(set(ids)) != 4:
            raise ValueError("서버 ID와 세 채널 ID는 모두 달라야 해요.")

        port = env.get("PORT", "10000")

        if not port.isdigit() or not 0 < int(port) < 65536:
            raise ValueError("PORT를 지우고 Render 기본값을 사용하세요.")

        return cls(
            need("DISCORD_TOKEN"),
            need("OPENAI_API_KEY"),
            *ids,
            model=env.get("OPENAI_MODEL", "").strip() or "gpt-5.4-mini",
            port=int(port),
        )


class Quota:
    """한 프로세스에서 검사와 질문을 독립 집계한다. 대기 중 중복 요청도 막는다."""

    def __init__(self, clock: Callable = time.monotonic):
        self.clock = clock
        self.history = {}
        self.active = set()
        self.posts = set()
        self.swept = clock()

    def check(self, user: int, kind: str):
        now = self.clock()

        if now - self.swept >= 600:
            self.history = {
                k: v
                for k, v in self.history.items()
                if now - v[-1] < 600
            }
            self.swept = now

        key = (user, kind)

        if key in self.active:
            raise Notice("이미 요청을 처리하고 있어요. 결과를 기다려 주세요.")

        times = self.history.get(key, [])

        if len(times) >= 3 and times[-1] + 600 > now:
            left = math.ceil(times[-1] + 600 - now)
            name = "검사" if kind == "review" else "질문"

            raise Notice(
                f"{name} 기회 3회를 모두 썼어요. "
                f"{left // 60}분 {left % 60}초 후 다시 이용해 주세요."
            )

    @contextmanager
    def use(self, user: int, kind: str, post: int | None = None):
        self.check(user, kind)

        if post is not None and post in self.posts:
            raise Notice("이 글은 이미 검사 중이에요.")

        key = (user, kind)
        self.active.add(key)

        if post is not None:
            self.posts.add(post)

        try:
            yield

            # 결과가 나온 시점에 차감한다.
            # 안내, 오류, 중복 차단은 횟수에서 제외한다.
            now = self.clock()

            recent = [
                t
                for t in self.history.get(key, [])
                if now - t < 600
            ]

            self.history[key] = recent + [now]

        finally:
            self.active.discard(key)
            self.posts.discard(post)


def plain(text: str, limit: int) -> str:
    value = " ".join(text.split())

    value = discord.utils.escape_markdown(
        discord.utils.escape_mentions(value)
    )

    value = value.replace("://", "∶//")

    # Discord는 일부 문자를 UTF-16 두 칸으로 센다.
    units = value.encode("utf-16-le")

    if len(units) > 2 * limit:
        return (
            units[: 2 * (limit - 1)]
            .decode("utf-16-le", errors="ignore")
            + "…"
        )

    return value


def validate_verdict(result: Verdict) -> None:
    """모순된 AI 판정은 통과나 불통과로 처리하지 않는다."""

    # 정상 통과: passed=True, issues 비어 있음
    # 정상 불통과: passed=False, issues 존재
    # 그 외 조합은 AI 판정 오류로 처리한다.

    if result.passed != (not result.issues):
        raise Notice(
            "AI 판정 결과가 일치하지 않아 검사를 취소했어요. "
            "다시 `/검사`를 실행해 주세요."
        )


def review_text(tier: str, result: Verdict, basic: bool) -> str:
    validate_verdict(result)

    scope = " · 필수 정보만 확인" if basic else ""

    if result.passed:
        return (
            f"**{tier} 캐릭터 통과{scope}**\n"
            "첫 게시글에 ✅를 달았어요."
        )

    lines = [
        f"**{tier} 캐릭터 불통과{scope}**"
    ]

    for label, reason, change in result.issues[:6]:
        lines.append(
            f"• **{plain(label, 25)}**  "
            f"{plain(reason, 80)} → {plain(change, 102)}"
        )

    # 첫 메시지 수정 및 재검사 안내를 강제로 추가하지 않는다.
    # 실제 AI가 반환한 위반 사유와 수정 사항만 출력한다.

    return "\n".join(lines)


def marked(message) -> bool:
    return any(
        r.me and str(r.emoji) == CHECK
        for r in message.reactions
    )


def version(message) -> str:
    return digest(
        message.content,
        str(message.edited_at),
    )


class Service:
    def __init__(
        self,
        config: Config,
        ai: AI,
        clock: Callable = time.monotonic,
    ):
        self.cfg = config
        self.ai = ai
        self.quota = Quota(clock)

        self.sent: OrderedDict[str, float] = OrderedDict()
        self.passed: OrderedDict[int, str] = OrderedDict()

    def eligible(self, interaction):
        thread = interaction.channel

        if (
            interaction.guild_id != self.cfg.guild
            or not isinstance(thread, discord.Thread)
            or thread.parent_id != self.cfg.forum
        ):
            raise Notice(
                "입학-신청서-캐신 포럼의 본인 게시글을 열고 "
                "그 안에서 `/검사`를 입력해 주세요."
            )

        if (
            thread.owner_id != interaction.user.id
            and not interaction.permissions.manage_threads
        ):
            raise Notice(
                "이 게시글의 작성자 또는 스레드 관리 권한이 있는 "
                "운영진만 검사할 수 있어요."
            )

        return thread

    async def unmark(self, message, bot_user):
        if marked(message):
            await message.remove_reaction(CHECK, bot_user)

        self.passed.pop(message.id, None)

    async def edited(self, thread, bot_user):
        """통과 후 본문이 수정되면 봇이 단 체크만 회수한다."""

        latest = await thread.fetch_message(thread.id)

        if self.passed.get(thread.id) != version(latest):
            await self.unmark(latest, bot_user)

    async def review(self, interaction, tier: str) -> str:
        thread = self.eligible(interaction)

        if tier not in TIERS:
            raise Notice("등급을 다시 선택해 주세요.")

        bot_user = interaction.client.user

        with self.quota.use(
            interaction.user.id,
            "review",
            thread.id,
        ):
            # 포럼에서는 글 ID와 첫 메시지 ID가 같다.
            # 항상 현재 신청서 본문을 직접 읽는다.
            first = await thread.fetch_message(thread.id)

            if (
                first.author.id != interaction.user.id
                and not interaction.permissions.manage_threads
            ):
                raise Notice(
                    "이 신청서의 작성자만 검사할 수 있어요."
                )

            if tier == "오리진":
                return await self.origin(interaction, first)

            if not first.content.strip():
                raise Notice(
                    "첫 메시지의 텍스트가 보이지 않아요. "
                    "본문과 봇의 Message Content Intent 설정을 확인해 주세요."
                )

            snapshot = version(first)

            verdict = await self.ai.review(
                thread.id,
                tier,
                first.content,
            )

            # 모순된 판정은 불통과 처리하지 않는다.
            # 이 단계에서 오류가 발생하면 검사 횟수도 차감하지 않는다.
            validate_verdict(verdict)

            latest = await thread.fetch_message(thread.id)

            changed = (
                "검사 중에 글이 수정되어 판정을 취소했어요. "
                "최신 글에서 다시 `/검사`를 실행해 주세요."
            )

            if version(latest) != snapshot:
                await self.unmark(latest, bot_user)
                return changed

            if verdict.passed:
                self.passed[thread.id] = snapshot
                self.passed.move_to_end(thread.id)

                if len(self.passed) > 4096:
                    self.passed.popitem(last=False)

                if not marked(latest):
                    await latest.add_reaction(CHECK)

                # 판정 직후 본문이 변경되었는지 다시 확인한다.
                if version(
                    await thread.fetch_message(thread.id)
                ) != snapshot:

                    await latest.remove_reaction(CHECK, bot_user)
                    self.passed.pop(thread.id, None)

                    return changed

            else:
                # 실제 불통과인 경우 기존 봇 체크만 회수한다.
                # X 이모티콘은 추가하지 않는다.
                await self.unmark(latest, bot_user)

            return review_text(
                tier,
                verdict,
                not self.ai.rules.review,
            )

    async def origin(self, interaction, first) -> str:
        staff = interaction.guild.get_channel(
            self.cfg.staff
        )

        if not isinstance(staff, discord.TextChannel):
            raise Notice(
                "관리실을 찾지 못했어요. "
                "운영진이 STAFF_CHANNEL_ID와 채널 권한을 확인해 주세요."
            )

        now = self.quota.clock()

        while (
            self.sent
            and next(iter(self.sent.values())) <= now
        ):
            self.sent.popitem(last=False)

        key = digest(
            str(first.id),
            version(first),
        )

        if key in self.sent:
            raise Notice(
                "이 버전은 이미 관리실에 전달했어요. "
                "운영진의 검토를 기다려 주세요."
            )

        await self.unmark(
            first,
            interaction.client.user,
        )

        await staff.send(
            f"**오리진 수동 검토 요청**\n"
            f"작성자 <@{first.author.id}> · "
            f"요청자 <@{interaction.user.id}>\n"
            f"[신청서 열기](<{first.jump_url}>)\n"
            "최신 본문을 직접 확인하고, "
            "통과 시 첫 메시지에 ✅를 달아 주세요. "
            "보완이 필요하면 작성자에게 알려 주세요.",
            allowed_mentions=NO_PINGS,
        )

        self.sent[key] = now + 600

        if len(self.sent) > 2048:
            self.sent.popitem(last=False)

        return (
            "오리진 신청서 링크를 관리실에 보냈어요. "
            "운영진이 직접 검토할 때까지 기다려 주세요."
        )

    async def ask(self, interaction, question: str) -> str:
        if (
            interaction.guild_id != self.cfg.guild
            or interaction.channel_id != self.cfg.qa
        ):
            raise Notice(
                "질의응답방에서 `/질문`을 사용해 주세요."
            )

        if not question.strip() or len(question) > 1000:
            raise Notice(
                "질문을 1~1,000자로 입력해 주세요."
            )

        with self.quota.use(
            interaction.user.id,
            "qa",
        ):
            answer = await self.ai.answer(
                interaction.user.id,
                question,
            )

            return (
                f"**질문**  {plain(question, 405)}\n\n"
                f"**답변**  {plain(answer, 1050)}"
            )
