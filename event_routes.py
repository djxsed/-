"""서버 안의 실제 Discord ForumChannel만 해석한다. AI가 채널 ID나 글 URL을 지정할 수 없다."""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlsplit

import discord

from ai import Notice
from service import plain

AUTO = "자동"
PREFER = "기존 우선"
REUSE = "기존 전용"
CREATE = "신규 전용"
OFF = "제외"
EVENT_TITLE = re.compile(r"^(?:〔(?:스탠다드|미니|이벤트)\s*\d+|【(?:스탠다드|미니)】)")


def key(s):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", s).casefold())


def aliases(f):
    name = key(f.name)
    names = {name} if name else set()
    if "숙소" in name:
        names.update(
            ("숙소", "협회숙소", "aml숙소", "반요괴협회숙소", "aml반요괴협회숙소")
        )
    elif "기숙사" in name:
        names.add("기숙사")
    elif "동아리" in name:
        names.add("동아리")
    elif "반요괴협회" in name or name in {"aml", "aml본부", "협회본부", "협회"}:
        names.update(("반요괴협회", "aml", "협회본부", "협회", "aml반요괴협회"))
    elif name.endswith("학교") or "하람고" in name or name == "학교":
        names.update(("하람고등학교", "하람고", "학교"))
    elif "병원" in name:
        names.update(("대병원", "병원"))
    elif "도시바깥" in name or "다른곳" in name:
        names.update(("도시바깥", "도시외곽", "도시밖", "다른곳", "시외"))
    elif name == "도시":
        names.update(("도심", "시내"))
    return names


def default_policy(f):
    names = aliases(f)
    return PREFER if "학교" in names or "반요괴협회" in names else CREATE


def thread_id(text, guild_id):
    raw = text.strip().strip("<>")
    if raw.isascii() and raw.isdigit():
        n = int(raw)
    else:
        p = urlsplit(raw)
        m = re.fullmatch(r"/channels/(\d+)/(\d+)(?:/\d+)?/?", p.path)
        if not (
            p.scheme == "https"
            and p.netloc in {"discord.com", "canary.discord.com", "ptb.discord.com"}
            and m
            and int(m[1]) == guild_id
        ):
            raise Notice("이 서버의 포럼 글 링크나 글 ID를 넣어 주세요.")
        n = int(m[2])
    if not 0 < n < 2**63:
        raise Notice("올바른 글 ID를 입력해 주세요.")
    return n


def location_forum(guild, forum_id):
    f = guild.get_channel(forum_id)
    if not (
        isinstance(f, discord.ForumChannel)
        and f.type == discord.ChannelType.forum
        and f.guild.id == guild.id
    ):
        raise Notice(
            "이 서버의 포럼 채널을 선택해 주세요. 일반 채널과 미디어 채널은 사용할 수 없어요."
        )
    return f


class AccessIssue(Notice):
    """명백한 접근 불가만 새 글 대체 대상으로 분류한다."""


def check_access(guild, f, *, main=False, new=False):
    p = f.permissions_for(guild.me)
    if not (p.view_channel and p.read_message_history and p.send_messages_in_threads):
        raise AccessIssue(
            f"<#{f.id}>에서 채널 보기, 기록 보기, 스레드 전송 권한을 확인해 주세요."
        )
    if new and not p.send_messages:
        raise AccessIssue(
            f"<#{f.id}>에 새 게시물을 작성할 수 없어요. 기존 글을 지정하거나 포럼을 바꿔 주세요."
        )
    return p


def topic_match(f, place, title):
    """공백·장식과 장소 앞의 포럼명만 제거한다. '정문'으로 '정문 옆 골목'을 선택하지 않는다."""
    a, b = key(place), key(title)
    if not a or not b or EVENT_TITLE.match(title):
        return 0
    if a == b:
        return 3

    def variants(x):
        return {x} | {
            x[len(prefix) :]
            for prefix in aliases(f)
            if x.startswith(prefix) and len(x) > len(prefix)
        }

    if variants(a) & variants(b):
        return 2
    tagless = re.sub(
        r"^\s*(?:\[[^]]{1,18}\]|【[^】]{1,18}】|〔[^〕]{1,18}〕)\s*", "", title
    )
    if tagless != title and variants(a) & variants(key(tagless)):
        return 1
    return 0


def valid_thread(guild, f, t):
    if not (
        isinstance(t, discord.Thread)
        and t.guild.id == guild.id
        and t.parent_id == f.id
        and t.type == discord.ChannelType.public_thread
    ):
        raise Notice("지정한 서버와 포럼의 공개 게시글인지 확인해 주세요.")
    if t.locked:
        raise AccessIssue(f"<#{t.id}> 글은 잠겨 있어요. 잠금을 변경하지 않았어요.")
    perms = t.permissions_for(guild.me)
    if not (
        perms.view_channel
        and perms.read_message_history
        and perms.send_messages_in_threads
    ):
        raise AccessIssue(f"<#{t.id}>의 보기·기록 보기·답장 권한이 부족해요.")


