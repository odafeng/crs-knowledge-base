"""Short Traditional Chinese display titles for the home page headline (ADR-0051).

python scripts/display_title.py [--database-url URL] [--kind paper news event] [--only ID ...] [--dry-run]

The headline on the home page is the daily pick. A journal article's own title is long English with n counts, years
and the journal; display_title is a reader-facing Chinese title of display width at most 22 and at most 30 characters
instead. Claude writes a candidate from the item's public text only (abstract and entry fields, a story's text, a
Newsroom event's revision and the quotes its claims rest on); never patient data. A candidate is stored only if the
deterministic check below passes. A refused one is written once more, the model told which rules refused it. If the
rewrite is still too long, the original title is stored instead when it passes the same check; otherwise, or if the
rewrite is refused for another rule, display_title stays null, the page shows the original title (which keeps its own
column) and no_valid_short_title counts it. A title is never cut.

Paper Watch fills it for new papers (paper_summary.summarize_new) and new stories (news_writer.write_news_for_new),
the Newsroom pipeline for the events it stores. This command fills rows that are still null, e.g. older ones.
"""

import argparse
import json
import os
import re
import sys
import unicodedata
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, LiteralString

from config import ANTHROPIC_API_KEY, CLASSIFY_MODEL, FALLBACK_BETA
from content_store import DATABASE_ENV
from paper_summary import entry_text, numbers, spelled
from plain_headline import plain_headline
from usage import USAGE

MAX_CHARS = 30  # code points, as the column's char_length check counts them
MAX_WIDTH = 22  # display width (width()): two lines of the headline on a phone
# Wording that tells a reader what to do or ranks a treatment absolutely, its synonyms, and the Simplified forms of
# each. Allowed only when the item's own source text uses the same phrase. Both sides are compared without combining
# marks (U+0301, the variation selector U+FE0F): Chinese phrases with every other non-alphanumeric character removed
# too ("最 佳", "推·薦", "推_薦"); English ones case-insensitively as whole words, so "suboptimal", "bestow" and
# "lab-estimate" contain no phrase, while punctuation inside a word does not split it ("opti-mal" is "optimal").
RECOMMENDATION_PHRASES = (
    "最佳", "建議使用", "首選", "優於所有", "必用", "recommended", "best",
    "推薦", "優先", "第一選擇", "應使用", "最優", "preferred",
    "最好", "最理想", "宜使用", "應該使用", "建議採用", "金標準",
    "optimal", "optimally", "superior", "superiorly",
    "建议使用", "首选", "优于所有", "推荐", "优先", "第一选择", "应使用", "最优", "应该使用", "建议采用", "金标准",
)  # fmt: skip
# Treatment names that contain a recommendation word without recommending anything: best supportive care is the
# comparator arm of many trials. Masked on both sides before the comparison, so they neither refuse a title nor let a
# source allow 最佳 or "best" used on its own.
NOT_RECOMMENDATIONS = (
    "最佳支持療法", "最佳支持治療", "最佳支持性治療", "最佳支持照護", "最佳支持性照護",
    "最佳支持疗法", "最佳支持治疗", "最佳支持性治疗", "最佳支持照护", "最佳支持性照护", "best supportive care",
)  # fmt: skip
TABLES: dict[str, LiteralString] = {"paper": "papers", "news": "news", "event": "news_events"}

_CJK = re.compile(r"[㐀-䶿一-鿿豈-﫿]")
# On folded text with its whitespace kept, so the n stands on its own ("mCRC n=241", not "regimen 為 3"), and any
# whitespace inside the label is allowed: "N＝76", "n = 76", "n: 241", "ｎ：241" and "n 為 241" are all caught.
_N_EQUALS = re.compile(r"(?<![a-z])n\s*[=:為为是]")
# A sample size written as a label and a number ("收案數 241 位", "納入 241 位"), on the same text after Chinese
# numerals became Arabic. A count with only a unit ("8 位 irAE") is not refused: it is as often a result as a sample
# size, and its number must be in the source anyway. Nor is a count of studies ("納入 3 項試驗", "納入 12 篇研究"):
# a meta-analysis is described by it, and rule (a) still needs the number in the source.
_CASE_COUNT = re.compile(
    r"(?:收案人數|收案人数|收案數|收案数|收案|納入|纳入|樣本數|样本数|樣本|样本|病例數|病例数|個案數|个案数|受試者|受试者|例數|例数)"
    r"[:=為为共約约達达計计]*\d"
    r"(?!\d*(?:項|项|篇|個|个|份)?(?:隨機|随机)?(?:對照|对照)?(?:試驗|试验|研究|文獻|文献|trials?|studies|study|rcts?))"
)
# A word that names the journal as a journal: "Gut 期刊", "《Gut》", "刊於 Gut", "Gut 2026;75:123".
_JOURNAL_AFTER = r"\s*[.,]?\s*(?:期刊|雜誌|杂志|journal|(?:19|20)\d{2}|\d+\s*[;:(])"
_JOURNAL_BEFORE = r"(?:刊於|刊于|刊登於|刊登于|發表於|发表于|登上|published\s+in)\s*"
_JOURNAL_FIELD = re.compile(r"^\s*journal:.*$", re.MULTILINE)  # the entry line paper_summary.entry_text() writes
# A 19xx/20xx year, alone or as either end of a range ("2016-2024"). A count such as "2000 位" is refused as well.
_YEAR = re.compile(r"(?<![\d.])(?:19|20)\d{2}(?![\d.])")
# Never part of a headline: markup and links. The page renders the title as plain text; this keeps it plain.
_UNSAFE = ("<", ">", "://", "www.")
# Characters a reader cannot see or that break the line: controls (newline, tab), format characters (zero-width,
# bidi overrides such as U+202E), the line and paragraph separators, private-use and unassigned code points.
_HIDDEN = frozenset({"Cc", "Cf", "Zl", "Zp", "Co", "Cn"})
# And three invisible combining marks (Mn) the categories miss: the Khmer inherent vowels and the grapheme joiner.
_HIDDEN_CHARS = frozenset("឴឵͏")
# Letters and symbols that render as blank space: Hangul fillers, the braille blank, the object replacement character.
_BLANK = frozenset("ㅤ⠀ᅟᅠﾠ￼")
# More combining marks in a row than this pile up over the line ("Zalgo" text); a title needs none.
_MAX_MARKS = 2

