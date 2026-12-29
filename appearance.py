"""문의 패널과 봇 안내에 함께 쓰는 테마. 권한·실행 ID는 꾸미기 대상에서 제외한다."""

from __future__ import annotations

import copy
import re
import discord
from ai import Notice
from service import NO_PINGS

THEMES = {
    "달빛 서가": (0x8174DE, "🌙", "✉️", "🔎", "파랑", "회색", "하람고 · 문의 데스크"),
    "봄날 교정": (
        0xE282A3,
        "🌸",
        "💌",
        "📌",
        "초록",
        "파랑",
        "학생 지원실 · 함께 확인해요",
    ),
    "야간 관제실": (0x29ADB5, "🛰️", "📨", "🚨", "파랑", "빨강", "A.M.L. · 사건 접수처"),
    "기본": (0x43BC83, "📚", "📩", "⚠️", "파랑", "파랑", "서버 운영진 · 비공개 문의"),
}
COLORS = {
    "파랑": discord.ButtonStyle.primary,
    "회색": discord.ButtonStyle.secondary,
    "초록": discord.ButtonStyle.success,
    "빨강": discord.ButtonStyle.danger,
}
DEFAULT = "달빛 서가"
TITLE = "일반 문의 / 사건 문의"
BODY = "궁금한 점이나 도움이 필요한 일이 있나요?\n아래에서 문의 종류를 고르면 본인과 서버 관리자만 볼 수 있는 방이 열려요."
IMAGE = "academy-panel.jpg"
FIELDS = (
    "appearance",
    "panel_revision",
    "panel_id",
    "panel_channel",
    "panel_title",
    "panel_body",
    "panel_image",
    "general",
    "incident",
    "category",
)


def snapshot(cfg):
    return copy.deepcopy({key: cfg.get(key) for key in FIELDS})


def style(cfg):
    custom = cfg.get("appearance") or {}
    theme = custom.get("theme", DEFAULT)
    color, mark, mail, alert, a, b, foot = THEMES.get(theme, THEMES[DEFAULT])
    return {
        **dict(
            theme=theme,
            color=color,
            mark=mark,
            general_icon=mail,
            incident_icon=alert,
            general_color=a,
            incident_color=b,
            general_label="일반 문의",
            incident_label="사건 문의",
            footer=foot,
            welcome="",
        ),
        **custom,
    }


def clean_field(raw, limit):
    value = raw.strip()
    if value == "-":
        return None
    if (
        not value
        or len(value.encode("utf-16-le")) > limit * 2
        or re.search(r"@(?:everyone|here)|<[@#]|[\x00-\x1f]", value, re.I)
    ):
        raise Notice(
            f"멘션과 줄바꿈 없이 {limit}자 이내로 입력해 주세요. 초기화하려면 - 를 써 주세요."
        )
    return value


def icon(guild, raw):
    if raw.strip() == "-":
        return None
    emoji = discord.PartialEmoji.from_str(raw.strip())
    if emoji.id:
        src = next(
            (x for x in guild.emojis if x.id == emoji.id and x.is_usable()), None
        )
        if not src:
            raise Notice("이 서버에서 봇이 쓸 수 있는 이모지를 선택해 주세요.")
        return str(src)
    if not re.fullmatch(
        r"[\u2300-\u23ff\u2600-\u27bf\U0001F000-\U0001FAFF](?:\ufe0f|[\U0001F3FB-\U0001F3FF])?",
        raw.strip(),
    ):
        raise Notice("일반 그림 이모지 한 개나 서버의 <:이름:번호>를 사용해 주세요.")
    return raw.strip()


def update(o, **items):
    raw = {} if items.pop("reset", False) else dict(o.cfg.get("appearance") or {})
    for k, v in items.items():
        if v is None:
            continue
        v = v.strip()
        if v == "-":
            raw.pop(k, None)
            continue
        if k == "color":
            if not re.fullmatch(r"#?[0-9a-fA-F]{6}", v):
                raise Notice("강조색은 #8174DE처럼 여섯 자리로 적어 주세요.")
            v = int(v.lstrip("#"), 16)
        elif k.endswith("_icon"):
            v = icon(o.guild, v)
        elif k.endswith("_label") or k in ("footer", "welcome"):
            v = clean_field(v, 280 if k == "welcome" else 90 if k == "footer" else 24)
        raw[k] = v
    preview = style({"appearance": raw})
    if preview["general_label"] == preview["incident_label"]:
        raise Notice("두 문의 버튼은 서로 구분할 수 있게 이름을 다르게 정해 주세요.")
    return raw


