"""허용된 작업만 정형 값으로 실행한다. AI가 제안한 문장은 권한 또는 실행 인자로 사용하지 않는다."""

from __future__ import annotations
import time
import json
import discord
from ai import Notice, obj
from roleplay.event_ai import STR, clean, clip
from roleplay.event_engine import shuffle_time
from roleplay.event_store import dump
from service import NO_PINGS
from .knowledge import sanitized, link

INFO = {
    "답변": ("메시지 전송", "요청자에게 바로 보임"),
    "공지": ("메시지 전송", "채널 전체에 공개"),
    "개발": ("소스 변경 필요", "개발 제안만 게시, 코드 실행 없음"),
    "역할지급": ("역할 관리", "대상자의 채널 접근이 달라질 수 있음"),
    "역할회수": ("역할 관리", "대상자의 채널 접근이 달라질 수 있음"),
    "채널주제": ("채널 관리", "채널 설명 교체"),
    "저속모드": ("채널 관리", "일반 메시지 전송 간격 변경"),
    "자동미니": ("이벤트 관리", "미니 기획 예약 변경, 기존 회차 유지"),
    "규정": ("운영 설정", "공개 검색 자료를 갱신, 기존 원본 메시지는 보존"),
    "FAQ": ("운영 설정", "공개 질의응답 참고 자료 갱신"),
}
REVERSIBLE = {"역할지급", "역할회수", "저속모드", "채널주제", "자동미니", "규정", "FAQ"}
OPS = {
    "pending": "승인 대기",
    "approved": "승인 · 실행 전",
    "hold": "보류",
    "direct": "직접 처리",
    "reject": "거부",
    "done": "완료",
    "failed": "실패 · 결과 확인 필요",
    "running": "처리 중",
    "reverted": "복구 완료",
    "uncertain": "중단 · 실제 결과 확인 필요",
}
BUTTONS = {
    "approve": "승인",
    "run": "실행",
    "edit": "내용 수정",
    "retry": "대안 생성",
    "hold": "보류",
    "reject": "거부",
    "direct": "직접 처리",
    "resume": "AI 재개",
    "undo": "실행 취소",
    "notice": "제안 공지 게시",
    "update": "업데이트 공지 게시",
    "complete": "직접 처리 완료",
}


def available(j):
    state, b = j["state"], j["body"]
    if state in ("pending", "approved", "hold"):
        return (
            (
                ["approve"]
                if state != "approved"
                else (
                    ["notice", "run"]
                    if j["kind"] == "meeting"
                    and b["action"] != "개발"
                    and not b.get("notice_id")
                    else ["run"]
                )
            )
            + ["edit", "retry", "hold", "reject"]
            + (["direct"] if j["kind"] == "ticket" else [])
        )
    if state == "done":
        return (
            ["update"]
            if j["kind"] == "meeting"
            and b["action"] in REVERSIBLE
            and not b.get("update_id")
            else []
        ) + (
            ["undo"]
            if b["action"] in REVERSIBLE and "before" in b and not b.get("manual")
            else []
        )
    if state == "direct":
        return ["resume", "complete"]
    if state in ("failed", "uncertain"):
        return ["complete", "reject"]
    return []


def unpack(row):
    if not row:
        raise Notice("처리 항목이 없어요.")
    return {**row, "body": json.loads(row["body"])}


def buttons(j):
    v = discord.ui.View(timeout=None)
    for n, key in enumerate(available(j)):
        btn = discord.ui.Button(
            label=BUTTONS[key],
            row=n // 4,
            style=discord.ButtonStyle.success
            if key in ("approve", "run", "update")
            else discord.ButtonStyle.danger
            if key in ("reject", "undo")
            else discord.ButtonStyle.secondary,
            custom_id=f"ops:{j['id']}:{j['rev']}:{key}",
        )
        v.add_item(ActionButton(btn, j["id"], j["rev"], key))
    return v if v.children else None


