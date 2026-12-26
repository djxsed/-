"""원본 → 휴지통 이동과 되돌리기. 지갑, 결제 내역, Discord 글은 삭제 대상이 아니다."""

from __future__ import annotations
import asyncio
import json
import time
import discord
from ai import Notice
from roleplay.event_ai import clean, clip
from roleplay.event_store import dump
from service import NO_PINGS

TABLES = ("runs", "drafts", "episodes", "record_flags")
LABEL = {
    "draft": "초안/승인 대기",
    "rejected": "취소",
    "missed": "일정 경과",
    "scheduled": "모집 중",
    "posting": "모집 준비",
    "live": "진행 중",
    "finishing": "요약 중",
    "waiting": "다음 화 대기",
    "closed": "완료",
    "npc": "일반 역극",
}


async def catalog(o, mode):
    if mode == "휴지통":
        rows = await o.pool.fetch(
            """SELECT eid,title,created,reason FROM academy_events.trash WHERE guild=$1 ORDER BY created DESC LIMIT 500""",
            o.gid,
        )
        return [
            f"#{r['eid']} · {clean(r['title'], 60)} · {clean(r['reason'], 60)} · <t:{int(r['created'].timestamp())}:d>"
            for r in rows
        ]
    rows = await o.pool.fetch(
        """WITH list AS (
        SELECT coalesce(w.eid,p.eid) eid,coalesce(w.body->>'title',p.title,'제목 없음') title,
        coalesce(w.state,'npc') state,coalesce(p.cnt,0) cnt,
        coalesce((w.body->>'composing')::bool,false) composing,
        coalesce(w.body->>'kind','NPC') kind,
        f.canon, f.world, f.sequel, f.important, coalesce((w.body->>'failures')::int,0) errors
        FROM (SELECT * FROM academy_events.work_items WHERE guild=$1) w FULL JOIN
        (SELECT guild,eid,max(title) title,count(*) cnt FROM academy_events.episodes WHERE guild=$1 GROUP BY guild,eid) p USING(guild,eid)
        LEFT JOIN academy_events.record_flags f USING(guild,eid))
        SELECT *, count(*) OVER (PARTITION BY lower(title)) as duplicates FROM list ORDER BY eid DESC""",
        o.gid,
    )
    out = []
    for r in rows:
        if mode == "미진행" and (
            r["cnt"] or r["state"] not in ("draft", "rejected", "missed")
        ):
            continue
        if mode == "중복후보" and r["duplicates"] < 2:
            continue
        if mode == "오류" and not r["errors"]:
            continue
        if mode == "연계없음" and r["sequel"] is not False:
            continue
        flags = " · ".join(
            [
                name
                for key, name in zip(
                    ("canon", "world", "sequel", "important"),
                    ("정사", "반영", "연계", "중요"),
                )
                if r[key]
            ]
        )
        state = LABEL.get(r["state"], r["state"])
        if r["state"] == "draft":
            state = (
                "작성 중"
                if r["composing"]
                else ("제안" if r["kind"] == "미니" else "승인 대기")
            )
        out.append(
            f"#{r['eid']} {clean(r['title'], 68)} · {state} · {r['cnt']}회 · {flags or ('미분류' if r['sequel'] is None else '연계 없음')}"
        )
    return out


async def snapshot(c, gid, eid, event_only):
    await c.execute("SELECT pg_advisory_xact_lock($1::bigint)", eid)
    data = {}
    for t in TABLES:
        rows = await c.fetch(
            f"SELECT to_jsonb(x) value FROM academy_events.{t} x WHERE guild=$1 AND eid=$2 FOR UPDATE",
            gid,
            eid,
        )
        data[t] = [json.loads(row["value"]) for row in rows]
    work = data["runs"] + data["drafts"]
    episodes = sorted(data["episodes"], key=lambda v: v["episode"])
    if len(work) > 1 or (
        not work
        and (event_only or not episodes or any(x["kind"] != "NPC" for x in episodes))
    ):
        raise Notice("기록 번호 또는 휴지통을 확인하세요.")
    item = work[0] if work else {}
    body = item.get("body", {})
    if (
        item.get("state", "closed") not in ("closed", "rejected", "draft")
        or body.get("announce")
        or body.get("openings")
    ):
        raise Notice(
            "진행 중이거나 후속 일정·공지가 남아 있어요. 먼저 완결 또는 취소를 확인해 주세요."
        )
    if any(
        r.get("lease", 0) > time.time() for r in work + episodes
    ) or await c.fetchval(
        "SELECT 1 FROM academy_events.thread_claims WHERE guild=$1 AND eid=$2", gid, eid
    ):
        raise Notice("전송 중이거나 장소를 사용 중이라 보호했어요.")
    if any(r.get("next_try") is not None and not r.get("message") for r in episodes):
        raise Notice(
            "게시가 남아 있는 기록이에요. 기록재시도 또는 전송 완료 후 확인하세요."
        )
    if any(
        f[k]
        for f in data["record_flags"]
        for k in ("canon", "world", "sequel", "important")
    ):
        raise Notice(
            "정사·세계관·후속·중요 표시를 확인하세요. 보호 중인 기록은 삭제할 수 없어요."
        )
    title = (
        body.get("title")
        or (episodes[-1].get("title") if episodes else "")
        or "제목 없음"
    )
    return data, title, recap(data)


