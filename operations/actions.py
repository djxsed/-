"""허용된 작업만 정형 값으로 실행한다. AI가 제안한 값은 검증과 관리자 승인을 통과한 경우만 적용한다."""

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
from .answer_sources import attach_links, destination, verify

INFO = {
    "답변": ("메시지 전송", "요청자에게 바로 보임"),
    "공지": ("메시지 전송", "채널 전체에 공개"),
    "개발": ("추가 설계 필요", "게시 보류 · 실제 작업 선택 필요"),
    "실행계획": ("단계별 작업", "각 단계에서 권한과 한도 재확인"),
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
    "queued":"실행 대기","partial":"부분 성공","blocked":"실행 불가","cancelled":"취소","verifying":"결과 검증 중",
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
    "plan": "조치안 작성",
    "fast": "수락·실행",
    "setup": "조치·대상 설정",
    "approve": "승인만",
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
    if state in ("pending","approved","hold") and j["kind"]=="meeting":
        if b["action"]=="실행계획":
            return ["fast","hold","reject"] if b.get("frozen") else ["fast","retry","hold","reject"]
        if b["action"]=="개발":
            return ["setup","retry","hold","reject"]
    if state in ("pending", "approved", "hold") and b.get("qa"):
        return (["run"] if state=="approved" else ["fast"]) + ["edit","hold","reject"]
    if state in ("pending", "approved", "hold"):
        tools = ["setup", "edit", "retry", "hold", "reject"] + (
            ["direct"] if j["kind"] == "ticket" else []
        )
        if j["kind"] == "ticket" and b.get("combined"):
            tools.insert(0, "plan")
        if b.get("needs"):
            return [x for x in tools if x != "edit"]
        return (
            (["fast"] if b.get("combined") and state != "approved" else [])
            + (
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
            + tools
        )
    if state == "done":
        return (
            ["update"]
            if (j["kind"] == "meeting" or b.get("combined"))
            and b["action"] in REVERSIBLE
            and not b.get("manual")
            and not b.get("uncertain_send")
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
        b = j["body"]
        label = BUTTONS[key]
        if key == "fast":
            label = (
                ("수락·답변" if j["kind"] == "ticket" else "수락·게시")
                if b["action"] not in REVERSIBLE
                else (
                    "수락·적용 후 답변"
                    if j["kind"] == "ticket"
                    else "수락·적용 후 공지"
                )
            )
        if key=="fast" and b["action"]=="실행계획":
            label="계획 실행"
        if key == "run":
            label = (
                "변경만 적용"
                if b["action"] in REVERSIBLE
                else ("답변 전송" if j["kind"] == "ticket" else "공지 게시")
            )
        if key == "update" and j["kind"] == "ticket":
            label = "답변 전송"
        btn = discord.ui.Button(
            label=label,
            row=n // 4,
            style=discord.ButtonStyle.success
            if key in ("fast", "run", "update")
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
    if b.get("qa"):
        kind = "/질문" if b.get("slash") else "질의응답"
    if b.get("number"):
        kind = f"제안 {b['number']}번"
    emb = discord.Embed(
        title=f"{kind} #{j['id']} · "
        + (
            "실행 대기열 등록" if b.get("initiative") else "적용 완료 · 전송 확인 필요"
            if j["state"] == "done" and "전송 확인 필요" in b.get("result", "")
            else OPS[j["state"]]
        ),
        description=clip(b["summary"], 480),
        color=0x297D73 if j["state"] == "done" else 0x465C87,
    )
    for label, key in [
        ("먼저 조치·대상 설정을 열어 주세요", "needs"),
        ("추가 문의 · 문안 재확인 필요", "followup"),
        ("근거", "refs"),
        ("원인과 영향", "cause"),
        ("권장 조치", "solution"),
        ("반복 문의", "frequent"),
        ("제안 공지", "proposal"),
        (
            "보낼 답변"
            if j["kind"] == "ticket"
            else (
                "개발 제안 · 자동 변경 없음"
                if b["action"] == "개발"
                else "업데이트 공지"
            ),
            "text",
        ),
        ("처리 결과", "result"),
    ]:
        if key == "proposal" and b["action"] == "개발":
            continue
        if b.get(key):
            value=clip(b[key],930 if key in ("text","proposal") else 330)
            if key=="refs" and b.get("qa") and b.get("links"):
                from .answer_sources import attach_links
                # Retain complete Markdown links on the review card.
                lines=[]
                for pair in b["links"]:
                    part=attach_links("",[pair]).partition("참고 · ")[2]
                    if part and part not in lines and len("\n".join(lines+[part]).encode("utf-16-le"))<=1390:
                        lines.append(part)
                value="\n".join(lines) or "현재 확인 가능한 출처 없음"
            emb.add_field(
                name=label,
                value=value,
                inline=False,
            )
    a = b["action"]
    desc = f"{a} · {INFO[a][0]} · {INFO[a][1]}"
    if b.get("frozen"):
        from .executor import preview
        desc=preview(b["steps"])
    elif a=="실행계획":
        for i,step in enumerate(b["steps"],1):
            desc+=f"\n{i}. {step['op']} · "+clip((step.get("trigger") or "")+" "+step["value"],175)
    if b.get("label") and a in ("규정", "FAQ"):
        desc += f"\n문서 {b['label']}"
    if b.get("target") and not b.get("frozen"):
        desc += f"\n대상 <#{b['target']}>"
    if b.get("dest"):
        desc += f" · 게시 <#{b['dest']}>"
    if b.get("role"):
        desc += f" · <@{b['uid']}> → <@&{b['role']}>"
    if "before" in b:

        def shown(v):
            if type(v) is bool:
                if a == "자동미니":
                    return "켜기" if v else "끄기"
                return "역할 있음" if v else "역할 없음"
            if a == "저속모드":
                return f"{v}초"
            return str(v) or "없음"

        desc += f"\n기존 {clip(shown(b['before']), 165)} → 변경 {clip(shown(b['value']), 460)}"
    elif b.get("needs") and b.get("value"):
        desc += f"\n검토할 값 · {str(b['value'])[:450]}"
    if b.get("jump"):
        desc += f"\n[문의 바로가기]({b['jump']})"
    emb.add_field(name="실행 미리보기", value=clip(desc, 1010), inline=False)
    if b.get("combined") and j["state"] in ("pending", "hold", "approved"):
        if b.get("qa"):
            tip = "수락·답변을 누르면 원래 질문 채널에 한 번만 전송해요. 보류·반려는 이곳에만 표시돼요."
        elif j["kind"] == "ticket" and a == "답변":
            tip = "수락·답변은 위 문안만 보냅니다. 서버 변경이 필요하면 조치안 작성 또는 조치·대상 설정을 누르세요."
        elif a=="실행계획":
            tip="승인한 단계만 적용하고 다시 조회해요. /실행 상태에서 결과를 확인할 수 있어요."
        elif a=="개발":
            tip="대안 생성으로 실행 가능한 작업을 고르거나 조치·대상 설정에서 직접 정해 주세요."
        elif b.get("needs"):
            tip = "조치·대상 설정을 마쳐야 승인할 수 있어요."
        elif a in REVERSIBLE:
            tip = "수락하면 변경 후 전송해요. 승인만 누르면 적용과 게시를 따로 결정할 수 있어요."
        else:
            tip = "수락하면 지정 채널에 문안만 게시합니다."
        emb.add_field(name="다음 단계", value=tip, inline=False)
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
    emb = card(j)
    opts = dict(embed=emb, view=buttons(j), allowed_mentions=NO_PINGS)
    if not ch.permissions_for(o.guild.me).embed_links:
        text = "\n".join(
            [
                f"**{emb.title}**",
                emb.description,
                *[f"**{x.name}** · {x.value}" for x in emb.fields],
            ]
        )
        opts.update(content=text, embed=None)
        if clip(text, 1950) != text:
            opts.update(
                content=clip(text, 1750)
                + f"\n검토 #{j['id']} · 관리실의 링크 첨부 권한을 켜고 /운영 처리목록에서 다시 열어 주세요.",
                view=None,
            )
    elif message and getattr(message, "content", ""):
        opts["content"] = ""
    if message:
        if message.author.id != o.bot.user.id:
            raise Notice("원본 검토 카드만 수정할 수 있어요.")
        await message.edit(**opts)
    else:
        msg = await ch.send(opts.pop("content", ""), **opts)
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
            # 이전 전송이 권한 오류로 실패했다면 저장된 동일 검토판으로 재개한다.
            row = await c.fetchrow(
                "SELECT * FROM academy_events.jobs WHERE guild=$1 AND origin=$2",
                o.gid,
                origin,
            )
            if not row or row["message"]:
                return
        else:
            await o.audit(
                actor, "검토 요청", {"작업": b["action"]}, job=row["id"], conn=c
            )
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
        if state=="running" and (j["body"].get("frozen") or j["body"].get("ledger_apply")) and op in (BUTTONS["run"]+" 시작",BUTTONS["fast"]+" 시작"):
            if not await o.runs.submit(f"job:{j['id']}",j["body"]["steps"],actor,c):
                raise Notice("이미 승인한 실행안이에요.")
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


async def generate(o, idea, b, *, background=""):
    from .history import passage
    refs = await o.kb.search(idea, "meeting", n=4)
    report = (await o.bot.events.db.automation())["report"]
    info = await o.router.analyze(
        "meeting",
        "서버 개선을 검토한다. 문제와 원인, 구체적 해결 및 부작용을 쓰고 proposal에는 확정 전 공개 제안문, text에는 실행 후 공개 업데이트 문안을 각각 600자 이내 작성한다. 개인 정보와 비공개 근거는 공개 문안에서 제외한다. 개발은 미구현 기획임을 밝힌다. 운영 기능은 이용자가 겪는 불편과 달라질 실제 행동 한 가지를 첫 문장에 담는다. 역극 소재라면 결정적인 모순이나 긴박한 첫 장면, 참가 방식과 선택의 대가를 보여 준다. 보상이나 승인 사실을 창작하지 않는다.",
        {
            "안건": idea,
            **({"이번_배경": background} if background else {}),
            "작업": b["action"],
            "값": b.get("value"),
            "회의": report.get("summary", "")[:800],
            "검색": [passage(r,idea) for r in refs],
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
    if a not in ("역할지급", "역할회수") and await current(o, b) != old:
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
    if a in ("저속모드","채널주제"):
        fresh=await o.guild.fetch_channel(b["target"])
        actual=fresh.slowmode_delay if a=="저속모드" else (fresh.topic or "")
    else:
        actual=await current(o,b)
    if actual!=new: raise Notice(f"{a} · 결과 불일치 · 요청 {str(new)[:130]} · 실제 {str(actual)[:130]}")


async def send_text(o, b, key,*,readback=True):
    from .executor import verify_post
    if not b.get("ticket") and not b.get("qa"):
        from .outreach import publishable
        if not publishable(b.get(key,"")):
            raise Notice("운영 메모가 포함되어 게시하지 않았어요. 이용자가 볼 문구로 수정해 주세요.")
    if not b.get(key):
        raise Notice("전송 내용이 비어 있어요.")
    ch = destination(o,b) if b.get("qa") else channel(o,b["dest"])
    if b.get("qa"):
        await verify(o,b,ch)
        if b.get("slash"):
            from service import plain
            text = f"**질문**  {plain(b['question'],380)}\n\n**답변**  {clip(b[key],900)}"
            msg = await ch.send(attach_links(text,b.get("links",())),allowed_mentions=NO_PINGS,suppress_embeds=True)
            await verify_post(o,ch,msg,attach_links(text,b.get("links",())))
            return msg.id
        if ch.id != o.bot.service.cfg.qa:
            raise Notice("질의응답방에서만 답할 수 있어요.")
        msg = await ch.send(
            attach_links(clip(b[key], 1500),b.get("links",())),
            reference=ch.get_partial_message(b["reply_id"]).to_reference(
                fail_if_not_exists=True
            ),
            allowed_mentions=NO_PINGS,
            suppress_embeds=True,
        )
        await verify_post(o,ch,msg,attach_links(clip(b[key],1500),b.get("links",())))
        return msg.id
    if b.get("ticket"):
        if not o.tickets.valid(ch) or ch.id != b["ticket"]:
            raise Notice("티켓 범위가 변경됐어요.")
    if not b.get("ticket") and ch.id == o.cfg.get("announce") and hasattr(o, "center"):
        from .publishing import post

        msg = await post(o, "공지", ch, clip(b[key], 1650), o.bot.user.id)
    else:
        msg = await ch.send(
            clip(b[key], 1650), allowed_mentions=NO_PINGS, suppress_embeds=True
        )
        if readback: await verify_post(o,ch,msg,clip(b[key],1650))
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
        and op in ("run", "approve", "fast", "update")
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
            if b.get("ticket") and (b["action"] == "답변" or b.get("combined")):
                await o.tickets.pause(b["ticket"], op == "direct", user.id)
        return result
    if op == "plan":
        if not user.guild_permissions.administrator:
            raise Notice("서버 관리자만 조치안을 요청할 수 있어요.")
        from .proposals import ticket_plan

        await ticket_plan(o, b)
        return await change(o, j, user.id, "pending", "티켓 조치안 작성")
    if (
        op == "retry"
        and b.get("ticket")
        and not b.get("combined")
        and b["action"] in REVERSIBLE
    ):
        raise Notice("조치·대상 설정에서 실제 작업과 답변을 지정하세요.")
    if op == "retry":
        if j["kind"] == "ticket":
            out = await o.router.ask(
                "ticket",
                "확정할 수 없는 일은 명시하고 다른 안전한 답변 문안과 운영진 조치를 제안한다. 실행을 약속하지 않는다.",
                {
                    k: (clean(b.get(k, ""), 280) if k == "followup" else b.get(k))
                    for k in (
                        "summary",
                        "followup",
                        "cause",
                        "text",
                        "solution",
                        "action",
                        "value",
                    )
                },
                obj(text=STR, solution=STR),
            )
            for k, x in out.items():
                b[k] = sanitized(x, 800)
            if not b.get("text"):
                raise Notice("안전한 답변을 만들지 못했어요. 내용을 직접 수정하세요.")
        elif b.get("replan") or b["action"]=="개발" or (b.get("needs") and b.get("number")):
            from .proposals import plan

            updated = await plan(o, b["summary"])
            j["body"] = dict(updated, number=b.get("number"))
        else:
            await generate(o, b["summary"], b)
        return await change(o, j, user.id, "pending", "대안 생성")
    if op not in ("fast", "notice", "run", "update", "undo"):
        raise Notice("작업을 확인하세요.")
    # 서버 작업 전에 처리권을 커밋한다. 네트워크 결과가 불확실하면 자동 재전송하지 않는다.
    if b["action"]=="실행계획" and not b.get("frozen"):
        from .blueprint import reviewed
        from .executor import compile_request
        j["body"]=await compile_request(o,b["summary"]) or await reviewed(o,b)
        return await change(o,j,user.id,"pending","이전 계획 세부 대상 확인")
    if op in ("run","fast") and o.runs.ready and b["action"] in REVERSIBLE:
        from .ledger import adapt
        steps=[adapt(b)]
        if op=="fast":
            if not b.get("dest") or not b.get("text"): raise Notice("답변 문안과 대상 채널을 확인해 주세요.")
            dest=channel(o,b["dest"])
            perms=dest.permissions_for(o.guild.me)
            if not perms.send_messages or not perms.read_message_history: raise Notice("게시 및 기록 보기 권한이 필요해요.")
            steps.append(dict(op="메시지",value=clip(b["text"],1650),before=None,target=dest.id,
                              ticket=b.get("ticket"),delivery=j["id"],depends=True))
        b.update(steps=steps,ledger_apply=True)
    claim = await change(o, j, user.id, "running", BUTTONS[op] + " 시작")
    b = claim["body"]
    if op in ("run","fast") and (b.get("frozen") or b.get("ledger_apply")):
        await o.runs.run(f"job:{j['id']}")
        return unpack(await o.pool.fetchrow("SELECT * FROM academy_events.jobs WHERE guild=$1 AND id=$2",o.gid,j["id"]))
    state = "done"
    changed = False
    sending = False
    try:
        async with o.action_lock:
            if op == "notice":
                b["notice_id"] = await send_text(o, b, "proposal")
                state = "approved"
            elif op == "update":
                b["update_id"] = await send_text(o, b, "text")
                if b.get("ticket"):
                    await o.tickets.pause(b["ticket"], False, user.id)
            elif op == "undo":
                await apply(o, b, True)
                state = "reverted"
            elif op in ("run", "fast"):
                deliver = op == "fast" or b["action"] not in REVERSIBLE
                if deliver:
                    dest = destination(o,b) if b.get("qa") else channel(o,b["dest"])
                    perm = dest.permissions_for(o.guild.me)
                    if (
                        not b.get("text")
                        or not (perm.send_messages_in_threads if isinstance(dest,discord.Thread) else perm.send_messages)
                    ):
                        raise Notice(
                            "전송할 문안과 봇의 메시지 보내기 권한을 확인하세요."
                        )
                if b["action"] in REVERSIBLE:
                    await apply(o, b)
                    changed = True
                if deliver:
                    sending = True
                    b["update_id"] = await send_text(o, b, "text")
                    sending = False
                    if b.get("ticket"):
                        await o.tickets.pause(b["ticket"], False, user.id)
            else:
                raise Notice("작업을 확인하세요.")
        b["result"] = (f"자율운영 #{b['initiative']}에 등록 · /자동화 자율운영에서 결과 확인" if b.get("initiative") else BUTTONS[op]+" 완료")
    except Exception as exc:
        state = "failed"
        b["result"] = (
            str(exc)
            if isinstance(exc, Notice)
            else f"{type(exc).__name__} · Discord {getattr(exc, 'code', '-')} · 실제 반영 여부 확인 후 직접 처리"
        )
        if changed and sending:
            # 이미 반영한 조치는 반복하지 않는다. 전송 여부가 불명확할 땐 수동 확인만 허용한다.
            state = "partial"
            b["uncertain_send"] = not isinstance(
                exc, (discord.Forbidden, discord.NotFound, Notice)
            )
            b["result"] = "변경 적용 완료 · 공지/답변 전송 확인 필요. " + b["result"]
    if state=="done" and j["kind"]=="meeting" and not b.get("uncertain_send") and not b.get("initiative"):
        mid=b.get("update_id") or 0
        await o.steward.watch("업데이트",b.get("text") if mid else "적용한 운영 변경을 확인하고 보완해요.",
                              b.get("dest") if mid else 0,mid,origin=f"post:{mid}" if mid else f"job:{j['id']}",delay=5)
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
            if (
                k == "text"
                and j["kind"] == "ticket"
                and j["body"]["action"] != "답변"
                and not j["body"].get("combined")
            ):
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
            if "text" in self.fields and not j["body"]["text"]:
                raise Notice("보낼 내용을 입력하세요.")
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
            if self.op == "setup" and "setup" in available(j):
                if not o.is_admin(i):
                    raise Notice("서버 관리자만 변경 대상을 지정할 수 있어요.")
                from .proposals import Adjust

                view = Adjust(j, i.user.id)
                return await i.edit_original_response(
                    content=view.hint(), view=view, allowed_mentions=NO_PINGS
                )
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
