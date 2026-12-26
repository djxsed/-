from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta, timezone
from typing import Literal

import asyncpg
import discord
from discord import app_commands as ac

from ai import AI, Notice
from service import NO_PINGS, plain

from .billing import Bill, WalletNotice, wallet_call
from .checkout import Checkout
from .panel import Panel
from .play import LENGTH_LABELS, MAX_ACTORS, MAX_BATCH, MAX_LINES, Engine, Scene, actors
from .providers import FREE_MODEL, FREE_MODELS, OpenRouter
from .rates import MODELS, cash, rate_text
from .storage import Store, WalletMismatch

log = logging.getLogger("academy")
KST = timezone(timedelta(hours=9))


def interval(batch, distinct):
    if not batch:
        return "기본 · 연속 지문 자동 묶기"
    return f"서로 다른 화자 {batch}명마다 1회" if distinct else f"지문 {batch}개마다 1회"


def counting_mode(batch, group, mode):
    if batch is not None and (type(batch) is not int or not 1 <= batch <= MAX_BATCH):
        raise Notice(f"응답간격은 지문 1~{MAX_BATCH}개 중에서 정해 주세요.")
    if mode not in ("지문 수", "화자 수"):
        raise Notice("집계기준을 다시 골라 주세요.")
    if mode == "화자 수" and (not group or not batch):
        raise Notice("화자 수를 쓰려면 주변지문을 켜고 응답간격에 인원수를 입력해 주세요.")
    return mode == "화자 수"


def cast_summary(cast, batch, distinct=False):
    names = " · ".join(f"{a.name}/{a.say}/{a.act}" for a in cast)
    total = sum(a.say + a.act for a in cast)
    mode = interval(batch, distinct)
    return (
        f"{names}\n"
        "-# 이름/대사줄/행동줄 · 하린/2/3은 하린의 대사 2줄과 행동 3줄이에요.\n"
        f"NPC {len(cast)}명 · 합계 {total}줄 · {mode}"
    )