# Chinese numerals. A run of two or more ("四十三", "二〇二六", "兩千"), "百分之…" and "…點…" is a number; a single
# numeral is one only before a counting word ("兩成", "八位", "三倍"), so "一線", "一致", "進一步" and "三期" stay words.
_ZH_DIGITS = {"〇": 0, "零": 0, "一": 1, "二": 2, "兩": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}  # fmt: skip
_ZH_UNITS = {"十": 10, "百": 100, "千": 1000, "萬": 10000, "万": 10000}
_ZH_NUMERAL = "".join(_ZH_DIGITS) + "".join(_ZH_UNITS)
# A run of more than 20 numerals is no number at all: it is not converted (int() refuses more than 4300 digits, and a
# run cut into pieces would compare by accident). One in the sources allows no number; one in a title is refused.
_ZH_RUN = 20
_ZH_NUMBER = re.compile(
    rf"(?<![{_ZH_NUMERAL}])(百分之)?([{_ZH_NUMERAL}]{{1,{_ZH_RUN}}})(?![{_ZH_NUMERAL}])"
    rf"(?:[點点]([{''.join(_ZH_DIGITS)}]{{1,{_ZH_RUN}}})(?![{''.join(_ZH_DIGITS)}]))?"
)
_ZH_OVERLONG = re.compile(rf"[{_ZH_NUMERAL}]{{{_ZH_RUN + 1},}}")
# Not 只 (Simplified 隻): it is also "only".
_COUNTING = ("成", "位", "例", "人", "名", "年", "個月", "个月", "月", "倍", "次", "歲", "岁", "週", "周", "天", "日", "小時", "小时", "%", "趴", "組", "组", "項", "项", "種", "种", "級", "级", "隻", "家", "所", "條", "条", "顆", "颗", "件")  # fmt: skip
# What makes a lone numeral character _arabic() does not read a quantity ("參位", "廿天", "Ⅻ位"). Wider than
# _COUNTING, which _arabic() uses for the numerals it reads, where 十分 ("very") and 一個 ("a") are words.
_UNITS = (*_COUNTING, "分", "個", "个", "％")
# Words made of numerals that are not numbers: the duodenum, "in case", "by all means", "one by one", "a kind of",
# primary, secondary and tertiary prevention.
_NOT_NUMBERS = re.compile(
    rf"(?<![{_ZH_NUMERAL}])(?:十二指[腸肠]|萬一|万一|千萬|千万|一一|一[種种]|[一二三][級级](?:預防|预防))(?![{_ZH_NUMERAL}])"
)
# What may stand between a numeral and the numeral or unit after it and still be read as one number: whitespace
# (NBSP and the full-width space are spaces after NFKC), middle dots and combining marks such as U+FE0F. Format
# characters (zero-width, soft hyphen, bidi) are already gone after _fold().
_GAP_DOTS = frozenset("·・‧")
# Roman numerals: NFKC would make Ⅻ the letters XII, so the numeral check keeps them as they are.
_ROMAN = re.compile("([Ⅰ-Ⅻⅰ-ⅻ])")
_ZH_SPACED = re.compile(rf"(?<=[{_ZH_NUMERAL}])\s+(?=[{_ZH_NUMERAL}點点成])")
_TENTHS = re.compile(r"(?<![\d.])([1-9])成")  # "2成" is 20%
# An Arabic number before 萬 or 億 ("3萬" is 30000, "1.2億" 120000000) and whatever numbers and numeral characters
# follow it with nothing between: "1萬2000" is one quantity, never 10000 followed by 2000.
_ARABIC_LARGE = re.compile(rf"(?<![\d.])(\d+(?:\.\d+)?)\s*([萬万億亿])((?:\d+(?:\.\d+)?|[{_ZH_NUMERAL}億亿])*)")
# What may follow it: under 億 a count of 萬 and then a section below 萬; under 萬 a section below 萬. A section is
# four digits ("2000", "0500") or digits with 千, 百 and 十 in that order ("2千", "5千3百"); a count of 萬 may also be
# fewer digits ("1億200萬"). A shorter section alone ("1萬2", "1萬200") is not read: spoken, "1萬2" is 12000.
_SMALL = r"(?=[1-9][千百十])(?:[1-9]千)?(?:[1-9]百)?(?:[1-9]十)?"
# An Arabic number before 千, 百 or 十 with no 萬 or 億 (#458): "2千" is 2000 and "3百" is 300, read with _section(). Only
# one digit before each unit, in the order 千, 百, 十, and nothing after the last unit is read; "2千3", "2.5千", "12千"
# and one followed by 萬 or 億 ("2千萬") are not read, since a reading of them would be a guess.
_ARABIC_SMALL = re.compile(r"(?<![\d.])\d+(?:\.\d+)?\s*[千百十](?:\d|[千百十])*(?:[萬万億亿])?")
_SMALL_EXACT = re.compile(rf"{_SMALL}")
_AFTER_YI = re.compile(rf"(\d{{1,4}}|{_SMALL})[萬万](\d{{4}}|{_SMALL})?")
_AFTER_WAN = re.compile(rf"\d{{4}}|{_SMALL}")
# A share with no number in it. Allowed only when the source has the same wording; a lone 半 ("半年") is not one.
_VAGUE = ("一半", "過半", "过半", "近半")
_FRACTION = re.compile(rf"[\d{_ZH_NUMERAL}]{{1,20}}分之[\d{_ZH_NUMERAL}]{{1,20}}")  # 三分之一; 百分之… is a percentage

