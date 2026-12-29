"""관리실의 단계별 이벤트 작성. 임시 입력은 메모리 대신 기존 이벤트 레코드에 바로 저장한다."""

from __future__ import annotations

import re
from datetime import datetime

import discord
from operations.visibility import sensitive_options

from ai import Notice
from service import NO_PINGS, plain

from .event_ai import KST, cast_of, clip, field_text, image_url, valid_name
from .event_discord import STANDARD
from .event_routes import key as place_key

FIELDS = {
    "소개": "brief",
    "스토리": "plot",
    "기타": "extra",
    "세계관": "world",
    "지문분량": "writing",
}
QUESTIONS = {
    "장소": (
        "어디서 시작하나요?",
        "예시 · 하람고 정문. 포럼을 먼저 고르려면 작성 화면의 포럼 선택을 이용하세요.",
    ),
    "일정": ("한국 시간으로 언제 시작하고 마치나요?", "예시 · 2027-01-02 19:30"),
    "소개": (
        "참여자에게 어떤 사건으로 소개할까요?",
        "모집 공지에 공개돼요. 반전이나 결말은 스토리에 적으세요.",
    ),
    "등장인물": (
        "어떤 주연이 등장하나요?",
        "한 줄에 한 명씩 이름|설명 또는 이름|설명|사진주소. 이름만 넣어도 돼요.",
    ),
    "스토리": (
        "사건의 흐름과 결말 조건을 적어 주세요.",
        "도입, 전개, 전투 기믹과 분기 등을 적으세요. 한 번에 다 쓰지 않아도 돼요.",
    ),
    "기타": (
        "추가 규칙이나 복선이 있나요?",
        "예시 · 금지 사항, 조연, 아이템, 에피소드 분기",
    ),
    "세계관": (
        "이 사건의 배경 설정을 적어 주세요.",
        "이 이벤트 안에서만 사용할 설정이에요. 기본 세계관은 그대로 유지돼요.",
    ),
    "지문분량": (
        "AI가 장면을 어떻게 서술할까요?",
        "예시 · 전투는 행동 중심으로, 일상은 대화를 길게",
    ),
    "인물설정": (
        "누구의 설정을 더 적을까요?",
        "이미 등록한 주연 한 명의 능력, 성격, 말투를 이어 적어요.",
    ),
}
REQUIRED = ("소개", "시작", "종료", "장소", "등장인물", "스토리")
OPTIONS = {
    *REQUIRED,
    "모집인원",
    "참가조건",
    "진행방식",
    "보상",
    "제목",
    "기타",
    "세계관",
    "유동성",
    "모델",
    "포럼",
    "접수시간",
    "장소수",
    "사진",
    "지문분량",
    "출력토큰",
    "턴방식",
    "묶음수",
    "대사줄",
    "행동줄",
    "지문사진",
    "지문양식",
    "들여쓰기",
    "선작성",
}
HEADING = re.compile(r"^[ \t]*\[([^\n\[\]]+)\][ \t]*[:：]?[ \t]*", re.MULTILINE)


async def read_text(file, guild):
    if not file.filename.lower().endswith(".txt") or file.size > guild.filesize_limit:
        raise Notice(
            "서버 첨부 한도 안의 UTF-8 .txt 파일을 선택해 주세요. 큰 원고는 여러 파일로 나눠 `이어쓰기`로 올릴 수 있어요."
        )
    try:
        text = (await file.read()).decode("utf-8-sig")
    except UnicodeDecodeError:
        raise Notice(
            "메모장에서 다른 이름으로 저장 → 인코딩 UTF-8을 선택해 주세요."
        ) from None
    return field_text(text.replace("\r\n", "\n").replace("\r", "\n"))


def manuscript(text):
    """완성 원고에서 설정을 분리한다. 파일 제목은 공개 제목에 사용하지 않는다."""
    fields = {}
    current = None
    start = 0
    for match in HEADING.finditer(text):
        name = "".join(match[1].split())
        if name not in OPTIONS:
            # 장면 안의 [1화] 같은 소제목은 원문 그대로 보존한다.
            if current in {"스토리", "기타", "세계관", "지문분량", "등장인물", "제목"}:
                continue
            raise Notice(
                f"TXT에서 [{plain(name, 40)}] 항목을 확인해 주세요. 항목명은 /이벤트 도움말에서 볼 수 있어요."
            )
        if current:
            fields[current] = text[start : match.start()].strip()
        elif text[: match.start()].strip():
            raise Notice(
                "TXT의 첫 줄을 [소개] 또는 [제목] 등 대괄호 항목으로 시작해 주세요."
            )
        if name in fields:
            raise Notice(f"원고에 [{name}]이 두 번 있어요. 한 항목으로 합쳐 주세요.")
        current, start = name, match.end()
    if current:
        fields[current] = text[start:].strip()
    fields.pop("제목", None)
    todo = [f"[{k}]" for k in REQUIRED if not fields.get(k)]
    if todo:
        raise Notice(
            "TXT에서 빠졌거나 빈 항목을 채우고 다시 올려 주세요. "
            + " ".join(todo)
            + "\n스토리 한 항목만 올리려면 제목으로 초안을 만든 뒤 `/이벤트 장문`을 사용하세요."
        )
    return {k: field_text(v) for k, v in fields.items() if v}