class Roleplay:
    def __init__(self, service, opts, db):
        self.cfg, self.opts, self.db = service.cfg, opts, db
        self.service = service
        self.free = (
            OpenRouter(service.ai.session, self.cfg.openrouter_key, service.ai.rules)
            if self.cfg.openrouter_key
            else None
        )
        self.clients = {FREE_MODEL: self.free} if self.free else {}
        if db is not None and self.cfg.api_key:
            self.clients.update(
                {
                    mid: AI(service.ai.session, self.cfg.api_key, mid, service.ai.rules)
                    for mid in opts.models
                }
            )
        self.engine = Engine(db, service.ai, opts, self.free)
        self.pay = (
            Checkout(db, service.ai.session, opts)
            if db is not None and opts.mode in ("test", "live")
            else None
        )
        self.opening = set()
        self.event_threads = set()
        self.event_archive = None

    @classmethod
    async def open(cls, service, opts):
        db = None
        if opts.dsn:
            try:
                db = await Store.open(service.cfg.guild, opts.dsn, opts.wallet_lock)
            except WalletMismatch:
                log.error(
                    "지갑 잠김 · WALLET_LOCK_ID 불일치. 기존 Supabase 프로젝트와 GUILD_ID를 확인하세요. 새 지갑을 만들지 않았습니다."
                )
            except Exception as exc:  # noqa: BLE001 - DB 장애 시 무료 기능은 계속 제공
                log.error(
                    "Supabase 연결 실패 (%s) · DATABASE_URL, DB 비밀번호, 풀러 및 프로젝트 상태를 확인하고 재배포하세요. 지갑과 유료 모델을 잠급니다.",
                    type(exc).__name__,
                )
        return cls(service, opts, db)

    def require_wallet(self):
        if not self.db:
            raise WalletNotice(
                "지갑 연결이 꺼져 있어요. 입금하지 마세요. 운영진이 Supabase 연결을 확인해야 해요."
            )

    async def select_school(self, command, *, tier=None, question=None):
        if hasattr(self, "ops"):
            return await self.ops.school(command, tier=tier, question=question)
        kind = "review" if tier else "qa"
        heading = (
            f"**{tier} 검사** · 신청서 본문과 작성자 댓글을 전송해요. 결과는 이 글에 공개돼요."
            if tier
            else "**세계관 질문** · 질문을 전송하고 질문과 답변을 질의응답방에 공개해요."
        )

        async def run(i, model, length):
            client = self.clients[model]

            async def request(bill=None):
                if tier:
                    return await self.service.review(i, tier, publish=True, ai=client, bill=bill)
                return await self.service.ask(i, question, publish=True, ai=client, bill=bill)

            if model == FREE_MODEL:
                return await request() + f"\n{FREE_MODEL} · 0 캐시"
            async with Bill(self, i, model, kind) as bill:
                result = await request(bill)
            receipt = bill.receipt()
            if bill.sponsored or bill.usage is None:
                return result + "\n" + MODELS[model] + " · " + receipt
            await self.personal_receipt(i, receipt)
            return result + "\n" + MODELS[model]

        view = Panel(self, command, kind, heading, run)
        if tier:
            await command.response.edit_message(
                content=view.text(), view=view, allowed_mentions=NO_PINGS
            )
        else:
            await command.response.send_message(
                view.text(), view=view, ephemeral=False, allowed_mentions=NO_PINGS
            )

    @staticmethod
    async def personal_receipt(i, text):
        try:
            await i.followup.send(text, ephemeral=True, allowed_mentions=NO_PINGS)
        except (discord.HTTPException, OSError, TimeoutError):
            log.warning("개인 영수증 전송 실패 · /캐시 내역에서 확인")

    async def account_free(self, kind, model, usage):
        try:
            async with asyncio.timeout(4):
                await self.db.free_cost(kind, model, usage, self.opts.fx)
        except (
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            OSError,
            TimeoutError,
            TypeError,
            ValueError,
            OverflowError,
        ) as exc:
            log.warning("무료 기능 운영비 기록 실패 (%s)", type(exc).__name__)

    async def close(self):
        await self.engine.close()
        if self.db:
            await self.db.pool.close()

    def install(self, tree, server):
        for name, description, callback in (
            (
                "역극",
                "이 글에서 NPC 역극 시작 · 서버 설정에 따라 자동 또는 직접 모델 선택",
                self.start,
            ),
            (
                "역극수정",
                "시작자 전용 · 현재 역극의 모델과 분량, NPC, 설정, 응답간격을 수정합니다",
                self.revise,
            ),
            ("종료", "이 글의 NPC 역극과 대기 중인 응답을 종료합니다", self.end),
            (
                "기억",
                "진행 중인 장면의 기억 노트를 보거나 고정 메모를 바꿉니다",
                self.memory,
            ),
            ("요금", "모델별 캐시 단가와 사용 방법을 확인합니다", self.prices),
            (
                "무료진단",
                "운영진 전용 · 생성 없이 무료 모델 연결과 이 글의 역극 상태를 확인합니다",
                self.diagnose,
            ),
            ("캐시", "내 잔액·충전 주문·사용 내역을 확인합니다", self.wallet),
            ("충전", "내 계정에 유료 모델용 캐시를 충전합니다", self.order),
            (
                "입금확인",
                "관리실 전용 · 은행 앱에서 입금 확인 후 충전을 승인합니다",
                self.approve,
            ),
            (
                "입금반환",
                "관리실 전용 · 직접 전액 반환한 계좌 주문의 캐시를 회수합니다",
                self.reverse,
            ),
            (
                "운영비",
                "관리실 전용 · 역극 원가와 캐검·질문 운영비를 확인합니다",
                self.totals,
            ),
        ):
            tree.command(name=name, description=description, guild=server)(callback)
        if self.pay:
            tree.command(
                name="결제동기화",
                description="관리실 전용 · 토스 승인·취소를 다시 조회합니다",
                guild=server,
            )(self.sync)

    def check(self, i):
        if i.guild_id != self.cfg.guild:
            raise Notice("지정한 서버에서만 사용할 수 있어요.")

    def admin(self, i):
        self.check(i)
        from operations.access import in_management

        if not in_management(i, self.cfg) or i.user.id not in {
            i.guild.owner_id,
            *self.opts.managers,
        }:
            raise Notice(
                "서버장과 지정된 정산 담당자만 관리실 또는 관리 카테고리에서 사용할 수 있어요."
            )
        self.require_wallet()

    def scene(self, i, allow_staff=False):
        self.check(i)
        s = self.engine.scenes.get(i.channel_id)
        if not s:
            raise Notice("이 글에서 진행 중인 역극이 없어요.")
        if s.owner != i.user.id and not (allow_staff and i.permissions.manage_threads):
            raise Notice("역극을 시작한 본인만 이 기능을 쓸 수 있어요.")
        return s

    def scene_picture(self, value):
        from .artwork import picture_option

        pics = getattr(self.engine, "pictures", None)
        return picture_option(value, pics.events.api.photos if pics else {})

    @ac.rename(
        names="이름",
        setting="설정",
        say="대사줄",
        act="행동줄",
        group="주변지문",
        batch="응답간격",
        mode="집계기준",
    )
    @ac.describe(
        names=f"최대 {MAX_ACTORS}명 · 쉼표로 구분 · 이름/대사줄/행동줄 예시 하린/2/3은 대사 2줄, 행동 3줄 · 전체 합계 {MAX_LINES}줄까지",
        setting="장소·상황·성격·말투 등. 기존 포스트는 읽지 않아요",
        say="이름만 쓴 NPC의 대사 줄 수 · 기본 1줄 · 전체 대사와 행동 합계 24줄까지",
        act="이름만 쓴 NPC의 행동 줄 수 · 기본 1줄 · 전체 대사와 행동 합계 24줄까지",
        batch=f"1~{MAX_BATCH} 입력 · 마지막 NPC 답변 이후부터 집계 · 시간 제한 없음 · 생략 시 연속 지문 자동 묶기",
        mode="기본은 지문 수 · 화자 수는 같은 화자를 한 번만 세요. Tupperbox는 캐릭터별로 구분해요.",
        group="기본 켜짐 · 다른 유저와 Tupperbox에도 답해요. 유료는 시작자가 부담해요. 끄면 본인 일반 글만 사용",
    )
    @ac.describe(지문사진="자동, 없음, 분류, 승인 사진 번호 또는 등록 주소", 지문양식="직접 선택 시 설정란의 양식 적용", 들여쓰기="문장 앞 공백 수 · 0은 끄기")
    async def start(
        self,
        i: discord.Interaction,
        names: ac.Range[str, 1, 200],
        setting: ac.Range[str, 1, 1300],
        say: ac.Range[int, 0, MAX_LINES] = 1,
        act: ac.Range[int, 0, MAX_LINES] = 1,
        group: bool = True,
        batch: ac.Range[int, 1, MAX_BATCH] | None = None,
        mode: Literal["지문 수", "화자 수"] = "지문 수",
        지문사진: str = "자동",
        지문양식: Literal["기본", "자동", "직접"] = "기본",
        들여쓰기: ac.Range[int, 0, 8] = 1,
    ):
        self.check_forum(i)
        layout = {"scene_art":self.scene_picture(지문사진), "style_mode":지문양식, "indent":들여쓰기}
        if not setting.strip():
            raise Notice("장면과 배역 설정을 한 줄 이상 입력해 주세요.")
        distinct = counting_mode(batch, group, mode)
        cast = actors(names, say, act)
        info = cast_summary(cast, batch, distinct)
        scope = (
            "모든 참여자와 Tupperbox 등 웹훅의 새 지문에 답해요."
            if group
            else "혼자 진행 · 본인 일반 채팅만 사용해요. 웹훅은 제외돼요."
        )
        heading = f"**NPC 역극**　{info}\n{scope} 시작 전 글은 읽지 않아요.\n설정은 모델로 전송돼요. /기억 내용과 답변은 공개돼요."

        async def run(button, model, length):
            return await self.begin(
                button, model, cast, setting.strip(), group, length, batch, distinct, **layout
            )

        if hasattr(self, "ops") and self.ops.router.auto("npc"):
            await i.response.defer(thinking=True)
            chosen = self.ops.router.default("npc")
            self.ops.router.client("npc", chosen)
            text = await self.begin(
                i,
                chosen if chosen in MODELS else FREE_MODEL,
                cast,
                setting.strip(),
                group,
                "중",
                batch,
                distinct,
                automatic=True, **layout,
            )
            return await i.edit_original_response(
                content=text, allowed_mentions=NO_PINGS
            )
        view = Panel(self, i, "npc", heading, run, group=group)
        await i.response.send_message(
            view.text(), view=view, ephemeral=False, allowed_mentions=NO_PINGS
        )

    def check_forum(self, i):
        self.check(i)
        ch = i.channel
        if (
            not isinstance(ch, discord.Thread)
            or ch.parent_id not in self.opts.forums
            or not isinstance(ch.parent, discord.ForumChannel)
        ):
            raise Notice("도시·학교·AML 등 지정된 역극 포럼의 개별 글에서 실행해 주세요.")
        if ch.id in self.event_threads:
            raise Notice("이벤트 전용 포스트예요. 접수 시간에 바로 지문을 보내 주세요.")
        if ch.id in self.opening or ch.id in self.engine.scenes:
            raise Notice("이 글에는 진행 중인 역극이 있어요. 먼저 /종료 해 주세요.")

    async def begin(
        self,
        i,
        model,
        cast,
        setting,
        group,
        length,
        batch=None,
        distinct=False,
        automatic=False,
        *, scene_art="자동", style_mode="기본", indent=1,
    ):
        self.check_forum(i)
        ch = i.channel
        if model not in self.clients:
            raise Notice("사용할 수 없는 모델이에요.")
        self.opening.add(ch.id)
        try:
            if self.event_archive and await self.event_archive.owner(ch.id):
                raise Notice("이벤트에서 사용 중인 장소예요.")
            free = model == FREE_MODEL
            if not free and not automatic:
                self.require_wallet()
                if await wallet_call(self.db.balance(i.user.id)) <= 0:
                    raise WalletNotice(
                        "잔액이 없어요. /충전 후 다시 시작하거나 무료 모델을 선택해 주세요."
                    )
            rid, record_channel = (
                await self.event_archive.begin_npc()
                if self.event_archive
                else (i.id, 0)
            )
            recording = (
                f"종료 시 줄거리·캐릭터 이름이 <#{record_channel}>에 게시돼요.\n"
                if record_channel
                else ""
            )
            place = self.opts.forums[ch.parent_id] or ch.parent.name
            provider = (
                "서버 지정 AI"
                if automatic
                else "OpenRouter와 모델 제공사"
                if free
                else "OpenAI"
            )
            info = cast_summary(cast, batch, distinct)
            scope = (
                "모든 참여자와 Tupperbox 등 웹훅의 새 지문에 답해요."
                if group
                else "시작자의 일반 채팅에만 답해요. 웹훅은 제외돼요."
            )
            posted = await ch.send(
                f"**NPC 역극 시작** · #{rid}\n{info}\n{recording}"
                f"{scope} 지문은 {provider}로 전송돼요. 제외할 글은 //로 시작하세요.\n"
                + (
                    "진행 설정과 기억은 재시작을 위해 종료 전까지 저장해요.\n"
                    if self.event_archive
                    else ""
                )
                + f"시작자 <@{i.user.id}> · /기억 공개 · /역극수정 으로 변경 · /종료 로 끝내세요.",
                allowed_mentions=NO_PINGS,
            )
            start_id = posted.id if type(getattr(posted, "id", None)) is int else i.id
            scene = Scene(
                ch,
                i.user.id,
                max(start_id, i.id),
                model,
                place,
                cast,
                setting,
                group=group,
                batch=batch,
                distinct=distinct,
                length=length,
                rid=rid,
                record_channel=record_channel,
                automatic=automatic, scene_art=scene_art, style_mode=style_mode, indent=indent,
            )
            scene.track(posted)
            for ident in (
                getattr(i, "application_id", None),
                getattr(getattr(i.guild, "me", None), "id", None),
            ):
                if type(ident) is int:
                    scene.bot_ids.add(ident)
            if hasattr(self, "ops"):
                await self.ops.save_scene(scene)
            self.engine.scenes[ch.id] = scene
            name = FREE_MODEL if free else MODELS[model]
            log.info(
                "역극 시작 · %s · %s · 첫 지문 대기",
                name,
                "전체" if group else "혼자",
            )
            payment = (
                "개인 차감 없음" if automatic else "0 캐시" if free else "시작자 부담"
            )
            mode = interval(batch, distinct)
            return f"**{name} · 분량 {LENGTH_LABELS[length]} · {payment}**\n{mode} · NPC 답변은 세지 않아요. /역극수정 으로 바꿀 수 있어요."
        finally:
            self.opening.discard(ch.id)

    @ac.rename(
        names="이름",
        setting="설정",
        say="대사줄",
        act="행동줄",
        group="주변지문",
        batch="응답간격",
        mode="집계기준",
    )
    @ac.describe(
        names="전체 명단 교체 · 쉼표로 구분 · 이름/대사줄/행동줄 · 생략하면 현재 명단 유지",
        setting="장소·상황·성격 등 기존 설정 전체를 교체해요. 생략하면 그대로 유지해요.",
        say="모든 NPC의 대사 줄 수 변경 · 이름 뒤에 직접 지정한 줄 수가 우선해요.",
        act="모든 NPC의 행동 줄 수 변경 · 이름 뒤에 직접 지정한 줄 수가 우선해요.",
        group="켜면 모두와 Tupperbox, 끄면 시작자의 일반 지문만 사용해요.",
        batch=f"1~{MAX_BATCH} 입력 · 0은 연속 지문 자동 묶기로 복귀 · 생략하면 현재 간격 유지",
        mode="지문 수는 매 지문을 세고, 화자 수는 한 차례에 같은 화자를 한 번만 세요.",
    )
    @ac.describe(지문사진="자동, 없음, 분류, 승인 사진 번호 또는 등록 주소", 지문양식="직접 선택 시 설정란의 양식 적용", 들여쓰기="문장 앞 공백 수 · 0은 끄기")
    async def revise(
        self,
        i: discord.Interaction,
        names: ac.Range[str, 1, 200] | None = None,
        setting: ac.Range[str, 1, 1300] | None = None,
        say: ac.Range[int, 0, MAX_LINES] | None = None,
        act: ac.Range[int, 0, MAX_LINES] | None = None,
        group: bool | None = None,
        batch: ac.Range[int, 0, MAX_BATCH] | None = None,
        mode: Literal["지문 수", "화자 수"] | None = None,
        지문사진: str | None = None,
        지문양식: Literal["기본", "자동", "직접"] | None = None,
        들여쓰기: ac.Range[int, 0, 8] | None = None,
    ):
        scene = self.scene(i)
        picture = self.scene_picture(지문사진) if 지문사진 else scene.scene_art
        version = scene.revision
        group = scene.group if group is None else group
        batch = scene.batch if batch is None else (batch or None)
        if mode is None:
            mode = "화자 수" if scene.distinct and batch and group else "지문 수"
        distinct = counting_mode(batch, group, mode)
        if names is None:
            names = ",".join(a.name for a in scene.cast)
        cast = actors(names, say, act, scene.cast)
        next_setting = scene.setting if setting is None else setting.strip()
        if not next_setting:
            raise Notice("장면과 배역 설정을 한 줄 이상 입력해 주세요.")
        scope = "모두와 Tupperbox" if group else "시작자의 일반 지문만"
        status = "설정 유지" if setting is None else "새 설정으로 교체"
        heading = (
            f"**역극 수정**　{cast_summary(cast, batch, distinct)}\n"
            f"{scope} · {status} · 대기 지문 {len(scene.queue)}개\n"
            "모델과 분량을 고른 뒤 **변경 적용**을 눌러 주세요. 기억은 유지돼요."
        )

        async def apply(button, model, length):
            # 기존 응답의 모델·단가·출력 형식이 중간에 바뀌지 않도록 전송과 정산까지 기다린다.
            async with scene.turn_lock:

                def check_current():
                    if (
                        self.scene(button) is not scene
                        or not scene.active
                        or scene.revision != version
                    ):
                        raise Notice(
                            "이미 다른 설정이나 장면으로 바뀌었어요. /역극수정 을 다시 열어 주세요."
                        )

                check_current()
                if model not in self.clients or length not in LENGTH_LABELS:
                    raise Notice("사용 가능한 모델과 분량을 다시 골라 주세요.")
                if model != FREE_MODEL and not scene.automatic:
                    self.require_wallet()
                    if await wallet_call(self.db.balance(button.user.id)) <= 0:
                        raise WalletNotice(
                            "잔액이 없어 설정을 바꾸지 않았어요. /충전 후 다시 시도해 주세요."
                        )
                    check_current()
                reset = model != scene.model or group != scene.group
                if reset:
                    # 이전 모델이나 참여 범위로 받은 지문을 새 설정으로 결제하지 않는다.
                    scene.queue.clear()
                    scene.last_id = max(scene.last_id, button.id)
                scene.model, scene.length, scene.cast = model, length, cast
                scene.setting, scene.group = next_setting, group
                scene.scene_art = picture
                scene.style_mode = 지문양식 or scene.style_mode
                if 들여쓰기 is not None:
                    scene.indent = 들여쓰기
                scene.batch, scene.distinct = batch, distinct
                scene.revision += 1
                if hasattr(self, "ops"):
                    await self.ops.save_scene(scene)
                scene.progress = scene.progress_text()
                self.engine.schedule(scene)
                name = FREE_MODEL if model == FREE_MODEL else MODELS[model]
                pending = "대기 지문을 비우고 새로 세요." if reset else scene.progress_text()
                return (
                    f"**역극 변경 완료**　{name} · 분량 {LENGTH_LABELS[length]}\n"
                    f"{cast_summary(cast, batch, distinct)}\n{scope} · {status} · {pending}"
                )

        if scene.automatic:
            await i.response.defer(thinking=True)
            text = await apply(i, scene.model, scene.length)
            return await i.edit_original_response(
                content=text, allowed_mentions=NO_PINGS
            )
        view = Panel(self, i, "npc", heading, apply, group=group, editing=scene)
        await i.response.send_message(
            view.text(), view=view, ephemeral=False, allowed_mentions=NO_PINGS
        )

    async def end(self, i: discord.Interaction):
        s = self.scene(i, True)
        await i.response.defer(ephemeral=False, thinking=True)
        result = await self.engine.end(s, self.event_archive)
        await i.edit_original_response(
            content=f"**NPC 역극 종료 · #{s.rid or s.start}** · {s.turns}회 응답 · 이후 지문은 읽지 않아요.\n{result}".strip(),
            allowed_mentions=NO_PINGS,
        )
        if s.owner == i.user.id and s.spent:
            await self.personal_receipt(i, f"이 장면에서 사용한 금액 · {cash(s.spent)}")

    @ac.rename(note="고정메모")
    @ac.describe(
        note="내용은 공개됩니다. 생략하면 현재 기억 확인. 새 메모로 기존 메모를 교체합니다. 지우려면 '삭제' 입력"
    )
    async def memory(self, i: discord.Interaction, note: ac.Range[str, 1, 500] | None = None):
        s = self.scene(i)
        if note is not None:
            s.pinned = "" if note.strip() == "삭제" else note.strip()
            if hasattr(self, "ops"):
                await self.ops.save_scene(s)
        await i.response.send_message(
            f"**고정 메모**\n{plain(s.pinned, 660) or '없음'}\n\n**자동 기억**\n{plain(s.note, 660) or '첫 답변 후 기록해요.'}\n"
            f"\n응답 {s.turns}회 · 분량 {LENGTH_LABELS[s.length]}"
            + f" · {s.progress_text()} · /역극수정",
            allowed_mentions=NO_PINGS,
            ephemeral=False,
            suppress_embeds=True,
        )

    async def prices(self, i: discord.Interaction):
        self.check(i)
        lines = [
            "**직접 선택 역극 요금**",
            "검사와 질문은 서버 지정 모델로 즉시 처리되며 개인 차감이 없어요.",
        ]
        if self.free:
            lines.append(f"{FREE_MODEL} · 0 캐시 · 혼잡하면 다른 무료 모델로 자동 전환해요.")
        if not self.db or not self.cfg.api_key:
            lines.append("유료 모델 연결 대기 중 · 입금하지 마세요.")
        else:
            lines.append(
                f"\n**유료 모델 · 100만 토큰당 USD**　1캐시 = 1원 · $1 = {self.opts.fx:,}캐시 · 원가 × 1.1"
            )
            for m in self.opts.models:
                lines.append(f"**{MODELS[m]}**\n{rate_text(m)}")
            lines.append(
                "\n선택한 모델에 보낸 설정과 기억, 출력과 추론도 포함돼요. 실제 사용량으로 정산해요."
            )
            if self.opts.sponsor:
                lines.append(
                    f"{MODELS[self.opts.sponsor]} 검사·질문은 운영자가 부담해요."
                )
        await i.response.send_message("\n".join(lines), ephemeral=False, allowed_mentions=NO_PINGS)

    async def diagnose(self, i: discord.Interaction):
        self.check(i)
        if (
            i.user.id not in (i.guild.owner_id, *self.opts.managers)
            and not i.permissions.manage_guild
        ):
            raise Notice(
                "서버장, 서버 관리 권한이 있는 운영진 또는 지정 담당자만 진단할 수 있어요."
            )
        await i.response.defer(ephemeral=False, thinking=True)
        result = (
            await self.free.diagnose() if self.free else "OPENROUTER_API_KEY가 등록되지 않았어요."
        )
        if self.free:
            result += f"\n무료 모델 자동 전환 · {len(FREE_MODELS)}종 등록 · 일시 대기 {self.free.waiting()}종"
        scene = self.engine.scenes.get(i.channel_id)
        if not scene:
            state = "진행 중인 장면 없음 · /역극 에서 모델을 고르고 시작 버튼까지 눌러 주세요."
        else:
            model = FREE_MODEL if scene.model == FREE_MODEL else MODELS[scene.model]
            group = "전체 · 웹훅 포함" if scene.group else "시작자 일반 채팅만"
            state = f"{model} · {group} · {scene.progress}"
        await i.edit_original_response(
            content=f"**무료 연결 진단**\n{result}\n**이 글**　{state}\n생성 요청과 캐시 차감은 없어요. 공급사 혼잡은 실제 요청 때 확인할 수 있어요.",
            allowed_mentions=NO_PINGS,
        )

    async def wallet(self, i: discord.Interaction):
        self.check(i)
        self.require_wallet()
        await i.response.defer(ephemeral=True, thinking=True)
        b, h, rows, orders = await self.db.history(i.user.id)
        lines = [f"**사용 가능 {cash(b - h)}** · 예약 중 {cash(h)}"]
        for r in orders:
            lines.append(
                f"대기 {r['memo']} · {r['won']:,}원 · {r['channel']} (같은 금액과 방식으로 다시 열기)"
            )
        lines.append("\n**최근 내역 · 한국 시간**")
        for r in rows:
            data = json.loads(r["data"])
            usage = data.get("usage", {})
            desc = (
                data.get("memo", "")
                if not usage
                else f"{MODELS.get(data.get('model'), '유료 모델')} · 입력 {usage['input_tokens']:,} / 출력 {usage['output_tokens']:,}"
            )
            lines.append(
                f"{r['created'].astimezone(KST):%m/%d %H:%M}  {r['kind']}  {cash(r['delta'])}  {desc}"
            )
        await i.edit_original_response(
            content="\n".join(lines) if rows else "\n".join(lines) + "\n아직 내역이 없어요."
        )

    @ac.rename(won="금액", method="방식")
    @ac.describe(
        won="1,000원~50,000원 · 1원당 1캐시",
        method="직접 입금은 운영진 확인 후 지급, 토스는 승인 후 자동 반영",
    )
    async def order(
        self,
        i: discord.Interaction,
        won: ac.Range[int, 1000, 50000],
        method: Literal["직접입금", "토스결제"] | None = None,
    ):
        self.check(i)
        self.require_wallet()
        if not self.cfg.api_key:
            raise Notice("유료 모델이 준비될 때까지 충전할 수 없어요.")
        bank = method == "직접입금" or (method is None and bool(self.opts.bank))
        if (bank and not self.opts.bank) or (
            method is None and not self.opts.bank and not self.pay
        ):
            raise Notice(
                "직접입금 계좌가 등록되지 않았어요. 운영진이 Render의 NPC_BANK_INFO에 은행명·계좌번호·예금주를 넣고 재배포해야 해요."
            )
        if not bank and not self.pay:
            hint = (
                "방식에서 직접입금을 선택해 주세요."
                if self.opts.bank
                else "운영진에게 문의해 주세요."
            )
            raise Notice("토스결제가 꺼져 있어요. " + hint)
        await i.response.defer(ephemeral=True, thinking=True)
        r, new = await self.db.order(i.user.id, won, "bank" if bank else self.opts.mode)
        if bank:
            memo = r["memo"]
            await i.edit_original_response(
                content=f"**직접 입금 · {won:,}원 → {won:,} 캐시**\n{self.opts.bank}\n"
                f"받는 분 통장에 표시될 이름을 `{memo}`로 바꿔 정확한 금액을 한 번만 보내 주세요.\n"
                "운영진의 실입금 확인 후 충전돼요. 이미 보냈다면 재송금하지 말고 /캐시 로 확인하세요. "
                "24시간이 지난 주문은 새로 신청하세요.",
                allowed_mentions=NO_PINGS,
            )
            if new:
                staff = i.guild.get_channel(self.cfg.staff)
                if staff:
                    try:
                        await staff.send(
                            f"**직접 입금 신청** · <@{i.user.id}> · {won:,}원 · `{memo}`\n"
                            "아직 입금이 확인되지 않았어요. 은행 앱에서 표시 이름과 금액을 확인한 뒤 /입금확인 을 실행하세요.",
                            allowed_mentions=NO_PINGS,
                        )
                    except discord.HTTPException:
                        log.warning("충전 주문 관리실 알림 실패")
            return
        view = discord.ui.View(timeout=None)
        view.add_item(
            discord.ui.Button(
                label="결제창 열기", url=self.opts.base_url + "/pay/order/" + r["oid"]
            )
        )
        label = (
            "**테스트 모드 · 실제 결제 및 캐시 지급 없음**"
            if self.opts.mode == "test"
            else f"**{won:,}원 → {won:,} 캐시**"
        )
        await i.edit_original_response(
            content=f"{label}\n주문번호 `{r['memo']}` · 결제창은 최초 발급 후 20분간 유효합니다. "
            "링크를 다른 사람에게 공유하지 마세요.",
            view=view,
        )

    @ac.rename(memo="주문번호", amount="실입금액")
    @ac.describe(
        memo="은행 입금 내역에 표시된 N으로 시작하는 주문번호",
        amount="은행에서 실제로 확인한 입금액",
    )
    async def approve(self, i: discord.Interaction, memo: str, amount: ac.Range[int, 1000, 50000]):
        self.admin(i)
        await i.response.defer(ephemeral=True, thinking=True)
        uid = await self.db.bank_approve(memo, amount, i.user.id)
        await i.edit_original_response(
            content=f"<@{uid}> 계정에 {amount:,}캐시를 충전했어요.", allowed_mentions=NO_PINGS
        )

    @ac.rename(memo="주문번호", confirmation="확인")
    async def reverse(
        self, i: discord.Interaction, memo: str, confirmation: Literal["은행에서 전액 반환 완료"]
    ):
        self.admin(i)
        await i.response.defer(ephemeral=True, thinking=True)
        uid = await self.db.bank_reverse(memo, i.user.id)
        await i.edit_original_response(
            content=f"<@{uid}> 계정의 해당 충전 캐시를 회수했어요. 은행 송금은 봇이 처리하지 않습니다.",
            allowed_mentions=NO_PINGS,
        )

    @ac.rename(memo="주문번호")
    async def sync(self, i: discord.Interaction, memo: str):
        self.admin(i)
        await i.response.defer(ephemeral=True, thinking=True)
        amount = await self.pay.sync(await self.db.by_memo(memo))
        await i.edit_original_response(
            content=f"결제사 기준 잔여 승인액 {amount:,}원 · {self.opts.mode}"
        )

    async def totals(self, i: discord.Interaction):
        self.admin(i)
        await i.response.defer(ephemeral=True, thinking=True)
        t = await self.db.totals()
        event_cost = t.get("event", 0)
        other = t.get("operations", 0)
        left = t["support"] - t["qa"] - t["review"] - event_cost - other
        flag = "보호 중" if self.opts.wallet_lock else "Render에 등록 권장"
        await i.edit_original_response(
            content=f"**기록 시작부터 누적한 예상 운영비**\n"
            f"역극 원가 {cash(t['npc'])} · 유료 검사·질문 원가 {cash(t['paid_help'])}\n전체 가산분 {cash(t['support'])}\n"
            f"운영자 지원 검사 {cash(t['review'])} · 질문 {cash(t['qa'])} · 이벤트 {cash(event_cost)} · 기타 운영 {cash(other)} · 차액 {cash(left)}\n"
            f"가격 미확인 {t['unknown']}건 · 결제 수수료, 세금, 실패 호출 등은 별도예요."
            + f"\n지갑 보호 코드 WALLET_LOCK_ID · {flag}\n{self.db.lock_id}"
            + (
                f"\n\n토스 웹훅 등록 주소 · 외부 공유 금지\n`{self.pay.hook_url}`"
                if self.pay
                else ""
            )
        )
