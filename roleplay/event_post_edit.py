"""운영진이 공개된 주연 메시지를 제자리에서 고치고 다음 연기용 기억을 정정한다."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, replace

import discord
from operations.visibility import sensitive_options

from ai import Notice, digest
from service import NO_PINGS, plain

from .event_continuity import snapshot
from .event_discord import HOOK_NAME
from .event_engine import recent_dialogue
from .event_memory import _PIN, _facts, _select, _summary, _voices, refresh_digest
from .event_performance import _key, remember_battle
from .event_style import action_only

log = logging.getLogger("academy")
_LINK = re.compile(
    r"https://(?:(?:ptb|canary|www)\.)?discord(?:app)?\.com/channels/([0-9]{1,20})/([0-9]{1,20})/([0-9]{1,20})/?(?:[?#].*)?"
)
_WRONG = "지정한 이벤트 장소에 이 봇이 게시한 주연 지문의 메시지 링크를 사용해 주세요."


def parse_link(value, guild):
    match = _LINK.fullmatch(value.strip().strip("<>"))
    if (
        not match
        or int(match[1]) != guild
        or not all(0 < int(k) < 2**64 for k in match.groups())
    ):
        raise Notice(
            "이 서버에서 주연 지문을 우클릭한 뒤 ‘메시지 링크 복사’를 선택해 주세요."
        )
    return int(match[2]), int(match[3])


def post_record(r, mid):
    for turn in reversed(r.story.get("posts", [])):
        for row in turn["rows"]:
            if row[0] == mid:
                return turn, row
    return None, None


@dataclass(frozen=True)
class Target:
    eid: int
    thread: int
    mid: int
    name: str
    hook: int
    prefix: str
    original: str
    stamp: str

    @property
    def limit(self):
        return 2000 - len(self.prefix.encode("utf-16-le")) // 2


def target_for(engine, e, r, msg):
    """웹훅 표시 이름만으로 소유권을 판단하지 않는다. R11 지문은 저장된 본문·회차도 대조한다."""
    _, row = post_record(r, msg.id)
    proxy = getattr(msg, "webhook_id", None) or 0
    prefix = ""
    if proxy:
        if proxy not in (r.hook, e.hook):
            raise Notice(_WRONG)
        name = msg.author.name
    elif engine.api.mine(msg):
        name = next(
            (n for n in e.cast if msg.content.startswith(f"### {plain(n, 100)}\n")), ""
        )
        prefix = f"### {plain(name, 100)}\n"
    else:
        raise Notice(_WRONG)
    body = msg.content[len(prefix) :]
    if not name or name not in e.cast or not body.strip():
        raise Notice(_WRONG)
    if row:
        if row[1] != name or row[2].strip() != body.strip():
            raise Notice(
                "저장된 지문과 Discord 원문이 달라요. 현재 글과 배역을 확인해 주세요."
            )
    else:
        known = any(f"{name} {body}" in text for text in (r.recent, r.public_log))
        posted = r.pending.get("posted", {})
        sending = any(v == msg.id for v in posted.values())
        # 예전 버전은 ID를 남기지 않았다. 재사용 포스트의 이전 이벤트 글과 공지는 제외한다.
        when = discord.utils.snowflake_time(msg.id).timestamp()
        if not (
            known
            or sending
            or (
                proxy
                and e.start
                and e.start <= when <= e.end
                and name in {*r.leads, *e.performed}
            )
        ):
            raise Notice(_WRONG)
    stamp = digest(str(getattr(msg, "edited_at", None)), msg.content)
    return Target(e.eid, r.thread, msg.id, name, proxy, prefix, body, stamp)


async def fetch_target(engine, e, thread, mid):
    r = next((room for room in e.rooms if room.thread == thread), None)
    if not r:
        raise Notice(_WRONG)
    ch = await engine.api.thread(e, r)
    if (
        ch.id != thread
        or ch.guild.id != engine.api.guild.id
        or ch.parent_id != (r.forum or e.forum)
    ):
        raise Notice(_WRONG)
    try:
        msg = await ch.fetch_message(mid)
    except (discord.NotFound, KeyError) as exc:
        raise Notice(
            "원문을 찾지 못했어요. 삭제된 글인지 메시지 링크를 확인해 주세요."
        ) from exc
    if msg.id != mid:
        raise Notice(_WRONG)
    return target_for(engine, e, r, msg), r, ch, msg


async def owned_hook(engine, ch, hook_id):
    hook = engine.api.hooks.get(ch.parent_id)

    def matches(x):
        return (
            x
            and x.id == hook_id
            and getattr(x, "token", None)
            and x.name == HOOK_NAME
            and getattr(getattr(x, "user", None), "id", None) == engine.bot.user.id
        )

    if matches(hook):
        return hook
    # 새 웹훅을 만들면 예전 글을 수정할 수 없다. 원본에 쓰인 웹훅만 복구한다.
    hook = next((x for x in await ch.parent.webhooks() if matches(x)), None)
    if not hook:
        raise Notice(
            "원래 지문을 보낸 이벤트 웹훅을 찾지 못했어요. 포럼의 웹훅 관리 권한과 원본 웹훅을 확인해 주세요."
        )
    engine.api.hooks[ch.parent_id] = hook
    return hook


def _swap_once(text, old, new, *, later=0):
    if not old:
        return text
    pos = len(text)
    for _ in range(1 + later):
        pos = text.rfind(old, 0, pos)
        if pos < 0:
            return text
    return text[:pos] + new + text[pos + len(old) :]


def _strip_record(text, facts):
    return " / ".join(x for x in text.split(" / ") if x not in facts)


def correct_memory(e, r, target, new):
    """완료된 다른 턴은 유지한다. 최근 발행분은 메시지 ID 순서로, 구버전은 남은 원문으로 정정한다."""
    name, old = target.name, target.original
    story = r.story
    pending = r.pending
    r.preview = {}
    r.cue = {}
    for index, mid in pending.get("posted", {}).items():
        if mid == target.mid:
            pending["messages"][int(index)] = [name, new]
            pending.update(
                note=" ".join(action_only(t) for n, t in pending["messages"] if n)[
                    :500
                ],
                discard_note=True,
            )
            return
    entry, row = post_record(r, target.mid)
    previous = recent_dialogue([[name, old]])
    current = recent_dialogue([[name, new]])
    entries = story.get("posts", [])
    later = []
    if entry:
        later = entries[entries.index(entry) + 1 :]
        previous = recent_dialogue([[n, t] for _, n, t in entry["rows"]])
        row[2] = new
        current = recent_dialogue([[n, t] for _, n, t in entry["rows"]])
    last = (
        entry["turn"] == story.get("last")
        if entry
        else f"{name} {old}" in r.recent or previous == r.recent
    )
    if last:
        r.recent = current if entry else _swap_once(r.recent, previous, current)
    count = sum(
        recent_dialogue([[n, t] for _, n, t in item["rows"]]) == previous
        for item in later
    )
    # public_log는 장소 제목 앞 공백이 제거되고 오래된 턴이 앞쪽부터 잘린다.
    r.public_log = _swap_once(
        r.public_log, previous.strip(), current.strip(), later=count
    )[-5500:]
    if (
        entry
        and entry["turn"].startswith(f"{e.episode}화 ")
        and not count
        and previous.strip() not in r.public_log
        and current.strip() not in r.public_log
    ):
        # 해당 턴의 첫 부분만 잘렸다면 남은 원문만 정정한다.
        r.public_log = _swap_once(r.public_log, f"{name} {old}", f"{name} {new}")[
            -5500:
        ]
    timeline = story.get("timeline", [])
    prior = set(_facts(old))
    turn = (
        entry["turn"]
        if entry
        else next(
            (
                x["시점"]
                for x in reversed(timeline)
                if any(
                    v.startswith(name + " · ")
                    and prior.intersection(v.partition(" · ")[2].split(" / "))
                    for v in x.get("결과", [])
                )
            ),
            story.get("last") if last else None,
        )
    )
    for item in timeline:
        if item.get("시점") != turn:
            continue
        if entry:
            item["결과"] = _select(
                _summary([(n, t) for _, n, t in entry["rows"]]), set(), 700, last=2
            )
        else:
            others = []
            for v in item["결과"]:
                if v.startswith(name + " · "):
                    remain = _strip_record(v.partition(" · ")[2], prior)
                    if remain:
                        others.append(name + " · " + remain)
                else:
                    others.append(v)
            item["결과"] = _select(others + _summary([(name, new)]), set(), 700, last=2)
        item.pop("연출용", None)
    if turn:
        stem = f"{turn} · {name} · "
        keep = [
            x
            for x in story.get("anchors", [])
            if not (x.startswith(stem) and x[len(stem) :] in prior)
        ]
        keep.extend(
            stem + f
            for f in _facts(new)
            if _PIN.search(f) and not f.startswith("미확정")
        )
        story["anchors"] = list(dict.fromkeys(keep))[-72:]
        said = story.get("said", [])
        for idx, item in enumerate(reversed(timeline)):
            if idx >= len(said):
                break
            if item.get("시점") == turn:
                old_ids = set(_voices(name, old))
                said[-idx - 1] = list(
                    dict.fromkeys(
                        [h for h in said[-idx - 1] if h not in old_ids]
                        + list(_voices(name, new))
                    )
                )[-48:]
    if last:
        r.note = " ".join(action_only(r.recent).split())[:500]
        r.clue = ""
    # 기술과 부상 중 고친 문장에서 비롯된 기록만 없앤다. 직후의 치료나 이동은 시간순으로 다시 적용한다.
    state = e.battle.get(name, {})
    old_key = _key(old)
    for key in ("상태변화", "최근기술"):
        if key in state:
            state[key] = [
                x
                for x in state[key]
                if not (
                    _key(x)
                    and (
                        _key(x) in old_key
                        or any(len(_key(f)) > 9 and _key(f) in _key(x) for f in prior)
                    )
                )
            ]
    if entry:
        physical = entry["before"]
        for item in [entry, *later]:
            item["before"] = physical
            messages = [(n, t) for _, n, t in item["rows"]]
            physical = snapshot(e, replace(r, story={"physical": physical}), messages)
            remember_battle(e, [(n, t) for n, t in messages if n == name])
        story["physical"] = physical
    else:
        # R11의 public_log가 잘려 있어도 구버전 상태를 통째로 초기화하지 않는다.
        if last or turn:
            before = story.get("physical", {})
            cleaned = {n: dict(v) for n, v in before.items()}
            old_effects = snapshot(e, replace(r, story={"physical": {}}), [(name, old)])
            for key, value in old_effects.get(name, {}).items():
                if cleaned.get(name, {}).get(key) == value:
                    cleaned[name].pop(key, None)
            replay = [(name, new)]
            if not last and turn:
                found = False
                for item in timeline:
                    if item.get("시점") == turn:
                        found = True
                    elif found:
                        replay.extend(
                            (name, x.partition(" · ")[2])
                            for x in item.get("결과", [])
                            if x.startswith(name + " · ")
                        )
            story["physical"] = snapshot(
                e, replace(r, story={"physical": cleaned}), replay
            )
            remember_battle(e, replay)
    refresh_digest(story, rebuild=True)
    # 수신한 참가자의 글·시간·진행 위치는 그대로 둔다.
    if (
        pending.get("messages")
        and not pending.get("index")
        and not any(
            pending.get(k) for k in ("sending", "receipts", "opened", "deadline")
        )
    ):
        r.pending = {}


async def save_post(engine, i, target, body):
    await engine.guard(i, admin=True)
    body = body.replace("\r\n", "\n").replace("\r", "\n")
    if not body.strip() or len(body.encode("utf-16-le")) // 2 > target.limit:
        raise Notice(
            f"공백만 있는 글은 저장하지 않아요. 본문은 Discord 기준 {target.limit}자 이내로 입력해 주세요."
        )
    async with engine.edit_claim(target.eid) as (e, save):
        latest, r, ch, msg = await fetch_target(engine, e, target.thread, target.mid)
        if latest != target:
            raise Notice("편집 중 원문이 바뀌었어요. 최신 메시지로 다시 열어 주세요.")
        if body == latest.original:
            return "변경한 내용이 없어 원문을 유지했어요."
        hook = await owned_hook(engine, ch, target.hook) if target.hook else None

        async def edit(value):
            if hook:
                return await hook.edit_message(
                    target.mid, thread=ch, content=value, allowed_mentions=NO_PINGS
                )
            return await msg.edit(
                content=target.prefix + value, allowed_mentions=NO_PINGS
            )

        correct_memory(e, r, target, body)
        await edit(body)
        try:
            await save()
        except Exception as err:
            # 저장이 확정되지 않으면 다른 관리자의 새 편집을 건드리지 않고 원문만 복원한다.
            try:
                check = await ch.fetch_message(target.mid)
                if check.content == target.prefix + body:
                    await edit(target.original)
                elif check.content != target.prefix + target.original:
                    raise Notice("원문이 도중에 변경됐어요.")
            except Exception:
                log.exception(
                    "지문 수정 저장 중 Discord 복원 실패 · 이벤트 %s · 글 %s",
                    target.eid,
                    target.mid,
                )
                raise Notice(
                    "DB 저장과 원문 복원에 실패했어요. 해당 글과 이벤트 기억을 확인해 주세요."
                ) from err
            raise Notice(
                "이벤트 기억을 저장하지 못해 공개 글을 원문으로 되돌렸어요."
            ) from err
    return f"#{target.eid} · {plain(target.name, 60)} 지문을 수정했어요. 다음 작성부터 정정한 내용을 참고해요."


class Editor(discord.ui.Modal):
    def __init__(self, target, fail):
        super().__init__(title=f"#{target.eid} · 주연 지문 수정", timeout=900)
        self.target = target
        self.fail = fail
        self.box = discord.ui.TextInput(
            label=target.name[:40],
            style=discord.TextStyle.paragraph,
            default=target.original,
            max_length=target.limit,
            required=True,
        )
        self.add_item(self.box)

    async def on_submit(self, i):
        await i.response.defer(thinking=True, ephemeral=sensitive_options(i))
        engine = i.client.events
        result = await save_post(engine, i, self.target, self.box.value)
        await engine.ok(i, result)

    async def on_error(self, i, error):
        await self.fail(i, error)


class EditButton(discord.ui.View):
    def __init__(self, target, user, fail):
        super().__init__(timeout=900)
        self.target = target
        self.user = user
        self.fail = fail

    @discord.ui.button(label="원문 편집", style=discord.ButtonStyle.primary)
    async def open_editor(self, i, button):
        if i.user.id != self.user:
            raise Notice("명령을 실행한 관리자만 이 편집창을 열 수 있어요.")
        await i.response.send_modal(Editor(self.target, self.fail))

    async def on_error(self, i, error, item):
        await self.fail(i, error)
