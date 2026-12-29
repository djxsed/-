"""관리실의 원문 선택과 긴 항목 부분 편집. 미리보기나 영구 버튼에 원문을 저장하지 않는다."""

from __future__ import annotations

import discord
from operations.visibility import sensitive_options

from ai import Notice
from service import NO_PINGS

from .event_ai import pages
from .event_writing import FIELDS, writable

TEXT_FIELDS = {
    **FIELDS,
    "참가조건": "conditions",
    "진행방식": "method",
    "보상": "reward",
}


def segments(text):
    if len(text.encode("utf-16-le")) <= 8000:
        return [text]
    return list(pages(text, 3200))


class TextEditor(discord.ui.Modal):
    def __init__(self, e, key, actor="", page=0):
        from .events import edit_snapshot

        value = e.cast[actor]["info"] if actor else getattr(e, TEXT_FIELDS[key])
        chunks = segments(value)
        page = min(page, len(chunks) - 1)
        self.prefix, self.suffix = "".join(chunks[:page]), "".join(chunks[page + 1 :])
        self.eid, self.rev, self.key, self.actor = e.eid, e.version, key, actor
        self.baseline = edit_snapshot(e)
        super().__init__(
            title=f"#{e.eid} · {key} · {page + 1}/{len(chunks)}", timeout=900
        )
        self.add_item(
            discord.ui.TextInput(
                label=(actor[:20] if actor else key) + " · 이 부분만 변경",
                default=chunks[page],
                required=False,
                max_length=4000,
                style=discord.TextStyle.paragraph,
            )
        )

    async def on_submit(self, i):
        from .events import controls

        await i.response.defer(thinking=True, ephemeral=sensitive_options(i))
        engine = i.client.events
        await engine.guard(i)
        box = self.children[0]
        if box.value == (box.default or ""):
            return await i.edit_original_response(
                content="기존 내용을 유지했어요.",
                view=controls(await engine.db.get(self.eid)),
                allowed_mentions=NO_PINGS,
            )
        value = self.prefix + box.value + self.suffix
        if self.actor:
            value = (self.actor, value)
        await engine.edit(
            i, self.eid, self.rev, {self.key: value}, baseline=self.baseline
        )

    async def on_error(self, i, error):
        from .events import fail

        await fail(i, error)


class TextPicker(discord.ui.View):
    def __init__(self, e, key="", actor="", start=0):
        super().__init__(timeout=900)
        self.eid = e.eid
        self.key, self.actor = key, actor
        if not key:
            self.items = [(k, "") for k in TEXT_FIELDS] + [
                ("인물설정", name) for name in e.cast
            ]
            labels = [f"{k} · {name}" if name else k for k, name in self.items]
        else:
            value = e.cast[actor]["info"] if actor else getattr(e, TEXT_FIELDS[key])
            labels = [
                f"{j}쪽 · {' '.join(x.split())[:32]}"
                for j, x in enumerate(segments(value), 1)
            ]
        start = min(start, (len(labels) - 1) // 25 * 25)
        self.start = start
        self.menu = discord.ui.Select(
            placeholder="수정할 부분 선택" if key else "내용을 불러올 항목 선택",
            options=[
                discord.SelectOption(label=x[:80], value=str(j))
                for j, x in enumerate(labels[start : start + 25], start)
            ],
            row=0,
        )
        self.menu.callback = self.select
        self.add_item(self.menu)
        if len(labels) <= 25:
            self.remove_item(self.prev)
            self.remove_item(self.next)
        else:
            self.prev.disabled = start == 0
            self.next.disabled = start + 25 >= len(labels)

    async def latest(self, i):
        engine = i.client.events
        await engine.guard(i)
        e = await engine.db.get(self.eid)
        writable(e)
        if self.actor and self.actor not in e.cast:
            raise Notice("해당 인물의 이름이 변경됐어요. 항목을 다시 선택해 주세요.")
        return e

    async def select(self, i):
        index = int(self.menu.values[0])
        e = await self.latest(i)
        if self.key:
            return await open_text(i, e, self.key, self.actor, index)
        await open_text(i, e, *self.items[index])

    @discord.ui.button(label="이전 목록", row=1)
    async def prev(self, i, button):
        await i.response.edit_message(
            view=TextPicker(await self.latest(i), self.key, self.actor, self.start - 25)
        )

    @discord.ui.button(label="다음 목록", row=1)
    async def next(self, i, button):
        await i.response.edit_message(
            view=TextPicker(await self.latest(i), self.key, self.actor, self.start + 25)
        )

    async def on_error(self, i, error, item):
        from .events import fail

        await fail(i, error)


async def open_text(i, e, key="", actor="", page=None):
    writable(e)
    if key == "인물설정" and not actor:
        key = ""
    if key:
        if actor and actor not in e.cast:
            raise Notice("등록된 주연 이름을 확인해 주세요.")
        value = e.cast[actor]["info"] if actor else getattr(e, TEXT_FIELDS[key])
        if page is not None or len(value.encode("utf-16-le")) <= 8000:
            return await i.response.send_modal(TextEditor(e, key, actor, page or 0))
    await i.response.send_message(
        f"**#{e.eid} · {key or '항목 편집'}**  기존 내용을 불러와 원하는 부분만 고칠 수 있어요.",
        view=TextPicker(e, key, actor),
        ephemeral=sensitive_options(i),
        allowed_mentions=NO_PINGS,
    )