def button(s, action, guild=None):
    if action in ("general", "incident"):
        symbol = s[action + "_icon"]
        parsed = discord.PartialEmoji.from_str(symbol)
        if (
            parsed.id
            and guild
            and not any(e.id == parsed.id and e.is_usable() for e in guild.emojis)
        ):
            symbol = "✉️" if action == "general" else "🔎"
        return dict(
            label=s[action + "_label"], style=COLORS[s[action + "_color"]], emoji=symbol
        )
    if action == "close":
        return dict(label="문의 닫기", emoji="🔒", style=discord.ButtonStyle.secondary)
    return dict(label="다시 열기", emoji="🔓", style=discord.ButtonStyle.success)


def card(cfg, s, title, body, has_image):
    active = [k for k in ("general", "incident") if cfg.get(k, True)]
    embed = discord.Embed(
        title=title[:100],
        description=body[:1000]
        if active
        else "현재 문의 접수를 잠시 쉬고 있어요. 다시 열리면 여기에서 안내할게요.",
        color=s["color"],
    )
    if has_image:
        embed.set_image(url="attachment://" + IMAGE)
    embed.set_footer(text=f"{s['mark']}  {s['footer']}")
    return embed, active


class Preview(discord.ui.View):
    """미리보기에는 실제 접수 ID를 넣지 않는다. 저장 시 권한·대상·원본을 재검사한다."""

    def __init__(self, support, uid, draft):
        super().__init__(timeout=300)
        self.support, self.uid, self.draft = support, uid, draft
        self.before = snapshot(support.o.cfg)
        self.used = False
        self.s = style({"appearance": draft})
        for action in ("general", "incident"):
            self.add_item(
                discord.ui.Button(
                    **button(self.s, action, support.o.guild), row=0, disabled=True
                )
            )

    @discord.ui.select(
        placeholder="다른 테마로 미리 보기",
        row=2,
        options=[
            discord.SelectOption(label=name, emoji=values[1])
            for name, values in THEMES.items()
        ],
    )
    async def choose(self, i, select):
        name = select.values[0]
        if self.used or name not in THEMES:
            return await i.response.send_message(
                "이 미리보기를 다시 열어 주세요.", ephemeral=True
            )
        self.draft = dict(self.draft, theme=name)
        self.s = style({"appearance": self.draft})
        for k, child in zip(
            ("general", "incident"), [x for x in self.children if x.row == 0]
        ):
            for prop, v in button(self.s, k, self.support.o.guild).items():
                setattr(child, prop, v)
        for option in select.options:
            option.default = option.value == name
        await i.response.edit_message(
            content=f"**{name}** · 개별 지정한 문구와 색상은 유지해요. 저장하면 적용돼요.",
            embed=self.render(),
            view=self,
            allowed_mentions=NO_PINGS,
        )

    def render(self):
        cfg = self.support.o.cfg
        e, _ = card(
            cfg,
            self.s,
            cfg.get("panel_title", TITLE),
            cfg.get("panel_body", BODY),
            False,
        )
        if self.s["welcome"]:
            e.add_field(
                name="새 문의방 첫인사 · 견본", value=self.s["welcome"], inline=False
            )
        return e

    async def interaction_check(self, i):
        try:
            if i.user.id != self.uid or self.used:
                raise Notice("이 미리보기는 작성자만 한 번 사용할 수 있어요.")
            self.support.o.guard(i)
            return True
        except Notice as exc:
            await i.response.send_message(str(exc), ephemeral=True)
            return False

    @discord.ui.button(
        label="디자인 저장", emoji="✅", style=discord.ButtonStyle.success, row=1
    )
    async def apply(self, i, b):
        if self.used:
            return await i.response.send_message(
                "이미 처리한 설정이에요.", ephemeral=True
            )
        self.used = True
        await i.response.defer()
        o = self.support.o
        try:
            o.guard(i)
            async with self.support.panel_lock:
                if self.before != snapshot(o.cfg):
                    raise Notice(
                        "미리보기를 연 뒤 설정이 바뀌었어요. 최신 디자인을 확인해 주세요."
                    )
                if o.cfg.get("panel_id"):
                    ch = o.guild.get_channel(o.cfg["panel_channel"])
                    if not ch:
                        raise Notice(
                            "패널 채널이 사라졌어요. /자동화 패널에서 다시 지정해 주세요."
                        )
                    await self.support.publish(
                        ch,
                        o.cfg.get("panel_title", TITLE),
                        o.cfg.get("panel_body", BODY),
                        o.cfg["panel_id"],
                        draft=self.draft,
                        actor=self.uid,
                    )
                else:
                    await o.configure(self.uid, {"appearance": self.draft})
            text = "디자인을 저장했어요. 새 문의방과 도움말에도 적용돼요."
            if not o.cfg.get("panel_id"):
                text += "\n이제 /자동화 패널에서 처음 게시할 채널을 선택해 주세요."
        except discord.NotFound:
            text = "기존 패널이 사라졌어요. /자동화 패널에서 새로게시를 선택해 주세요."
        except Notice as exc:
            text = str(exc)
        except Exception as exc:
            text = f"적용 결과를 확인해 주세요. 패널 권한과 /자동화 디자인을 점검해 주세요. ({type(exc).__name__})"
        self.stop()
        await i.edit_original_response(
            content=text, view=None, embed=None, allowed_mentions=NO_PINGS
        )

    @discord.ui.button(label="취소", style=discord.ButtonStyle.secondary, row=1)
    async def cancel(self, i, b):
        if self.used:
            return await i.response.send_message(
                "이미 처리한 설정이에요.", ephemeral=True
            )
        self.used = True
        self.stop()
        await i.response.edit_message(
            content="변경하지 않고 닫았어요.", view=None, embed=None
        )


