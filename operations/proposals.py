"""제안의 게시 시점 번호를 고정한다. AI 초안과 관리자 지정 대상은 별도로 검증한다."""

from __future__ import annotations

import asyncio
import re
import discord
from ai import Notice, obj
from roleplay.event_ai import STR, enum, clean, clip
from service import NO_PINGS
from . import actions
from .knowledge import sanitized

ROLES = ("역할지급", "역할회수")
CHANNELS = ("저속모드", "채널주제")
TEXT_CHANNELS = [discord.ChannelType.text, discord.ChannelType.news]
OPTIONS = [a for a in actions.INFO if a not in {"답변","실행계획"}]


def idea_pages(batch, ideas, stamp):
    header = f"## 업데이트 제안 {len(ideas)}건\n<t:{stamp}:f> · 번호를 눌러 실행안을 확인해요. 자율운영과 업데이트가 모두 자동이면 하루 한 건까지 스스로 진행해요."
    page, view = header, discord.ui.View(timeout=None)
    for n, idea in enumerate(ideas, 1):
        row = f"\n\n**{n}.** {idea}"
        if clip(page + row, 1880) != page + row:
            yield page, view
            page, view = header, discord.ui.View(timeout=None)
        page += row
        item = discord.ui.Button(
            label=f"{n}번 실행안",
            style=discord.ButtonStyle.primary,
            custom_id=f"academy-idea:{batch}:{n}",
            row=len(view.children) // 5,
        )
        view.add_item(IdeaButton(item, batch, n))
    if view.children:
        yield page, view


async def validate(o, b):
    """실제 채널/역할은 검토자가 고른 값만 허용한다."""
    b.pop("needs", None)
    b.pop("before", None)
    a = b["action"]
    if a in ROLES and not (b.get("uid") and b.get("role")):
        raise Notice("대상자와 허용 역할을 지정하세요.")
    if a in CHANNELS and not b.get("target"):
        raise Notice("변경할 채널을 지정하세요.")
    if not b.get("dest"):
        raise Notice("공지 채널을 지정하세요.")
    dest = actions.channel(o, b["dest"])
    if b.get("ticket") and (not o.tickets.valid(dest) or dest.id != b["ticket"]):
        raise Notice("원래 티켓을 확인하세요.")
    if not b.get("text"):
        raise Notice("전송할 문안을 입력하세요.")
    await actions.prepare(o, b)


async def plan(o, idea):
    from .executor import compile_request
    if exact:=await compile_request(o,idea): return exact
    from .history import passage
    from .blueprint import make, BROADCAST, RISK
    if (o.cfg.get("autonomy") and o.steward.ready and not BROADCAST.search(idea)
            and not RISK.search(idea) and not re.search("역할(?:지급|회수)|FAQ 등록|규정 등록|자동미니",idea)):
        from . import budget
        with budget.scope(o):
            return await make(o,idea)
    refs = await o.kb.search(idea, "meeting", n=4)
    report = (await o.bot.events.db.automation())["report"]
    data = {
        "안건": idea,
        "회의": report.get("summary", "")[:1000],
        "검색": [passage(r,idea) for r in refs],
    }
    result = await o.router.analyze(
        "meeting",
        "주어진 안건 하나의 실행 계획을 한국어로 작성한다. cause는 원인·영향, solution은 구체적 서버 수정안과 부작용, "
        "proposal은 검토 중인 제안 공지, text는 적용 후 올릴 업데이트 공지이며 각 500자 이내. 공개문에 관리자 내부 사정과 개인정보 제외. "
        "action은 필요한 작업 하나. 역할지급/역할회수는 실제 대상자를 정하지 않는다. 규정/FAQ는 봇의 공개 지식 문서 갱신이다. "
        "value는 규정이나 FAQ 본문 또는 채널주제 문구 400자 이내, 저속모드는 초 숫자, 자동미니는 켜기/끄기, 이외에는 빈 문자열. "
        "명시적 단순 전달에만 공지를 고른다. 여러 단계는 실행 가능한 핵심 작업부터 선택한다. 실제 코드 개발이 필요한 경우에만 개발을 고른다.",
        data,
        obj(
            action=enum(OPTIONS),
            value=STR,
            cause=STR,
            solution=STR,
            proposal=STR,
            text=STR,
        ),
    )
    a = result["action"]
    if a not in OPTIONS:
        raise Notice("검토할 작업 종류를 확인하세요.")
    b = {
        k: sanitized(result[k], 800) for k in ("cause", "solution", "proposal", "text")
    }
    b.update(
        summary=idea,
        action=a,
        value=sanitized(result["value"], 450),
        combined=True,
        label=a + " · " + clean(idea, 86),
        dest=o.cfg.get("announce"),
    )
    if a=="개발" or (a=="공지" and not BROADCAST.search(idea)):
        b.update(text="",proposal="",dest=None,needs="대상과 실제 작업을 고르거나 자율운영을 켜고 대안을 생성하세요.",replan=True)
        return b
    if not (b["text"] and b["proposal"] and b["solution"]):
        raise Notice("초안에 공개할 수 없는 정보가 있거나 내용이 비었어요.")
    try:
        await validate(o, b)
    except Notice as exc:
        b["needs"] = str(exc)
    return b


