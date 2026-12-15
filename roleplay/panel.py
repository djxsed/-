"""공개 선택 화면. 신청자만 버튼을 조작할 수 있다. 모델을 바꿔도 확인 전에는 호출하지 않는다."""

from __future__ import annotations

import asyncio
import logging

import discord

from ai import Notice
from service import NO_PINGS

from .billing import WalletNotice
from .play import LENGTH_LABELS, LENGTHS
from .providers import FREE_MODEL
from .rates import MODELS, calculate, cash

log = logging.getLogger("academy")


class Choice(discord.ui.Button):
    def __init__(self, name, value, label, row, style=discord.ButtonStyle.secondary):
        super().__init__(label=label, row=row, style=style)
        self.name, self.value = name, value

    async def callback(self, interaction):
        await self.view.choose(interaction, self.name, self.value)


class Panel(discord.ui.View):
    def __init__(self, rp, command, kind, heading, action, *, group=False, editing=None):
        super().__init__(timeout=150)
        self.rp, self.command, self.kind = rp, command, kind
        self.heading, self.action = heading, action
        self.group = group
        self.owner = (command.guild_id, command.channel_id, command.user.id)
        self.model = FREE_MODEL if rp.free else None
        self.length = "중"
        self.editing = editing is not None
        if self.editing:
            self.previous_model = editing.model
            self.previous_group = editing.group
            self.model = editing.model if editing.model in rp.clients else None
            self.length = editing.length
        self.done = False
        self.lock = asyncio.Lock()
        self.models = tuple(rp.clients)
        if not self.models:
            raise Notice("사용할 모델이 없어요. 운영진이 API 키와 Supabase 연결을 확인해 주세요.")
        self.refresh()

    def sponsored(self, model):
        return self.kind != "npc" and model == self.rp.opts.sponsor

    @property
    def paid(self):
        return self.model not in (None, FREE_MODEL) and not self.sponsored(self.model)

    def refresh(self):
        self.clear_items()
        for model in self.models:
            if model == FREE_MODEL:
                label = FREE_MODEL
            else:
                label = ("지원 · " if self.sponsored(model) else "") + MODELS[model]
            style = (
                discord.ButtonStyle.primary
                if model == self.model
                else discord.ButtonStyle.secondary
            )
            self.add_item(Choice("model", model, label, 0 if model == FREE_MODEL else 1, style))
        if self.kind == "npc":
            for key, name in LENGTH_LABELS.items():
                self.add_item(
                    Choice(
                        "length",
                        key,
                        name,
                        2,
                        discord.ButtonStyle.primary
                        if key == self.length
                        else discord.ButtonStyle.secondary,
                    )
                )
        verb = {"npc": "역극 시작", "review": "검사", "qa": "질문"}[self.kind]
        if self.editing:
            verb = "변경 적용"
        label = ("캐시 사용 동의 · " if self.paid else "0 캐시 · ") + verb
        if self.paid and self.kind == "npc" and self.group:
            label = "모두의 지문에 내 캐시 사용 동의 · " + ("변경 적용" if self.editing else "시작")
        button = Choice(
            "confirm",
            (self.model, self.length),
            label if self.model else "모델을 골라 주세요",
            3,
            discord.ButtonStyle.success,
        )
        button.disabled = self.model is None
        self.add_item(button)
        self.add_item(Choice("cancel", None, "취소", 3))

    def text(self):
        lines = [self.heading, ""]
        if self.editing:
            if self.model != self.previous_model or self.group != self.previous_group:
                lines.append(
                    "**모델 또는 주변지문 변경 시 미응답 지문은 비우고 새로 세요.** 기존 기억과 최근 장면은 선택한 모델에 전달돼요."
                )
            else:
                lines.append(
                    "대기 지문을 유지해요. 간격을 줄이면 모아 둔 지문으로 바로 답할 수 있어요."
                )
            lines.append(
                "적용 전까지 기존 설정으로 진행해요. 생성 중인 답변은 기존 설정과 요금으로 마쳐요."
            )
        if self.model == FREE_MODEL:
            lines.extend(
                [
                    f"**{FREE_MODEL}**　0 캐시",
                    "OpenRouter가 혼잡하면 다른 무료 모델에 같은 내용을 보내요. 유료 전환은 없어요.",
                ]
            )
        elif self.model:
            name = MODELS[self.model]
            if self.sponsored(self.model):
                lines.append(f"**운영자 지원 · {name}**　0 캐시 · OpenAI로 전송해요.")
            else:
                fx = self.rp.opts.fx
                example = calculate(self.model, {"input_tokens": 800, "output_tokens": 300}, fx)
                lines += [
                    f"**유료 · {name}**　OpenAI에 전송하고 내 캐시로 결제해요.",
                    f"예시　입력 800토큰과 출력 300토큰에 **{cash(example.debit)}** · 자세한 단가는 /요금",
                    "예상 최대액을 잠시 확보한 뒤 실제 사용량으로 정산해요.",
                ]
                if self.kind == "npc":
                    lines.append(
                        "**다른 사람과 웹훅의 지문에도 답변마다 시작자의 캐시가 차감돼요.** 끝나면 /종료 하세요."
                        if self.group
                        else "시작자 본인 지문에만 답하고 캐시를 차감해요. 끝나면 /종료 하세요."
                    )
                else:
                    lines.append("이번 1회만 결제해요. 저장된 동일 결과를 재사용하면 0캐시예요.")
        else:
            lines.append("모델을 누르면 사용 전에 요금을 볼 수 있어요.")
        if self.kind == "npc":
            lines += [
                "",
                f"답변 분량　**{LENGTH_LABELS[self.length]}** · 한 줄 최대 약 {LENGTHS[self.length][0]}자. 대사·행동 줄 수는 유지해요.",
            ]
        return "\n".join(lines)

    async def interaction_check(self, i):
        if (i.guild_id, i.channel_id, i.user.id) != self.owner:
            await i.response.send_message("처음 신청한 사람만 선택할 수 있어요.", ephemeral=False)
            return False
        return True

    async def choose(self, i, name, value):
        async with self.lock:
            if self.done or (name == "confirm" and value != (self.model, self.length)):
                await i.response.send_message(
                    "이미 처리했거나 선택이 바뀌었어요. 최신 화면을 확인하세요.", ephemeral=False
                )
                return
            if name in ("model", "length"):
                if name == "model" and value in self.models:
                    self.model = value
                elif name == "length" and value in LENGTHS and self.kind == "npc":
                    self.length = value
                else:
                    raise Notice("선택 항목을 다시 확인해 주세요.")
                self.refresh()
                await i.response.edit_message(
                    content=self.text(), view=self, allowed_mentions=NO_PINGS
                )
                return
            self.done = True
            self.stop()
            if name == "cancel":
                await i.response.edit_message(
                    content="변경을 취소했어요. 현재 역극은 그대로 이어져요."
                    if self.editing
                    else "취소했어요. 캐시는 사용하지 않았어요.",
                    view=None,
                )
                return
            if name != "confirm" or self.model not in self.models:
                raise Notice("모델을 선택해 주세요.")
            await i.response.edit_message(
                content="진행 중인 답변이 있다면 마친 뒤 변경할게요."
                if self.editing
                else "선택한 설정으로 처리하고 있어요…",
                view=None,
            )
        result = await self.action(i, self.model, self.length)
        await i.edit_original_response(content=result, view=None, allowed_mentions=NO_PINGS)

    async def on_error(self, i, error, item):
        if isinstance(error, Notice):
            message = str(error)
        else:
            log.warning("선택 처리 중 오류 (%s)", type(error).__name__)
            message = "처리를 마치지 못했어요. 채널 권한과 연결을 확인해 주세요."
            if self.paid:
                message += " 재시도 전 /캐시 로 내역을 확인하세요."
        if isinstance(error, WalletNotice):
            # 개인 지갑 정보는 공개 패널을 수정할 때 포함하지 않는다.
            if not i.response.is_done():
                return await i.response.send_message(
                    message, ephemeral=True, allowed_mentions=NO_PINGS
                )
            await i.edit_original_response(
                content="유료 요청을 진행하지 못했어요. 신청자에게 안내했어요.",
                view=None,
                allowed_mentions=NO_PINGS,
            )
            await i.followup.send(message, ephemeral=True, allowed_mentions=NO_PINGS)
            return
        if i.response.is_done():
            await i.edit_original_response(content=message, view=None, allowed_mentions=NO_PINGS)
        else:
            await i.response.send_message(message, ephemeral=False, allowed_mentions=NO_PINGS)

    async def on_timeout(self):
        if not self.done:
            self.done = True
            try:
                await self.command.edit_original_response(
                    content="선택 시간이 끝났어요. 다시 명령을 입력해 주세요.", view=None
                )
            except discord.HTTPException:
                pass
