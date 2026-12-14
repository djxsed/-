"""검사·질문 1회당 임시 확보액. 결과 공개가 확인된 경우에만 원장에 반영한다."""

from __future__ import annotations

import asyncio

from ai import Notice

from .rates import Cost, calculate, cash, upper


class WalletNotice(Notice):
    """개인에게만 전달할 지갑·정산 안내."""


async def wallet_call(operation):
    try:
        return await operation
    except Notice as exc:
        raise WalletNotice(str(exc)) from None


class Bill:
    def __init__(self, rp, interaction, model, kind):
        self.rp = rp
        self.uid, self.event = interaction.user.id, interaction.id
        self.model, self.kind = model, kind
        self.fx = rp.opts.fx
        self.sponsored = rp.opts.sponsor == model
        self.held = 0
        self.usage = None
        self.cost = Cost(0, 0)
        self.cache_write = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        if self.held:
            await asyncio.shield(self.rp.db.release(self.uid, self.event))

    async def before(self, payload):
        if self.model != payload["model"] or self.rp.db is None:
            raise WalletNotice("결제 정보를 확인할 수 없어 유료 요청을 중단했어요.")
        if self.sponsored:
            return
        if await wallet_call(self.rp.db.balance(self.uid)) <= 0:
            raise WalletNotice("잔액이 없어요. /충전 하거나 무료 모델을 선택해 주세요.")
        count = await self.rp.engine.estimate(payload, maximum=48000)
        hold = upper(self.model, count, payload["max_output_tokens"], self.fx)
        await wallet_call(self.rp.db.reserve(self.uid, self.event, hold, self.model, self.fx))
        self.held = hold

    async def record(self, usage):
        self.usage = usage
        if self.sponsored:
            await self.rp.account_free(self.kind, self.model, usage)
            return
        cost = calculate(self.model, usage, self.fx)
        if cost.debit > self.held:
            raise WalletNotice(
                "토큰 수가 예약액을 넘어서 결과를 취소했어요. 캐시는 차감하지 않아요."
            )

    async def deliver(self, publish):
        if self.held:
            self.cost = await wallet_call(
                self.rp.db.finish(
                    self.uid,
                    self.event,
                    self.usage,
                    publish,
                    kind="검사" if self.kind == "review" else "질문",
                )
            )
            self.held = 0
        else:
            # 같은 요청의 로컬 캐시, 또는 운영자 부담.
            await publish()
        if self.cache_write:
            self.cache_write()

    def receipt(self):
        if self.usage is None:
            return "기존 결과 재사용 · 0 캐시"
        if self.sponsored:
            return "운영자 지원 · 0 캐시"
        return "개인 사용 " + cash(self.cost.debit)
