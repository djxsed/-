"""검사와 질문의 접근 범위, 쿨다운, 포스트 최신본 검증."""

from __future__ import annotations

import logging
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
from operations.audience import reading
from operations.visibility import sensitive

class PublishedAnswer(str):
    """채널에 게시를 마친 질문. 원래의 임시 응답은 정리할 수 있다."""


NO_PINGS = discord.AllowedMentions.none()
log = logging.getLogger("academy")
REVIEW_ROLES = ("캐릭터 보유자", "학생", "요괴")


def review_roles(guild, ids=()):
    """이름이 중복되거나 관리 권한이 있는 역할은 자동 부여하지 않는다."""
    roles = []
    if ids and len(ids) != 3:
        raise Notice("관리실에서 /검사역할로 역할 세 개를 다시 선택해 주세요.")
    for idx, name in enumerate(REVIEW_ROLES):
        matches = (
            [guild.get_role(ids[idx])]
            if ids
            else [r for r in guild.roles if r.name == name]
        )
        if len(matches) != 1 or not matches[0]:
            raise Notice(
                f"‘{name}’ 역할이 없거나 이름이 겹쳐요. 관리실에서 /검사역할로 지정해 주세요."
            )
        role = matches[0]
        if (
            role.guild.id != guild.id
            or role.is_default()
            or role.managed
            or not role.is_assignable()
        ):
            raise Notice(
                f"‘{name}’에 봇의 최상위 역할보다 낮은 일반 역할을 지정해 주세요."
            )
        if any(
            getattr(role.permissions, p)
            for p in (
                "administrator",
                "manage_guild",
                "manage_roles",
                "manage_channels",
                "manage_webhooks",
                "kick_members",
                "ban_members",
                "moderate_members",
                "manage_threads",
                "manage_messages",
            )
        ):
            raise Notice(
                "서버·채널·회원 관리 권한이 있는 역할은 자동 부여 대상에 넣을 수 없어요."
            )
        roles.append(role)
    if len({r.id for r in roles}) != 3:
        raise Notice("보유자·학생·요괴에는 서로 다른 역할을 지정해 주세요.")
    if not guild.me.guild_permissions.manage_roles:
        raise Notice("봇 역할의 ‘역할 관리’ 권한을 켜 주세요.")
    return roles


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
            val = (
                "1359513063060930650"
                if name == "QA_CHANNEL_ID" and not env.get(name)
                else need(name)
            )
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

        # Render에 따옴표 또는 Authorization 헤더 값을 붙여 넣어도 Bearer가 중복되지 않게 한다.
        def api_key(name):
            value = env.get(name, "").strip().strip(chr(34) + chr(39)).strip()
            value = re.sub(
                r"^(?:authorization\s*:\s*)?bearer(?:\s+|$)", "", value, flags=re.I
            )
            return value.strip().strip(chr(34) + chr(39)).strip()

        paid = api_key("OPENAI_API_KEY")
        free = api_key("OPENROUTER_API_KEY")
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

        if now - self.swept >= 300:
            self.history = {k: v for k, v in self.history.items() if now - v[-1] < 300}
            self.swept = now

        key = (user, kind)

        if key in self.active:
            raise Notice("이미 요청을 처리하고 있어요. 결과를 기다려 주세요.")

        times = [t for t in self.history.get(key, []) if now - t < 300]

        if len(times) >= 5:
            left = math.ceil(times[0] + 300 - now)
            name = "검사" if kind == "review" else "질문"

            raise Notice(
                f"{name} 기회 5회를 모두 썼어요. "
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

            recent = [t for t in self.history.get(key, []) if now - t < 300]

            self.history[key] = recent + [now]

        finally:
            self.active.discard(key)
            self.posts.discard(post)


def plain(text: str, limit: int) -> str:
    value = " ".join(text.split())

    value = discord.utils.escape_markdown(discord.utils.escape_mentions(value))

    value = value.replace("://", "∶//")

    # Discord는 일부 문자를 UTF-16 두 칸으로 센다.
    units = value.encode("utf-16-le")

    if len(units) > 2 * limit:
        return units[: 2 * (limit - 1)].decode("utf-16-le", errors="ignore") + "…"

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
        return f"**{tier} 캐릭터 통과{scope}**\n첫 게시글에 ✅를 달았어요."

    lines = [f"**{tier} 캐릭터 불통과{scope}**"]

    for label, reason, change in result.issues[:6]:
        lines.append(
            f"• **{plain(label, 25)}**  {plain(reason, 80)} → {plain(change, 102)}"
        )

    # 첫 메시지 수정 및 재검사 안내를 강제로 추가하지 않는다.
    # 실제 AI가 반환한 위반 사유와 수정 사항만 출력한다.

    return "\n".join(lines)


def marked(message) -> bool:
    return any(r.me and str(r.emoji) == CHECK for r in message.reactions)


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
        text = message.content[: end.start()] if end else message.content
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
        self.role_ids = ()
        self.manager_roles = ()
        self.manual: OrderedDict[int, str] = OrderedDict()
        self.review_archive = None
        self.persisted: set[int] = set()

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

    async def clear_manual(self, thread):
        signature = self.manual.pop(thread, None)
        if not signature:
            return False
        if self.review_archive and thread in self.persisted:
            self.persisted.discard(thread)
            try:
                return bool(await self.review_archive.remove_review(thread, signature))
            except Exception as exc:
                log.warning("오리진 대기 해제 실패 (%s)", type(exc).__name__)
                if thread not in self.manual:
                    self.manual[thread] = signature
                    self.persisted.add(thread)
                return False
        return True

    async def grant_review_roles(self, guild, first):
        """서버에서 최신 글 작성자 정보를 확인하고 보유자 역할은 마지막에 준다."""
        try:
            if getattr(first.author, "bot", False) or getattr(
                first, "webhook_id", None
            ):
                return
            roles = review_roles(guild, self.role_ids)
            if set(self.manager_roles).intersection(r.id for r in roles):
                raise Notice(
                    "검사 통과 역할에 이벤트 관리 역할이 포함돼요. /검사역할에서 변경해 주세요."
                )
            member = await guild.fetch_member(first.author.id)
            held = {role.id for role in member.roles}
            if member.bot or roles[0].id in held:
                return
            missing = [r for r in (*roles[1:], roles[0]) if r.id not in held]
            # 다른 서버 역할을 덮어쓰지 않는다. 중간에 실패해도 재검사로 나머지를 지급할 수 있다.
            await member.add_roles(
                *missing, reason=f"캐릭터 검사 통과 · 글 {first.id}", atomic=True
            )
            return
        except Exception as exc:
            # 판정과 결제까지 끝난 뒤 역할 지급만 실패한 경우 결과는 유지한다.
            reason = (
                str(exc)
                if isinstance(exc, Notice)
                else f"{type(exc).__name__} · 작성자의 서버 가입 상태와 봇 역할 순서를 확인해 주세요."
            )
            log.warning("캐릭터 역할 지급 보류 (%s)", type(exc).__name__)
        try:
            staff = guild.get_channel(self.cfg.staff)
            if staff:
                await staff.send(
                    f"**검사 통과 · 역할 확인 필요**  [신청서](<{first.jump_url}>)\n{reason}\n"
                    "판정은 유지돼요. /검사역할 확인 후 누락된 역할만 수동으로 지급하거나 재검사해 주세요.",
                    allowed_mentions=NO_PINGS,
                )
        except Exception as exc:
            log.warning("역할 누락 안내 실패 (%s)", type(exc).__name__)

    async def review(
        self, interaction, tier: str, *, publish: bool = False, ai=None, bill=None
    ) -> str:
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
                raise Notice("이 신청서의 작성자만 검사할 수 있어요.")

            parts, snapshot = await read_application(thread, first)
            if tier == "오리진":
                return await self.origin(interaction, first, snapshot)

            if not parts:
                raise Notice(
                    "본문과 작성자 댓글에서 신청서 텍스트를 찾지 못했어요. "
                    "글 내용과 봇의 Message Content Intent 설정을 확인해 주세요."
                )

            with reading(interaction.user, thread):
                verdict = await (ai or self.ai).review(
                    thread.id, tier, parts, bill=bill,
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
                    verified = (
                        current == snapshot and self.passed.get(thread.id) is snapshot
                    )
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
            await self.clear_manual(thread.id)
            if not publish:
                if verdict.passed:
                    await self.grant_review_roles(interaction.guild, first)
                return result

            async def announce():
                try:
                    await thread.send(
                        result, allowed_mentions=NO_PINGS, suppress_embeds=True
                    )
                except discord.Forbidden:
                    raise Notice(
                        "검사 결과를 공개하지 못했어요. 봇의 ‘스레드에서 메시지 보내기’ 권한을 확인해 주세요."
                    ) from None

            try:
                if bill is not None:
                    await bill.deliver(announce)
                else:
                    await announce()
            except BaseException:
                if verdict.passed and self.passed.get(thread.id) is snapshot:
                    self.passed.pop(thread.id, None)
                    if not had_check:
                        await latest.remove_reaction(CHECK, bot_user)
                raise
            if verdict.passed and self.passed.get(thread.id) is snapshot:
                await self.grant_review_roles(interaction.guild, first)
            return f"{tier} 캐릭터 검사 결과를 이 게시글에 공개했어요."

    async def origin(self, interaction, first, snapshot: Revision) -> str:
        staff = interaction.guild.get_channel(self.cfg.staff)

        if not isinstance(staff, discord.TextChannel):
            raise Notice(
                "관리실을 찾지 못했어요. "
                "운영진이 STAFF_CHANNEL_ID와 채널 권한을 확인해 주세요."
            )

        now = self.quota.clock()

        while self.sent and next(iter(self.sent.values())) <= now:
            self.sent.popitem(last=False)

        key = digest(
            str(first.id),
            snapshot.signature,
        )

        if key in self.sent:
            raise Notice(
                "이 버전은 이미 관리실에 전달했어요. 운영진의 검토를 기다려 주세요."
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
            "통과 시 스레드 관리 권한이 있는 운영진이 첫 메시지에 ✅를 달아 주세요. "
            "신청서가 바뀌면 다시 검사를 요청해 주세요. "
            "보완이 필요하면 작성자에게 알려 주세요.",
            allowed_mentions=NO_PINGS,
        )

        self.manual[first.id] = snapshot.signature
        self.manual.move_to_end(first.id)
        if self.review_archive:
            self.persisted.discard(first.id)
            try:
                await self.review_archive.queue_review(first.id, snapshot.signature)
                self.persisted.add(first.id)
                if self.manual.get(first.id) != snapshot.signature:
                    await self.review_archive.remove_review(
                        first.id, snapshot.signature
                    )
                    self.persisted.discard(first.id)
            except Exception as exc:
                log.warning(
                    "오리진 대기 저장 실패 (%s) · 이번 실행 중에만 승인 가능",
                    type(exc).__name__,
                )
        elif len(self.manual) > 2048:
            self.manual.popitem(last=False)
        self.sent[key] = now + 600

        if len(self.sent) > 2048:
            self.sent.popitem(last=False)

        return (
            "오리진 신청서 링크를 관리실에 보냈어요. "
            "운영진이 직접 검토할 때까지 기다려 주세요."
        )

    async def ask(
        self, interaction, question: str, *, ai=None, bill=None, publish=False, attachment=None
    ) -> str:
        if interaction.guild_id != self.cfg.guild:
            raise Notice("서버 안에서 질문해 주세요.")

        if not question.strip() or len(question) > 1000:
            raise Notice("질문을 1~1,000자로 입력해 주세요.")

        with self.quota.use(
            interaction.user.id,
            "qa",
        ):
            image = None
            if attachment:
                from operations.photos import prepare
                image = await prepare(attachment)
            # 공개 질문에는 처음부터 이 채널에서 함께 읽을 수 있는 출처만 넣는다.
            private_input = sensitive(question)
            channel = getattr(interaction, "channel", None)
            share = publish and not private_input and channel is not None
            try:
                with reading(interaction.user, channel, personal=not share) as audience:
                    answer = await (ai or self.ai).answer(
                        interaction.user.id, question, bill=bill,
                        **({"photo":image} if image else {}),
                    )
            except Notice as exc:
                if image:
                    raise Notice("사진을 확인하지 못했어요. 이미지 지원 설정을 확인하거나 보이는 문구를 글로 알려 주세요. 사진은 다시 게시하지 않았어요.") from exc
                raise

            result = (
                f"**질문**  {plain(question, 405)}\n\n**답변**  {plain(answer, 1050)}"
            )
            # 모델 출력의 링크는 기존처럼 무효화하고 검증된 Discord 원문만 별도로 붙인다.
            if audience.member_refs:
                for idx, url in enumerate(audience.member_refs):
                    suffix = ("\n-# 회원 자료 참고 · " if not idx else " ") + f"<{url}>"
                    if len((result + suffix).encode("utf-16-le")) > 3800:
                        break
                    result += suffix
            if not publish:
                return result
            if private_input or sensitive(answer):
                return result + "\n\n-# 개인정보가 포함됐을 수 있어 본인에게만 보여요."
            if not share or audience.private_reply:
                return result + "\n\n-# 원본 자료의 열람 범위에 맞춰 본인에게만 보여요."

            async def announce():
                if image:
                    from operations.photos import file
                    await interaction.channel.send(result, file=file(image,"academy-question.jpg"),allowed_mentions=NO_PINGS)
                else:
                    await interaction.channel.send(
                        result, allowed_mentions=NO_PINGS, suppress_embeds=True
                    )

            if bill is not None:
                await bill.deliver(announce)
            else:
                try:
                    await announce()
                except (discord.Forbidden, discord.NotFound):
                    return result + "\n\n-# 이 채널에 게시할 수 없어 본인에게만 답변을 보내요."
            return PublishedAnswer("질문과 답변을 이 채널에 공유했어요.")