def file_number(fields, name, default):
    if name not in fields:
        return default
    value = fields[name]
    try:
        number = int(value) if value.isascii() and value.isdecimal() else 0
    except ValueError:
        number = 0
    if number > 0:
        return number
    raise Notice(f"[{name}]에는 1 이상의 정수를 적어 주세요.")


def file_forum(api, value):
    """입력된 포럼은 이 서버에서만, 정확히 하나로 식별될 때만 사용한다."""
    if value in ("", "자동", "기본"):
        return None
    name = value.removeprefix("#").strip()
    channel = re.fullmatch(r"<#([0-9]+)>", value)
    forums = api.forums()
    if channel or name.isdecimal():
        matches = [f for f in forums if str(f.id) == (channel[1] if channel else name)]
    else:
        matches = [f for f in forums if f.name == name]
        if not matches and place_key(name):
            matches = [f for f in forums if place_key(f.name) == place_key(name)]
    if len(matches) != 1:
        reason = "이름이 겹쳐요" if matches else "이 서버에서 포럼을 찾을 수 없어요"
        raise Notice(f"[포럼] {reason}. 포럼 이름이나 채널 ID를 확인해 주세요.")
    return api.forum(matches[0].id, main=True)


def file_place(route):
    """괄호 안의 쉼표는 장소 구분자가 아니다. 경로 원문은 비공개 설정에 남긴다."""
    depth = 0
    first = route
    for pos, char in enumerate(route):
        if char in "(（":
            depth += 1
        elif char in ")）":
            depth = max(0, depth - 1)
        elif not depth and (char in ",，\n→" or route.startswith("->", pos)):
            first = route[:pos]
            break
    place = re.sub(
        r"\s*[(（]\s*(?:시작|출발|기존\s*(?:글|포스트|우선)).*?[)）]\s*$", "", first
    ).strip()
    if not place_key(place):
        raise Notice("[장소]에 시작할 장소 이름을 먼저 적어 주세요.")
    return place


GROUP = re.compile(
    r"(?:(?:초반|중반|후반|최종|오리지널|\d+단계)\s*)?(?:보스|조력자|주연|적군|아군|등장인물)"
)


def file_cast(text):
    """프로필과 단계별 목록에서 같은 주연은 한 명으로 연결한다."""
    if not re.search(r"[:：()（）|]", text):
        return cast_of(text), ""
    cast, notes, described = {}, [], set()

    def actor(raw, info=None, photo=""):
        raw = raw.replace("（", "(").replace("）", ")").strip()
        alias = re.search(r"\([^()]+\)$", raw)
        name = valid_name(raw[: alias.start()] if alias else raw)
        entry = cast.setdefault(name, {"info": "", "url": ""})
        if alias and not entry["info"]:
            entry["info"] = alias[0]
        if info is not None:
            if name in described:
                raise Notice(f"{name}의 상세 설명을 한 줄에 합쳐 주세요.")
            described.add(name)
            entry["info"] = " ".join(filter(None, [entry["info"], info.strip()]))
            if photo.strip() not in ("", "-", "0000"):
                entry["url"] = image_url(photo.strip())

    for line in text.splitlines():
        line = line.strip().removeprefix("- ").strip()
        if not line:
            continue
        if "|" in line:
            for row in re.split(r"[;；]", line):
                if row.strip():
                    actor(*row.split("|", 2))
            continue
        parts = re.split(r"[:：]", line, maxsplit=1)
        label = parts[0].strip()
        if len(parts) == 2:
            if re.match(
                r"^(?:공통|전투 기믹|등장 순서|기믹|페이즈|참고|특이사항)", label
            ):
                notes.append(line)
                continue
            if not GROUP.fullmatch(label):
                actor(label, parts[1])
                continue
            notes.append(line)
        for raw in re.split(r"[,，;；]", parts[-1].rstrip(".")):
            if raw.strip():
                actor(raw)
    if not cast:
        raise Notice("한 명 이상의 주연을 적어 주세요. 예시 · 가람|교사|0000")
    return cast, "\n".join(notes)


