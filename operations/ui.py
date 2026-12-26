"""개인 응답 페이지와 관리실 설정 요약."""

import discord
from service import NO_PINGS
from roleplay.event_ai import clip
from .models import FEATURES


class Pager(discord.ui.View):
    def __init__(self, owner, items):
        super().__init__(timeout=420)
        self.owner, self.items, self.idx = owner, items, 0

    async def interaction_check(self, i):
        return i.user.id == self.owner

    def text(self):
        self.prev.disabled = self.idx == 0
        self.next.disabled = self.idx >= len(self.items) - 1
        return (
            clip(self.items[self.idx], 1910)
            + f"\n-# {self.idx + 1} / {len(self.items)}"
        )

    @discord.ui.button(label="이전", style=discord.ButtonStyle.secondary)
    async def prev(self, i, b):
        self.idx = max(0, self.idx - 1)
        await i.response.edit_message(
            content=self.text(), view=self, allowed_mentions=NO_PINGS
        )

    @discord.ui.button(label="다음", style=discord.ButtonStyle.primary)
    async def next(self, i, b):
        self.idx = min(len(self.items) - 1, self.idx + 1)
        await i.response.edit_message(
            content=self.text(), view=self, allowed_mentions=NO_PINGS
        )


async def paginate(i, items):
    v = Pager(i.user.id, items or ["항목이 없어요."])
    await i.edit_original_response(
        content=v.text(),
        view=v if len(v.items) > 1 else None,
        allowed_mentions=NO_PINGS,
    )


def model_text(o):
    return "\n".join(
        f"**{v}** · {o.router.default(k)} → {o.router.config(k).get('backup') or '없음'} · {'자동' if o.router.auto(k) else '직접'}"
        for k, v in FEATURES.items()
    )


def settings(o, tab="기본"):
    cfg = o.cfg

    def ch(k, default=None):
        return f"<#{cfg.get(k, default)}>" if cfg.get(k, default) else "미지정"

    if tab == "모델":
        return "## 기능별 모델\n" + model_text(o) + "\n/운영 모델 · 진단 · 사용량"
    if tab == "자료":
        rows = [
            f"<#{k}> · {v['label']} · {'관리 전용' if v['scope'] == 'admin' else '공개'} · {'최신 1건' if v['latest'] else '여러 건'}"
            for k, v in cfg.get("sources", {}).items()
        ]
        return clip(
            "## 검색 자료\n"
            + "\n".join(rows or ["등록된 채널 없음"])
            + "\n/운영 자료 · 갱신 · 분석",
            1800,
        )
    if tab == "권한":
        return (
            "## 위임 역할\n"
            + "\n".join(f"{k} · <@&{v}>" for k, v in cfg.get("managers", {}).items())
            + "\n지급 허용 · "
            + (" ".join(f"<@&{r}>" for r in cfg.get("grant", [])) or "없음")
            + "\n/운영 권한 · 허용역할"
        )
    if tab == "기록":
        return f"## 기록과 변경 이력\n로그 {ch('logs', o.staff)} · /운영 이력 · 자동회고 {'켜짐' if cfg.get('review') else '꺼짐'}\n/운영 기록 → 회고 → 분류 → 기록삭제 → 복구\n영구삭제는 30일 후 별도 확인 · 자동 삭제 없음\n/기록설정 에서 공개 기록 채널을 지정하세요."
    return (
        f"## 운영 설정\n필수 · 관리실 <#{o.staff}>　로그 {ch('logs', o.staff)}\n"
        f"티켓 카테고리 · {ch('category')}　공지 · {ch('announce')}\n"
        f"자료 갱신 · {cfg.get('refresh', 0) or '수동'}{('분' if cfg.get('refresh') else '')}　범프 알림 · {'켜짐' if cfg.get('bump') else '꺼짐'}\n"
        "/운영 설정 에서 바꿀 값만 선택하세요. 티켓을 켜려면 카테고리를 지정하세요.\n"
        "**티켓** /운영 티켓 · 처리목록 · 제안\n**회의** /서버정보 설정 → 제안 → /운영 제안\n"
        "**이벤트** /이벤트 설정 → /운영 공고수정\n**분석** /운영 자료 → 갱신 → 분석"
    )


class Dashboard(discord.ui.View):
    def __init__(self, o, owner):
        super().__init__(timeout=420)
        self.o, self.owner = o, owner

    async def interaction_check(self, i):
        return self.owner == i.user.id and self.o.is_admin(i)

    @discord.ui.select(
        placeholder="설정 항목 보기",
        options=[
            discord.SelectOption(label=x)
            for x in ("기본", "모델", "자료", "권한", "기록")
        ],
    )
    async def tab(self, i, select):
        await i.response.edit_message(
            content=settings(self.o, select.values[0]),
            view=self,
            allowed_mentions=NO_PINGS,
        )

    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=[discord.ChannelType.category],
        placeholder="티켓 카테고리 선택 · 즉시 적용",
    )
    async def category(self, i, select):
        await i.response.defer()
        await self.o.configure(i.user.id, {"category": select.values[0].id})
        await i.edit_original_response(
            content=settings(self.o), view=self, allowed_mentions=NO_PINGS
        )

    @discord.ui.select(
        cls=discord.ui.ChannelSelect,
        channel_types=[discord.ChannelType.text, discord.ChannelType.news],
        placeholder="업데이트 공지 채널 선택 · 즉시 적용",
    )
    async def announce(self, i, select):
        await i.response.defer()
        await self.o.configure(i.user.id, {"announce": select.values[0].id})
        await i.edit_original_response(
            content=settings(self.o), view=self, allowed_mentions=NO_PINGS
        )