SCHEMA = {
    "type": "object",
    "properties": {
        "display_title": {
            "type": "string",
            "description": (
                "顯示寬度 22 以內（中文字、全形符號與 emoji 算 1，英文字母、數字、半形符號與空白算 0.5）、"
                "最多 30 字的繁體中文標題"
            ),
        }
    },
    "required": ["display_title"],
    "additionalProperties": False,
}

PROMPT = """你替一個給台灣大腸直腸外科醫師看的實證網站，替首頁頭條寫一個短標題。原本的標題常是英文、帶收案數、年份和期刊，在手機上會占七行。

規則：
- 繁體中文、台灣用語，手機上最多兩行：顯示寬度 22 以內，中文字、全形符號與 emoji 每個算 1，英文字母、數字、半形符號與空白每個算 0.5；總字數（英文字母與空白也算字）不超過 30。
- 寫出族群與最重要的發現，格式像「族群：治療與最重要的結果」。
- 不寫收案數（n=）、年份或年份區間、期刊名稱或縮寫。
- 數字盡量不寫；要寫就只能照抄下面原文出現過的寫法。
- 不寫推薦或絕對排名的字眼（例如「最佳」「首選」「建議使用」「推薦」「優先」），除非原文就這樣寫。
- 純文字一行：不放 HTML、網址或 < > 符號，不換行。
- 只用下面提供的內容，不加入其他知識。藥名、試驗名、指標縮寫保留英文。

<item>
{item}
</item>

請只回傳 display_title。"""

type Caller = Callable[[str], str]


def _fold(text: str) -> str:
    """NFKC and casefolded, format characters (zero-width, bidi) removed, controls and line breaks made spaces: what
    the reader sees, so "最​佳" is "最佳" and the lines of the sources stay apart."""
    kept = []
    for c in unicodedata.normalize("NFKC", text):
        category = unicodedata.category(c)
        if category != "Cf":
            kept.append(" " if category in _HIDDEN else c)
    return "".join(kept).casefold()


def _tight(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _unmarked(text: str) -> str:
    """Folded and decomposed, combining marks (Mn, Me) dropped: "bést" is "best", "推" + U+FE0F + "薦" is "推薦"."""
    return "".join(c for c in unicodedata.normalize("NFD", _fold(text)) if unicodedata.category(c) not in ("Mn", "Me"))


def _bare(text: str) -> str:
    """_unmarked(), each run of other non-alphanumeric characters made one space: "推·薦", "推。薦" and "推_薦" are
    all "推 薦", "lab-estimate" is "lab estimate"."""
    return re.sub(r"[\W_]+", " ", _unmarked(text))


def _glued(text: str) -> str:
    """_unmarked(), punctuation removed but whitespace kept as one space: "opti-mal" is "optimal", "lab-estimate" is
    "labestimate", "best option" stays two words."""
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]|_", "", _unmarked(text)))


def _is_numeral(c: str) -> bool:
    """A character with a Unicode numeric value that is not a digit: 一, 十, 廿, 壹, 參, 億, 京, Ⅻ."""
    return unicodedata.category(c) != "Nd" and unicodedata.numeric(c, None) is not None


def _is_gap(c: str) -> bool:
    return c.isspace() or c in _GAP_DOTS or unicodedata.category(c) in ("Mn", "Me")


