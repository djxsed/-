"""회원이 올린 운영 참고 자료. 공식 판정과 분리하고 첨부 원본은 다운로드하지 않는다."""
import re
from .visibility import sensitive

KINDS = {"유저사례", "유저소통", "기타"}
HINTS = {
    "유저사례": re.compile("통과방|관캐|통과.{0,5}(목록|기록|사례)|처벌|사례|징계|제재.{0,4}기록"),
    "유저소통": re.compile("소통|잡담|채팅|대화|타주제|통방|반응|여론|근황"),
    "기타": re.compile("파트너|제휴|이미지|소스|그림|사진|자료실|배경화면|일러스트"),
}
PERSON = re.compile(r"^\s*(?:대상(?:자)?|처벌자|닉네임|유저명?|사용자|오너|신고자|가해자|피해자|아이디|ID|user(?:name)?)\s*[:：]", re.I)
HIDE = re.compile(r"\[(?:비공개|제외|사담|대외비|폐기|구버전)\]|\|\|")


def extract(message, label, *, title="", limit=None):
    from .knowledge import sanitized
    from .discovery import FORBID
    text = message.content or ""
    if message.webhook_id or (message.author.bot and label != "유저사례"):
        return ""
    if text.lstrip().startswith(("/", "!")) or HIDE.search(title + "\n" + text):
        return ""
    parts = [text]
    if label in ("유저사례", "기타"):
        for embed in getattr(message, "embeds", ())[:3]:
            parts.extend([embed.title or "", embed.description or ""])
            parts.extend(f"{f.name} · {f.value}" for f in embed.fields[:10]
                         if not PERSON.match(f.name + ":"))
    if label == "기타":
        for a in getattr(message, "attachments", ())[:5]:
            if getattr(a, "is_spoiler", lambda: False)():
                continue
            if (a.content_type or "").startswith("image/") or re.search(
                r"\.(png|webp|gif|jpeg|jpg|avif)$", a.filename, re.I
            ):
                parts.append(f"이미지 · {a.filename} · {getattr(a, 'description', None) or ''}")
        if not text.strip() and len(parts) == 1 and title:
            parts.append("자료 포스트")
        if re.search(r"https?://|discord\.gg/", text, re.I):
            parts.append("원문에 외부 링크 포함")
    raw = "\n".join(parts)
    if HIDE.search(raw) or sensitive(title):
        return ""
    if label in ("캐릭터","집단"):
        from .forums import PRIVATE_LINE
        raw = "\n".join(line for line in raw.splitlines() if not PRIVATE_LINE.search(line) and not sensitive(line))
    if label == "유저사례":
        raw = "\n".join(line for line in raw.splitlines() if not PERSON.match(line))
        # 공개된 처벌의 유형·규칙을 남기되 대상 계정은 검색용 본문에 남기지 않는다.
        raw = re.sub(r"<@!?\d+>", "", raw)
        raw = re.sub(r"(?:징계|차단|경고|제재|처벌)\s*(사유|기록|내역)", r"처벌 \1", raw)
        raw = raw.replace("징계", "처벌")
    if sensitive(raw) or re.search(r"(?<!\d)\d{4}[- ]?\d{4}[- ]?\d{4}[- ]?\d{4}(?!\d)", raw):
        return ""
    body = sanitized(raw, limit or (480 if label == "유저소통" else 1700))
    if not body or FORBID.search(body) or FORBID.search(title):
        return ""
    return body


def prefix(label):
    return f"[{label} 참고 · 규정이나 승인 증명 아님] "


def rank(doc, query, kind, words, channel=""):
    """제목과 본문만 비교한다. 반복되는 안내 문구는 검색 근거가 아니다."""
    from .knowledge import tokens
    label = doc["label"]
    if kind not in {"qa", "ticket", "public", "meeting", "analysis", "server"}:
        return 0
    body = doc["body"].removeprefix(prefix(label))
    relevant = HINTS[label].search(query)
    common = {"뭐야", "알려", "려줘", "주세요", "어떻", "어디", "하나", "있어", "어떤", "하는", "에서", "나요", "인가", "가요", "알려줘"}
    matched = (tokens(body) & words) - common
    if not matched and not (relevant and ((tokens(channel) & words) - common)):
        return 0
    if label == "유저소통" and not relevant and not any(
        len(term) >= 3 or re.search(r"(?<![가-힣a-z0-9])" + re.escape(term) + r"(?:은|는|이|가|의|를|을|란)?(?![가-힣a-z0-9])", query.casefold()) for term in matched
    ) and len(matched) < 2:
        return 0
    return sum(min(10, len(t)) for t in matched) + (10 if relevant else 0)