def recap(data):
    episodes = sorted(data["episodes"], key=lambda v: v["episode"])
    body = next(iter(data["runs"] + data["drafts"]), {}).get("body", {})
    return "\n".join(
        f"{v['episode']}화 · {clean(v['summary'], 240)}" for v in episodes[-4:]
    ) or clean(body.get("brief") or body.get("plot") or "미진행 초안", 650)


def audit_channel(o):
    ch = o.guild.get_channel(o.cfg.get("logs", o.staff))
    if not isinstance(ch, discord.TextChannel) or ch.guild.id != o.gid:
        raise Notice("삭제 요약을 남길 로그 채널을 확인하세요.")
    if (
        hasattr(o.guild, "default_role")
        and ch.permissions_for(o.guild.default_role).view_channel
    ):
        raise Notice("일반 유저에게 보이지 않는 로그 채널을 선택하세요.")
    if not ch.permissions_for(o.guild.me).send_messages:
        raise Notice("로그 채널 메시지 전송 권한이 없어요.")
    return ch


async def receipt(o, actor, eid, title, summary, reason, mode):
    channel = audit_channel(o)
    text = clip(
        f"**{mode} 전 보관 · #{eid} {clean(title, 100)}**\n{clean(summary, 1050)}\n사유 · {clean(reason, 220)}\n담당 <@{actor}> · <t:{int(time.time())}:F>\n저장 후 DB 작업을 시도합니다. 최종 결과는 /운영 이력에서 확인하세요.",
        1820,
    )
    try:
        async with asyncio.timeout(10):
            msg = await channel.send(text, allowed_mentions=NO_PINGS)
            if not msg or not msg.id:
                raise Notice("저장 확인 실패")
            return msg.id
    except Exception as exc:
        raise Notice("요약 저장을 확인하지 못해 삭제를 취소했어요.") from exc


async def remove(o, i, eid, reason, confirm, event_only=False):
    if not reason.strip():
        raise Notice("정리 사유를 적어 주세요.")
    async with o.db.tx() as c:
        data, title, summary = await snapshot(c, o.gid, eid, event_only)
        if confirm.strip() != f"삭제 {eid}":
            text = f"**#{eid} · {clean(title, 100)}**\n{summary}\n로그를 남기고 휴지통으로 옮겨요. 30일간 영구 삭제를 잠가요. 계속하려면 확인에 ‘삭제 {eid}’ 입력."
        else:
            mid = await receipt(
                o, i.user.id, eid, title, summary, reason, "휴지통 이동"
            )
            await c.execute(
                "INSERT INTO academy_events.trash(guild,eid,title,payload,reason,actor,receipt) VALUES($1,$2,$3,$4,$5,$6,$7)",
                o.gid,
                eid,
                title,
                dump(data),
                reason,
                i.user.id,
                mid,
            )
            for t in TABLES:
                await c.execute(
                    f"DELETE FROM academy_events.{t} WHERE guild=$1 AND eid=$2",
                    o.gid,
                    eid,
                )
            await o.audit(i.user.id, "휴지통 이동", {"번호": eid, "로그": mid}, conn=c)
            text = f"#{eid} · 휴지통으로 이동했어요. /운영 복구 로 되돌릴 수 있어요."
    o.kb.invalidate()
    await i.edit_original_response(content=text, allowed_mentions=NO_PINGS)


