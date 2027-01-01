"""채널용 길잡이와 관리자 설정 탭. 페이지 이동은 Discord 기록이나 AI를 조회하지 않는다."""

from __future__ import annotations

import asyncio
import discord
from ai import Notice
from service import NO_PINGS
from .appearance import style

from .replies import mode as reply_mode

PUBLIC = [
    ("시작하기", "🌱"),
    ("질문과 사진", "📷"),
    ("티켓과 이의", "✉️"),
    ("이벤트와 역극", "🎭"),
]
ADMIN = [("운영 현황", "📋"), ("문의설정", "📮"), ("기타", "⚙️"), ("패널 디자인", "🎨")]


def link(o, member):
    cfg = o.cfg
    cid = cfg.get("panel_channel")
    mid = cfg.get("panel_id")
    g = o.bot.get_guild(o.gid)
    ch = g.get_channel(cid) if g and cid and mid else None
    if not isinstance(ch, discord.TextChannel):
        return None
    perm = ch.permissions_for(member)
    if not perm.view_channel or not perm.read_message_history:
        return None
    return f"https://discord.com/channels/{o.gid}/{cid}/{mid}"


def card(o, page, admin):
    cfg = o.cfg
    theme = style(cfg)
    pages = ADMIN if admin else PUBLIC
    title, emoji = pages[page]
    e = discord.Embed(title=f"{emoji}  {title}", color=theme["color"])
    e.set_footer(
        text=f"{theme['mark']}  {'자동화 설정' if admin else '아카데미 안내'}   ·   {page + 1} / {len(pages)}   ·   채널 공유"
    )

    def flag(k, default=True):
        return "켜짐" if cfg.get(k, default) else "꺼짐"

    def channel(k):
        return f"<#{cfg[k]}>" if cfg.get(k) else "미지정"

    def row(name, value):
        e.add_field(name=name, value=value, inline=False)

    if not admin:
        if page == 0:
            e.description = "처음이라면 캐릭터 신청부터 시작해 보세요. 궁금한 주제를 아래에서 고르면 관련 명령을 보여 드릴게요."
            row(
                "01　캐릭터 등록",
                "신청 포럼에 캐릭터를 작성하고 본인 글에서 `/검사`로 등급을 선택해요. 검사와 질문은 각각 5분에 5회까지예요.",
            )
            row(
                "02　서버 알아보기",
                "`/질문`에 세계관이나 규칙을 물어보세요. 낯선 고유명사는 따옴표로 묶으면 좋아요.",
            )
            row(
                "03　역극 참여",
                "모집 공고의 참여 방법을 확인하거나, 지원 포럼에서 `/역극`으로 NPC를 만날 수 있어요.",
            )
        elif page == 1:
            row(
                "대화로 물어보기",
                "질의응답방에 글을 남겨 주세요. 설정에 따라 바로 답하거나 운영진이 검토해요."
                if cfg.get("qa_chat", True)
                else "채팅 자동 답변이 꺼져 있어요. 서버 안에서 `/질문`을 사용해 주세요.",
            )
            row(
                "화면을 보여 주고 싶다면",
                "`/질문`의 **사진**에 8MiB 이하의 PNG·JPG·WebP 한 장을 첨부해요. 서버의 AI 모델로 전달되니 개인정보는 먼저 가려 주세요.",
            )
            row(
                "누가 볼 수 있나요?",
                "글 질문과 답변은 현재 채널에 올라가요. 혼자 보려면 **공개**를 꺼 주세요. 사진은 **공개**를 직접 켜야 공유해요. 티켓에서는 그 방 안에서만 공유해요. 민감한 내용이 감지되면 본인에게만 보여요.",
            )
            if cfg.get("chat_photos"):
                row(
                    "사진질문 예시",
                    "일반 문의방이나 자동 답변 중인 질문방에 사진과 함께 `사진질문 이 화면에서 어느 메뉴를 눌러야 하나요?`라고 보내세요. 채팅 답변은 그 방에서 보여요.",
                )
        elif page == 2:
            row(
                theme["general_label"],
                "이용 방법과 빠진 역할을 문의할 수 있어요."
                if cfg.get("general", True)
                else "일반 문의는 잠시 쉬고 있어요.",
            )
            row(
                theme["incident_label"],
                "신고·중재를 요청해요. 시간, 장소, 원문 링크와 필요한 캡처를 첨부해 주세요. 사건 첨부는 AI로 읽지 않아요."
                if cfg.get("incident", True)
                else "사건 문의는 잠시 쉬고 있어요.",
            )
            row(
                "추가 설명이 필요하다면",
                "열어 둔 문의가 있으면 같은 유형 버튼으로 돌아갈 수 있어요. 주의에 대한 이의는 봇 DM이나 `/이의`로 알려 주세요.",
            )
        else:
            row(
                "이벤트",
                "모집 공고에서 참가 신청을 확인하고 지정한 장소에서 진행해요. 공개된 기록은 `/역극조회`로 찾을 수 있어요.",
            )
            row(
                "NPC와 대화",
                "`/역극` 시작 · `/역극수정` 배역과 분량 조절 · `/기억` 고정 메모 · `/종료` 마무리",
            )
            row(
                "비용 확인",
                "`/요금`에서 모델별 단가를, `/캐시`에서 내 이용 내역을 확인해 주세요.",
            )
    elif page == 0:
        row(
            "공지와 캠페인",
            f"공지 {channel('announce')} · {cfg.get('announce_mode', '수동')}\n캠페인 {channel('campaign')} · {cfg.get('campaign_mode', '수동')}",
        )
        row(
            "서버 운영",
            f"업데이트 {cfg.get('updates_mode', '수동')} · 경고 {o.center.mod.mode()}\n일일 요약 {flag('daily')} · 매일 {cfg.get('hour', 9):02d}시 (한국)",
        )
        row(
            "자율운영",
            f"`/자동화 자율운영` · {flag('autonomy', False)} · {cfg.get('auto_scope','서버')} 범위 · {channel('auto_channel')}\n"
            f"무료 {cfg.get('auto_free',24)}회 · 유료 {cfg.get('auto_tokens',0)}토큰 · 조치 {cfg.get('auto_changes',12)}회/일\n"
            "목표를 입력하면 실행 후 반응을 살펴요. 종료번호로 해당 목표만 멈춰요.",
        )
        row(
            "바로 찾기",
            "`/자동화 설정` 주요 모드 · `/자동화 대기` 미처리 목록\n`/자동화 규칙` 조치 기준 · `/자동화 트래픽` 요청 수",
        )
    elif page == 1:
        row(
            "소식과 질문",
            f"`/엘라시온 메시지`로 소식을 게시해요. 역할멘션으로 한 역할에만 알릴 수 있어요.\n`/엘라시온 질문설정` · 공개 /질문 {reply_mode(cfg,'qa_command')}",
        )
        row(
            "문의 접수",
            f"{channel('category')} · 일반 {flag('general')} · 사건 {flag('incident')}\n티켓 {reply_mode(cfg,'ticket')} · 질문 {reply_mode(cfg,'qa')} · 채팅 사진 분석 {flag('chat_photos', False)}",
        )
        row(
            "보관과 종료",
            f"문의 자동 종료 {flag('auto_close')} · "
            + (
                f"닫힌 일반 문의 {cfg['retention']}일 후 이동 · 추가 {cfg.get('trash_days', 7)}일 보관"
                if cfg.get("retention")
                else "자동 삭제 안 함"
            ),
        )
        row(
            "변경 방법",
            "`/자동화 문의설정`에서 바꿔요. 사진 분석을 켜도 ‘사진질문’이라고 표시한 한 장만 AI로 보내요. 사건 첨부는 제외해요.",
        )
    elif page == 2:
        row(
            "자료와 이미지",
            f"채팅 표본 {flag('sample')} · 이미지 {cfg.get('media', '없음')} · 승인 사진 {cfg.get('photo') or '미지정'}",
        )
        row(
            "조치",
            f"소명 {cfg.get('appeal_hours', 72)}시간 · 분쟁 점검 {flag('disputes')} · 역할 자동 복구 {flag('restore_roles', False)}",
        )
        row(
            "변경 방법",
            "`/자동화 기타`로 바꿔요. 시간을 입력할 때는 한국 시각 0~23시를 사용해 주세요.",
        )
    else:
        row(
            "현재 테마",
            f"{theme['theme']} · #{theme['color']:06X} · 배너 {'있음' if cfg.get('panel_image') else '없음'}",
        )
        row(
            "문의 버튼",
            f"{theme['general_icon']} {theme['general_label']} · {theme['general_color']}\n{theme['incident_icon']} {theme['incident_label']} · {theme['incident_color']}",
        )
        row(
            "수정 방법",
            "`/자동화 디자인`으로 미리 보고 저장해요. 배너와 안내문은 `/자동화 패널`에서 수정할 수 있어요.",
        )
    return e