def _close_gaps(text: str) -> str:
    """Remove what stands between a numeral and the numeral or unit after it: "三·成", "三" + U+FE0F + "成",
    "兩 倍" and "Ⅻ 位" are "三成", "兩倍" and "Ⅻ位". Linear: each gap is scanned at most twice."""
    out: list[str] = []
    i = 0
    while i < len(text):
        c = text[i]
        out.append(c)
        i += 1
        if _is_numeral(c):
            j = i
            while j < len(text) and _is_gap(text[j]):
                j += 1
            if j > i and j < len(text) and (_is_numeral(text[j]) or text.startswith(_UNITS, j)):
                i = j
    return "".join(out)


def _zh_value(run: str) -> int:
    if all(c in _ZH_DIGITS for c in run):  # read digit by digit: 二〇二六 is 2026
        return int("".join(str(_ZH_DIGITS[c]) for c in run))
    total = section = digit = 0
    for c in run:
        if c in _ZH_DIGITS:
            digit = _ZH_DIGITS[c]
        elif _ZH_UNITS[c] == 10000:
            total += ((section + digit) or 1) * 10000
            section = digit = 0
        else:
            section += (digit or 1) * _ZH_UNITS[c]
            digit = 0
    return total + section + digit


def _section(part: str) -> str:
    """A section below 萬 as four digits: "2000" or "2千" -> "2000", "5千3百" -> "5300", "200" -> "0200"."""
    if part.isdecimal():
        return part.zfill(4)
    digits = {unit: d for d, unit in re.findall(r"([1-9])([千百十])", part)}
    return "".join(digits.get(unit, "0") for unit in "千百十") + "0"


def _large(m: re.Match[str]) -> str | None:
    """1.2萬 -> 12000: the decimal point moved by 4 (萬) or 8 (億) places, as text so any length is exact. With what
    follows it, 1萬2000 -> 12000, 1萬2千 -> 12000, 1億2000萬 -> 120000000. None for what follows it that is not read
    (_AFTER_YI, _AFTER_WAN), or that follows a decimal (1.2萬3000)."""
    number, unit, rest = m.groups()
    whole, _, fraction = number.partition(".")
    places = 8 if unit in "億亿" else 4
    if rest:
        tail = (_AFTER_YI if places == 8 else _AFTER_WAN).fullmatch(rest)
        if fraction or not tail:
            return None
        sections = _section(rest) if places == 4 else _section(tail[1]) + _section(tail[2] or "0")
        return (whole + sections).lstrip("0") or "0"
    fraction = fraction.ljust(places, "0")
    rest = fraction[places:].rstrip("0")
    return ((whole + fraction[:places]).lstrip("0") or "0") + ("." + rest if rest else "")


def _arabic(text: str, unread: list[str] | None = None) -> str:
    """Chinese numerals as Arabic ones (四十三 -> 43, 百分之四十三 -> 43%, 三點五 -> 3.5), "兩成"/"2成" as 20 and
    "3萬" as 30000, so a number is compared by value whichever way the candidate or the source writes it. A quantity
    with 萬 or 億 that is not read (_large()) becomes "#" and gives no number; it is added to `unread`."""

    def large(m: re.Match[str]) -> str:
        if (value := _large(m)) is not None:
            return value
        if unread is not None:
            unread.append(m.group())
        return "#"

    def small(m: re.Match[str]) -> str:
        found = re.sub(r"\s+", "", m.group())
        if _SMALL_EXACT.fullmatch(found):
            return str(int(_section(found)))
        if unread is not None:
            unread.append(m.group())
        return "#"

    text = _ARABIC_LARGE.sub(large, _ZH_SPACED.sub("", _close_gaps(text)))  # before 萬 alone can be read as 10000
    # 2千 and 3百 before 千 or 百 alone is read as 1000 or 100 (21000, 3100), and before _NOT_NUMBERS takes 千萬 (#458).
    text = _ARABIC_SMALL.sub(small, text)
    text = _NOT_NUMBERS.sub(lambda m: "#" * len(m.group()), text)

    def number(m: re.Match[str]) -> str:
        percent, run, decimals = m.groups()
        if not (percent or decimals or len(run) > 1 or text.startswith(_COUNTING, m.end())):
            return m.group()
        value = str(_zh_value(run)) + ("." + "".join(str(_ZH_DIGITS[c]) for c in decimals) if decimals else "")
        return value + ("%" if percent else "")

    # 億 after a converted run ("二十億" -> "20億") is multiplied out too, as it is after an Arabic number.
    return _ARABIC_LARGE.sub(large, _TENTHS.sub(r"\g<1>0", _ZH_NUMBER.sub(number, text)))


def _numeral_text(text: str) -> str:
    """_arabic(_fold(text)), with Roman numerals kept as one numeral character each instead of NFKC's letters."""
    parts = _ROMAN.split(text)
    return _arabic("".join(p.casefold() if i % 2 else _fold(p) for i, p in enumerate(parts)))


