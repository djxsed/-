"""검사와 질문의 접근 범위, 쿨다운, 포스트 최신본 검증."""

from __future__ import annotations

import math
import os
import re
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
    model: str = "gpt-6-luna"
    port: int = 10000
    openrouter_key: str = field(default="", repr=False)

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

        paid = env.get("OPENAI_API_KEY","").strip()
        free = env.get("OPENROUTER_API_KEY","").strip()
        if not paid and not free:
            raise ValueError("OPENROUTER_API_KEY 또는 OPENAI_API_KEY를 등록하세요.")
        return cls(
            need("DISCORD_TOKEN"),
            paid,
            *ids,
            openrouter_key=free,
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


END_LINE = re.compile(r"^[ \t]*\[캐신끝\][ \t]*\r?$", re.MULTILINE)


@dataclass(frozen=True)
class Revision:
    """통과 후에는 원문 대신 변경 확인에 필요한 해시와 메시지 ID만 보관한다."""

    signature: str
    message_ids: frozenset[int]
    end_id: int | None


def author_comment(message, author_id: int) -> bool:
    return (
        message.author.id == author_id
        and not message.author.bot
        and message.webhook_id is None
        and message.type in (discord.MessageType.default, discord.MessageType.reply)
        and bool(message.content.strip())
    )


async def read_application(thread, first) -> tuple[list[str], Revision]:
    """후술한 내용과 다른 항목을 구분할 수 있도록 원글과 작성자 댓글의 경계를 보존한다."""
    async def messages():
        yield first
        async for reply in thread.history(limit=None, after=first, oldest_first=True):
            if reply.id != first.id and author_comment(reply, first.author.id):
                yield reply

    parts = []
    versions = []
    ids = set()
    end_id = None
    async for message in messages():
        end = END_LINE.search(message.content)
        text = message.content[:end.start()] if end else message.content
        if text.strip():
            parts.append(text.rstrip() if end else text)
        ids.add(message.id)
        # 끝 표시 뒤의 대화만 수정할 때는 같은 신청서로 본다.
        stamp = "end" if end else str(message.edited_at)
        versions.append(digest(str(message.id), text, stamp))
        if end:
            end_id = message.id
            break

    return parts, Revision(digest(*versions), frozenset(ids), end_id)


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
        self.passed: OrderedDict[int, Revision] = OrderedDict()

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
        """작성자 댓글을 포함한 검사 범위가 바뀐 경우에만 봇의 체크를 회수한다."""

        previous = self.passed.get(thread.id)
        latest = await thread.fetch_message(thread.id)
        if previous is not None:
            _, current = await read_application(thread, latest)
            if current == previous:
                return
        # 읽는 동안 새로 통과한 버전의 체크는 건드리지 않는다.
        if self.passed.get(thread.id) is previous:
            await self.unmark(latest, bot_user)

    async def review(self, interaction, tier: str, *, publish: bool = False, ai=None, bill=None) -> str:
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
            # 작성자 확인 후 해당 글 안에서만 댓글을 조회한다.
            first = await thread.fetch_message(thread.id)

            if (
                first.author.id != interaction.user.id
                and not interaction.permissions.manage_threads
            ):
                raise Notice(
                    "이 신청서의 작성자만 검사할 수 있어요."
                )

            parts, snapshot = await read_application(thread, first)
            if tier == "오리진":
                return await self.origin(interaction, first, snapshot)

            if not parts:
                raise Notice(
                    "본문과 작성자 댓글에서 신청서 텍스트를 찾지 못했어요. "
                    "글 내용과 봇의 Message Content Intent 설정을 확인해 주세요."
                )

            verdict = await (ai or self.ai).review(
                thread.id,
                tier,
                parts,
                bill=bill,
            )

            # 모순된 판정은 불통과 처리하지 않는다.
            # 이 단계에서 오류가 발생하면 검사 횟수도 차감하지 않는다.
            validate_verdict(verdict)

            latest = await thread.fetch_message(thread.id)

            changed = (
                "검사 중에 본문이나 작성자 댓글이 바뀌어 판정을 취소했어요. "
                "최신 글에서 다시 `/검사`를 실행해 주세요."
            )

            _, current = await read_application(thread, latest)
            if current != snapshot:
                await self.unmark(latest, bot_user)
                return changed

            had_check = marked(latest)
            if verdict.passed:
                if not had_check:
                    await latest.add_reaction(CHECK)

                self.passed[thread.id] = snapshot
                self.passed.move_to_end(thread.id)

                if len(self.passed) > 4096:
                    self.passed.popitem(last=False)

                # 체크를 다는 동안 바뀌었거나 최종 확인에 실패하면 체크를 남기지 않는다.
                verified = False
                try:
                    final = await thread.fetch_message(thread.id)
                    _, current = await read_application(thread, final)
                    verified = current == snapshot and self.passed.get(thread.id) is snapshot
                finally:
                    if not verified:
                        self.passed.pop(thread.id, None)
                        await latest.remove_reaction(CHECK, bot_user)
                if not verified:
                    return changed

            else:
                # 실제 불통과인 경우 기존 봇 체크만 회수한다.
                # X 이모티콘은 추가하지 않는다.
                await self.unmark(latest, bot_user)

            result = review_text(
                tier,
                verdict,
                not self.ai.rules.review,
            )
            if not publish:
                return result

            async def announce():
                try:
                    await thread.send(result, allowed_mentions=NO_PINGS, suppress_embeds=True)
                except discord.Forbidden:
                    raise Notice("검사 결과를 공개하지 못했어요. 봇의 ‘스레드에서 메시지 보내기’ 권한을 확인해 주세요.") from None
            try:
                if bill is not None:
                    await bill.deliver(announce)
                else:
                    await announce()
            except BaseException:
                if verdict.passed and self.passed.get(thread.id) is snapshot:
                    self.passed.pop(thread.id,None)
                    if not had_check:
                        await latest.remove_reaction(CHECK,bot_user)
                raise
            return f"{tier} 캐릭터 검사 결과를 이 게시글에 공개했어요."

    async def origin(self, interaction, first, snapshot: Revision) -> str:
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
            snapshot.signature,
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
            "최신 본문과 작성자가 이어 쓴 댓글을 확인해 주세요. "
            "별도 줄에 `[캐신끝]`이 있으면 그 앞까지만 검토해 주세요. "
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

    async def ask(self, interaction, question: str, *, ai=None, bill=None, publish=False) -> str:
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
            answer = await (ai or self.ai).answer(
                interaction.user.id,
                question,
                bill=bill,
            )

            result = (
                f"**질문**  {plain(question, 405)}\n\n"
                f"**답변**  {plain(answer, 1050)}"
            )
            if not publish:
                return result

            async def announce():
                await interaction.channel.send(result, allowed_mentions=NO_PINGS, suppress_embeds=True)

            if bill is not None:
                await bill.deliver(announce)
            else:
                await announce()
            return "질문과 답변을 질의응답방에 공개했어요."
