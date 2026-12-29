"""채널 공유 전에 질문 원문과 완성된 답변을 모두 확인한다."""
import re
import unicodedata

# 날짜·이벤트 번호·Discord 채널 ID나 일반적인 규칙 질문과 구별한다.
_SENSITIVE = re.compile(
    r"(?<!\d)(?:0(?:1[016789]|2|[3-6][1-5]|70)|\+82[ .-]?10)[ .-]?\d{3,4}[ .-]?\d{4}(?!\d)"
    r"|(?<!\d)\d{6}[ -]?[1-8]\d{6}(?!\d)"
    r"|[\w.+-]+@[\w.-]+\.[a-z가-힣]{2,}"
    r"|\b(?:sk-(?:or-v1-|proj-)?|mfa\.)[a-z0-9_.-]{10,}"
    r"|[a-z0-9_-]{22,}\.[a-z0-9_-]{5,}\.[a-z0-9_-]{20,}"
    r"|(?:api[ _-]?key|비밀번호|비번|인증\s*(?:코드|번호)|주민등록번호|주민번호|계좌번호|"
    r"카드번호|집\s*주소|실거주지|실제\s*주소|전화번호|연락처|본명|실명|여권번호|"
    r"password|bearer\s+\S{6,}|access[_ -]?token|discord[_ -]?token|봇\s*토큰)"
    r"|(?:내|제|본인|나의|저의|개인|<@!?\d+>)\s*(?:경고|징계|제재|차단|신고|계좌|잔액|결제|환불|이의|소명|주소|연락|이메일|메일\s*주소)"
    r"|(?:경고|징계|제재|차단|신고|환불|결제)\s*(?:사유|내역|당사자|기록)"
    r"|(?:\[비공개\]|\[대외비\]|나만\s*보이게|비밀로\s*해|신고자|피해자\s*정보)"
    r"|(?<!\d)\d{4}[ -]\d{4}[ -]\d{4}[ -]\d{4}(?!\d)"
    r"|(?:계좌|은행)\s*[:：]?\s*\d{2,}[ -]?\d{2,}"
    r"|discord(?:app)?\.com/api/(?:v\d+/)?webhooks/\d+/",
    re.I,
)


def sensitive(*parts):
    for part in parts:
        text = unicodedata.normalize("NFKC", str(part or ""))
        text = re.sub(r"[\u200b-\u200d\ufeff*`~]", "", text)
        if _SENSITIVE.search(text):
            return True
    return False


def sensitive_options(i):
    data = getattr(i, "data", None)
    if not isinstance(data, dict):
        return False
    stack = list(data.get("options", [])) + list(data.get("components", []))
    while stack:
        option = stack.pop()
        stack.extend(option.get("options", []))
        stack.extend(option.get("components", []))
        if isinstance(option.get("component"), dict):
            stack.append(option["component"])
        if option.get("type") in (3, 4) and sensitive(option.get("value")):
            return True
    return False