class PublishPreview(discord.ui.View):
    """한시적인 미리보기. 동일 액션의 연속 클릭과 이전 버전 덮어쓰기를 방지한다."""

    def __init__(self, support, actor, channel, title, body, existing, raw, remove):
        super().__init__(timeout=180)
        self.support, self.actor, self.cid = support, actor, channel.id
        self.title, self.body, self.existing = title, body, existing
        self.raw, self.remove = raw, remove
        self.before = snapshot(support.o.cfg)
        self.used = False
        if existing:
            self.publish.label = "이대로 수정"

    async def on_timeout(self):
        self.raw = None

    async def interaction_check(self, i):
        if self.actor != i.user.id or i.guild_id != self.support.o.gid:
            await i.response.send_message(
                "미리보기를 연 분만 결정할 수 있어요.", ephemeral=True
            )
            return False
        return True

    @discord.ui.button(
        label="이대로 게시", emoji="📮", style=discord.ButtonStyle.success, row=1
    )
    async def publish(self, i, b):
        await self.finish(i, True)

    @discord.ui.button(label="취소", style=discord.ButtonStyle.secondary, row=1)
    async def cancel(self, i, b):
        await self.finish(i, False)

    async def finish(self, i, apply):
        if self.used:
            return await i.response.send_message(
                "이미 처리한 미리보기예요.", ephemeral=True
            )
        self.used = True
        self.stop()
        await i.response.defer()
        text = "변경하지 않고 닫았어요."
        try:
            if apply:
                o = self.support.o
                o.guard(i)
                async with self.support.panel_lock:
                    if snapshot(o.cfg) != self.before:
                        raise Notice(
                            "미리보기 이후 패널이 바뀌었어요. 최신 패널에서 다시 열어 주세요."
                        )
                    channel = o.guild.get_channel(self.cid)
                    if not isinstance(channel, discord.TextChannel):
                        raise Notice("채널을 확인해 주세요. 패널을 게시하지 않았어요.")
                    msg = await self.support.publish(
                        channel,
                        self.title,
                        self.body,
                        self.existing,
                        prepared=self.raw,
                        remove=self.remove,
                        actor=self.actor,
                    )
                    text = "문의 패널을 준비했어요. " + msg.jump_url
        except Notice as exc:
            text = str(exc)
        except Exception as exc:
            text = f"채널 권한과 게시 결과를 확인해 주세요. ({type(exc).__name__})"
        finally:
            self.raw = None
        await i.edit_original_response(
            content=text,
            embed=None,
            attachments=[],
            view=None,
            allowed_mentions=NO_PINGS,
        )
