"""A deterministic screen for Taiwan patient identifiers in public text members write (forum posts, paper comments).

Public posts are stored, mailed in digests and embedded by a cloud search service, so a post that looks like it names
a patient is refused before any of that happens. The screen is local rules only: no model, no network, no state.

`scan(text)` counts hits per category; `reject_if_phi(*texts, where=...)` raises the API's 422 when anything hits.
Neither the refusal nor the log says what matched or where: the answer is one generic message, and the log carries
the endpoint and per-category counts only, never the text.

Text is normalised first (NFKC turns full-width digits, letters and most punctuation into ASCII; Unicode dashes become
"-"; invisible format characters such as zero-width spaces are dropped), so a number typed in full width with a Chinese
input method, or with a zero-width space slipped in, reads like its plain form.

Categories:

- national_id: a letter and nine digits passing the checksum: national IDs (second digit 1 or 2), the 2021 resident
  certificate numbers (second digit 8 or 9), and old resident certificate numbers (second character A-D).
- chart_number: 6-10 digits, optionally with a two-letter prefix, right after 病歷/病歷號/病歷號碼/病例號, chart (no.),
  MRN, MR no. or medical record (no.).
- phone: mobiles (09xx-xxx-xxx, +886 9xx…) and landlines with a Taiwan area code (02-xxxx-xxxx, (07) xxx-xxxx,
  +886-2-…), separated by spaces or dashes or not at all; 9-10 digits in national form.
- birth_date: a full date (Gregorian, ROC/民國 years, compact 19850312 / 0740312, English month names) within a few
  characters after 生日/出生/出生日期/生於/DOB/date of birth/born.
- email: any address.
- patient_name: a 2-4 character Chinese name starting with a common Taiwan surname, only in three shapes that rarely
  occur otherwise: after 姓名/名字 ("姓名: 王小明"); followed by 先生/小姐/女士/太太/阿伯/阿姨/阿嬤/阿公/伯伯/阿婆/
  奶奶/爺爺 when it starts a phrase or follows 病人/患者/病患/個案/位 ("王小明先生", "病人陳美麗女士"); or after
  病人/患者/病患/個案 and followed by an age or sex ("患者王小明, 65歲", "病人林美玲(女)").

Deliberately not caught, because the patterns would refuse ordinary clinical writing too often:
a surname with a title only (王先生, 林阿姨, 黃醫師, 王教授); a name with no title, age or field label
("病人王小明術後…"); names in Latin letters; identifiers written in Chinese numerals or spread over several posts;
partial dates (生日 3/12, 出生年 1985); dates without a birth cue (admission or surgery dates); chart numbers without a
cue word, or with the cue after the number; addresses; IDs broken up by spaces or dashes. An email address or phone
number is refused even when it is the writer's own: in a public post it identifies someone either way.
"""

import logging
import re
import unicodedata
from collections import Counter
from collections.abc import Callable
from typing import Literal

from fastapi import HTTPException

logger = logging.getLogger("guthub_api")

type Category = Literal["national_id", "chart_number", "phone", "birth_date", "email", "patient_name"]

#: The one answer for every hit. It names the kinds of data to look for, never which one matched or where.
MESSAGE = "內容疑似含有可辨識病人身分的資料（例如身分證字號、病歷號、電話、生日、Email 或姓名），請移除後再送出。"

_DASHES = str.maketrans(dict.fromkeys("‐‑‒–—―−ーｰ", "-"))


def normalize(text: str) -> str:
    """Full-width to ASCII, Unicode dashes to "-", invisible format characters (zero-width space, soft hyphen) dropped."""
    text = unicodedata.normalize("NFKC", text)
    return "".join(ch for ch in text if unicodedata.category(ch) != "Cf").translate(_DASHES)


# --- national and resident ID numbers -------------------------------------------------------------------------------

# Letter codes of the ID checksum. I, O, W, X, Y, Z were added after the others, hence the jumps.
_LETTER = dict(zip("ABCDEFGHJKLMNPQRSTUVXYWZIO", range(10, 36), strict=True))
_ID = re.compile(r"(?<![0-9A-Za-z])([A-Z])([1289A-D])(\d{8})(?![0-9A-Za-z])", re.IGNORECASE)


