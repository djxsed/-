"""지문에서 실제로 일어난 동작만 골라 한 턴에 한 컷의 효과를 만든다."""

from __future__ import annotations

import io
import math
import random
import re
from dataclasses import dataclass
from itertools import pairwise

_NO_ACTION = re.compile(
    r"지\s*않|지\s*못|진\s*않|않았|않는|아니라|(?:했|였|하)던|한다면|기억|예정|가정|할까|준비|직전|상상|가라앉|사그라|잦아들|멎었|사라진다"
)
_CONTACT = re.compile(
    r"격돌|충돌|맞부딪|부딪[혀쳤치힌]|내리꽂|직격|강타|작렬|터뜨|폭발|폭파|폭음|박살|산산|분쇄|충격파|관통|갈라[진졌지]|"
    r"내리찍|후려|가격한다|고꾸라|나가떨|때려|얻어맞|베[어었]|꿰뚫|휘둘|휘두|발사|내리친|내려[치친]|파고[든들]|튕겨|"
    r"쓸어\s*찬|걷어[찬차]|때린|후려친|차올[리린]|쳐[낸내]|받아[낸친내]|막아[낸섰]|강하게.{0,6}밀어|퍼붓|쏘아|폭주|폭쇄|솟구|휘갈|가르며|뻗[어는]|내지[르른]|"
    r"찌른|내려찍|휘몰아|힘껏.{0,6}던|터져|내리쳐|박혔|꽂[히힌혔]|발동|분출|강습|덮[쳐친]|쇄도|쏜다|방어해|내려꽂|"
    r"맞받|휩쓸|무너[진져]|뿜어|가른다|찢어|휩쓴|쏟아[진졌]|휘감|방출|치솟|날[린리]|내지른|가르[는고]|기폭|들이받|걷어[찬차]|"
    r"파편.{0,16}(?:튄|튀어|흩어|쏟아|쏘아|날아)|유리.{0,12}(?:깨|부서)|(?:번개|벼락).{0,16}내리"
)
_WEAPON = re.compile(
    r"필살기|마력|기공|충격파|발경|장풍|검으로|창을|낫을|창날|낫날|도끼|망치|권총|대포|포탄|주먹|발차기|펀치|어퍼컷|"
    r"옆차기|돌려차기|앞차기|팔꿈치|무릎으로|타격|공격|방패|가드|장벽|방벽|결계|검[이끝날격기]|검을|칼[날등끝을]|참격|창끝|화살|총탄|탄환|광선|포격|"
    r"무기|일격|충격|격돌|폭발|폭파|폭음|파편|지면|콘크리트|철근|파열|잔해|벽이|건물이"
)
_ELEMENTS = (
    ("번개", r"전류|전격|전기(?:가|로|를|의|충격)|번개|낙뢰|벼락|방전"),
    ("화염", r"불길(?![한하했해함])|화염|화구|불꽃|불기둥|청염|불덩|불바다|지옥불"),
    ("물보라", r"물줄기|물보라|수류(?!탄)|파도|해일|물대포|얼음|빙결|빙창"),
    ("섬광", r"광선|광탄|섬광|빛줄기|빛의 검|레이저"),
    ("폭발", r"폭발|폭파|폭음|폭풍|폭쇄|화약|수류탄"),
    ("방어", r"방패|장벽|방벽|결계"),
    ("파편", r"파편|산산|붕괴|박살|잔해|유리.{0,8}(?:깨|부서)|지면.{0,10}갈라"),
)
_COLORS = (
    ("violet", "(?<!물)보라|자주색|자줏빛|자색|자줏색|남보라|보랏"),
    ("ice", "푸른|푸르|파란|파랗|청색|청염|청광|하늘색|푸른빛|얼음"),
    ("red", "붉|빨[간갛]|진홍|선홍|핏빛|홍염|적색"),
    ("mint", "초록|녹색|황록|연두|에메랄드|청록|비취"),
    ("gold", "황금|금빛|황색|노란|노랗|금색"),
    ("pink", "분홍|핑크|장미빛"),
)
_SLASH = re.compile(
    r"검[기격을날]|참격|칼날|칼끝|베어|검으로|검이|검을|절단|초승달|낫을"
)
_DEBRIS = re.compile(
    r"무너|파편|잔해|산산|부서|분쇄|박살|지면|벽을|땅을|갈라|돌바닥|폭발|균열|조각|깨[진졌지]"
)