class Routing:
    policies: dict

    def policy(self, f):
        # 검사 포럼은 명시적으로 전용 글 작성만 허용할 수 있다.
        manual = self.policies.get(str(f.id), AUTO)
        if f.id == self.cfg.forum:
            return CREATE if manual == CREATE else OFF
        return manual if manual != AUTO else default_policy(f)

    def forum(self, fid, *, main=False):
        f = location_forum(self.guild, fid)
        if self.policy(f) == OFF:
            raise Notice(f"<#{fid}> 채널은 이벤트 경로에서 제외돼 있어요.")
        check_access(self.guild, f, main=main)
        return f

    def forums(self):
        return sorted(
            (
                f
                for f in self.guild.forums
                if f.type == discord.ChannelType.forum and f.guild.id == self.guild.id
            ),
            key=lambda f: f.id,
        )

    def catalog(self, notify, *, main=False):
        """모델에는 서버 ID 대신 이 요청에서만 유효한 번호와 포럼 이름을 준다."""
        result = {}
        role = self.guild.get_role(notify)
        for f in self.forums():
            try:
                self.forum(f.id, main=main)
                if self.policy(f) == CREATE:
                    check_access(self.guild, f, new=True)
            except Notice:
                continue
            if role is None or not f.permissions_for(role).view_channel:
                continue
            result[f"F{len(result) + 1}"] = f
        return result

    def infer(self, place, default, notify, *, main=False, hint=0):
        """명시된 장소 접두어, 모델이 본 후보, 현재/기본 포럼 순으로 결정한다."""
        name = key(place)
        scores = {}
        eligible = {f.id for f in self.catalog(notify, main=main).values()}
        for f in self.forums():
            score = max((len(a) for a in aliases(f) if name.startswith(a)), default=0)
            if score:
                scores[f.id] = score
        if scores:
            best = [k for k, v in scores.items() if v == max(scores.values())]
            if len(best) > 1 and hint not in best:
                raise Notice(
                    "이름이 비슷한 포럼이 여럿이에요. 포럼을 직접 지정해 주세요."
                )
            hint = hint if hint in best else best[0]
        if hint and hint not in eligible and hint != default:
            raise AccessIssue(
                "해당 포럼을 자동으로 사용할 수 없어요. 관리실에서 대상 포럼과 권한을 확인해 주세요."
            )
        fid = hint or default
        if not fid:
            raise Notice("장소에 맞는 포럼을 지정해 주세요.")
        return self.forum(fid, main=main).id

    def alternatives(self, e, parent, place, preferred):
        """이벤트에 이미 쓰는 공개 범위 안에서만 별도 장소 글을 연다."""
        spec = e.routes.get(key(place), {})
        if spec.get("thread") or spec.get("mode") in (REUSE, OFF):
            return
        visible = {f.id: f for f in self.catalog(e.notify).values()}
        ids = (
            (spec["forum"],)
            if spec.get("forum")
            else (preferred, parent.forum, e.forum)
        )
        for fid in dict.fromkeys(ids):
            f = visible.get(fid)
            if not f or self.policy(f) not in (CREATE, PREFER):
                continue
            try:
                check_access(self.guild, f, new=True)
            except Notice:
                continue
            if f.flags.require_tag and not any(
                not t.moderated for t in f.available_tags
            ):
                continue
            yield f

    async def primary_forum(self, place, default, notify):
        """접두어와 기본값이 모두 없을 때는 기존 장소가 유일하게 일치하는 포럼만 고른다."""
        if default or any(
            key(place).startswith(a) for f in self.forums() for a in aliases(f)
        ):
            return self.infer(place, default, notify, main=True)
        found = []
        for f in self.catalog(notify, main=True).values():
            if self.policy(f) not in (PREFER, REUSE):
                continue
            matches = await self.candidates(
                f, lambda t, f=f: topic_match(f, place, t.name)
            )
            if matches:
                found.append(f.id)
        if len(found) != 1:
            raise Notice(
                "장소 이름만으로 포럼을 정할 수 없어요. 스탠다드 명령에서 포럼을 직접 지정해 주세요."
            )
        return found[0]

    def route(self, e, place, *, parent=None, hint=0):
        spec = e.routes.get(key(place), {})
        fid = spec.get("forum")
        if not fid:
            fid = (
                e.relocation.get("forum", e.forum)
                if parent is None
                else self.infer(place, parent.forum, e.notify, hint=hint)
            )
        f = self.forum(fid, main=parent is None)
        mode = spec.get("mode", AUTO)
        if mode == AUTO:
            mode = self.policy(f)
        if f.id == self.cfg.forum and (mode != CREATE or spec.get("thread")):
            raise Notice("캐릭터 검사 포럼에서는 이벤트 전용 글만 허용돼요.")
        return f, mode, spec.get("thread", 0)

    async def fetch(self, f, tid):
        t = self.bot.get_channel(tid) or await self.bot.fetch_channel(tid)
        valid_thread(self.guild, f, t)
        return t

    def unoccupied(self, e, t):
        rp = self.bot.rp
        if t.id in rp.opening or t.id in rp.engine.scenes:
            raise Notice(
                f"<#{t.id}>에서 일반 역극이 열려 있어요. 다른 글을 지정해 주세요."
            )
        if t.id in rp.event_threads or any(r.thread == t.id for r in e.rooms):
            raise Notice(
                f"<#{t.id}>은 이미 이벤트에 배정됐어요. 같은 글을 중복 사용하지 않아요."
            )

    async def candidates(self, f, matcher):
        # 캐시 누락은 REST로 보완한다. 비공개 스레드, 다른 포럼 및 다른 서버의 결과를 제외한다.
        def suitable(t):
            return (
                isinstance(t, discord.Thread)
                and t.guild.id == self.guild.id
                and t.parent_id == f.id
                and t.type == discord.ChannelType.public_thread
                and matcher(t)
            )

        active = {t.id: t for t in f.threads if suitable(t)}
        for t in await self.guild.active_threads():
            if suitable(t):
                active[t.id] = t
        if active:
            return list(active.values())
        return [t async for t in f.archived_threads(limit=None) if suitable(t)]

    async def find(self, e, f, place, mode, pinned):
        if pinned:
            found = await self.fetch(f, pinned)
            if EVENT_TITLE.match(found.name):
                raise Notice("다른 이벤트 전용 게시글은 장소로 재사용할 수 없어요.")
        elif mode == CREATE:
            return None
        else:

            def score(t):
                return topic_match(f, place, t.name)

            options = await self.candidates(f, score)
            if not options:
                if mode == REUSE:
                    raise Notice(
                        f"<#{f.id}>에서 ‘{plain(place, 60)}’ 글을 찾지 못했어요. /이벤트 장소지정으로 직접 지정해 주세요."
                    )
                return None
            # 잠긴 글은 풀지 않는다. 유효한 동명 글이 따로 있으면 그 글만 비교한다.
            options = [t for t in options if not t.locked] or options
            best = max(map(score, options))
            matches = [t for t in options if score(t) == best]
            if len(matches) != 1:
                raise Notice(
                    "같은 이름의 장소가 여러 개예요. /이벤트 장소지정에 정확한 글 링크를 넣어 주세요. "
                    + " ".join(f"<#{t.id}>" for t in matches[:5])
                )
            found = matches[0]
            valid_thread(self.guild, f, found)
        self.unoccupied(e, found)
        return found