def _valid_id(letter: str, second: str, rest: str) -> bool:
    code = _LETTER[letter.upper()]
    # Old resident certificates carry a letter second; only the last digit of its code enters the sum.
    first = int(second) if second.isdigit() else _LETTER[second.upper()] % 10
    digits = [code // 10, code % 10, first, *map(int, rest)]
    return sum(d * w for d, w in zip(digits, (1, 9, 8, 7, 6, 5, 4, 3, 2, 1, 1), strict=True)) % 10 == 0


def _national_ids(text: str) -> int:
    return sum(_valid_id(*m.groups()) for m in _ID.finditer(text))


# --- the other categories -------------------------------------------------------------------------------------------

_SEP = r"(?:\s?-\s?|\s)?"  # one dash or one space between digit groups
_NOT_BEFORE = r"(?<![0-9A-Za-z])"
_NOT_AFTER = r"(?![0-9A-Za-z])"
_CC = r"(?:\(\+?886\)|\+?886)"  # Taiwan's country code

_CHART = re.compile(
    r"(?:病歷(?:號碼|號)?|病例號碼?|(?<![A-Za-z])(?:chart(?:\s*(?:no\.?|number|#))?|MRN|MR\s*(?:no\.?|#)"
    r"|medical\s+record(?:\s+(?:no\.?|number|#))?)(?![A-Za-z]))"
    r"\s*(?:[:#=]|是|為)?\s*[A-Za-z]{0,2}\d(?:-?\d){5,9}(?!\d)",
    re.IGNORECASE,
)

_MOBILE = re.compile(rf"{_NOT_BEFORE}(?:{_CC}{_SEP}0?|0)9\d{{2}}{_SEP}\d{{3}}{_SEP}\d{{3}}{_NOT_AFTER}")
# Area codes 02-08 with the three- and four-digit ones of outlying areas; the national number is 8 or 9 digits.
_LANDLINE = re.compile(
    rf"{_NOT_BEFORE}(?:{_CC}{_SEP}\(?0?|\(0|0)(?:2|3|37|4|49|5|6|7|8|82|826|836|89)\)?"
    rf"{_SEP}\d{{2,4}}{_SEP}\d{{3,4}}{_NOT_AFTER}"
)


def _phones(text: str) -> int:
    def national_length(number: str) -> int:
        digits = re.sub(r"\D", "", number)
        return len(digits.removeprefix("886").removeprefix("0"))

    return len(_MOBILE.findall(text)) + sum(national_length(m) in (8, 9) for m in _LANDLINE.findall(text))


_MONTH = r"(?:0?[1-9]|1[0-2])"
_DAY = r"(?:0?[1-9]|[12]\d|3[01])"
_MONTH_NAME = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_DATE = "|".join(
    (
        rf"(?:19|20)\d{{2}}\s*[-/.年]\s*{_MONTH}\s*[-/.月]\s*{_DAY}",  # 1985-03-12, 1985年3月12日
        rf"(?:民國|民)?\s*\d{{2,3}}\s*[-/.年]\s*{_MONTH}\s*[-/.月]\s*{_DAY}",  # 民國74年3月12日, 74/03/12
        r"(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])",  # 19850312
        r"0?\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])",  # 0740312, 740312
        r"\d{1,2}[-/.]\d{1,2}[-/.](?:19|20)\d{2}",  # 12/03/1985, 3-12-1985
        rf"{_MONTH_NAME}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+(?:19|20)\d{{2}}",  # March 12, 1985
        rf"\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH_NAME},?\s+(?:19|20)\d{{2}}",  # 12 Mar 1985
    )
)
_BIRTH = re.compile(
    r"(?:出生(?:日期|年月日)?|生日|生於|(?<![A-Za-z])(?:DOB|D\.O\.B\.?|date\s+of\s+birth|birth\s*date|birthday"
    rf"|born(?:\s+on)?)(?![A-Za-z]))[^\d\n]{{0,6}}?(?<!\d)(?:{_DATE})(?!\d)",
    re.IGNORECASE,
)

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")

# --- Chinese names --------------------------------------------------------------------------------------------------

_SURNAMES = (
    "陳林黃張李王吳劉蔡楊許鄭謝洪郭邱曾廖賴徐周葉蘇莊呂江何蕭羅高潘簡朱鍾游彭詹胡施沈余盧梁趙顏柯翁魏孫戴范方宋鄧"
    "杜傅侯曹薛丁卓阮馬董溫温唐藍石蔣古紀姚連馮歐程湯田康姜白汪鄒尤巫鐘黎涂凃龔嚴韓袁金童陸夏柳邵錢伍倪于譚駱熊"
    "任甘秦顧毛章史官萬俞雷粘饒闕凌崔尹孔辛武辜陶段龍韋池葛褚孟麥殷莫賀賈管關包丘梅華裴樊房全佘左花鄞"
)
_COMPOUND = "歐陽|司馬|諸葛|上官|司徒|張簡|范姜|東方|皇甫|夏侯|端木|西門"
_HAN = r"[一-鿿]"
_NAME = rf"(?P<name>(?:{_COMPOUND}|[{_SURNAMES}]){_HAN}{{1,2}})"
_PATIENT = r"(?:病人|患者|病患|個案)"
_TITLE = r"(?:先生|小姐|女士|太太|阿伯|阿姨|阿嬤|阿公|伯伯|阿婆|奶奶|爺爺)"
# Words that start with a surname character but are not names: ages, symptoms, place names, fillers.
_NOT_NAMES = (
    "高齡", "高燒", "高血", "高度", "高雄", "黃疸", "曾經", "曾有", "曾因", "曾於", "方面", "方式", "何時", "全身", "全部",
    "金屬", "金門", "白血", "林口", "花蓮", "馬祖", "文獻", "周邊", "周圍", "石頭", "史上", "管路", "管理", "管家", "關於",
    "萬一", "于是", "陳述", "許多", "尤其", "全為", "全是", "華人", "童年", "房東", "連續", "施打", "施行", "康復",
)  # fmt: skip

_NAME_PATTERNS = (
    re.compile(rf"(?:姓名|名字)[\s:是為]{{0,3}}{_NAME}"),
    # Lookbehinds must be fixed-width, so each allowed predecessor is its own alternative.
    re.compile(rf"(?:(?<!{_HAN})|(?<=病人)|(?<=患者)|(?<=病患)|(?<=個案)|(?<=位)){_NAME}{_TITLE}"),
    re.compile(
        rf"{_PATIENT}[\s:是為]{{0,2}}{_NAME}[\s,、(]{{0,2}}"
        rf"(?:\d{{1,3}}\s*(?:歲|y/?o\b|y\.o\.|years?\s+old)|[男女]性?(?!{_HAN}))",
        re.IGNORECASE,
    ),
)


# A surname with a title or kinship word is how people are named without their full name: 王先生, 林姓阿嬤, 宋大哥.
_TITLE_ONLY = re.compile(r"[阿姓]|(?:先生|小姐|女士|太太|先|伯|姨|嬤|公|婆|奶|爺|哥|姊|姐|弟|妹|叔|嫂)$")


def _names(text: str) -> int:
    found: set[tuple[int, int]] = set()  # spans, so one name matched by two shapes counts once
    for pattern in _NAME_PATTERNS:
        for m in pattern.finditer(text):
            name = m["name"]
            if not name.startswith(_NOT_NAMES) and not _TITLE_ONLY.search(name[1:]):
                found.add(m.span("name"))
    return len(found)


_RULES: dict[Category, Callable[[str], int]] = {
    "national_id": _national_ids,
    "chart_number": lambda text: len(_CHART.findall(text)),
    "phone": _phones,
    "birth_date": lambda text: len(_BIRTH.findall(text)),
    "email": lambda text: len(_EMAIL.findall(text)),
    "patient_name": _names,
}


def scan(text: str) -> dict[Category, int]:
    """Hits per category in one text; empty when nothing looks like a patient identifier. Pure and side-effect free."""
    normalized = normalize(text)
    counts: dict[Category, int] = {category: rule(normalized) for category, rule in _RULES.items()}
    return {category: n for category, n in counts.items() if n}


def reject_if_phi(*texts: str | None, where: str) -> None:
    """Raises the API's 422 with MESSAGE when any text hits; logs `where` and per-category counts, nothing else.

    Call it before anything is stored, mailed or indexed. `where` names the endpoint in the log, e.g. "forum.reply".
    """
    counts: Counter[str] = Counter()
    for text in texts:
        if text:
            counts.update(scan(text))
    if counts:
        logger.info("patient data refused", extra={"where": where, "phi": dict(counts)})
        raise HTTPException(status_code=422, detail=MESSAGE)