def action_text(body, name=""):
    body = re.sub(r'“[^”]*”|"[^"]*"|「[^」]*」', "", body)
    body = re.sub(
        r"[\x60]([^\x60\n]+)[\x60]",
        lambda m: (
            m[1]
            if len(m[1]) > 12 and not re.search("위력|스탯|방어 ·|공격 ·", m[1])
            else ""
        ),
        body,
    )
    body = re.sub(r"[〔\x60\[][^\n〕\x60\]]*[〕\x60\]]", "", body)
    body = re.sub(r'(?m)^\s*[#>*_\-　 ]*["“”].*$', "", body)
    if name:
        body = re.sub(
            r"(?<!\w)" + re.escape(name) + r"(?=은|는|이|가|의|을|를|에|도|\s|$)",
            "",
            body,
        )
    return body


@dataclass(frozen=True)
class Strike:
    index: int
    kind: str
    color: str
    slash: bool
    rubble: bool
    tilt: str
    mood: str = ""
    frame: int = -1


def framing(strike, turn, interval=1):
    # 회차 대신 실제 첨부 순서를 사용한다. 동일 턴의 재전송은 같은 결과다.
    from dataclasses import replace
    return replace(strike, frame=max(0,turn//max(1,interval)-1))


def mood(text):
    for key, rx in (("시선","시선|살피|노려|응시|눈빛|훑|눈동자|바라|눈썹"),
                    ("발끝","발끝|발걸음|걸음|다리|구두|운동장|바닥|지면|모래|발을"),
                    ("빛","노을|석양|빛|해질|창문|창가|복도|교실|문틈"),
                    ("바람","바람|흩날|휘날|머리칼|옷자락|흩어"),
                    ("여운","숨|떨|침묵|미소|입술|웃|고요|한숨|말문")):
        if re.search(rx,text):
            return key
    return ""


def strongest(messages):
    """대사·스탯·대기 자세는 제외한다. 동작과 효과가 함께 있는 문장 우선."""
    best = None
    score = 0
    for i, (actor, text) in enumerate(messages):
        if not actor:
            continue
        body = action_text(text, actor)
        for sentence in re.split(r"[\n.!?。]", body):
            sentence = re.sub(
                r"^.*(?:지\s*않고|지\s*못하고|대신)[,，]?\s*", "", sentence
            )
            if re.search(
                "눈물|웃음|기쁨|울분|감정|분노|폭소|함성|주문을 외울|손을 흔들|파도가 부딪",
                sentence,
            ) and not re.search("검날|참격|타격|발사|주먹|강타|일격|화염", sentence):
                continue
            if _NO_ACTION.search(sentence) or not _CONTACT.search(sentence):
                continue
            kind = next(
                (tag for tag, pattern in _ELEMENTS if re.search(pattern, sentence)), ""
            )
            if not kind and not _WEAPON.search(sentence):
                continue
            if re.search("뻗|휘감|부딪", sentence) and not (
                kind
                or _SLASH.search(sentence)
                or re.search(
                    r"일격|주먹|충격|직격|강타|공격|내리|격돌|충돌|반격|내지른|발사|방패",
                    sentence,
                )
            ):
                continue
            slash = bool(_SLASH.search(sentence))
            rubble = bool(_DEBRIS.search(sentence))
            weight = (
                1
                + slash
                + rubble
                + 3 * bool(kind)
                + 2
                * bool(
                    re.search(r"직격|파열|격돌|폭발|충돌|강타|부딪|관통|작렬", sentence)
                )
            )
            if weight <= score:
                continue
            color = next((k for k, v in _COLORS if re.search(v, sentence)), "")
            # 색과 공격이 한 줄씩 나뉘어도 같은 속성의 색만 이어받는다.
            if not color and kind:
                element = dict(_ELEMENTS)[kind]
                color = next(
                    (
                        k
                        for k, v in _COLORS
                        if re.search("(?:" + v + r").{0,7}(?:" + element + ")", body)
                    ),
                    "",
                )
            tilt = (
                "down"
                if re.search("내리|내려|위에서", sentence)
                else "up"
                if re.search("솟구|치솟|올려|아래에서", sentence)
                else ""
            )
            best = Strike(i, kind or "충돌", color, slash, rubble, tilt)
            score = weight
    return best


# 명중 판정과 별개로, 공격 사이의 마찰·잔광·먼지도 실제 묘사에 맞게 그린다.
_TRANSIENT = (
    (
        "마찰",
        r"(?:검|칼|금속|날붙이|철판|쇠).{0,40}(?:긁|끌|튕|스치|마찰)|불티|불똥|스파크",
    ),
    (
        "충돌",
        r"(?:옆차기|발차기|돌려차기|주먹|일격|무릎|팔꿈치).{0,35}(?:차[고며]|때리|때린|맞[고아]|꽂|박[혀힌]|밀려|휘청|찔러|덮[쳐친]|걷어|파고)",
    ),
    (
        "참격",
        r"(?:검기|검날|칼날|참격|검격|검끝|칼끝).{0,24}(?:휘[둘두]|휩|베[어었]|가[르른]|쳐[낸내]|파고|갈라|스쳐|질주)",
    ),
    ("번개", r"전류|전격|방전|낙뢰|벼락|번개"),
    ("잔불", r"불길(?![한하했해함])|화염|불꽃|불씨|청염|불기둥"),
    ("섬광", r"섬광|번쩍|빛줄기|광선|광채가 터"),
    ("방어", r"(?:방패|장벽|방벽|결계|방어막).{0,20}(?:막|받|튕|펼|깨|일렁)"),
    (
        "파편",
        r"(?:유리|지면|돌바닥|바닥|벽).{0,16}(?:깨|갈라|무너|쪼개|파였)|파편.{0,20}(?:날아|튀|흩|쏟|떨)",
    ),
    ("물보라", r"물보라|물줄기|물방울.{0,8}(?:튄|튀|쏟)|얼음.{0,10}깨"),
    ("눈", r"눈발|눈보라|눈송이|폭설"),
    (
        "연기",
        r"(?:먼지|분진|안개|연기|연무).{0,25}(?:걷히|피어|일어|자욱|솟|흩|떨어|덮|번|오른|감싼|휘날[리린]|가[리린])",
    ),
    (
        "질주",
        r"발[로을]?\s*(?:박차|구른)|돌진[하한]|땅을 박차|내달[리린]|몸을 날[리린]|쇄도[하한]",
    ),
)


def scene_effect(messages, *, ambient=False, forced=""):
    hit = strongest(messages)
    if hit and (not forced or hit.kind == forced):
        return hit
    fallback = candidate = None
    for index, (name, text) in enumerate(messages):
        if not name or not text.strip():
            continue
        body = action_text(text, name)
        colors = next((key for key, pat in _COLORS if re.search(pat, body)), "")
        if fallback is None:
            fallback = Strike(index, forced or "정적", colors, False, False, "", mood(body))
        for line in re.split(r"[.!?。\n]", body):
            line = re.sub(r"^.*(?:지\s*않고|지\s*못하고|대신)[,，]?\s*", "", line)
            if _NO_ACTION.search(line) or re.search(
                "회상|과거|비유|만약|사라졌|없었|처럼", line
            ):
                continue
            for rank, (kind, pattern) in enumerate(_TRANSIENT):
                if (forced and forced != kind) or not re.search(pattern, line):
                    continue
                color = next((k for k, v in _COLORS if re.search(v, line)), "")
                if candidate is None or rank < candidate[0]:
                    candidate = (
                        rank,
                        Strike(
                            index,
                            kind,
                            color or colors,
                            kind == "참격",
                            bool(_DEBRIS.search(line)),
                            "",
                        ),
                    )
                break
    return candidate[1] if candidate else fallback if ambient or forced else None


# 암부, 반사광, 주색, 고광, 심지
_PALETTES = {
    "violet": ("#100d21", "#392062", "#8539ea", "#d585ff", "#fff1ff"),
    "ice": ("#081222", "#123964", "#087fea", "#5ce5ff", "#eaffff"),
    "red": ("#1c0d18", "#52122a", "#d91a30", "#ff653d", "#fff4c2"),
    "mint": ("#071820", "#11403f", "#00ab81", "#82f762", "#ecffce"),
    "gold": ("#19121b", "#4b2924", "#ed6316", "#ffc430", "#fffce5"),
    "pink": ("#1b0b22", "#471546", "#c82990", "#ff83bb", "#fff4fe"),
}
_DEFAULT = {
    "화염": "red",
    "잔불": "gold",
    "마찰": "gold",
    "눈": "ice",
    "연기": "ice",
    "정적": "violet",
    "물보라": "ice",
    "번개": "ice",
    "방어": "mint",
    "섬광": "ice",
    "폭발": "gold",
}


def render(strike, seed):
    """로컬 난수로 재전송 때 같은 구도 유지. 네트워크와 외부 에셋은 사용하지 않는다."""
    from PIL import Image, ImageDraw

    rng = random.Random(seed)
    u = rng.uniform
    one = rng.choice
    dark, mid, hue, glow, core = _PALETTES[
        strike.color or _DEFAULT.get(strike.kind) or one(("gold", "ice"))
    ]
    w, h = 960, 480
    canvas = Image.new("RGB", (w * 2, h * 2), dark)
    brush = ImageDraw.Draw(canvas)

    def poly(points, color):
        brush.polygon([(round(x * 2), round(y * 2)) for x, y in points], color)

    x0, y0 = u(345, 615), u(188, 282)

    def point(a, t, n=0):
        return x0 + t * math.cos(a) - n * math.sin(a), y0 + t * math.sin(
            a
        ) + n * math.cos(a)

    def ray(a, start, end, half, col):
        poly(
            [
                point(a, start),
                point(a, start + (end - start) * 0.24, half),
                point(a, end),
                point(a, start + (end - start) * 0.34, -half * 0.48),
            ],
            col,
        )

    angle = u(0.22, 0.76) * ({"up": -1, "down": 1}.get(strike.tilt) or one((-1, 1)))

    def ribbon(axis, bend, width, lo, hi, col):
        def at(t, side):
            return point(
                axis,
                t,
                bend * (t / 480) ** 2
                + side
                * width
                * max(0.0, math.sin(math.pi * (t - lo) / (hi - lo))) ** 0.8,
            )

        line = [lo + (hi - lo) * j / 44 for j in range(45)]
        poly([at(t, 1) for t in line] + [at(t, -0.45) for t in reversed(line)], col)

    def finish():
        buf = io.BytesIO()
        canvas.resize((w, h), Image.Resampling.LANCZOS).save(
            buf, "PNG", compress_level=2
        )
        return buf.getvalue()

    def disk(x, y, radius, col):
        brush.ellipse(
            tuple(
                round(v * 2) for v in (x - radius, y - radius, x + radius, y + radius)
            ),
            fill=col,
        )

    def arc(a, radius, ratio, start, span, size, color):
        # 원근이 눌린 타원에 두께가 사라지는 끊어진 호를 포갠다.
        def vertex(i, side):
            t = start + i * span / 58
            r = radius + side * size * math.sin(math.pi * i / 58)
            return point(a, r * math.cos(t), r * ratio * math.sin(t))

        poly(
            [vertex(j, 1) for j in range(59)]
            + [vertex(j, -1) for j in reversed(range(59))],
            color,
        )

    frame = strike.frame if strike.frame>=0 else rng.randrange(30)
    if strike.kind == "정적":
        # 지문 속 정지 동작을 상징하는 컷. 인물이나 본문에 없는 공격을 만들지 않는다.
        # 짝수 장면은 물체의 실루엣, 홀수 장면은 반사광/리듬. 분위기가 바뀌어도 이웃 구도는 다르다.
        shots = {"시선": (0,3,4,1,2,5), "발끝": (2,5,0,3,4,1),
                 "빛": (4,1,2,5,0,3), "바람": (0,5,2,1,4,3),
                 "여운": (4,3,0,5,2,1), "": (2,1,0,3,4,5)}
        shot = shots.get(strike.mood,shots[""])[frame%6]
        palettes = ("ice","gold","mint","pink","violet","red")
        dark,mid,hue,glow,core = _PALETTES[strike.color or palettes[(shot+frame//6*2)%6]]
        brush.rectangle((0,0,2*w,2*h),fill=dark)
        a = u(.07,.31)*one((-1,1))
        x0,y0 = u(150,330) if (frame//2)%2 else u(615,830), u(140,330)
        if shot==0:  # 얕은 사선 틈으로 들어오는 빛
            for k in range(9):
                shift = u(-145,145)
                length = u(410,1180)
                poly([point(a,-length,shift),point(a,85,shift*.18),
                      point(a,-length,shift+u(5,85))],mid)
            for thickness,col in ((46,hue),(22,glow),(5,core)):
                ray(a,-1120,485,thickness,col)
            disk(x0,y0,13,core)
            ray(a+math.pi/2,-94,85,3,glow)
        elif shot==1:  # 창틀을 통과한 빛과 긴 그림자
            for k in range(-3,5):
                x=k*190+u(-20,20)
                for top,bottom in ((-20,148),(167,380)):
                    poly([(x+top*a,top),(x+155+top*a,top),(x+155+bottom*a,bottom),
                          (x+bottom*a,bottom)],mid if k%3 else hue)
                poly([(x+380*a,380),(x+155+380*a,380),(x+170+770*a,510),(x-12+770*a,510)],hue if k%3 else glow)
            poly([(0,0),(w,0),(w,52),(0,349)],dark)
        elif shot==2:  # 바닥 가까이 길게 눕는 그림자와 모래
            y0=u(248,365)
            poly([(0,85),(w,180),(w,h),(0,h)],mid)
            for _ in range(110):
                x,y=u(0,w),u(147,490)
                size=(y/480)**2*u(4,42)
                poly([(x-size,y),(x+size,y+size*.1),(x,y-size*.36)],one((dark,dark,hue)))
            poly([(x0-55,y0),(x0+56,y0-21),(x0+690,h+5),(x0+170,h+5)],dark)
            for k in range(5):
                arc(a,45+k*26,.23,.13,2.8,u(1,4),glow if k==1 else hue)
        elif shot==3:  # 수면 동심원에 끊긴 반사광
            for k in range(58):
                t=k*8.6
                x=x0+u(-53,53)
                dx=u(5,70)+t*.15
                poly([(x-dx,t),(x+dx,t),(x+dx*.3,t+4)],one((mid,hue,glow)))
            for k in range(10):
                arc(a,29+k**2*7,.28,u(-1,1),u(3.8,6.1),u(1.5,6),one((hue,glow,mid)))
        elif shot==4:  # 원형 역광과 전경의 빛가림
            for radius,col in ((280,mid),(204,hue),(177,glow),(165,core)):
                disk(x0,y0,radius,col)
            for k in (-3,-1,1,2):
                x=x0+k*125
                poly([(x,-10),(x+u(30,103),-10),(x+100+a*h,h),(x+a*h,h)],dark)
            poly([(0,410),(w,260),(w,h),(0,h)],dark)
        else:  # 유선과 엇갈리는 잎 모양의 부유물
            for j in range(5):
                arc(a,420+j*50,.35,2.5,2.95,8+j*2,mid)
            for _ in range(35):
                x,y=u(-25,w+25),u(-12,h+12)
                size=u(3,48)
                poly([(x-size,y+size*.6),(x+size*.18,y-size*.31),(x+size,y-size*.45),
                      (x+size*.14,y+size*.16)],one((mid,hue,glow)))
        for _ in range(38):
            disk(u(0,w),u(0,h),u(.3,1.8),one((core,glow,mid)))
        return finish()

    if strike.kind in ("연기", "눈", "잔불", "회상"):
        # 틈새의 빛, 낮게 흐르는 연무, 날리는 재. 대화만 있는 장면에 폭발을 덧씌우지 않는다.
        angle = u(-0.45, 0.45)
        for _ in range(12):
            a, b = u(-800, 1250), u(5, 185)
            offset = math.tan(angle) * h * 2
            poly([(a, 0), (a + b, 0), (a + offset + b * 0.33, h), (a + offset, h)], mid)
        y0 = u(90,195)
        if frame%3==1:
            disk(x0,y0,u(73,143),hue)
        layers = (6,3,4)[frame%3]
        for j in range(layers):
            y, phase = (90,268,182)[frame%3] + 64*j, u(0, math.tau)
            edge = [
                (x, y + (x-480)*(-.31,0,.32)[frame%3] + 33 * math.sin(phase + x / 103) + 12 * math.cos(x / 42 + phase))
                for x in range(-10, 990, 8)
            ]
            poly(edge + [(980, h + 100), (-10, h + 100)], dark if j % 2 == 0 else mid)
            if strike.kind == "연기":
                for x, top in edge[::4]:
                    disk(x, top + 27, u(27, 63), dark if j % 2 == 0 else mid)
            if strike.kind == "잔불":
                for x, top in edge[::5]:
                    size = u(20, 125)
                    for scale, color in ((1, hue), (0.6, glow)):
                        poly(
                            [
                                (x - 18, top + 28),
                                (x + 14, top - size * scale * 0.4),
                                (x + 7, top - size * scale * 0.24),
                                (x + 39, top - size * scale),
                                (x + 15, top + 25),
                            ],
                            color,
                        )
        for _ in range(178):
            x, y = u(0, w), u(0, h)
            col = (
                one((mid, mid, glow, core))
                if strike.kind != "잔불"
                else one((hue, glow, core))
            )
            if strike.kind in ("눈", "회상"):
                disk(x, y, u(0.35, 3.6) if strike.kind != "회상" else u(1.5, 9), col)
            else:
                size = u(2, 14) if strike.kind == "잔불" else u(1, 6)
                poly(
                    [(x, y), (x + size * 0.4, y - size), (x + size * 0.35, y + 1)], col
                )
        return finish()

    if strike.frame>=0:
        x0 = u(197,330) if frame%2 else u(620,760)
        y0 = u(115,221) if frame%4<2 else u(258,369)
    if strike.kind in ("마찰", "질주") or (
        strike.slash and strike.kind != "번개" and rng.random() < 0.54
    ):
        # 한 점에서 사방으로 터지는 대신 화면 밖까지 이어지는 평행한 궤적과 역방향 불티.
        if strike.kind == "마찰":
            angle *= 0.37
            y0 = u(294, 370)
        for _ in range(124):
            t, height, length = u(-950, 360), u(-525, 525), u(35, 890)
            thick = u(0.2, 22)
            poly(
                [
                    point(angle, t, height),
                    point(angle, t + length, height - thick * 0.4),
                    point(angle, t + length * 0.3, height + thick),
                ],
                one((mid, mid, dark, mid, hue)),
            )
        if strike.kind == "마찰":
            poly(
                [
                    point(angle, -800, 0),
                    point(angle, 800, 0),
                    point(angle, 800, 420),
                    point(angle, -800, 420),
                ],
                mid,
            )
            for _ in range(96):
                a, t, length = angle - u(0.05, 2.95), u(5, 170), u(22, 450)
                ray(a, t, t + length, u(0.6, 3.8), one((hue, glow, core)))
            for size, col in ((16, hue), (6, glow), (2, core)):
                ray(angle, -550, 670, size, col)
        elif strike.slash:
            for k in range(one((1, 2, 3))):
                a = angle + k * u(0.10, 0.22)
                bend = u(95, 290) * one((-1, 1))
                for size, col in ((42, hue), (22, glow), (12, core)):
                    ribbon(a, bend, size, -760, 710, col)
                for _ in range(18):
                    ray(
                        a + u(-0.55, 0.55),
                        u(7, 140),
                        u(165, 550),
                        u(0.5, 4),
                        one((core, glow, hue)),
                    )
        return finish()

    if strike.kind in ("방어", "물보라") or (
        strike.kind in ("충돌", "섬광", "폭발") and rng.random() < 0.46
    ):
        axis = angle + (math.pi * 0.5 if strike.kind == "방어" else 0)
        ratio = u(0.23, 0.61)
        for j in range(9):
            size = 65 + j**1.7 * 12
            start = u(0, math.tau)
            for side in (0, math.pi):
                span = u(1.6, 3.1)
                for thick, col in ((29, mid), (17, hue), (7, glow), (3, core)):
                    arc(axis, size, ratio, start + side, span, thick, col)
        for j in range(145):
            a, t = u(0, math.tau), u(38, 510)
            ray(a, t, t + u(3, 68), u(0.6, 4.2), one((glow, hue, core)))
            if strike.kind == "물보라":
                disk(*point(a, t), u(0.4, 5.4), one((hue, glow, core)))
        for a in (angle, angle + math.pi):
            for size, col in ((31, hue), (17, glow), (6, core)):
                ray(a, -6, u(330, 700), size, col)
        if not strike.slash:
            return finish()

    # 원근을 따라 가늘어지는 배경 쐐기와 역광
    for j in range(58):
        a = u(0, math.tau)
        poly(
            [point(a, u(20, 240)), point(a, 780), point(a + u(0.002, 0.085), 780)],
            one((dark, mid, mid)),
        )
    for j in range(24):
        a = u(0, math.tau)
        ray(a, u(16, 130), u(220, 820), u(0.4, 4), one((hue, mid, hue)))

    # 지면에서 솟는 충격에는 기울어진 단층을 깐다.
    if strike.rubble and not strike.slash:
        for layer in range(2):
            for side in (-1, 1):
                t = 10
                while t < 680:
                    length = u(22, 140)
                    a = angle * 0.3 + math.pi * (side < 0)
                    s = side * (30 + layer * 110 - 0.11 * t + u(-24, 34))
                    l = point(a, t, s)
                    r = point(a, t + length, s + side * u(-50, 5))
                    down = (r[0], h + 260)
                    poly([l, r, down, (l[0], h + 260)], mid if not layer else "#0b0a18")
                    poly(
                        [l, r, (r[0], r[1] + u(3, 8)), (l[0], l[1] + 2)],
                        hue if not layer else mid,
                    )
                    t += length
    if strike.kind == "번개":
        for j in range(8):
            a = j * 0.79 + u(-0.3, 0.3)
            zig = [point(a, 0)] + [point(a, k * 53, u(-38, 38)) for k in range(1, 11)]
            for start, end in pairwise(zig):
                for thickness, col in ((22, hue), (9, glow), (4, core)):
                    brush.line(
                        [tuple(round(t * 2) for t in p) for p in (start, end)],
                        fill=col,
                        width=thickness,
                    )
    if strike.kind in ("화염", "물보라", "폭발"):
        for j in range(27):
            a = u(-math.pi, 0.25) if strike.kind != "폭발" else u(0, math.tau)
            length = u(155, 436)
            bend = u(-155, 155)
            for size, col in ((1, hue), (0.78, glow), (0.46, core)):
                outline = [
                    (0, 0),
                    (0.45, -38),
                    (0.47, -51),
                    (0.81, -30),
                    (0.65, -29),
                    (0.85, -11),
                    (1, 1),
                    (0.81, 1),
                    (0.68, 24),
                    (0.58, 12),
                    (0.66, 29),
                    (0.79, 41),
                    (0.62, 35),
                    (0.43, 9),
                    (0.32, 41),
                    (0.11, 32),
                ]
                poly(
                    [
                        point(a, t * length * size, (n + bend * t * t) * size)
                        for t, n in outline
                    ],
                    col,
                )
    if strike.slash or strike.kind in ("방어", "섬광"):
        bend = u(68, 145) * one((-1, 1)) if strike.kind != "섬광" else 0
        for offset, col, thickness in (
            (0, hue, 48),
            (0.13, glow, 4),
            (-0.08, glow, 3),
            (0, glow, 27),
            (0, core, 15),
        ):
            ribbon(angle + offset, bend, thickness, -690, 730, col)
        for j in range(9):
            ribbon(
                angle + u(-0.16, 0.16),
                bend + u(-67, 67),
                u(1, 4),
                u(-650, -320),
                u(230, 710),
                one((glow, core, hue)),
            )
        if strike.kind == "방어":
            ribbon(angle + 1.5, 390, 14, -370, 370, glow)
    spiky = strike.kind in ("충돌", "섬광", "폭발")
    for j in range(25 if spiky else 13):
        a = u(0, math.tau)
        length = u(54, 285) if spiky else u(42, 174)
        size = u(2, 26) if spiky else u(2, 16)
        for scale, col in ((1.15, hue), (0.94, glow), (0.72, core)):
            ray(a, -12, length * scale, size * scale, col)
    for a in (angle, angle + math.pi, angle + 1.6, angle - 1.54):
        ray(a, -8, u(255, 675), u(0.5, 3.5), core)
    # 외곽의 큰 파편에는 빛을 받는 면과 깨진 단면만 분리
    for j in range(76 if strike.rubble else 30):
        a = u(0, math.tau)
        t = u(70, 565)
        s = (t / 380) ** 1.32 * u(3, 57 if strike.rubble else 17)
        p, q, r, v, z = [
            point(a, t + s * dt, s * dn)
            for dt, dn in (
                (-1, 0),
                (-0.41, -0.76),
                (1.2, -0.23),
                (0.88, 0.54),
                (-0.2, 0.45),
            )
        ]
        poly([p, q, r, v, z], "#090914")
        poly([p, q, r, point(a, t + 0.15 * s, -0.17 * s)], mid)
        poly(
            [
                p,
                q,
                point(a, t - 0.40 * s, -0.59 * s),
                point(a, t - 0.77 * s, 0.09 * s),
                z,
            ],
            hue if j % 3 else glow,
        )
    for j in range(150):
        a = u(0, math.tau)
        t = u(64, 530)
        ray(a, t, t + u(3, 33), u(0.6, 3.1), one((core, glow, glow, hue)))
    return finish()
