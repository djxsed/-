"""공지, 캠페인, 관리 명령. 작업 대상은 관리자가 선택하거나 설정에 미리 고정한다."""

from __future__ import annotations
import json
import discord
from ai import Notice, obj
from roleplay.artwork import scene_tags, PHOTOS
from roleplay.scene_fx import scene_effect
from roleplay.event_ai import enum, STR, clip
from roleplay.event_store import dump
from service import NO_PINGS
from . import actions
from .access import MANAGEMENT_CATEGORY
from .knowledge import sanitized
from .topics import FRIENDLY

MEDIA = ("자동", "Pillow", "혼합", "허가", "없음")
POSTS = ("공지", "캠페인", "메시지")
EDITABLE = {"채널주제", "저속모드", "역할지급", "역할회수", "규정", "FAQ", "자동미니"}
PROMPTS = {
    "질문": "qa",
    "티켓": "ticket",
    "이벤트": "event",
    "역극": "npc",
    "공지": "meeting",
    "서버": "server",
}
TASKS = (
    *POSTS,
    *sorted(EDITABLE),
    "채널생성",
    "채널삭제",
    "채널이름",
    "역할생성",
    "쓰기권한",
    "보기권한",
    "경고",
    "추방",
    "프롬프트",
    "패널수정",
)


def endpoint(o, cid):
    ch = actions.channel(o, cid)
    if ch.id in (o.staff, o.cfg.get("logs")) or ch.category_id in (
        MANAGEMENT_CATEGORY,
        o.cfg.get("category") or -1,
    ):
        raise Notice("관리실·티켓 외의 채널을 지정해 주세요.")
    return ch


async def media(o, ch, text, mode, key="", attachment=None):
    if attachment:
        if attachment.content_type not in (
            "image/png",
            "image/jpeg",
            "image/webp",
            "image/gif",
        ) or attachment.size > min(ch.guild.filesize_limit, 10_000_000):
            raise Notice("10MB와 서버 한도 이내의 PNG, JPG, WebP, GIF를 첨부해 주세요.")
        return {"file": await attachment.to_file()}
    if mode == "없음":
        return {}
    if mode not in MEDIA:
        raise Notice("이미지 설정을 확인해 주세요.")
    events = o.bot.events
    pictures = events.pictures
    key = str(key or "").strip().lstrip("#")
    cfg, _ = await events.db.config()
    events.api.photos = (cfg or {}).get("photos", {})
    photos = events.api.photos
    tags = scene_tags(text, "") or [s for s in PHOTOS if s in text] or ["학교"]
    if key and key not in photos:
        raise Notice("이벤트 사진관리에서 승인된 사진 번호를 지정해 주세요.")
    strike = scene_effect([("안내", text)], ambient=True)
    if mode in ("자동", "혼합", "허가"):
        if not key:
            key = next((k for k, v in photos.items() if v.get("tag") in tags), "")
        if key:
            art = await pictures.selected(ch, key)
            if art:
                return art
            raise Notice("승인 사진 원본과 첨부 권한을 확인해 주세요.")
        if mode == "허가":
            raise Notice(
                "허가 모드는 승인한 사진을 지정하거나 관련 사진을 등록해 주세요."
            )
        if mode == "자동" and pictures.cfg["mode"] == "자동검색":
            try:
                rows = await pictures.find(tags[0], automatic=True)
                if rows and (art := await pictures.render_photo(ch, rows[0])):
                    return art
            except (Notice, TimeoutError, OSError):
                pass
    if strike and (
        art := await pictures.effect(ch, strike, "post-" + text[:80], local=True)
    ):
        return art
    raise Notice("공지 효과를 만들 수 없어요. 파일 첨부 권한을 확인해 주세요.")


def checked_role(o, ch, rid):
    role = o.guild.get_role(rid)
    if role is None or role.guild.id != o.gid or role.is_default() or rid == o.gid:
        raise Notice("전체 역할은 사용할 수 없어요. 서버에 있는 역할 하나를 골라 주세요.")
    if not role.mentionable and not ch.permissions_for(o.guild.me).mention_everyone:
        raise Notice("봇이 그 역할을 멘션할 수 없어요. 해당 역할과 채널의 멘션 권한을 확인해 주세요.")
    return role