# '[장소] 헌티드-아카데미 채널 안에서 포스트 생성'은 배경 이름이 아니다.
_AUTO_POST = re.compile(
    r"^(?P<name>.*?)\s*(?:(?:포럼|채널)(?:\s*채널)?\s*)?"
    r"(?:(?:안|내|안쪽)\s*)?(?:에서|에)?\s*(?:새로운?\s*|새\s*)?"
    r"(?:포스트|게시글|글)(?:을|를)?\s*(?:생성|작성|만들기|만들어)(?:해\s*주세요|하기|한다)?[.!\s]*$"
)


def auto_forum_name(place):
    """None은 구체적인 장소, 빈 문자열은 포럼을 별도로 지정한 자동 배치."""
    place = place.strip()
    if place in ("자동", "AI 자동", "자동 배치", "자동 생성"):
        return ""
    match = _AUTO_POST.fullmatch(place)
    if match:
        return match["name"].strip().removeprefix("#").strip()
    return None


def scene_place(value):
    """모델이 채널 ID·링크·생성 지시 또는 공개 줄거리를 제목으로 쓰지 못하게 한다."""
    place = " ".join(value.split())
    if (
        auto_forum_name(place) is not None
        or not key(place)
        or len(place.encode("utf-16-le")) > 96
        or re.search(
            r"[<>{}@:/\\\[\]#\x00-\x1f]|\d{15,}|https?|discord\.gg|(?:반전|비공개|최종\s*보스|스포일러|줄거리)",
            value,
            re.I,
        )
        or EVENT_TITLE.match(place)
    ):
        raise Notice("구체적인 장소명을 확인해 주세요. 예시 · 하람고등학교 운동장")
    return place