def _quantities(text: str) -> list[str]:
    """Numeral expressions _arabic() does not read, on _numeral_text(): a run of two or more numeral characters with
    one it does not read in it (壹拾參, 貳零貳陸, 三億), or one such character alone before a unit (參位, 廿天, Ⅻ位).
    One alone and before no unit is a word or a name (北京, 陸續, 參與, 壹), not a quantity. The numerals _arabic()
    reads are numbers by now, or words (一線, 三期); digits are left to numbers()."""
    found: list[str] = []
    i = 0
    while i < len(text):
        if not _is_numeral(text[i]):
            i += 1
            continue
        j = i
        while j < len(text) and _is_numeral(text[j]):
            j += 1
        run = text[i:j]
        if any(c not in _ZH_NUMERAL for c in run):
            if len(run) > 1:
                found.append(run)
            elif unit := next((u for u in _UNITS if text.startswith(u, j)), None):
                found.append(run + unit)
        i = j
    return found


def _east_asian(c: str) -> float:
    """A combining mark (Mn) or format character (Cf) is 0, an East Asian wide or full-width character 1, any other
    0.5."""
    if unicodedata.category(c) in ("Mn", "Cf"):
        return 0
    return 1 if unicodedata.east_asian_width(c) in ("W", "F") else 0.5


_KEYCAP_BASE = frozenset("0123456789#*")


def _is_regional_indicator(c: str) -> bool:
    return "\U0001f1e6" <= c <= "\U0001f1ff"


def width(text: str) -> float:
    """Display width on the page, as the length limit counts it, per original character without hidden and blank
    characters: _east_asian() of the character, or of its NFKC expansion if that is wider ("™" is "TM", 1; "㈱" is
    "(株)", 2). A full-width colon or letter is 1. An emoji presentation sequence (character + U+FE0F), a keycap
    sequence ([0-9#*] + optional U+FE0F + U+20E3, e.g. "1️⃣"), and a flag pair of Regional Indicator Symbols (e.g.
    "🇯🇵") each count as one emoji glyph of width 1."""
    total = 0.0
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if unicodedata.category(c) in _HIDDEN or c in _HIDDEN_CHARS or c in _BLANK:
            i += 1
            continue
        if c in _KEYCAP_BASE:
            if text.startswith("\ufe0f\u20e3", i + 1):
                total += 1
                i += 3
                continue
            if text.startswith("\u20e3", i + 1):
                total += 1
                i += 2
                continue
        if _is_regional_indicator(c) and i + 1 < n and _is_regional_indicator(text[i + 1]):
            total += 1
            i += 2
            if i < n and text[i] == "\ufe0f":
                i += 1
            continue
        wide = max(_east_asian(c), sum(_east_asian(x) for x in unicodedata.normalize("NFKC", c)))
        total += max(wide, 1) if wide and text.startswith("\ufe0f", i + 1) else wide
        i += 1
    return total


def too_long(title: str | None) -> list[str]:
    """Why a title does not fit the headline: more than MAX_CHARS code points (the column's char_length check) or
    display width more than MAX_WIDTH. Both are checked; either one is enough."""
    text = (title or "").strip()
    found = []
    if len(text) > MAX_CHARS:
        found.append(f"{len(text)} characters, more than {MAX_CHARS}")
    if (wide := width(text)) > MAX_WIDTH:
        found.append(f"display width {wide:g}, more than {MAX_WIDTH}")
    return found


def _longest_mark_run(text: str) -> int:
    longest = run = 0
    for c in text:
        run = run + 1 if unicodedata.category(c) == "Mn" else 0
        longest = max(longest, run)
    return longest


def _names_journal(text: str, sources: str, journal: str) -> bool:
    """Whether `text` names `journal`. Its words are matched whole, with any punctuation or none between them, so
    "ONCOL. RES." and "OncolRes" are Oncol Res but "Gutenberg" is not Gut. A journal named by one English word
    (Cancer, Gut, Surgery, Lancet, JAMA) is that word only when the title marks it as a journal ("Gut 期刊", "《Gut》",
    "刊於 Gut", "Gut 2026;75:123") or the source text never uses the word outside its journal line. When the source
    does ("colorectal cancer"), "Cancer 篩檢" in a title is the ordinary word."""
    words = _bare(journal).split()
    if not words:
        return False
    name = " ?".join(re.escape(w) for w in words)
    bounded = rf"(?<![a-z]){name}(?![a-z])"
    if not re.search(bounded, _bare(text)):
        return False
    if len(words) > 1 or not words[0].isascii() or not words[0].isalpha():
        return True
    folded = _fold(text)
    if re.search(rf"{bounded}{_JOURNAL_AFTER}|{_JOURNAL_BEFORE}{bounded}|《\s*{bounded}\s*》", folded):
        return True
    return not re.search(bounded, _bare(_JOURNAL_FIELD.sub("", sources)))


