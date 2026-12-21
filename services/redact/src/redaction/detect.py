"""Personal data in a line of text: what looks like it, and where, as character ranges of that text."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass


@dataclass(frozen=True)
class Hit:
    kind: str
    start: int  # character index into the line's text, end exclusive
    end: int


# The value the official check gives each letter: A 10 ... H 17, J 18 ... N 22, P 23 ... V 29, X 30, Y 31, W 32, Z 33, I 34, O 35.
ID_LETTERS = dict(zip("ABCDEFGHJKLMNPQRSTUVXYWZIO", range(10, 36)))


def valid_tw_id(value: str, second: str = "12") -> bool:
    """A123456789: a letter, 1 or 2, eight digits. The letter's tens count once and its units nine times, the
    digits 8 7 6 5 4 3 2 1 and the check digit once; the sum is a multiple of ten. A resident certificate of the
    new kind is the same with 8 or 9 for the second character: pass second="89"."""
    value = value.upper()
    if len(value) != 10 or value[0] not in ID_LETTERS or value[1] not in second or not value[1:].isdigit():
        return False
    tens, units = divmod(ID_LETTERS[value[0]], 10)
    total = tens + units * 9 + sum(int(d) * w for d, w in zip(value[1:], (8, 7, 6, 5, 4, 3, 2, 1, 1)))
    return total % 10 == 0


def luhn(digits: str) -> bool:
    total = 0
    for i, d in enumerate(reversed(digits)):
        n = int(d) * (2 if i % 2 else 1)
        total += n - 9 if n > 9 else n
    return total % 10 == 0


# A Taiwan address: [county or city][district][village][road][section][lane][alley]<number>號[floor][room].
# The road and the number carry it, so what is found always ends in 號; the parts before the road are optional,
# because many addresses start at the road. Chinese numerals and digits both count. A road is one to four
# characters and 路, 街 or 大道, and not 公路, 鐵路 or 道路, which are not roads one lives on.
_NUM = r"(?:\d+|[一二三四五六七八九十百]+)"
_CITY = (r"(?:[臺台]北|新北|桃園|[臺台]中|[臺台]南|高雄|基隆|新竹|嘉義|宜蘭|花蓮|[臺台]東|苗栗|彰化|南投|雲林|屏東|"
         r"澎湖|金門|連江)[縣市]")
_ADDRESS = re.compile(
    rf"(?:{_CITY})?(?:[\u4e00-\u9fff]{{1,3}}?[區鄉鎮市])?(?:[\u4e00-\u9fff]{{1,3}}[村里](?:\d{{1,3}}鄰)?)?"
    rf"[\u4e00-\u9fff]{{1,4}}?(?<![公鐵道])(?:路|街|大道)"
    rf"(?:{_NUM}段)?(?:{_NUM}巷)?(?:{_NUM}弄)?{_NUM}(?:[之\-]{_NUM})?號"
    rf"(?:{_NUM}樓(?:之{_NUM})?|\d+[Ff])?(?:{_NUM}室)?")

# The kinds that are a value after a label: kind -> (the labels, the value). On a form the label and the value are
# often in two cells, so a line that is only a label is also looked up by `label_kinds`, and a line that is only a
# value by `value_span`; the pairing of the two lines is done where the lines have positions, in plan.py.
LABELLED = {
    # a resident certificate of the old kind (two letters, eight digits); the new kind has a check digit and is below
    "arc": (r"居留證(?:號碼|號)?|統一證號|外僑居留證(?:號碼|號)?", r"[A-Za-z]{1,2}\d{8,9}(?![A-Za-z0-9])"),
    "passport": (r"護照(?:號碼|號)?", r"(?=[A-Za-z0-9]*\d)[A-Za-z0-9]{6,12}(?![A-Za-z0-9])"),
    "health_card": (r"健保(?:IC)?卡(?:號碼|號)?", r"\d(?:[\s-]?\d){11}(?!\d)"),
    # the number of a company (統一編號, 統編) is public business information, not personal data: it is left alone
    "account": (r"銀行帳號|匯款帳號|帳號", r"\d[\d\s-]{5,22}\d"),
    "name": (r"姓名|收件人|收貨人|聯絡人|申請人", r"[\u4e00-\u9fff]{2,4}"),
}
_LABEL_ONLY = {kind: re.compile(rf"\s*(?:{label})\s*[:：#]?\s*") for kind, (label, _) in LABELLED.items()}
# Other names of a field on a form. They are not values of a kind of their own, but a heading is never the value of a
# label next to it: in a row of 姓名 電話 地址, 電話 is not a name.
FIELD_NAMES = (r"電話|手機|行動電話|聯絡電話|市話|傳真|地址|通訊地址|戶籍地址|住址|電子郵件|E-?mail|身分證字號|身分證統一編號|"
               r"統一編號|統編|公司名稱|出生日期|生日|性別|國籍|職稱|部門|日期|金額|備註|簽名|簽章|品名|數量|單價")
_ANY_LABEL = re.compile("|".join([f"(?:{label})" for label, _ in LABELLED.values()] + [FIELD_NAMES]))
_VALUE_ONLY = {kind: re.compile(rf"\s*({value})\s*") for kind, (_, value) in LABELLED.items()}


def _labelled(kind: str) -> tuple[str, re.Pattern[str], None]:
    label, value = LABELLED[kind]
    return kind, re.compile(rf"(?:{label})[\s:：#]*({value})"), None


# kind -> pattern; a pattern with a group redacts the group only, so the label stays readable.
PATTERNS: tuple[tuple[str, re.Pattern[str], Callable[[str], bool] | None], ...] = (
    ("tw_id", re.compile(r"(?<![A-Za-z0-9])([A-Za-z][12]\d{8})(?!\d)"), valid_tw_id),
    ("phone", re.compile(r"(?<![\d+])((?:\+886[-\s]?9\d{2}|09\d{2})[-\s]?\d{3}[-\s]?\d{3})(?!\d)"), None),
    ("phone", re.compile(r"(?<![\d+])(0[2-8][-\s]?\d{3,4}[-\s]?\d{4})(?!\d)"), None),
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"), None),
    ("card", re.compile(r"(?<!\d)(\d(?:[ -]?\d){12,18})(?!\d)"), lambda v: luhn(re.sub(r"\D", "", v))),
    # a resident certificate of the new kind: its check digit is the one of a national ID, with 8 or 9 for 1 or 2
    ("arc", re.compile(r"(?<![A-Za-z0-9])([A-Za-z][89]\d{8})(?!\d)"), lambda v: valid_tw_id(v, "89")),
    _labelled("arc"),
    _labelled("passport"),
    _labelled("health_card"),
    _labelled("account"),
    _labelled("name"),
    ("address", _ADDRESS, None),
)

# what a caller can ask for, in the order the patterns are tried
ENTITIES = tuple(dict.fromkeys(kind for kind, _, _ in PATTERNS))


def normalise(text: str) -> tuple[str, list[int]]:
    """NFKC one character at a time, so a full-width ＡＢＣ matches and every normalised character still knows
    which character of the original it came from."""
    out, origin = [], []
    for i, char in enumerate(text):
        for n in unicodedata.normalize("NFKC", char):
            out.append(n)
            origin.append(i)
    return "".join(out), origin


def find(text: str, entities=ENTITIES) -> list[Hit]:
    """Every stretch of `text` that looks like one of the asked kinds of personal data, as character ranges of `text`."""
    norm, origin = normalise(text)
    hits: dict[tuple[int, int], Hit] = {}  # two patterns on the same stretch are one hit
    for kind, pattern, check in PATTERNS:
        if kind not in entities:
            continue
        for match in pattern.finditer(norm):
            start, end = match.span(1) if pattern.groups else match.span()
            if check is None or check(norm[start:end]):
                span = (origin[start], origin[end - 1] + 1)
                hits.setdefault(span, Hit(kind, *span))
    return sorted(hits.values(), key=lambda h: h.start)


def label_kinds(text: str, entities=ENTITIES) -> list[str]:
    """The kinds this line is the label of, when it is a label and nothing else: 姓名： or 護照號碼."""
    norm, _ = normalise(text)
    return [kind for kind, pattern in _LABEL_ONLY.items() if kind in entities and pattern.fullmatch(norm)]


def is_label(text: str) -> bool:
    """Whether this line is a label of any kind, so that it is not taken for the value of another."""
    norm, _ = normalise(text)
    return bool(re.fullmatch(rf"\s*(?:{_ANY_LABEL.pattern})\s*[:：#]?\s*", norm, re.IGNORECASE))


def value_span(kind: str, text: str) -> tuple[int, int] | None:
    """The character range of `text`, when the whole line is a value of this kind: 王小明 for a name."""
    norm, origin = normalise(text)
    match = _VALUE_ONLY[kind].fullmatch(norm)
    return (origin[match.start(1)], origin[match.end(1) - 1] + 1) if match else None