def card(j):
    b = j["body"]
    kind = "티켓" if j["kind"] == "ticket" else "회의"
    emb = discord.Embed(
        title=f"{kind} #{j['id']} · {OPS[j['state']]}",
        description=clip(b["summary"], 480),
        color=0x297D73 if j["state"] == "done" else 0x465C87,
    )
    for label, key in [
        ("근거", "refs"),
        ("원인과 영향", "cause"),
        ("권장 조치", "solution"),
        ("반복 문의", "frequent"),
        ("제안 공지", "proposal"),
        ("답변 또는 업데이트 초안", "text"),
        ("처리 결과", "result"),
    ]:
        if key == "proposal" and b["action"] == "개발":
            continue
        if b.get(key):
            emb.add_field(
                name=label,
                value=clip(b[key], 930 if key in ("text", "proposal") else 385),
                inline=False,
            )
    a = b["action"]
    desc = f"{a} · {INFO[a][0]} · {INFO[a][1]}"
    if b.get("label") and a in ("규정", "FAQ"):
        desc += f"\n문서 {b['label']}"
    if b.get("target"):
        desc += f"\n대상 <#{b['target']}>"
    if b.get("dest"):
        desc += f" · 게시 <#{b['dest']}>"
    if b.get("role"):
        desc += f" · <@{b['uid']}> → <@&{b['role']}>"
    if "before" in b:
        desc += f"\n기존 {str(b['before'])[:460]} → 변경 {str(b['value'])[:460]}"
    if b.get("jump"):
        desc += f"\n[문의 바로가기]({b['jump']})"
    emb.add_field(name="실행 미리보기", value=clip(desc, 1010), inline=False)
    emb.set_footer(
        text=f"요청 {j['requester']} · 처리 {j['actor'] or '미정'} · 버전 {j['rev']}"
    )
    return emb


async def display(o, j, message=None):
    ch = o.staff_channel()
    if not message and j.get("message"):
        try:
            message = await ch.fetch_message(j["message"])
        except discord.NotFound:
            pass
    opts = dict(embed=card(j), view=buttons(j), allowed_mentions=NO_PINGS)
    if message:
        if message.author.id != o.bot.user.id:
            raise Notice("원본 검토 카드만 수정할 수 있어요.")
        await message.edit(**opts)
    else:
        msg = await ch.send("", **opts)
        await o.pool.execute(
            "UPDATE academy_events.jobs SET message=$3 WHERE guild=$1 AND id=$2 AND rev=$4",
            o.gid,
            j["id"],
            msg.id,
            j["rev"],
        )


async def create(o, kind, actor, b, origin=None):
    async with o.db.tx() as c:
        row = await c.fetchrow(
            """INSERT INTO academy_events.jobs(guild,kind,requester,body,origin)
              VALUES($1,$2,$3,$4,$5) ON CONFLICT(guild,origin) DO NOTHING RETURNING *""",
            o.gid,
            kind,
            actor,
            dump(b),
            origin,
        )
        if not row:
            return
        await o.audit(actor, "검토 요청", {"작업": b["action"]}, job=row["id"], conn=c)
    await display(o, unpack(row))
    return row["id"]


async def change(o, j, actor, state, op, detail=None):
    async with o.db.tx() as c:
        row = await c.fetchrow(
            """UPDATE academy_events.jobs SET actor=$4,state=$5,body=$6,rev=rev+1,updated=now()
            WHERE guild=$1 AND id=$2 AND rev=$3 AND state=$7 RETURNING *""",
            o.gid,
            j["id"],
            j["rev"],
            actor,
            state,
            dump(j["body"]),
            j["state"],
        )
        if not row:
            raise Notice(
                "이미 처리했거나 다른 관리자가 변경했어요. 최신 카드에서 확인하세요."
            )
        await o.audit(
            actor,
            op,
            detail
            or {
                "상태": state,
                "작업": j["body"]["action"],
                "전": j["body"].get("before"),
                "후": j["body"].get("value"),
            },
            job=j["id"],
            conn=c,
        )
    return unpack(row)


async def generate(o, idea, b):
    refs = await o.kb.search(idea, "meeting", n=4)
    report = (await o.bot.events.db.automation())["report"]
    info = await o.router.ask(
        "meeting",
        "서버 개선을 검토한다. 문제와 원인, 구체적 해결 및 부작용을 쓰고 proposal에는 확정 전 공개 제안문, text에는 실행 후 공개 업데이트 문안을 각각 600자 이내 작성한다. 개인 정보와 비공개 근거는 공개 문안에서 제외한다. 개발은 미구현 기획임을 밝힌다.",
        {
            "안건": idea,
            "작업": b["action"],
            "값": b.get("value"),
            "회의": report.get("summary", "")[:800],
            "검색": [r["body"] for r in refs],
        },
        obj(cause=STR, solution=STR, proposal=STR, text=STR),
    )
    for k, v in info.items():
        b[k] = sanitized(v, 800)
    if not b["text"] or not b["proposal"]:
        raise Notice("공개용 초안을 검증하지 못했어요. 민감한 내용을 제외해 주세요.")
    if b["action"] == "개발":
        b["text"] = b["proposal"]
    b["refs"] = " ".join(
        f"[{d['label']}]({link(o.gid, d)})" for d in refs if d["source"] > 0
    )
    return b