async def trash_action(o, i, eid, confirm=None):
    async with o.db.tx() as c:
        await c.execute("SELECT pg_advisory_xact_lock($1::bigint)", eid)
        row = await c.fetchrow(
            "SELECT *,created+interval '30 days'<=now() AS ready FROM academy_events.trash WHERE guild=$1 AND eid=$2 FOR UPDATE",
            o.gid,
            eid,
        )
        if not row:
            raise Notice("휴지통에서 찾을 수 없어요.")
        if confirm is not None:
            if not row["ready"]:
                raise Notice("30일간 복구가 우선이에요. 자동 영구 삭제는 없어요.")
            if confirm != f"영구삭제 {eid}":
                raise Notice(
                    f"{clean(row['title'], 90)} · 되돌릴 수 없어요. 확인에 ‘영구삭제 {eid}’ 입력."
                )
            mid = await receipt(
                o,
                i.user.id,
                eid,
                row["title"],
                recap(json.loads(row["payload"])),
                row["reason"],
                "영구 삭제",
            )
            action = "영구 삭제"
        else:
            if await c.fetchval(
                "SELECT 1 FROM academy_events.work_items WHERE guild=$1 AND eid=$2 UNION ALL SELECT 1 FROM academy_events.episodes WHERE guild=$1 AND eid=$2",
                o.gid,
                eid,
            ):
                raise Notice("같은 번호가 사용 중이라 복구를 중단했어요.")
            for t, rows in json.loads(row["payload"]).items():
                if t not in TABLES:
                    raise Notice("복구 대상이 올바르지 않아요.")
                if rows:
                    await c.execute(
                        f"INSERT INTO academy_events.{t} SELECT * FROM jsonb_populate_recordset(NULL::academy_events.{t},$1::jsonb)",
                        dump(rows),
                    )
            mid = row["receipt"]
            action = "복구"
        await c.execute(
            "DELETE FROM academy_events.trash WHERE guild=$1 AND eid=$2", o.gid, eid
        )
        await o.audit(i.user.id, action, {"번호": eid, "로그": mid}, conn=c)
    o.kb.invalidate()
    return f"#{eid} · {action} 완료"


async def flags(o, actor, eid, values):
    async with o.db.tx() as c:
        await c.execute("SELECT pg_advisory_xact_lock($1::bigint)", eid)
        if not await c.fetchval(
            "SELECT 1 FROM academy_events.episodes WHERE guild=$1 AND eid=$2",
            o.gid,
            eid,
        ):
            raise Notice("진행된 회차가 있는 기록만 분류할 수 있어요.")
        row = await c.fetchrow(
            "SELECT * FROM academy_events.record_flags WHERE guild=$1 AND eid=$2 FOR UPDATE",
            o.gid,
            eid,
        )
        current = dict(row or {})
        current.update({k: v for k, v in values.items() if v is not None})
        if current.get("world") and not current.get("canon"):
            raise Notice("세계관 반영에는 정사 승인이 필요해요.")
        await c.execute(
            """INSERT INTO academy_events.record_flags(guild,eid,canon,world,sequel,important,review)
        VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT(guild,eid) DO UPDATE SET canon=excluded.canon,world=excluded.world,
        sequel=excluded.sequel,important=excluded.important,review=excluded.review""",
            o.gid,
            eid,
            *[
                current.get(k, None if k == "sequel" else False)
                for k in ("canon", "world", "sequel", "important")
            ],
            current.get("review", ""),
        )
        await o.audit(
            actor,
            "기록 분류",
            {"번호": eid, **{k: v for k, v in values.items() if k != "review"}},
            conn=c,
        )
    o.kb.invalidate()


async def review(o, eid):
    rows = await o.pool.fetch(
        "SELECT title,episode,summary,names,guests FROM academy_events.episodes WHERE guild=$1 AND eid=$2 ORDER BY episode DESC LIMIT 5",
        o.gid,
        eid,
    )
    if not rows:
        raise Notice("진행된 회차가 없어요.")
    ref = await o.kb.search(" ".join(r["summary"] for r in rows)[:2000], "analysis")
    raw = await o.pool.fetchval(
        "SELECT body FROM academy_events.runs WHERE guild=$1 AND eid=$2", o.gid, eid
    )
    run = json.loads(raw or "{}")
    output = await o.router.analyze(
        "summary",
        "운영진용 회고. 주요 사건, 등장·참여 명단, 전투 결과와 밸런스, 상태 변화, 보상 지급 증거, 후속 가능성, 규정·세계관 충돌, 참여와 개선안을 구분한다. 명단과 실제 참가율을 혼동하지 말고 불명은 미확인으로 표시. 정사를 확정하지 않는다.",
        {
            "기록": [dict(x) for x in rows],
            "신청": len(run.get("participants", [])),
            "정원": run.get("capacity"),
            "지문수": run.get("checks"),
            "보상안": run.get("reward"),
            "근거": [r["body"] for r in ref],
        },
    )
    text = clean(output["answer"], 3100)
    await flags(o, o.bot.user.id, eid, {"review": text})
    return text