def text_parts(body, byte_limit):
    """서버 첨부 한도를 넘긴 원고도 유니코드 한 글자씩 온전히 나눈다."""
    raw = body.encode("utf-8")
    start = 0
    while start < len(raw):
        end = min(start + byte_limit, len(raw))
        while start < end < len(raw) and raw[end] & 0xC0 == 0x80:
            end -= 1
        if end == start:
            raise Notice("텍스트 첨부 용량을 확인해 주세요.")
        yield raw[start:end]
        start = end


def missing(e):
    if e.kind != STANDARD:
        return []
    return [
        name
        for name, ready in (
            ("장소", e.place.strip() and e.forum),
            ("일정", e.start and e.end),
            ("소개", e.brief.strip()),
            ("등장인물", e.cast),
            ("스토리", e.plot.strip()),
        )
        if not ready
    ]


def size(e, name):
    if name == "등장인물":
        return f"{len(e.cast):,}명"
    if name in FIELDS:
        return f"{len(getattr(e, FIELDS[name])):,}자"
    return ""


def prompt(e, last=""):
    todo = missing(e)
    lines = [
        f"## 이벤트 #{e.eid} · {plain(e.title, 65)}",
        "관리실 임시 저장 · 모집 공지는 **제작 완료 → 모집 승인** 후에 올라가요.",
    ]
    if last:
        lines.append(f"**{last} 저장 완료** · {size(e, last) or '반영됨'}")
    lines += [
        f"**장소** {plain(e.place, 75) or '미입력'} · **일정** "
        + (f"<t:{e.start}:f> ~ <t:{e.end}:t>" if e.start else "미입력"),
        " · ".join(
            f"{name} {size(e, name)}" for name in ("소개", "등장인물", "스토리")
        ),
        " · ".join(
            f"{name} {size(e, name)}" for name in ("기타", "세계관", "지문분량")
        ),
    ]
    if todo:
        lines += [
            f"**남은 필수 항목** {' → '.join(todo)}",
            f"**다음 질문**  {QUESTIONS[todo[0]][0]}",
        ]
    else:
        lines.append(
            "필수 항목이 채워졌어요. 더 쓸 내용이 있으면 항목을 고르고, 모두 적었으면 **제작 완료**를 눌러 주세요."
        )
    if last == "등장인물":
        lines.append(
            "기존 주연의 설명은 **인물설정**에서 이어 쓰고, 새 주연은 **등장인물**에서 추가하세요."
        )
    lines.append(
        f"-# 입력창 한 칸에 최대 4,000자씩 반복 저장 · 다시 열려면 `/이벤트 장문`에서 번호 {e.eid}만 선택"
    )
    return "\n".join(lines)


def writable(e):
    if e.state in ("closed", "rejected", "finishing"):
        raise Notice("종료 또는 요약 중인 이벤트예요.")


async def error(i, exc):
    from .event_engine import problem

    if i.response.is_done():
        await i.edit_original_response(content=problem(exc), allowed_mentions=NO_PINGS)
    else:
        await i.response.send_message(
            problem(exc), ephemeral=True, allowed_mentions=NO_PINGS
        )