def channel(o, cid):
    ch = o.guild.get_channel(cid)
    if not isinstance(ch, discord.TextChannel) or ch.guild.id != o.gid:
        raise Notice("대상 채널이 없어요.")
    return ch


async def subject(o, b):
    role = o.guild.get_role(b["role"])
    if (
        not role
        or role.id not in o.cfg.get("grant", [])
        or role.is_default()
        or role.managed
        or not role.is_assignable()
    ):
        raise Notice("지급 허용 목록과 봇의 역할 순서를 확인하세요.")
    p = role.permissions
    if (
        any(
            (
                p.administrator,
                p.manage_roles,
                p.manage_guild,
                p.manage_channels,
                p.manage_webhooks,
                p.ban_members,
                p.kick_members,
                p.moderate_members,
                p.manage_messages,
                p.manage_threads,
            )
        )
        or role.id in o.cfg.get("managers", {}).values()
        or role.id in (o.bot.service.manager_roles or [])
    ):
        raise Notice("운영 권한이 있는 역할은 사용할 수 없어요.")
    member = await o.guild.fetch_member(b["uid"])
    if member.bot or member.guild.id != o.gid:
        raise Notice("같은 서버의 일반 멤버만 지정하세요.")
    return member, role


async def current(o, b):
    a = b["action"]
    if a in ("역할지급", "역할회수"):
        member, role = await subject(o, b)
        return role in member.roles
    if a in ("저속모드", "채널주제"):
        ch = channel(o, b["target"])
        return ch.slowmode_delay if a == "저속모드" else (ch.topic or "")
    if a == "자동미니":
        cfg, _ = await o.bot.events.db.config()
        if not cfg:
            raise Notice("/이벤트 설정을 먼저 완료하세요.")
        return bool(cfg.get("next"))
    if a in ("FAQ", "규정"):
        return (
            await o.pool.fetchval(
                "SELECT body FROM academy_events.docs WHERE guild=$1 AND source=-1 AND current AND label=$2 ORDER BY stamp DESC LIMIT 1",
                o.gid,
                b["label"],
            )
            or ""
        )
    return None


async def prepare(o, b):
    a = b["action"]
    if a not in INFO:
        raise Notice("허용되지 않은 작업이에요.")
    if a in REVERSIBLE:
        b["before"] = await current(o, b)
        if a in ("역할지급", "역할회수"):
            b["value"] = a == "역할지급"
        if a == "저속모드":
            if not str(b["value"]).isdecimal() or not 0 <= int(b["value"]) <= 21600:
                raise Notice("0~21600초로 입력하세요.")
            b["value"] = int(b["value"])
        if a == "자동미니":
            if b["value"] not in ("켜기", "끄기", True, False):
                raise Notice("켜기 또는 끄기를 지정하세요.")
            b["value"] = b["value"] in (True, "켜기")
        if a in ("규정", "FAQ", "채널주제"):
            b["value"] = sanitized(b["value"], 450)
            if not b["value"]:
                raise Notice("변경할 공개 문구를 넣어 주세요.")
        if b["value"] == b["before"]:
            raise Notice("이미 해당 값이에요.")
    return b