def _unrecommending(text: str) -> tuple[tuple[str, str], str]:
    """((words, glued), joined) as the recommendation check compares them: English phrases as whole words in either
    _bare() or _glued() text, Chinese ones in `joined`, _bare() without its spaces. NOT_RECOMMENDATIONS are masked by
    "#" (which is in no phrase, so the text on either side of a mask is not joined into one)."""
    words, glued = _bare(text), _glued(text)
    for phrase in NOT_RECOMMENDATIONS:
        if phrase.isascii():
            words, glued = words.replace(phrase, "#"), glued.replace(phrase, "#")
    joined = words.replace(" ", "")
    for phrase in NOT_RECOMMENDATIONS:
        if not phrase.isascii():
            joined = joined.replace(phrase, "#")
    return (words, glued), joined


def _has_phrase(phrase: str, english: tuple[str, str], joined: str) -> bool:
    if not phrase.isascii():
        return phrase in joined
    word = re.compile(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])")
    return any(word.search(text) for text in english)


def problems(title: str | None, sources: str, journal: str | None = None) -> list[str]:
    """Why a candidate cannot be stored (ADR-0051); empty when it may be. `sources` is the item's own text.

    A title that is too long (too_long()) is refused for that alone, before any other rule reads it, so an overlong
    candidate never reaches the patterns below."""
    text = (title or "").strip()
    if not text:
        return ["empty"]
    if found := too_long(text):
        return found
    if not _CJK.search(text):
        found.append("no Chinese characters")
    hidden = {c for c in text if unicodedata.category(c) in _HIDDEN or c in _HIDDEN_CHARS}
    if hidden := sorted(f"U+{ord(c):04X}" for c in hidden):
        found.append(f"control or format characters: {', '.join(hidden)}")
    if blank := sorted({f"U+{ord(c):04X}" for c in text if c in _BLANK}):
        found.append(f"blank characters: {', '.join(blank)}")
    if (marks := _longest_mark_run(text)) > _MAX_MARKS:
        found.append(f"{marks} combining marks in a row, more than {_MAX_MARKS}")
    folded, source_folded = _fold(text), _fold(sources)
    if unsafe := [mark for mark in _UNSAFE if mark in folded]:
        found.append(f"markup or a link: {' '.join(unsafe)}")
    unread: list[str] = []  # a quantity with 萬 or 億 that is not read is refused whatever the source says
    counted, source_counted = _arabic(folded, unread), _arabic(source_folded)
    if _N_EQUALS.search(counted):
        found.append("contains n=")
    if _CASE_COUNT.search(_tight(counted)):
        found.append("contains a case count")
    if _YEAR.search(counted):
        found.append("contains a year")
    if _ZH_OVERLONG.search(counted):
        found.append(f"a Chinese numeral run longer than {_ZH_RUN} characters")
    if journal and _names_journal(text, sources, journal):
        found.append(f"contains the journal {journal}")
    (english, joined), (source_english, source_joined) = _unrecommending(text), _unrecommending(sources)
    for phrase in RECOMMENDATION_PHRASES:
        wording = phrase.casefold()
        if _has_phrase(wording, english, joined) and not _has_phrase(wording, source_english, source_joined):
            found.append(f"recommendation wording not in the source: {phrase}")
    tight, source_tight = _tight(folded), _tight(source_folded)
    counted_tight, source_counted_tight = _tight(counted), _tight(source_counted)
    vague = [p for p in _VAGUE if p in tight and p not in source_tight]
    vague += [f for f in dict.fromkeys(_FRACTION.findall(counted_tight)) if f not in source_counted_tight]
    if vague:
        found.append(f"a share not in the source: {', '.join(vague)}")
    allowed = numbers(source_counted) | spelled(source_counted)
    if missing := sorted((numbers(counted) - allowed) | set(unread)):
        found.append(f"numbers not in the source: {', '.join(missing)}")
    # The sources are read for quantities only when the title has one: a long source is scanned character by character.
    if quantities := _quantities(_numeral_text(text)):
        source_quantities = set(_quantities(_numeral_text(sources)))
        if unsourced := [q for q in quantities if q not in source_quantities]:
            chars = sorted({c for q in unsourced for c in q if _is_numeral(c) and c not in _ZH_NUMERAL})
            found.append(f"numeral characters not in the source: {' '.join(chars)}")
    return found


RETRY = "\n\n上一個標題沒有通過檢查，沒通過的規則：\n{rules}\n請依上面的規則重寫一個新的標題。"


def _rule(finding: str) -> str:
    """A refusal as the retry prompt names it: the rule only, never the numbers, words or journal it quoted, nor the
    measured length or width."""
    if finding.startswith("display width "):
        return f"display width more than {MAX_WIDTH}"
    rule = finding.split(":", 1)[0]
    return "contains the journal" if rule.startswith("contains the journal") else rule


def _checked(title: str, sources: str, journal: str | None) -> list[str]:
    try:
        return problems(title, sources, journal)
    except Exception as exc:  # the type only: the message may quote the item's text
        return [f"check failed: {type(exc).__name__}"]