class Part(discord.ui.Modal):
    def __init__(self, e, name, append=True, forum=None):
        writable(e)
        self.forum = forum
        self.eid, self.rev, self.name = e.eid, e.version, name
        self.append = append and name not in ("장소", "일정")
        label = "추가" if self.append else "입력"
        if self.append and name in FIELDS and getattr(e, FIELDS[name]):
            label = "이어쓰기"
        super().__init__(title=f"#{e.eid} · {name} {label}", timeout=900)
        question, hint = QUESTIONS[name]
        if name == "일정":
            for key, stamp in (("시작", e.start), ("종료", e.end)):
                self.add_item(
                    discord.ui.TextInput(
                        label=f"{key} · 한국 시간",
                        placeholder=hint,
                        default=datetime.fromtimestamp(stamp, KST).strftime(
                            "%Y-%m-%d %H:%M"
                        )
                        if stamp
                        else None,
                        max_length=16,
                    )
                )
        else:
            if name == "인물설정":
                self.add_item(
                    discord.ui.TextInput(label="등록된 주연 이름", max_length=80)
                )
            if label == "이어쓰기":
                previous = getattr(e, FIELDS[name])
                hint = "직전 끝부분 · " + plain(previous[-60:], 65)
            self.add_item(
                discord.ui.TextInput(
                    label=question,
                    placeholder=hint,
                    max_length=4000,
                    default=clip(e.place, 4000)
                    if name == "장소"
                    and e.place
                    and len(e.place.encode("utf-16-le")) <= 8000
                    else None,
                    style=discord.TextStyle.short
                    if name == "장소"
                    else discord.TextStyle.paragraph,
                )
            )

    async def on_submit(self, i):
        engine = i.client.events
        await i.response.defer(thinking=True, ephemeral=sensitive_options(i))
        await engine.guard(i, admin=True)
        if self.name == "일정":
            fields = {"시작": self.children[0].value, "종료": self.children[1].value}
        elif self.name == "인물설정":
            fields = {
                self.name: (self.children[0].value, field_text(self.children[1].value))
            }
        else:
            fields = {self.name: field_text(self.children[0].value)}
        if self.name == "장소" and self.forum is not None:
            fields["포럼"] = self.forum
        await engine.edit(
            i, self.eid, self.rev, fields, append=self.append, writing=self.name
        )

    async def on_error(self, i, error_value):
        await error(i, error_value)


class Choice(discord.ui.Button):
    def __init__(self, label, name, style=discord.ButtonStyle.primary):
        super().__init__(label=label, style=style, row=0)
        self.name = name

    async def callback(self, i):
        await self.view.choose(i, self.name)


class Menu(discord.ui.Select):
    def __init__(self, e):
        options = [
            discord.SelectOption(
                label=k,
                value=k,
                description=(
                    "등록한 주연의 긴 설명 이어쓰기"
                    if k == "인물설정"
                    else "새 주연 추가"
                    if k == "등장인물" and e.cast
                    else "기존 내용 뒤에 이어쓰기"
                    if k in FIELDS and getattr(e, FIELDS[k])
                    else QUESTIONS[k][0]
                ),
            )
            for k in QUESTIONS
            if k != "인물설정" or e.cast
        ]
        super().__init__(
            placeholder="직접 항목 선택 · 기존 글은 이어쓰기", options=options, row=1
        )

    async def callback(self, i):
        await self.view.choose(i, self.values[0])


class ForumChoice(discord.ui.ChannelSelect):
    def __init__(self):
        super().__init__(
            placeholder="포럼을 직접 고른 뒤 장소 입력 · 선택사항",
            row=2,
            channel_types=[discord.ChannelType.forum],
        )

    async def callback(self, i):
        await self.view.choose(i, "장소", forum=self.values[0])


class Writer(discord.ui.View):
    """팝업 제출 직후에는 다음 질문을 버튼으로 제시한다. 답변마다 버전을 대조한다."""

    def __init__(self, e, last=""):
        super().__init__(timeout=900)
        self.eid, self.rev = e.eid, e.version
        todo = missing(e)
        if last in FIELDS or last in ("인물설정", "등장인물"):
            label = "주연 더 추가" if last == "등장인물" else f"{last} 이어쓰기"
            self.add_item(Choice(label, last))
        if todo:
            self.add_item(Choice(f"다음 · {todo[0]}", todo[0]))
        else:
            self.add_item(Choice("제작 완료", "done", discord.ButtonStyle.success))
        self.add_item(Choice("기존 원문 편집", "edit", discord.ButtonStyle.secondary))
        self.add_item(Menu(e))
        self.add_item(ForumChoice())

    async def choose(self, i, name, *, forum=None):
        engine = i.client.events
        await engine.guard(i, admin=True)
        if name == "done":
            await i.response.defer(thinking=True, ephemeral=sensitive_options(i))
            return await engine.finish_writing(i, self.eid, self.rev)
        e = await engine.db.get(self.eid)
        if e.version != self.rev or e.state != "draft":
            raise Notice(
                f"이미 저장했거나 다른 운영진이 수정했어요. `/이벤트 장문`에서 번호 {self.eid}로 다시 여세요."
            )
        if name == "edit":
            from .event_editor import open_text
            return await open_text(i, e)
        await i.response.send_modal(Part(e, name, forum=forum))

    async def on_error(self, i, error_value, item):
        await error(i, error_value)


async def show_writer(i, e, last=""):
    await i.edit_original_response(
        content=prompt(e, last), view=Writer(e, last), allowed_mentions=NO_PINGS
    )