async def apply(o, b, undo=False):
    a = b["action"]
    if a not in REVERSIBLE:
        raise Notice("자동 실행 범위를 벗어났어요.")
    old = b["value" if undo else "before"]
    new = b["before" if undo else "value"]
    if await current(o, b) != old:
        raise Notice("미리보기 이후 값이 바뀌어 중단했어요.")
    if a in ("역할지급", "역할회수"):
        member, role = await subject(o, b)
        if (role in member.roles) != old:
            raise Notice("역할이 바뀌어 작업을 중단했어요.")
        await (member.add_roles if new else member.remove_roles)(
            role, reason="승인된 운영 변경"
        )
    elif a in ("채널주제", "저속모드"):
        await channel(o, b["target"]).edit(
            **({"topic": new} if a == "채널주제" else {"slowmode_delay": new}),
            reason="승인된 운영 변경",
        )
    elif a == "자동미니":
        cfg, rev = await o.bot.events.db.config()
        if bool(cfg.get("next")) != old:
            raise Notice("자동 미니 설정이 변경됐어요.")
        cfg["next"] = shuffle_time(cfg) if new else 0
        await o.bot.events.db.configure(cfg, rev)
    else:
        async with o.db.tx() as c:
            await c.execute("SELECT pg_advisory_xact_lock($1::bigint)", o.gid)
            prev = await c.fetchval(
                "SELECT body FROM academy_events.docs WHERE guild=$1 AND source=-1 AND current AND label=$2 FOR UPDATE",
                o.gid,
                b["label"],
            )
            if (prev or "") != old:
                raise Notice("문서가 이미 바뀌었어요.")
            await c.execute(
                "UPDATE academy_events.docs SET current=false WHERE guild=$1 AND source=-1 AND label=$2",
                o.gid,
                b["label"],
            )
            if new:
                await c.execute(
                    """INSERT INTO academy_events.docs(guild,source,mid,scope,label,body,stamp)
                    VALUES($1,-1,$2,'public',$3,$4,$2)""",
                    o.gid,
                    time.time_ns() // 1000,
                    b["label"],
                    new,
                )
        o.kb.invalidate()


async def send_text(o, b, key):
    if not b.get(key):
        raise Notice("전송 내용이 비어 있어요.")
    ch = channel(o, b["dest"])
    if b.get("ticket"):
        if not o.tickets.valid(ch) or ch.id != b["ticket"]:
            raise Notice("티켓 범위가 변경됐어요.")
    msg = await ch.send(
        clip(b[key], 1650), allowed_mentions=NO_PINGS, suppress_embeds=True
    )
    return msg.id


async def execute(o, j, user, op):
    if op not in available(j):
        raise Notice("더 이상 쓸 수 없는 버튼이에요.")
    b = j["body"]
    if (
        b["action"] in REVERSIBLE or j["kind"] == "meeting"
    ) and not user.guild_permissions.administrator:
        raise Notice("설정 변경과 공개 게시에는 관리자 권한이 필요해요.")
    if (
        b.get("ticket")
        and op in ("run", "approve")
        and not o.tickets.valid(channel(o, b["ticket"]))
    ):
        raise Notice("원래 티켓 채널이 삭제되었거나 카테고리가 바뀌었어요.")
    if op in ("approve", "hold", "reject", "direct", "resume", "complete"):
        state = {
            "approve": "approved",
            "hold": "hold",
            "reject": "reject",
            "direct": "direct",
            "resume": "pending",
            "complete": "done",
        }[op]
        if op == "complete":
            b["manual"] = True
        result = await change(o, j, user.id, state, BUTTONS[op])
        if j["kind"] == "ticket" and op in ("direct", "resume", "complete", "reject"):
            if b["action"] == "답변":
                await o.tickets.pause(b["ticket"], op == "direct", user.id)
        return result
    if op == "retry":
        if j["kind"] == "ticket":
            out = await o.router.ask(
                "ticket",
                "확정할 수 없는 일은 명시하고 다른 안전한 답변 문안과 운영진 조치를 제안한다. 실행을 약속하지 않는다.",
                {k: b.get(k) for k in ("summary", "cause", "text", "solution")},
                obj(text=STR, solution=STR),
            )
            for k, x in out.items():
                b[k] = sanitized(x, 800)
        else:
            await generate(o, b["summary"], b)
        return await change(o, j, user.id, "pending", "대안 생성")
    # 서버 작업 전에 처리권을 커밋한다. 네트워크 결과가 불확실하면 자동 재전송하지 않는다.
    claim = await change(o, j, user.id, "running", BUTTONS[op] + " 시작")
    b = claim["body"]
    state = "done"
    try:
        async with o.action_lock:
            if op == "notice":
                b["notice_id"] = await send_text(o, b, "proposal")
                state = "approved"
            elif op == "update":
                b["update_id"] = await send_text(o, b, "text")
            elif op == "undo":
                await apply(o, b, True)
                state = "reverted"
            elif op == "run":
                if b["action"] in REVERSIBLE:
                    await apply(o, b)
                else:
                    b["update_id"] = await send_text(o, b, "text")
                if j["kind"] == "ticket" and b["action"] == "답변":
                    await o.tickets.pause(b["ticket"], False, user.id)
            else:
                raise Notice("작업을 확인하세요.")
        b["result"] = BUTTONS[op] + " 완료"
    except Exception as exc:
        state = "failed"
        b["result"] = (
            str(exc)
            if isinstance(exc, Notice)
            else f"{type(exc).__name__} · Discord {getattr(exc, 'code', '-')} · 실제 반영 여부 확인 후 직접 처리"
        )
    return await change(
        o,
        claim,
        user.id,
        state,
        BUTTONS[op] + " 결과",
        {"결과": b["result"], "게시": b.get("update_id") or b.get("notice_id")},
    )