def generate(
    call: Caller, item: str, sources: str, journal: str | None = None, original: str | None = None
) -> tuple[str | None, list[str]]:
    """A candidate, kept only if it passes the check. A refused candidate is written once more, the second prompt
    told which rules refused it (ADR-0051); the check is the same both times. When the rewrite is still too long
    (too_long()), the item's `original` title is returned instead if it passes the same check; it is never cut. A
    failed call is not retried. A failed call or check is a refusal, never an exception; what is returned with None is
    why the last candidate failed."""
    prompt = PROMPT.format(item=item)
    found: list[str] = []
    candidate = ""
    for _ in range(2):
        try:
            candidate = call(prompt).strip()
        except Exception as exc:  # a display title is optional; the item is published either way
            return None, [f"generation failed: {type(exc).__name__}"]
        found = _checked(candidate, sources, journal)
        if not found:
            return candidate, []
        rules = dict.fromkeys(_rule(f) for f in found)
        prompt = PROMPT.format(item=item) + RETRY.format(rules="\n".join(f"- {r}" for r in rules))
    fallback = (original or "").strip()
    if fallback and too_long(candidate) and not _checked(fallback, sources, journal):
        return fallback, []
    return None, found


def original_title(kind: str, row: dict[str, Any]) -> str:
    """The title the page shows when there is no display title (apps/api daily.py): a paper's summary title when it
    has a summary with a takeaway, else the regimen with the journal and year in full-width parentheses; a story's or
    an event's headline."""
    if kind == "paper":
        summary = row.get("summary")
        if isinstance(summary, dict):
            title, takeaway = str(summary.get("title") or "").strip(), str(summary.get("takeaway") or "").strip()
            if title and takeaway:
                return title
        return f"{row.get('regimen')}（{row.get('journal')} {row.get('year')}）"
    headline = row.get("headline")
    return plain_headline(headline) if isinstance(headline, list) else str(headline or "")


def claude(client: Any) -> Caller:
    """The Paper Watch call (paper_summary.write): same model, fallback and usage record."""

    def call(prompt: str) -> str:
        response = client.beta.messages.create(
            model=CLASSIFY_MODEL,
            max_tokens=16000,
            output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{"role": "user", "content": prompt}],
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
        USAGE.record(response, CLASSIFY_MODEL)
        if response.stop_reason != "end_turn":
            raise ValueError(f"stopped: {response.stop_reason}")
        return str(json.loads(next(b.text for b in response.content if b.type == "text"))["display_title"])

    return call


# --- what each kind of item gives the model, and what its numbers are checked against ---------------------------------


def _summary_lines(summary: Any) -> list[str]:
    if not isinstance(summary, dict):
        return []
    return [f"{k}: {summary[k]}" for k in ("title", "takeaway", "meaning") if summary.get(k)]


def paper_text(paper: dict[str, Any], abstract: str = "") -> tuple[str, str]:
    """(item, sources) for a paper: its entry and summary, plus the abstract when there is one."""
    keys = ("regimen", "studyType", "endpoint", "result", "bottomLine")
    lines = [f"{k}: {paper[k]}" for k in keys if paper.get(k)] + _summary_lines(paper.get("summary"))
    item = "\n".join(lines + ([f"abstract: {abstract}"] if abstract else []))
    sources = "\n".join([abstract, entry_text(paper), *_summary_lines(paper.get("summary"))])
    return item, sources


def _section_texts(body: Any) -> list[str]:
    if not isinstance(body, list):
        return []
    return [str(s.get("text") or "") for s in body if isinstance(s, dict)]


def news_text(story: dict[str, Any]) -> tuple[str, str]:
    """(item, sources) for a legacy news story: its headline, dek and sections, and its paper's bottom line."""
    headline = story.get("headline")
    head = plain_headline(headline) if isinstance(headline, list) else str(headline or "")
    lines = [f"headline: {head}", f"dek: {story.get('dek') or ''}", *_section_texts(story.get("body"))]
    if story.get("bottomLine"):
        lines.append(f"paper bottomLine: {story['bottomLine']}")
    item = "\n".join(lines)
    return item, "\n".join([item, json.dumps(story.get("key") or [], ensure_ascii=False)])


def event_text(event: dict[str, Any], verified: str = "") -> tuple[str, str]:
    """(item, sources) for a Newsroom event: its revision, and the source text its claims were checked against."""
    keys = ("headline", "what_happened", "why_it_matters", "clinical_relevance")
    item = "\n".join(f"{k}: {event[k]}" for k in keys if event.get(k))
    return item, "\n".join(
        [item, str(event.get("evidence_limitations") or ""), str(event.get("quotes") or ""), verified]
    )


def store(conn: Any, kind: str, ident: str, title: str, revision_id: Any = None) -> bool:
    """Write a checked title where none is stored yet. The column's own check is the last guard (1-30 characters).

    An event's title is written only while the event still points at the revision it was written from: a revise in
    between moves current_revision_id (and clears display_title), so a title for the old text is not written back."""
    table = TABLES[kind]
    query: LiteralString = f"update app.{table} set display_title = %s where id = %s and display_title is null"
    params: list[Any] = [title, ident]
    if kind == "event":
        if revision_id is None:
            raise ValueError("an event's display title needs the revision it was written from")
        query += " and current_revision_id = %s"
        params.append(revision_id)
    return conn.execute(query, params).rowcount == 1


# --- filling rows that have none ---------------------------------------------------------------------------------------