async def ticket_plan(o, b):
    """개인 티켓은 정리용 공급처에 추가 전송하지 않는다. 답변과 허용된 조치만 선택한다."""
    choices = ["답변", *sorted(actions.REVERSIBLE)]
    data = {
        k: sanitized(b[k], 500)
        for k in ("summary", "followup", "cause", "solution", "text")
        if b.get(k)
    }
    out = await o.router.ask(
        "ticket",
        "관리자 검토용 조치 하나를 제안한다. 추가 문의를 우선한다. 불확실하거나 다른 작업이 필요하면 action은 답변으로 두고 solution에 수동 절차를 쓴다. "
        "개인정보 및 티켓 내용을 공개하지 않는다. 권한 지급이나 회수는 신청자 대상이고 역할은 관리자가 직접 고른다. "
        "규정/FAQ는 모두에게 공개 가능한 일반 안내만 허용한다. value는 공개 문구나 채널주제, 저속모드는 초, 자동미니는 켜기 또는 끄기, 그 외 빈 문자열이다. "
        "solution은 조치와 예상 영향, text는 관리자 수락과 변경 성공 이후 원래 티켓에서 보낼 안내문이다. 미확정 처리를 약속하지 않는다.",
        data,
        obj(action=enum(choices), value=STR, solution=STR, text=STR),
    )
    a = out["action"]
    if a not in choices:
        raise Notice("지원하는 작업을 선택하세요.")
    solution = sanitized(out["solution"], 370)
    text = sanitized(out["text"], 800)
    if not solution or not text:
        raise Notice("안전한 초안을 만들지 못했어요. 원문을 확인하고 직접 수정하세요.")
    b.update(
        action=a,
        value=sanitized(out["value"], 450),
        solution=solution,
        text=text,
        combined=True,
    )
    for key in ("role", "target", "label"):
        b.pop(key, None)
    if a in ("FAQ", "규정"):
        b["label"] = a + " · 공개 제목 지정 필요"
    try:
        if a in ("FAQ", "규정"):
            raise Notice(
                "공개 문서의 제목과 본문에 개인 정보가 없는지 확인하고 직접 지정하세요."
            )
        await validate(o, b)
    except Notice as exc:
        b["needs"] = str(exc)