async def post(o, kind, ch, text, actor, mode=None, key=None, attachment=None, edit=0, *, mention_role_id=None):
    endpoint(o, ch.id)
    if actor==o.bot.user.id and kind in POSTS:
        from .outreach import publishable
        if not publishable(text):
            raise Notice("내부 메모처럼 보이는 글은 게시하지 않았어요.")
    if not text.strip() or clip(text, 1900) != text:
        raise Notice("본문은 공백을 제외하고 1~1,900자까지 입력해 주세요.")
    if edit and not await o.pool.fetchval(
        "SELECT 1 FROM academy_events.posts WHERE guild=$1 AND channel=$2 AND mid=$3 AND kind=$4",
        o.gid,
        ch.id,
        edit,
        kind,
    ):
        raise Notice(
            "해당 채널에서 이 기능으로 게시한 같은 종류의 메시지 ID만 수정할 수 있어요."
        )
    opts = dict(content=text, allowed_mentions=NO_PINGS)
    if not edit or mode or key or attachment:
        mode = mode or (
            "허가"
            if key
            else "없음"
            if kind == "메시지"
            else o.cfg.get("media", "없음")
        )
        key = (
            key
            if key is not None
            else (o.cfg.get("photo", "") if mode not in ("없음", "Pillow") else "")
        )
        art = await media(o, ch, text, mode, key, attachment)
        if edit:
            opts.update(
                attachments=[art["file"]] if art.get("file") else [],
                embed=art.get("embed"),
            )
        else:
            opts.update(art)
    if edit:
        msg = await ch.get_partial_message(edit).edit(**opts)
    else:
        if mention_role_id is not None:
            # 이미지/문안 준비 도중 삭제된 역할도 확인한다. AI 출력에는 멘션 권한이 없다.
            role = checked_role(o, endpoint(o, ch.id), mention_role_id)
            opts["content"] = f"{role.mention}\n{discord.utils.escape_mentions(text)}"
            opts["allowed_mentions"] = discord.AllowedMentions(
                users=False, roles=[role], everyone=False, replied_user=False
            )
        msg = await ch.send(**opts)
        await o.pool.execute(
            "INSERT INTO academy_events.posts VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING",
            o.gid,
            ch.id,
            msg.id,
            kind,
        )
    from .executor import verify_post
    await verify_post(o,ch,msg,opts["content"])
    await o.audit(
        actor, kind + (" 수정" if edit else " 게시"), {"채널": ch.id, "게시": msg.id, **({"멘션역할": mention_role_id} if mention_role_id and not edit else {})}
    )
    if not edit and getattr(o,"steward",None) and kind in POSTS:
        await o.steward.watch(kind,text,ch.id,msg.id,delay=2)
    return msg