def _rows(conn: Any, kind: str, only: list[str] | None) -> list[dict[str, Any]]:
    from psycopg.rows import dict_row

    queries: dict[str, LiteralString] = {
        "paper": "select id, doi, regimen, study_type, n, endpoint, result, bottom_line, journal, year, summary"
        " from app.papers where withdrawn_at is null and display_title is null",
        "news": "select n.id, n.headline, n.dek, n.key, n.body, p.bottom_line, p.journal"
        " from app.news n join app.papers p on p.id = n.paper_id"
        " where n.withdrawn_at is null and n.display_title is null",
        "event": "select e.id, r.id as revision_id, r.headline, r.what_happened, r.why_it_matters, r.clinical_relevance,"
        " r.evidence_limitations,"
        " (select string_agg(c.evidence_quote, E'\\n') from app.news_claims c where c.revision_id = r.id) as quotes"
        " from app.news_events e join app.news_revisions r on r.id = e.current_revision_id"
        " where e.status = 'published' and e.withdrawn_at is null and e.hidden_at is null"
        " and e.display_title is null",
    }
    rows = conn.cursor(row_factory=dict_row).execute(queries[kind] + " order by 1").fetchall()
    names = {"study_type": "studyType", "bottom_line": "bottomLine"}
    items = [{names.get(str(k), str(k)): v for k, v in row.items()} for row in rows]
    return [i for i in items if only is None or i["id"] in only]


def fill(
    conn: Any,
    kind: str,
    call: Caller,
    *,
    only: list[str] | None = None,
    dry_run: bool = False,
    abstract: Callable[[str], str] | None = None,
) -> dict[str, Any]:
    """Generate, check and store titles for `kind` rows that have none; returns what was written and why not.
    no_valid_short_title counts the rows left without one: the candidate was refused after its retry (and the original
    title could not stand in for it), or the call failed."""
    report: dict[str, Any] = {"written": [], "skipped": {}, "no_valid_short_title": 0}
    for row in _rows(conn, kind, only):
        if kind == "paper":
            text = (abstract(row["doi"]) if abstract and row.get("doi") else "") or ""
            item, sources = paper_text(row, text)
        elif kind == "news":
            item, sources = news_text(row)
        else:
            item, sources = event_text(row)
        journal = row.get("journal") if kind != "event" else None
        title, found = generate(call, item, sources, journal, original_title(kind, row))
        if dry_run:
            print(json.dumps({"kind": kind, "id": row["id"], "title": title, "problems": found}, ensure_ascii=False))
        if title is None:
            report["skipped"][row["id"]] = "; ".join(found)
            report["no_valid_short_title"] += 1
            continue
        if not dry_run and not store(conn, kind, row["id"], title, row.get("revision_id")):
            report["skipped"][row["id"]] = "already has a display title, or was revised since it was read"
            continue
        report["written"].append(row["id"])
    return report


def fill_new(kind: str, ids: list[str]) -> None:
    """Paper Watch hook, after publishing: titles for these new items. A failure is reported, never fatal."""
    url = os.environ.get(DATABASE_ENV)
    if not ids or not url or not ANTHROPIC_API_KEY:
        return
    try:
        import psycopg
        from anthropic import Anthropic

        from paper_summary import abstract_for

        with psycopg.connect(url, autocommit=True) as conn:
            report = fill(conn, kind, claude(Anthropic(api_key=ANTHROPIC_API_KEY)), only=ids, abstract=abstract_for)
        print(f"  [Display title] {kind}: {json.dumps(report, ensure_ascii=False)}")
    except Exception as exc:  # the items are already published; the page falls back to the original title
        print(f"  [Display title] {kind} not written: {type(exc).__name__}")  # the type only: never the message


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", default=os.environ.get(DATABASE_ENV))
    parser.add_argument("--kind", nargs="*", choices=sorted(TABLES), help="paper, news and/or event (default: all)")
    parser.add_argument("--only", nargs="*", help="item IDs")
    parser.add_argument("--dry-run", action="store_true", help="print every candidate and its check, write nothing")
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error(f"--database-url (or {DATABASE_ENV}) is required")
    if not ANTHROPIC_API_KEY:
        parser.error("ANTHROPIC_API_KEY is required")
    import psycopg
    from anthropic import Anthropic

    from paper_summary import abstract_for

    call = claude(Anthropic(api_key=ANTHROPIC_API_KEY))
    report: dict[str, Any] = {}
    with psycopg.connect(args.database_url, autocommit=True) as conn:
        for kind in args.kind or ["paper", "news", "event"]:
            report[kind] = fill(conn, kind, call, only=args.only or None, dry_run=args.dry_run, abstract=abstract_for)
    at = datetime.now(UTC).isoformat(timespec="seconds")
    print(json.dumps({"job": "display-title", **report, "at": at, "dryRun": args.dry_run}, ensure_ascii=False))
    # The same count as the Newsroom run summary's, alone on the last line: a number only, no title or reason.
    missing = sum(r["no_valid_short_title"] for r in report.values())
    print(json.dumps({"job": "display-title", "no_valid_short_title": missing}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