async def open_idea(i, batch, num):
    o = i.client.ops
    if i.guild_id != o.gid or not i.user.guild_permissions.administrator:
        raise Notice("서버 관리자만 검토안을 만들 수 있어요.")
    o.staff_channel()
    if (
        not o.pool
        or not i.message
        or i.message.author.id != o.bot.user.id
        or getattr(i.message, "webhook_id", None)
    ):
        raise Notice("봇이 올린 원본 제안에서 열어 주세요.")
    ideas = await o.pool.fetchval(
        "SELECT ideas FROM academy_events.idea_sets WHERE guild=$1 AND batch=$2 AND channel=$3",
        o.gid,
        batch,
        i.channel_id,
    )
    if not ideas or not 1 <= num <= len(ideas):
        raise Notice("초기화되었거나 유효하지 않은 제안이에요.")
    origin = f"idea:{batch}:{num}"

    async def existing():
        return await o.pool.fetchrow(
            "SELECT * FROM academy_events.jobs WHERE guild=$1 AND origin=$2",
            o.gid,
            origin,
        )

    async with o.plan_locks.setdefault(origin, asyncio.Lock()):
        if o.runs.ready and (executed:=await o.runs.get(origin)):
            from .ledger import report
            return report(executed)[:1800]
        if o.steward.ready:
            active=await o.pool.fetchrow("SELECT id,state FROM academy_events.initiatives WHERE guild=$1 AND origin=$2",o.gid,origin)
            if active:
                return f"이 제안은 자율운영 #{active['id']}에 등록됐어요. /자동화 자율운영에서 진행 결과를 확인하세요."
        row = await existing()
        if not row:
            idea = ideas[num - 1]
            try:
                b = await plan(o, idea)
            except Notice as exc:
                from .intent import detect
                if detect(idea): raise
                b = dict(
                    summary=idea,
                    action="개발",
                    combined=True,
                    text="",
                    proposal="",
                    solution="초안 생성에 실패했어요. 대안 생성 또는 조치·대상 설정으로 직접 작성하세요.",
                    cause=str(exc),
                    needs="실행할 조치와 문안을 확인하세요.",
                    dest=None,
                    replan=True,
                )
            b["number"] = num
            await actions.create(o, "meeting", i.user.id, b, origin)
            row = await existing()
        elif not row["message"]:
            await actions.display(o, actions.unpack(row))
            row = await existing()
    return f"{num}번 제안 · {actions.OPS[row['state']]} · [관리실 검토 #{row['id']} 열기](https://discord.com/channels/{o.gid}/{o.staff}/{row['message']})"


class IdeaButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"academy-idea:(?P<batch>[a-f0-9]{20}):(?P<num>\d{1,2})",
):
    def __init__(self, item, batch, num):
        super().__init__(item)
        self.batch, self.num = batch, num

    @classmethod
    async def from_custom_id(cls, i, item, match):
        return cls(item, match["batch"], int(match["num"]))

    async def callback(self, i):
        await i.response.defer(ephemeral=False, thinking=True)
        try:
            text = await open_idea(i, self.batch, self.num)
        except Notice as exc:
            text = str(exc)
        except Exception as exc:
            text = f"검토판을 열지 못했어요. /운영 처리목록에서 회의와 관리실 권한을 확인하세요. ({type(exc).__name__})"
        await i.edit_original_response(content=text, allowed_mentions=NO_PINGS)


class Adjust(discord.ui.View):
    """개인 임시 입력. 저장은 검토판만 갱신하고 실제 변경은 승인 버튼에서 진행한다."""

    def __init__(self, j, owner):
        super().__init__(timeout=420)
        self.j, self.owner = j, owner
        b = j["body"]
        self.kind = b["action"]
        self.ticket = b.get("ticket") or b.get("qa")
        self.values = {k: b.get(k) for k in ("dest", "role", "target", "uid")}
        self.build()

    async def interaction_check(self, i):
        return self.owner == i.user.id and i.client.ops.is_admin(i)

    def build(self):
        self.clear_items()
        allowed = ["답변", *sorted(actions.REVERSIBLE)] if self.ticket else OPTIONS
        pick = discord.ui.Select(
            placeholder="1 · 실제 처리할 작업",
            options=[
                discord.SelectOption(
                    label=a, description=actions.INFO[a][1], default=self.kind == a
                )
                for a in allowed
            ],
        )

        async def choose(i):
            self.kind = pick.values[0]
            self.build()
            await i.response.edit_message(
                content=self.hint(), view=self, allowed_mentions=NO_PINGS
            )

        pick.callback = choose
        self.add_item(pick)

        def add(cls, key, label):
            extra = (
                {"channel_types": TEXT_CHANNELS}
                if cls == discord.ui.ChannelSelect
                else {}
            )
            select = cls(placeholder=label, **extra)

            async def select_one(i):
                self.values[key] = select.values[0].id
                await i.response.edit_message(
                    content=self.hint(), view=self, allowed_mentions=NO_PINGS
                )

            select.callback = select_one
            self.add_item(select)

        if self.kind in ROLES:
            if not self.ticket:
                add(discord.ui.UserSelect, "uid", "대상자 선택")
            add(discord.ui.RoleSelect, "role", "지급·회수할 허용 역할 선택")
        if self.kind in CHANNELS:
            add(discord.ui.ChannelSelect, "target", "설정을 바꿀 채널 선택")
        if not self.ticket:
            add(discord.ui.ChannelSelect, "dest", "공지 채널 선택 · 기존 값 유지 가능")
        submit = discord.ui.Button(
            label="문안 확인과 값 입력", style=discord.ButtonStyle.primary
        )

        async def confirm(i):
            await i.response.send_modal(AdjustForm(self))

        submit.callback = confirm
        self.add_item(submit)

    def hint(self):
        v = self.values
        rows = [f"**{self.kind}** · {actions.INFO[self.kind][1]}"]
        if self.kind in ROLES:
            rows.append(
                "대상자 "
                + (f"<@{v['uid']}>" if v.get("uid") else "미지정")
                + " · 역할 "
                + (f"<@&{v['role']}>" if v.get("role") else "미지정")
            )
        if self.kind in CHANNELS:
            rows.append(
                "변경 채널 " + (f"<#{v['target']}>" if v.get("target") else "미지정")
            )
        rows.append("보낼 곳 " + (f"<#{v['dest']}>" if v.get("dest") else "미지정"))
        return (
            "\n".join(rows)
            + "\n아래에서 작업과 대상을 고른 뒤 문안을 확인하세요. 저장하면 다시 승인 대기가 됩니다."
        )