class Plans:
    def __init__(self, h):
        self.h = h
        self.o = h.o

    async def parse(self, request, channel, member, role, kind=None):
        data = {
            "지시": request,
            "작업": kind or "분류",
            "채널": getattr(channel, "name", "미지정"),
            "대상자선택": bool(member),
            "역할": getattr(role, "name", "미지정"),
        }
        out = await self.o.router.ask(
            "meeting",
            FRIENDLY
            + "관리자가 지시한 단일 작업을 분류하고 value에 실제 적용할 문구만 쓴다. 공개 메시지는 바로 게시할 본문, 생성은 이름, 저속모드는 초 숫자, 자동미니는 켜기 또는 끄기, 권한은 허용/거부/초기화, 경고·추방은 사유, 프롬프트는 답변 지침 문장만 쓴다. reason에 영향과 유의점을 쓴다. 복수 작업 또는 불분명하면 보류.",
            data,
            obj(action=enum([*TASKS, "보류"]), value=STR, reason=STR),
            tokens=1200,
        )
        if out["action"] == "보류":
            raise Notice(
                "실행할 작업을 하나씩 지정해 주세요. " + sanitized(out["reason"], 240)
            )
        return dict(
            action=kind or out["action"],
            value=sanitized(out["value"], 900),
            reason=sanitized(out["reason"], 240),
            target=getattr(channel, "id", None),
            uid=getattr(member, "id", None),
            role=getattr(role, "id", None),
        )

    async def prepare(self, b):
        o = self.o
        a = b["action"]
        if a not in TASKS:
            raise Notice("지원하지 않는 작업이에요.")
        if not str(b["value"]).strip() and a not in ("역할지급", "역할회수"):
            raise Notice("적용할 내용이 비어 있어요.")
        if a == "채널삭제":
            if not b.get("target"):
                raise Notice("삭제 대기할 채널을 직접 골라 주세요.")
            ch = o.guild.get_channel(b["target"])
            self.h.bin.check(ch)
            b["before"] = (
                f"{ch.name} · {ch.category_id} · {o.cfg.get('trash_days', 7)}일 유예"
            )
        if a in (*POSTS, "채널이름", "채널주제", "저속모드", "쓰기권한", "보기권한"):
            b["target"] = b.get("target") or (
                o.cfg.get("announce")
                if a == "공지"
                else o.cfg.get("campaign")
                if a == "캠페인"
                else 0
            )
            if not b["target"]:
                raise Notice("대상 채널을 함께 지정해 주세요.")
            ch = endpoint(o, b["target"])
            if a == "채널이름":
                b["before"] = ch.name
        if a in ("경고", "추방", "역할지급", "역할회수") and not b.get("uid"):
            raise Notice("대상 멤버를 직접 선택해 주세요.")
        if a in ("역할지급", "역할회수", "쓰기권한", "보기권한") and not b.get("role"):
            raise Notice("대상 역할을 직접 선택해 주세요.")
        if a in ("쓰기권한", "보기권한"):
            role = o.guild.get_role(b["role"])
            if (
                not role
                or role.managed
                or role.is_default()
                or not role.is_assignable()
                or b["value"] not in ("허용", "거부", "초기화")
            ):
                raise Notice(
                    "봇보다 낮은 일반 역할과 허용·거부·초기화 중 하나를 지정해 주세요."
                )
            b["before"] = getattr(
                ch.overwrites_for(role),
                "send_messages" if a == "쓰기권한" else "view_channel",
            )
        if a in ("역할생성", "채널생성", "채널이름") and not 1 <= len(b["value"]) <= 90:
            raise Notice("이름은 90자 이내로 입력해 주세요.")
        if a in ("규정", "FAQ"):
            b["label"] = b.get("label") or a + " · 자동화"
        if a in EDITABLE:
            await actions.prepare(o, b)
        if a == "프롬프트":
            if b.get("feature") not in PROMPTS.values():
                raise Notice("프롬프트 적용 기능을 지정해 주세요.")
            b["before"] = o.cfg.get("notes", {}).get(b["feature"], "")
        if a == "패널수정":
            if not o.cfg.get("panel_id"):
                raise Notice("먼저 패널을 설치해 주세요.")
            b["before"] = o.cfg.get("panel_body", "")

    async def create(self, b, origin, auto=False):
        o = self.o
        await self.prepare(b)
        r = await o.pool.fetchrow(
            """INSERT INTO academy_events.auto_plans(guild,origin,body) VALUES($1,$2,$3)
             ON CONFLICT DO NOTHING RETURNING *""",
            o.gid,
            origin,
            dump(b),
        )
        if not r:
            return
        if auto:
            await self.decide(r, True, o.bot.user.id, automatic=True)
        else:
            await self.display(r)
        return r["id"]

    async def display(self, r):
        b = json.loads(r["body"])
        ids = " ".join(
            t
            for t in (
                f"<#{b['target']}>" if b.get("target") else "",
                f"<@{b['uid']}>" if b.get("uid") else "",
                f"<@&{b['role']}>" if b.get("role") else "",
                b.get("feature", ""),
                b.get("label", ""),
            )
            if t
        )
        states = {
            "pending": "승인 대기",
            "done": "실행 완료",
            "failed": "결과 확인 필요",
            "rejected": "거절",
            "running": "처리 중","queued":"실행 대기","blocked":"실행 불가","partial":"부분 성공","cancelled":"취소",
        }
        text = f"**운영안 #{r['id']} · {b['action']} · {states[r['state']]}**  {ids}\n{b.get('reason', '')[:230]}\n"
        if "before" in b:
            text += "기존 · " + str(b["before"])[:230] + "\n"
        text += "적용 · " + str(b["value"])[:950] + "\n" + (r["outcome"] or "")
        opts = (
            [("approve", "수락·실행"), ("edit", "내용 수정"), ("reject", "거절")]
            if r["state"] == "pending"
            else []
        )
        await self.h.card("plan", r, text, opts)

    async def update(self, r, actor, value):
        o = self.o
        b = json.loads(r["body"])
        b["value"] = value.strip()
        await self.prepare(b)
        updated = await o.pool.fetchrow(
            """UPDATE academy_events.auto_plans SET rev=rev+1,body=$4,updated=now()
             WHERE guild=$1 AND id=$2 AND rev=$3 AND state='pending' RETURNING *""",
            o.gid,
            r["id"],
            r["rev"],
            dump(b),
        )
        if not updated:
            raise Notice("이미 변경됐어요. 최신 카드를 사용해 주세요.")
        await o.audit(actor, "운영안 수정", {"번호": r["id"]})
        await self.display(updated)

    async def decide(self, r, apply, actor, automatic=False):
        o = self.o
        b = json.loads(r["body"])
        a = b["action"]
        if automatic and a not in (
            "캠페인",
            "공지",
            "FAQ",
            "프롬프트",
            "패널수정",
            "채널주제",
            "저속모드",
        ):
            raise Notice("관리자 검토가 필요한 작업이에요.")
        from .ledger import adapt
        step=adapt(b)
        if apply and step and o.runs.ready and a not in POSTS:
            key=f"plan:{r['id']}"
            async with o.db.tx() as c:
                ok=await c.fetchval("""UPDATE academy_events.auto_plans SET state='running',rev=rev+1,updated=now()
                  WHERE guild=$1 AND id=$2 AND rev=$3 AND state='pending' RETURNING id""",o.gid,r["id"],r["rev"])
                if not ok or not await o.runs.submit(key,[step],actor,c):
                    raise Notice("이미 처리한 운영안이에요.")
            record=await o.runs.run(key)
            if automatic and record["state"]=="done" and a in {"FAQ","채널주제","저속모드","자동미니"}:
                await o.steward.watch(a,"적용한 "+a+" 변경의 효과와 보완할 점을 확인해요.",origin=key,delay=15)
            return
        claimed = await o.pool.fetchrow(
            """UPDATE academy_events.auto_plans SET state=$4,rev=rev+1,updated=now()
            WHERE guild=$1 AND id=$2 AND rev=$3 AND state='pending' RETURNING *""",
            o.gid,
            r["id"],
            r["rev"],
            "running" if apply else "rejected",
        )
        if not claimed:
            raise Notice("먼저 변경되었어요. 최신 상태를 확인해 주세요.")
        state = "rejected"
        outcome = ""
        if apply:
            try:
                async with o.action_lock:
                    outcome = await self.execute(b, actor, r["id"])
                state = "done"
            except Exception as exc:
                state = "failed"
                outcome = (
                    str(exc)[:240]
                    if isinstance(exc, Notice)
                    else type(exc).__name__ + " · 실제 반영 여부를 확인해 주세요."
                )
        done = await o.pool.fetchrow(
            """UPDATE academy_events.auto_plans SET state=$3,outcome=$4,rev=rev+1,updated=now()
            WHERE guild=$1 AND id=$2 RETURNING *""",
            o.gid,
            r["id"],
            state,
            outcome or "",
        )
        await o.audit(
            actor,
            "운영안 " + state,
            {
                "번호": r["id"],
                "작업": a,
                "결과": outcome,
                "기존": b.get("before"),
                "이후": b.get("value"),
            },
        )
        if state=="done" and a in {"FAQ","채널주제","저속모드","자동미니","패널수정","프롬프트"}:
            await o.steward.watch(a,"적용한 "+a+" 변경의 효과와 보완할 점을 확인해요.",
                                  origin=f"plan:{r['id']}",delay=15)
        await self.display(done)

    async def execute(self, b, actor, pid):
        o = self.o
        a, v = b["action"], b["value"]
        why = f"운영안 #{pid} · {actor}"
        if a in POSTS:
            msg = await post(o, a, endpoint(o, b["target"]), v, actor)
            return f"게시 완료 · {msg.id}"
        if a in EDITABLE:
            if a in ("채널주제", "저속모드"):
                endpoint(o, b["target"])
            await actions.apply(o, b)
        elif a in ("경고", "추방"):
            member = await o.guild.fetch_member(b["uid"])
            from .moderation import protected

            if protected(member, o.guild) or member.top_role >= o.guild.me.top_role:
                raise Notice("관리자, 봇, 같거나 높은 역할에는 적용할 수 없어요.")
            if a == "경고":
                result = await self.h.mod.create(
                    member, "수동", v, "", f"plan:{pid}", True, True
                )
                if not result or result["state"] != "applied":
                    raise Notice("경고 카드에서 처리 결과를 확인해 주세요.")
            else:
                await member.kick(reason=why + " " + v[:260])
                try: await o.guild.fetch_member(member.id)
                except discord.NotFound: pass
                else: raise Notice("추방 후에도 대상이 서버에 있어요.")
        elif a == "채널삭제":
            before = b.get("before")
            await self.prepare(b)
            if before != b["before"]:
                raise Notice("채널 또는 보관일이 변경됐어요. 다시 검토해 주세요.")
            return await self.h.bin.stage(o.guild.get_channel(b["target"]), actor)
        elif a == "채널생성":
            ch = await o.guild.create_text_channel(v, reason=why)
            if (await o.guild.fetch_channel(ch.id)).name!=v: raise Notice("생성 채널명 검증 실패")
            return f"새 채널 <#{ch.id}>"
        elif a == "역할생성":
            role = await o.guild.create_role(
                name=v, permissions=discord.Permissions.none(), reason=why
            )
            if (await o.guild.fetch_role(role.id)).name!=v: raise Notice("생성 역할 검증 실패")
            return f"새 역할 <@&{role.id}>"
        elif a in ("채널이름", "쓰기권한", "보기권한"):
            prev = b["before"]
            await self.prepare(b)
            if prev != b["before"]:
                raise Notice("그사이 설정이 바뀌었어요. 다시 검토해 주세요.")
            ch = endpoint(o, b["target"])
            if a == "채널이름":
                await ch.edit(name=v, reason=why)
            else:
                role = o.guild.get_role(b["role"])
                overwrites = ch.overwrites_for(role)
                setattr(
                    overwrites,
                    "send_messages" if a == "쓰기권한" else "view_channel",
                    {"허용": True, "거부": False, "초기화": None}[v],
                )
                await ch.set_permissions(role, overwrite=overwrites, reason=why)
            actual=await o.guild.fetch_channel(ch.id)
            if a=="채널이름":
                if actual.name!=v: raise Notice("채널명 검증 실패")
            elif getattr(actual.overwrites_for(role),"send_messages" if a=="쓰기권한" else "view_channel")!={"허용":True,"거부":False,"초기화":None}[v]:
                raise Notice("권한 검증 실패")
        elif a == "프롬프트":
            notes = dict(o.cfg.get("notes", {}))
            if notes.get(b["feature"], "") != b["before"]:
                raise Notice("지침이 변경됐어요.")
            notes[b["feature"]] = "" if v == "-" else v[:900]
            await o.configure(actor, {"notes": notes})
            saved=await o.pool.fetchval("SELECT config FROM academy_events.ops WHERE guild=$1",o.gid)
            if json.loads(saved).get("notes",{}).get(b["feature"])!=notes[b["feature"]]:raise Notice("저장 지침 검증 실패")
        elif a == "패널수정":
            if o.cfg.get("panel_body", "") != b["before"]:
                raise Notice("패널이 바뀌었어요.")
            await self.h.support.panel(
                actions.channel(o, o.cfg["panel_channel"]),
                o.cfg["panel_title"],
                v,
                o.cfg["panel_id"],
            )
        else:
            raise Notice("지원하지 않는 작업이에요.")