async def original(i, jid, rev):
    o = i.client.ops
    j = unpack(
        await o.pool.fetchrow(
            "SELECT * FROM academy_events.jobs WHERE guild=$1 AND id=$2", o.gid, jid
        )
    )
    o.guard(i, "ticket" if j["kind"] == "ticket" else "meeting")
    if (j["kind"] == "meeting" or j["body"]["action"] in REVERSIBLE) and not o.is_admin(
        i
    ):
        raise Notice("변경 검토 및 공개 게시에는 관리자 권한이 필요해요.")
    if rev != j["rev"] or (i.message and i.message.id != j["message"]):
        raise Notice("지난 카드예요. 최신 카드를 확인하세요.")
    return o, j


class Edit(discord.ui.Modal):
    def __init__(self, j):
        super().__init__(title="수정 후 다시 승인", timeout=420)
        self.jid, self.rev = j["id"], j["rev"]
        self.fields = []
        for k, label in (
            ("proposal", "제안 공지"),
            ("text", "답변 또는 업데이트 초안"),
            ("solution", "운영진 조치"),
        ):
            if k == "proposal" and (
                j["kind"] == "ticket" or j["body"]["action"] == "개발"
            ):
                continue
            if k == "text" and j["kind"] == "ticket" and j["body"]["action"] != "답변":
                continue
            self.fields.append(k)
            self.add_item(
                discord.ui.TextInput(
                    label=label,
                    default=j["body"].get(k, "")[:880],
                    max_length=880,
                    style=discord.TextStyle.paragraph,
                    required=k != "solution",
                )
            )
        if j["body"]["action"] in ("규정", "FAQ", "채널주제", "저속모드", "자동미니"):
            self.fields.append("value")
            v = j["body"]["value"]
            v = ("켜기" if v else "끄기") if type(v) is bool else str(v)
            self.add_item(
                discord.ui.TextInput(
                    label="실제로 적용할 값", default=v, max_length=450
                )
            )

    async def on_submit(self, i):
        await i.response.defer(thinking=True, ephemeral=True)
        try:
            o, j = await original(i, self.jid, self.rev)
            if "edit" not in available(j):
                raise Notice("수정할 수 없는 상태예요.")
            for k, item in zip(self.fields, self.children):
                j["body"][k] = clean(item.value, 900)
            if "value" in self.fields:
                if not i.user.guild_permissions.administrator:
                    raise Notice("관리자만 적용 값을 수정할 수 있어요.")
                await prepare(o, j["body"])
            result = await change(o, j, i.user.id, "pending", "문안 수정")
            await display(o, result)
            text = "수정했어요. 새 문안을 확인하고 승인하세요."
        except Exception as exc:
            text = (
                str(exc)
                if isinstance(exc, Notice)
                else "수정 결과를 이력에서 확인하세요."
            )
        await i.edit_original_response(content=text, allowed_mentions=NO_PINGS)


class ActionButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"ops:(?P<id>\d+):(?P<rev>\d+):(?P<op>[a-z]+)",
):
    def __init__(self, item, jid, rev, op):
        super().__init__(item)
        self.jid, self.rev, self.op = jid, rev, op

    @classmethod
    async def from_custom_id(cls, i, item, match):
        return cls(item, int(match["id"]), int(match["rev"]), match["op"])

    async def callback(self, i):
        try:
            if self.op != "edit":
                await i.response.defer(thinking=True, ephemeral=True)
            o, j = await original(i, self.jid, self.rev)
            if self.op == "edit" and "edit" in available(j):
                return await i.response.send_modal(Edit(j))
            result = await execute(o, j, i.user, self.op)
            await display(o, result, i.message)
            text = OPS[result["state"]]
        except Exception as exc:
            text = (
                str(exc)
                if isinstance(exc, Notice)
                else f"처리 결과를 /운영 이력에서 확인하세요. {type(exc).__name__}"
            )
        if i.response.is_done():
            await i.edit_original_response(content=text, allowed_mentions=NO_PINGS)
        else:
            await i.response.send_message(
                text, ephemeral=True, allowed_mentions=NO_PINGS
            )