class AdjustForm(discord.ui.Modal):
    def __init__(self, view):
        super().__init__(title="조치와 문안 검토", timeout=420)
        self.j, self.owner = view.j, view.owner
        self.kind, self.selected = view.kind, dict(view.values)
        b = self.j["body"]
        same = self.kind == b["action"]
        self.fields = {}

        def add(k, label, default, limit):
            item = discord.ui.TextInput(
                label=label,
                max_length=limit,
                default=default[:limit],
                style=discord.TextStyle.paragraph,
            )
            self.add_item(item)
            self.fields[k] = item

        if self.kind in ("규정", "FAQ"):
            add(
                "label",
                "공개 문서 제목 · 동일 제목이면 본문 교체",
                b.get("label", "") if same and not b.get("ticket") else "",
                92,
            )
        if self.kind in ("규정", "FAQ", *CHANNELS, "자동미니"):
            value = b.get("value", "") if same else ""
            if type(value) is bool:
                value = "켜기" if value else "끄기"
            add(
                "value",
                {"저속모드": "저속모드 초 · 0~21600", "자동미니": "켜기 또는 끄기"}.get(
                    self.kind, "실제로 적용할 공개 문구"
                ),
                str(value),
                450,
            )
        if not view.ticket and self.kind != "개발":
            add(
                "proposal",
                "제안 공지 · 별도 게시 선택 가능",
                b.get("proposal", ""),
                860,
            )
        add(
            "text",
            "티켓 답변" if view.ticket else "공개 문안 · 실제 변경 내용과 맞춰 주세요",
            b.get("text", ""),
            860,
        )
        add("solution", "관리실용 조치 설명", b.get("solution", ""), 370)

    async def on_submit(self, i):
        await i.response.defer(ephemeral=True, thinking=True)
        try:
            o = i.client.ops
            o.guard(i)
            if i.user.id != self.owner or not o.is_admin(i):
                raise Notice("설정을 연 관리자만 수정할 수 있어요.")
            j = actions.unpack(
                await o.pool.fetchrow(
                    "SELECT * FROM academy_events.jobs WHERE guild=$1 AND id=$2",
                    o.gid,
                    self.j["id"],
                )
            )
            if j["rev"] != self.j["rev"] or "setup" not in actions.available(j):
                raise Notice("변경된 검토판을 다시 열어 주세요.")
            b = j["body"]
            b.update(self.selected, action=self.kind, combined=True, value="")
            b.pop("replan", None)
            if self.kind not in ROLES:
                b.pop("role", None)
            if self.kind not in CHANNELS:
                b.pop("target", None)
            fields = {k: clean(x.value, x.max_length) for k, x in self.fields.items()}
            if not all(fields.values()):
                raise Notice("빈 항목을 확인하세요.")
            b.update(fields)
            if self.kind == "개발":
                b["proposal"] = b["text"]
            await validate(o, b)
            result = await actions.change(
                o, j, i.user.id, "pending", "조치 및 대상 수정"
            )
            await actions.display(o, result)
            text = "검토판에 저장했어요. 대상과 변경 내용을 확인하고 수락하세요."
        except Notice as exc:
            text = str(exc)
        except Exception as exc:
            text = f"검토판과 대상 권한을 확인하세요. ({type(exc).__name__})"
        await i.edit_original_response(content=text, allowed_mentions=NO_PINGS)