class Pages(discord.ui.View):
    def __init__(self, o, member, *, admin=False, page=0):
        super().__init__(timeout=300)
        self.o, self.uid, self.admin, self.page = o, member.id, admin, page
        self.lock = asyncio.Lock()
        self.build(member)

    def build(self, member):
        self.clear_items()
        for n, (name, icon) in enumerate(ADMIN if self.admin else PUBLIC):
            b = discord.ui.Button(
                label=name,
                emoji=icon,
                style=discord.ButtonStyle.primary
                if self.page == n
                else discord.ButtonStyle.secondary,
                disabled=n == self.page,
                row=0,
            )

            async def choose(i, idx=n):
                self.page = idx
                self.build(i.user)
                await i.response.edit_message(
                    embed=self.embed(), view=self, allowed_mentions=NO_PINGS
                )

            b.callback = choose
            self.add_item(b)
        if self.admin and self.page == 1:
            for key, title in (
                ("qa_chat", "질문 답변"),
                ("auto_close", "해결 시 닫기"),
                ("ticket_chat", "티켓 답변"),
            ):
                state = self.o.cfg.get(key, True)
                b = discord.ui.Button(
                    label=f"{title} {'끄기' if state else '켜기'}",
                    row=1,
                    style=discord.ButtonStyle.secondary
                    if state
                    else discord.ButtonStyle.success,
                )

                async def toggle(i, k=key, was=state):
                    await i.response.defer()
                    async with self.lock:
                        self.o.guard(i)
                        if self.o.cfg.get(k, True) != was:
                            raise Notice(
                                "설정이 바뀌었어요. /자동화 설정에서 다시 확인해 주세요."
                            )
                        await self.o.configure(i.user.id, {k: not was})
                        self.build(i.user)
                        await i.edit_original_response(
                            content="선택한 설정을 저장했어요.",
                            embed=self.embed(),
                            view=self,
                            allowed_mentions=NO_PINGS,
                        )

                b.callback = toggle
                self.add_item(b)
        url = link(self.o, member)
        if url:
            self.add_item(
                discord.ui.Button(label="문의 패널 열기", emoji="📮", url=url, row=2)
            )

    def embed(self):
        return card(self.o, self.page, self.admin)

    async def interaction_check(self, i):
        try:
            if i.user.id != self.uid or i.guild_id != self.o.gid:
                raise Notice("직접 명령을 연 분만 사용할 수 있어요.")
            if self.admin:
                self.o.guard(i)
            return True
        except Notice as exc:
            await self.on_error(i, exc, None)
            return False

    async def on_error(self, i, error, item):
        text = (
            str(error)
            if isinstance(error, Notice)
            else "이 화면을 갱신하지 못했어요. 명령을 다시 열어 주세요."
        )
        send = i.followup.send if i.response.is_done() else i.response.send_message
        await send(text, ephemeral=True, allowed_mentions=NO_PINGS)
