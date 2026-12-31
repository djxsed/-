"""개인 응답 페이지와 관리실 설정 요약."""

import discord
from . import interval
from service import NO_PINGS
from ai import Notice
from roleplay.event_ai import clip
from roleplay.rates import MODELS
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


def reader_text(o):
    order = o.router.readers()
    if not order:
        return "정리 생략 · 바로 작성"
    if order[0] in MODELS:
        return f"{MODELS[order[0]]} · {order[0]} · 운영자 비용 발생"
    if not o.bot.rp.free:
        return "OpenRouter 키 없음 · 바로 작성"
    return (
        " → ".join(m.split("/")[-1].split(":")[0] for m in order)
        + " → 기본 무료 순환 → openrouter/free"
    )


GUIDE = """## 처음 사용하는 관리자
**1　티켓**　/자동화 패널에서 문의 버튼을 게시해요. 카테고리를 바꿀 때는 아래에서 지정하고 ‘티켓 점검’을 눌러 주세요. /운영 자료에서 인증 역할 전용 규정과 FAQ도 연결하면 근거가 있는 질문에 바로 답해요.
**2　제안**　공지 채널을 정한 뒤 /서버정보 제안 → 배경설명에 이번 주제를 적으세요. 제안 번호를 누르면 관리실에 검토판이 생겨요.
**3　검토**　내용 수정은 문안, 조치·대상 설정은 실제 작업과 대상을 바꿔요. 결과와 전송할 문구를 함께 확인한 뒤 수락하세요.
**4　진행 확인**　/운영 처리목록에서 티켓 또는 회의를 고르세요. 처리된 변경은 전체를 켜고 번호로 다시 열면 복구 가능한 작업을 취소할 수 있어요.
**더 보기**　/운영 분석 · /서버정보 실행 · /이벤트 도움말 · /운영 공고수정
-# 설정판은 7분간 함께 쓸 수 있어요. 만료되면 /운영 설정으로 다시 여세요."""


def settings(o, tab="기본"):
    cfg = o.cfg

    def ch(k, default=None):
        return f"<#{cfg.get(k, default)}>" if cfg.get(k, default) else "미지정"

    if tab == "처음 사용":
        return GUIDE
    if tab == "모델":
        return (
            "## 자료 정리\n"
            + reader_text(o)
            + "\n## 기능별 모델\n"
            + model_text(o)
            + "\n/운영 모델 · 진단 · 사용량"
        )
    if tab == "자료":
        rows = [
            f"<#{k}> · {v['label']} · {'관리 전용' if v['scope'] == 'admin' else '원본 열람자'} · {'최신 1건' if v['latest'] else '여러 건'}"
            for k, v in cfg.get("sources", {}).items()
        ]
        return clip(
            "## 검색 자료\n자동·공개는 원본 열람자만, 관리실은 운영진만 참고해요. 이벤트는 이야기, 공지는 모집·일정에 우선해요. 캐릭터·집단·종족·세계관·서버정보를 구분해 두면 검색이 더 정확해져요. 포럼은 제목과 첫 글을 찾고 필요한 댓글도 읽어요. 유저사례는 통과방·관캐·공개 처벌 사례, 유저소통은 잡담·타주제, 기타는 파트너·이미지에 사용해요. 사례는 관리실 전용이에요.\n"
            + "\n".join(rows or ["등록된 채널 없음"])
            + f"\n갱신 간격 · {interval.display(cfg)} · /운영 갱신 주기",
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
        f"## 운영 설정 · 관리자 공유\n관리실 <#{o.staff}>　로그 {ch('logs', o.staff)}\n"
        f"티켓 카테고리 · {ch('category')}　공지 · {ch('announce')}\n"
        f"자료 갱신 · {interval.display(cfg)}　범프 알림 · {'켜짐' if cfg.get('bump') else '꺼짐'}\n"
        f"관리자 발언 시 티켓 중지 · {'켬' if cfg.get('pause_staff') else '끔'}\n"
        f"자료 정리 · {reader_text(o)}\n"
        "아래에서 채널을 고르면 바로 저장돼요. 다른 값은 /운영 설정에서 변경하세요.\n"
        "**자동화** /자동화 설정 · 패널 · 공지 · 규칙 · 지시\n**티켓** /운영 티켓 · 처리목록 · 제안\n**회의** /서버정보 제안 → 번호 선택 → 관리실 검토\n"
        "**이벤트** /이벤트 설정 → /운영 공고수정\n**분석** /운영 자료 → 갱신 → 분석"
    )


class Dashboard(discord.ui.View):
    def __init__(self, o):
        super().__init__(timeout=420)
        self.o = o

    async def interaction_check(self, i):
        try:
            self.o.guard(i)
        except Notice as exc:
            await i.response.send_message(str(exc), ephemeral=True)
            return False
        return self.o.is_admin(i)

    async def on_error(self, i, error, item):
        text = (
            str(error)
            if isinstance(error, Notice)
            else "저장 결과를 /운영 설정에서 다시 확인하세요."
        )
        if i.response.is_done():
            await i.followup.send(text, ephemeral=True)
        else:
            await i.response.send_message(text, ephemeral=True)

    @discord.ui.button(label="처음 사용", style=discord.ButtonStyle.primary, row=3)
    async def first(self, i, button):
        await i.response.edit_message(
            content=GUIDE, view=self, allowed_mentions=NO_PINGS
        )

    @discord.ui.button(label="티켓 점검", row=3)
    async def check(self, i, button):
        await i.response.defer(ephemeral=True, thinking=True)
        from roleplay.event_ai import pages

        await paginate(i, list(pages("\n".join(await self.o.tickets.inspect()))))

    @discord.ui.button(label="현재 설정", row=3)
    async def home(self, i, button):
        await i.response.edit_message(
            content=settings(self.o), view=self, allowed_mentions=NO_PINGS
        )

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
