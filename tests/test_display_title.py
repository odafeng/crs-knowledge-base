"""Display titles for the home page headline (ADR-0051).

The rule check and generation need nothing: the model is a stub that returns a fixed candidate, so every run is the
same and nothing goes over the network. The storage tests need Supabase local (GUTHUB_TEST_DATABASE_URL) and run in a
rolled-back transaction.
"""

import os
import unicodedata
from datetime import date
from types import SimpleNamespace
from typing import Any

import pytest

import display_title
from display_title import MAX_CHARS, RECOMMENDATION_PHRASES, generate, paper_text, problems

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not DB_URL and os.environ.get("GUTHUB_REQUIRE_DB") != "1", reason="no test database")

# The headline of 2026-12-08, as the live API returned it (full-width parentheses) and with half-width ones.
RAW_TITLE = (
    "First-line chemotherapy + panitumumab (n=76) vs cetuximab (n=80) vs bevacizumab (n=85), RAS-wt mCRC, 2016-2024"
    "（Oncol Res 2026）"
)
RAW_TITLE_HALF = RAW_TITLE.replace("（", " (").replace("）", ")")
CONCLUSION = (
    "回溯性 241 位 RAS-wt mCRC：一線 panitumumab 組 ORR 69.7%、轉化手術率 34.2% 最高；"
    "僅肝轉移者轉化手術率 50.0% vs bevacizumab 19.4%，但 PFS、OS 三組相近"
)
GOOD = "RAS 野生型肝轉移：panitumumab 轉化手術率最高"
PAPER: dict[str, Any] = {
    "id": "chiang-liver-limited",
    "doi": None,
    "regimen": RAW_TITLE.split("（")[0],
    "studyType": "Retrospective",
    "n": None,
    "endpoint": None,
    "result": None,
    "bottomLine": CONCLUSION,
    "journal": "Oncol Res",
    "year": 2026,
    "summary": None,
}


def stub(candidate: str, calls: list[str] | None = None) -> display_title.Caller:
    def call(prompt: str) -> str:
        if calls is not None:
            calls.append(prompt)
        return candidate

    return call


def acceptance(title: str, journal: str = "Oncol Res") -> None:
    """The headline acceptance: Chinese, at most 30 characters, no n=, no year, no journal."""
    assert display_title._CJK.search(title)
    assert len(title) <= MAX_CHARS
    assert "n=" not in title.lower() and "n＝" not in title.lower()
    assert not display_title._YEAR.search(title)
    assert journal.lower() not in title.lower()


# --- today's headline -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("raw", [RAW_TITLE, RAW_TITLE_HALF])
def test_todays_headline_gets_the_good_title_and_the_raw_title_is_refused(raw: str) -> None:
    paper = {**PAPER, "regimen": raw.split("（")[0].split(" (Oncol")[0]}
    item, sources = paper_text(paper)
    calls: list[str] = []

    title, found = generate(stub(GOOD, calls), item, sources, paper["journal"])
    assert (title, found) == (GOOD, [])
    acceptance(GOOD)
    assert len(GOOD) == 30
    # The model was given the entry, never the journal or the year as such.
    assert "Oncol Res" not in calls[0] and "year:" not in calls[0]

    # The raw title is too long, which is refused before any other rule reads it; the original title (the same raw
    # title, as the page builds it) is too long to stand in.
    title, found = generate(stub(raw), item, sources, paper["journal"], display_title.original_title("paper", paper))
    assert title is None
    assert found == [
        f"{len(raw)} characters, more than 30",
        f"display width {display_title.width(raw):g}, more than 22",
    ]
    # A short raw title is refused for every rule it breaks.
    found = problems("mCRC (n=76)（Oncol Res 2026）", sources, paper["journal"])
    assert "no Chinese characters" in found and "contains n=" in found and "contains a year" in found
    assert "contains the journal Oncol Res" in found


def test_the_backfilled_title_in_the_migration_passes_the_check() -> None:
    from pathlib import Path

    sql = (Path(__file__).resolve().parent.parent / "supabase/migrations/20261208080000_display_title.sql").read_text()
    assert f"set display_title = '{GOOD}'" in sql
    assert problems(GOOD, paper_text(PAPER)[1], "Oncol Res") == []


def test_an_altered_number_is_refused() -> None:
    _, sources = paper_text(PAPER)
    title, found = generate(stub("panitumumab 轉化手術率 43.2% 最高"), "", sources, "Oncol Res")
    assert title is None and found == ["numbers not in the source: 43.2"]
    # The number as written in the source is fine.
    assert problems("panitumumab 轉化手術率 34.2% 最高", sources, "Oncol Res") == []


def test_recommendation_wording_needs_the_same_phrase_in_the_source() -> None:
    candidate = "RAS 野生型 mCRC：panitumumab 為最佳一線標靶"  # 32 characters, so the length rule refuses it too
    _, sources = paper_text(PAPER)
    title, found = generate(stub(candidate), "", sources, "Oncol Res")
    assert title is None and found == ["32 characters, more than 30"]  # too long, so no other rule is read
    short = "RAS 野生型：panitumumab 為最佳一線標靶"
    assert problems(short, sources, "Oncol Res") == ["recommendation wording not in the source: 最佳"]
    with_phrase = sources + "\n作者認為 panitumumab 是最佳一線標靶"
    assert problems(short, with_phrase, "Oncol Res") == []
    assert problems(candidate, with_phrase, "Oncol Res") == ["32 characters, more than 30"]
    assert {"最佳", "建議使用", "首選", "優於所有", "必用", "recommended", "best"} <= set(RECOMMENDATION_PHRASES)
    assert problems("RAS 野生型：Best 一線標靶", sources) == ["recommendation wording not in the source: best"]


@pytest.mark.parametrize(
    ("title", "message"),
    [
        ("肝" * 31, "31 characters, more than 30"),
        ("", "empty"),
        ("   ", "empty"),
        ("RAS wild-type liver metastases", "no Chinese characters"),
        ("panitumumab 組（N＝76）轉化手術率最高", "contains n="),
        ("panitumumab 組 n = 76 轉化手術率最高", "contains n="),
        ("2016 年起 panitumumab 轉化手術率最高", "contains a year"),
        ("１９９９ 年 panitumumab 轉化手術率最高", "contains a year"),
        ("回溯 2016-2024：panitumumab 轉化最高", "contains a year"),
        ("ONCOL. RES. 研究：轉化手術率最高", "contains the journal Oncol Res"),
    ],
)
def test_each_rule_refuses_on_its_own(title: str, message: str) -> None:
    sources = "76 2016 2024 1999 " + CONCLUSION
    assert message in problems(title, sources, "Oncol Res")


def test_thirty_characters_and_display_width_22_are_the_limits() -> None:
    assert problems("肝" * 22, "") == []
    assert problems("肝" * 23, "") == ["display width 23, more than 22"]
    assert problems("肝" * 30, "") == ["display width 30, more than 22"]
    assert len(GOOD) == 30 and display_title.width(GOOD) == 22 and problems(GOOD, paper_text(PAPER)[1]) == []
    assert problems(GOOD + "。", paper_text(PAPER)[1]) == [
        "31 characters, more than 30",
        "display width 23, more than 22",
    ]


def test_a_failed_call_stores_nothing() -> None:
    def broken(prompt: str) -> str:
        raise TimeoutError("api down")

    assert generate(broken, "item", "sources") == (None, ["generation failed: TimeoutError"])


def test_numbers_an_abstract_spells_out_count() -> None:
    assert problems("二十八位 pMMR：8 位 irAE", "Twenty-eight patients; eight had irAEs") == []


# --- #439 item 1: rewritten numbers, synonyms and split keywords do not get past ------------------------------------


@pytest.mark.parametrize(
    ("title", "message"),
    [
        # Chinese numerals are compared by value.
        ("panitumumab 轉化手術率四十三趴", "numbers not in the source: 43"),
        ("panitumumab 轉化手術率百分之四十三", "numbers not in the source: 43"),
        ("兩成肝轉移者可轉化手術", "numbers not in the source: 20"),
        ("肝轉移轉化手術率高三點五倍", "numbers not in the source: 3.5"),
        ("兩千位肝轉移：panitumumab", "numbers not in the source: 2000"),
        ("回溯二〇二六年：panitumumab 轉化最高", "contains a year"),
        ("回溯二 〇 二 六年：panitumumab 轉化最高", "contains a year"),
        # n: and case counts are n=.
        ("肝轉移 n: 241 回溯", "contains n="),
        ("肝轉移（ｎ：２４１）回溯", "contains n="),
        ("收案數 241 位肝轉移：panitumumab", "contains a case count"),
        ("納入兩百四十一位肝轉移：panitumumab", "contains a case count"),
        # Whitespace and invisible characters do not split a keyword.
        ("最 佳一線標靶：panitumumab", "recommendation wording not in the source: 最佳"),
        ("建議　使用 panitumumab：肝轉移", "recommendation wording not in the source: 建議使用"),
        ("最​佳一線標靶：panitumumab", "recommendation wording not in the source: 最佳"),
        ("肝轉移 n​= 76 回溯", "contains n="),
    ],
)
def test_rewritten_numbers_counts_and_split_keywords_are_refused(title: str, message: str) -> None:
    _, sources = paper_text(PAPER)  # has 241, 34.2, 69.7 ... but not 43, 20, 3.5 or 2000
    assert message in problems(title, sources, "Oncol Res")


@pytest.mark.parametrize("phrase", [p for p in RECOMMENDATION_PHRASES if not p.isascii()])
def test_every_recommendation_synonym_and_simplified_form_needs_the_source(phrase: str) -> None:
    assert {"推薦", "優先", "第一選擇", "應使用", "首选", "推荐", "优先", "第一选择", "应使用", "建议使用"} <= set(
        RECOMMENDATION_PHRASES
    )
    title = f"肝轉移：{phrase} panitumumab"
    assert problems(title, CONCLUSION) == [f"recommendation wording not in the source: {phrase}"]
    # The same phrase in the source allows it, however the source spaces it.
    spaced = " ".join(phrase)
    assert problems(title, f"{CONCLUSION}\n作者認為 {spaced} panitumumab") == []


def test_a_number_matches_by_value_whichever_way_it_is_written() -> None:
    assert problems("肝轉移：轉化手術率 43%", "conversion rate 四十三%") == []
    assert problems("肝轉移：轉化手術率四十三%", "conversion rate 43%") == []
    assert problems("兩成肝轉移可轉化", "20% were converted") == []
    assert problems("PFS 延長三點五個月", "PFS +3.5 months") == []


@pytest.mark.parametrize(
    "title",
    [
        "RAS 野生型：一線 panitumumab 轉化手術率最高",
        "進一步分析：單一中心結果一致",
        "十二指腸轉移：唯一的治療選項",
        "萬一復發：三期試驗再確認",
        "lab estimate：肝轉移風險",
    ],
)
def test_ordinary_words_with_numerals_are_not_numbers(title: str) -> None:
    assert problems(title, "") == []


# --- #447 review item 1: an overlong Chinese numeral run never raises ------------------------------------------------

# 5000 numerals: int() of more than 4300 digits raises ValueError, so this used to escape problems().
HUGE = "二三" * 2500
HUGE_SPACED = "二 三 " * 2500
OVERLONG = "Chinese numeral run longer than 20 characters"


@pytest.mark.parametrize("source", [HUGE, HUGE_SPACED, "三點" + "五" * 5000])
def test_an_overlong_numeral_run_in_the_sources_is_no_number_and_no_error(source: str) -> None:
    assert problems("肝轉移：轉化手術率最高", source) == []
    # It allows no number either: 43 is not read out of it.
    assert problems("肝轉移：轉化手術率 43%", source) == ["numbers not in the source: 43"]


@pytest.mark.parametrize(
    "title",
    [
        "二" * 21,  # display width 21: short enough for the other rules to read it
        "二" * 10 + " " + "二" * 11,  # the space goes before the run is measured
        "二" * 22,
    ],
)
def test_an_overlong_numeral_run_in_the_title_is_refused(title: str) -> None:
    found = problems(title, title)  # even when the source has the same run: it cannot be compared by value
    assert any(OVERLONG in f for f in found)
    assert generate(stub(title), "", title) == (None, found)


@pytest.mark.parametrize("title", ["肝轉移：三點" + "五" * 21, HUGE, HUGE_SPACED])
def test_a_longer_numeral_run_is_refused_for_its_length(title: str) -> None:
    found = problems(title, title)
    assert found and all("more than" in f for f in found) and not any(OVERLONG in f for f in found)
    assert generate(stub(title), "", title) == (None, found)


def test_a_numeral_run_of_twenty_is_still_a_number() -> None:
    run = "二" * 20
    assert problems(f"{run}位", f"{run} 位") == []
    assert problems(f"{run}位", "") == [f"numbers not in the source: {'2' * 20}"]


def test_the_newsroom_hook_survives_an_overlong_numeral_run() -> None:
    from newsroom.pipeline import write_display_title

    draft = {**EVENT_DRAFT, "what_happened": HUGE}
    ok = {"display_title": "肛門膿瘍引流後：抗生素未減少瘻管"}
    assert write_display_title(FakeConn(), lambda p, s: (ok, 0.001), "e1", draft, HUGE_SPACED) == (True, 0.001)
    bad = {"display_title": "二" * 21}  # refused twice: the retry is charged too
    assert write_display_title(FakeConn(), lambda p, s: (bad, 0.001), "e1", draft, HUGE) == (False, 0.002)


def _check_breaks(title: str | None, sources: str, journal: str | None = None) -> list[str]:
    raise RuntimeError("secret source text")


def test_a_check_that_raises_is_a_refusal_never_an_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    from newsroom.pipeline import write_display_title

    monkeypatch.setattr(display_title, "problems", _check_breaks)
    assert generate(stub(GOOD), "", "") == (None, ["check failed: RuntimeError"])  # the type only, not the text

    monkeypatch.setattr(display_title, "_rows", lambda conn, kind, only: [{**PAPER, "id": "p1"}])
    conn = FakeConn()
    assert display_title.fill(conn, "paper", stub(GOOD)) == {
        "written": [],
        "skipped": {"p1": "check failed: RuntimeError"},
        "no_valid_short_title": 1,
    }
    assert conn.updates == []

    ok = {"display_title": "肛門膿瘍引流後：抗生素未減少瘻管"}
    conn = FakeConn()  # the check fails on the retry as well, and both calls are charged
    assert write_display_title(conn, lambda p, s: (ok, 0.001), "e1", EVENT_DRAFT, "") == (False, 0.002)
    assert conn.updates == []


# --- #439 item 2: markup, links and hidden characters are never stored ----------------------------------------------


@pytest.mark.parametrize(
    ("title", "message"),
    [
        ("<b>肝轉移</b> 轉化手術", "markup or a link: < >"),
        ("肝轉移＜b＞轉化手術", "markup or a link: < >"),
        ("肝轉移 www.evil.tw", "markup or a link: www."),
        ("肝轉移 https://x.tw", "markup or a link: ://"),
        ("肝轉移\n轉化手術率最高", "control or format characters: U+000A"),
        ("肝轉移‮高最率術手化轉", "control or format characters: U+202E"),
        ("肝轉移​轉化手術", "control or format characters: U+200B"),
        ("肝轉移 轉化手術", "control or format characters: U+2028"),
    ],
)
def test_markup_links_and_hidden_characters_are_refused(title: str, message: str) -> None:
    assert message in problems(title, "")
    assert generate(stub(title), "", "")[0] is None


def test_a_full_width_space_is_still_allowed() -> None:
    assert problems("RAS 野生型　肝轉移：轉化手術", "") == []


# --- #447 review item 2: numeral characters the conversion does not read --------------------------------------------


@pytest.mark.parametrize(
    ("title", "chars"),
    [
        ("回溯貳零貳陸年：panitumumab", "貳 陸"),  # the year rule cannot read it; the characters are refused
        ("轉化手術率壹拾參趴", "參 壹 拾"),
        ("共參位肝轉移：panitumumab", "參"),
        ("轉化手術率肆拾參%", "參 拾 肆"),
        ("廿位肝轉移：panitumumab", "廿"),
        ("卅天內再手術：肝轉移", "卅"),
        ("卌例肝轉移：panitumumab", "卌"),
        ("三億元：肝轉移手術成本", "億"),
        ("贰零贰陆年：肝转移", "贰 陆"),
        ("佰位肝轉移：仟例回溯", "仟 佰"),
    ],
)
def test_numeral_characters_not_in_the_source_are_refused(title: str, chars: str) -> None:
    _, sources = paper_text(PAPER)
    assert f"numeral characters not in the source: {chars}" in problems(title, sources, "Oncol Res")
    assert generate(stub(title), "", sources, "Oncol Res")[0] is None


def test_a_numeral_character_in_the_source_is_allowed() -> None:
    assert problems("廿位肝轉移：panitumumab", "廿位肝轉移") == []
    assert problems("共參位肝轉移", "共參位肝轉移") == []


@pytest.mark.parametrize(
    "title",
    [
        "第一期肝轉移：轉化手術",
        "一線治療：panitumumab 轉化手術率最高",
        "二期試驗：肝轉移轉化手術",
        "第三型肝轉移：轉化手術",
        "三期大腸癌：輔助化療",
        "十二指腸轉移：唯一的治療選項",
        "進一步分析：單一中心結果一致",
        "萬一復發：三期試驗再確認",
        "千萬別忽略：肝轉移追蹤",
        "MSI-H 大腸癌：免疫治療",
        "RAS 野生型　肝轉移：轉化手術",
        "半年內肝轉移復發",
    ],
)
def test_words_made_of_numerals_still_pass_with_an_empty_source(title: str) -> None:
    assert problems(title, "") == []


@pytest.mark.parametrize(
    ("title", "sources", "found"),
    [
        ("肝轉移 3萬人：轉化手術", "3 patients", ["numbers not in the source: 30000"]),
        ("肝轉移 3 萬人：轉化手術", "3 patients", ["numbers not in the source: 30000"]),
        ("肝轉移 1.2萬人：轉化手術", "1.2 and 12 patients", ["numbers not in the source: 12000"]),
        ("肝轉移 3億元：轉化手術", "3 dollars", ["numbers not in the source: 300000000"]),
        ("肝轉移 3萬人：轉化手術", "30000 patients", []),
        ("肝轉移 3萬人：轉化手術", "共 3萬人", []),
        ("肝轉移 30000 人：轉化手術", "共 3 萬人", []),
        ("肝轉移 1.2萬人：轉化手術", "12000 patients", []),
        ("肝轉移 1.25萬人：轉化手術", "12500 patients", []),
        ("肝轉移 0.5億元：轉化手術", "50000000", []),
    ],
)
def test_arabic_numbers_with_wan_or_yi_compare_by_value(title: str, sources: str, found: list[str]) -> None:
    assert problems(title, sources) == found


# --- PR #450 review (Codex P2): a mixed-unit quantity is one number, never the expansion joined to the digits after it


@pytest.mark.parametrize(
    ("written", "value"),
    [
        ("1萬2000", "12000"),
        ("1萬2千", "12000"),
        ("3萬5千", "35000"),
        ("1萬5千5百", "15500"),
        ("1萬0500", "10500"),
        ("12萬3456", "123456"),
        ("1億2000萬", "120000000"),
        ("1億2千萬", "120000000"),
        ("1億200萬", "102000000"),
        ("1億2000萬3000", "120003000"),
        ("3萬", "30000"),
        ("1.2萬", "12000"),
        ("2億", "200000000"),
        ("一萬二千", "12000"),
    ],
)
def test_a_mixed_unit_quantity_is_read_as_one_number(written: str, value: str) -> None:
    assert display_title._arabic(written) == value


@pytest.mark.parametrize(
    ("title", "sources"),
    [
        ("肝轉移12000人", "共1萬2000人"),
        ("肝轉移1萬2000人", "共12000人"),
        ("肝轉移1萬2千人", "共12000人"),
        ("肝轉移1萬2000人", "共一萬二千人"),
        ("肝轉移35000人", "共3萬5千人"),
        ("醫療支出120000000元", "共1億2000萬元"),
        ("醫療支出1億2千萬元", "120000000"),
        ("肝轉移3萬人", "30000 patients"),
        ("肝轉移30000人", "共3萬人"),
        ("肝轉移1.2萬人", "12000 patients"),
        ("肝轉移12000人", "共1.2萬人"),
        ("醫療支出2億元", "200000000"),
        ("醫療支出200000000元", "共2億元"),
    ],
)
def test_a_mixed_unit_quantity_matches_its_value_either_way(title: str, sources: str) -> None:
    assert problems(title, sources) == []


@pytest.mark.parametrize(
    ("title", "sources", "joined"),
    [
        ("肝轉移100002000人", "共1萬2000人", "100002000"),
        ("肝轉移1000021000人", "共1萬2千人", "1000021000"),
        ("醫療支出10000000020000000元", "共1億2000萬元", "10000000020000000"),
    ],
)
def test_an_expansion_joined_to_the_digits_after_it_is_refused(title: str, sources: str, joined: str) -> None:
    assert problems(title, sources) == [f"numbers not in the source: {joined}"]


@pytest.mark.parametrize(
    "written",
    [
        "1萬2",  # spoken for 12000, or 10002
        "3萬5",
        "1萬200",  # 10200, or 12000 with the zeros dropped
        "1.2萬3000",  # a decimal before the rest
        "1億2000",  # no 萬 under 億
        "2000萬1億",  # units in the wrong order
        "1萬2萬",
        "1萬二千",  # Arabic and Chinese numerals in one quantity
    ],
)
def test_a_mixed_unit_quantity_that_is_not_read_is_refused_and_never_joined(written: str) -> None:
    assert display_title._arabic(written) == "#"  # no number at all, so nothing joined
    # Refused even when the source writes it the same way: it is not guessed.
    assert problems(f"肝轉移{written}人", f"共{written}人") == [f"numbers not in the source: {written}"]


def test_a_source_quantity_that_is_not_read_allows_no_number() -> None:
    assert problems("肝轉移100002人", "共1萬2人") == ["numbers not in the source: 100002"]  # what joining made
    assert problems("肝轉移12000人", "共1萬2人") == ["numbers not in the source: 12000"]  # not guessed either


# --- #447 review item 5: shares and counts with no number in them ---------------------------------------------------


@pytest.mark.parametrize(
    ("title", "message"),
    [
        ("一半肝轉移可轉化手術", "a share not in the source: 一半"),
        ("過半肝轉移可轉化手術", "a share not in the source: 過半"),
        ("超過半數肝轉移可轉化", "a share not in the source: 過半"),
        ("近半肝轉移可轉化手術", "a share not in the source: 近半"),
        ("二分之一肝轉移可轉化", "a share not in the source: 二分之一"),
        ("三分之一肝轉移可轉化", "a share not in the source: 三分之一"),
        ("三 分之 一肝轉移可轉化", "a share not in the source: 三分之一"),
        ("十二分之一肝轉移可轉化", "a share not in the source: 12分之一"),
        ("七種化療：肝轉移", "numbers not in the source: 7"),
        ("五級併發症：肝轉移", "numbers not in the source: 5"),
        ("七家醫院：肝轉移回溯", "numbers not in the source: 7"),
        ("六所醫院：肝轉移回溯", "numbers not in the source: 6"),  # not 三: the source has 三組
        ("兩條路徑：肝轉移", "numbers not in the source: 2"),
        ("六顆腫瘤：肝轉移", "numbers not in the source: 6"),
        ("四件不良事件：肝轉移", "numbers not in the source: 4"),
        ("九隻小鼠：肝轉移", "numbers not in the source: 9"),
        ("五级并发症：肝转移", "numbers not in the source: 5"),
    ],
)
def test_shares_and_counts_without_a_source_are_refused(title: str, message: str) -> None:
    assert message in problems(title, CONCLUSION)


@pytest.mark.parametrize(
    ("title", "sources"),
    [
        ("一半肝轉移可轉化手術", "約一半可轉化"),
        ("過半肝轉移可轉化手術", "過 半數可轉化"),
        ("三分之一肝轉移可轉化", "三 分之 一的病人"),
        ("七種化療：肝轉移", "7 種化療"),
        ("七種化療：肝轉移", "七種化療"),
        ("五級併發症：肝轉移", "grade 5"),
        ("七家醫院：肝轉移回溯", "seven hospitals"),
        ("半年內肝轉移復發", ""),
        ("肝轉移：百分之四十三轉化", "43%"),  # 百分之 is a percentage, not a share
        ("唯一只用 FOLFOX：肝轉移", ""),  # 只 is "only", not a counting word
    ],
)
def test_shares_and_counts_in_the_source_pass(title: str, sources: str) -> None:
    assert problems(title, sources) == []


# --- #447 review item 6: private-use, unassigned and blank characters, piled-up marks --------------------------------


@pytest.mark.parametrize(
    ("char", "message"),
    [
        ("", "control or format characters: U+E000"),  # private use
        ("͸", "control or format characters: U+0378"),  # unassigned
        ("ㅤ", "blank characters: U+3164"),  # Hangul filler
        ("⠀", "blank characters: U+2800"),  # braille blank
        ("ᅟ", "blank characters: U+115F"),
        ("ᅠ", "blank characters: U+1160"),
        ("ﾠ", "blank characters: U+FFA0"),
        ("￼", "blank characters: U+FFFC"),  # object replacement
    ],
)
def test_private_use_unassigned_and_blank_characters_are_refused(char: str, message: str) -> None:
    title = f"肝轉移{char}轉化手術"
    assert message in problems(title, "")
    assert generate(stub(title), "", "")[0] is None


def test_piled_up_combining_marks_are_refused() -> None:
    title = "肝轉移：a" + "́" * 20
    assert len(title) <= MAX_CHARS
    assert problems(title, "") == ["20 combining marks in a row, more than 2"]
    assert problems("肝轉移：á̂̃", "") == ["3 combining marks in a row, more than 2"]


@pytest.mark.parametrize(
    "title",
    [
        "肝轉移：é 轉化手術",  # a decomposed accent
        "肝轉移：é̂ 轉化手術",
        "RAS 野生型　肝轉移：轉化手術",
        "RAS 野生型肝轉移：panitumumab 轉化手術率最高",
    ],
)
def test_ordinary_titles_and_up_to_two_marks_pass(title: str) -> None:
    assert problems(title, paper_text(PAPER)[1]) == []


# --- #447 review items 3 and 4, and the Codex P2 on #447 ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "phrase"),
    [
        ("肝轉移：推·薦 panitumumab", "推薦"),
        ("肝轉移：推-薦 panitumumab", "推薦"),
        ("肝轉移：推。薦 panitumumab", "推薦"),
        ("肝轉移：推_薦 panitumumab", "推薦"),
        ("肝轉移：推️薦 panitumumab", "推薦"),  # a variation selector (Mn)
        ("肝轉移：推́薦 panitumumab", "推薦"),  # a combining acute accent (Mn)
        ("肝轉移：推⃝薦 panitumumab", "推薦"),  # a combining enclosing circle (Me)
        ("肝轉移：首、選 panitumumab", "首選"),
        ("肝轉移：金·標準 panitumumab", "金標準"),
        ("肝轉移：bést panitumumab", "best"),  # NFKC makes it bést; the accent is still dropped
        ("肝轉移：PREFERRED panitumumab", "preferred"),
    ],
)
def test_punctuation_and_combining_marks_do_not_split_recommendation_wording(title: str, phrase: str) -> None:
    assert problems(title, CONCLUSION) == [f"recommendation wording not in the source: {phrase}"]


def test_recommendation_wording_in_the_source_counts_however_either_side_punctuates_it() -> None:
    assert {"最優", "preferred", "最优"} <= set(RECOMMENDATION_PHRASES)
    assert not {"首要", "標準治療", "标准治疗"} & set(RECOMMENDATION_PHRASES)  # removed: see the tests below
    assert problems("肝轉移：推薦 panitumumab", CONCLUSION + "\n作者推·薦 panitumumab") == []
    assert problems("肝轉移：推-薦 panitumumab", CONCLUSION + "\n作者推薦 panitumumab") == []
    assert problems("肝轉移：preferred panitumumab", CONCLUSION + "\npanitumumab was preferred") == []


@pytest.mark.parametrize(
    "title",
    ["lab-estimate：肝轉移風險", "lab.estimate：肝轉移風險", "lab_estimate：肝轉移風險", "Lab/Estimate：肝轉移風險"],
)
def test_punctuation_between_english_words_does_not_join_them(title: str) -> None:
    assert problems(title, "") == []  # "labestimate" would contain "best"


SAMPLE_SOURCE = "241 patients with mCRC"


@pytest.mark.parametrize(
    "title",
    [
        # The Codex P2: removing all whitespace made "mCRC n=241" read "mcrcn=241", past the boundary before n.
        "mCRC n=241：肝轉移治療",
        "mCRC n 為 241：肝轉移治療",
        "mCRC n = 241：肝轉移治療",
        "mCRC n ＝ 241：肝轉移治療",
        "mCRC Ｎ：２４１：肝轉移治療",
        "mCRC n 是 241：肝轉移治療",
        "mCRC n为241：肝转移治疗",
        "mCRC n 為兩百四十一：肝轉移治療",
        "肝轉移 n 為 241 回溯",
    ],
)
def test_an_n_label_after_an_english_word_is_refused(title: str) -> None:
    assert "contains n=" in problems(title, SAMPLE_SOURCE)


@pytest.mark.parametrize(
    "title", ["樣本 241 位 mCRC：肝轉移治療", "样本 241 mCRC：肝转移治疗", "樣本數 241：肝轉移治療"]
)
def test_a_sample_label_with_a_number_is_a_case_count(title: str) -> None:
    assert "contains a case count" in problems(title, SAMPLE_SOURCE)


@pytest.mark.parametrize(
    "title",
    [
        "mCRC regimen 為主：肝轉移治療",  # a word that ends in n is not the label n
        "Conversion 是主要終點：肝轉移",
        "樣本外驗證：肝轉移模型穩定",  # 樣本 without a number
        "RAS 野生型肝轉移：panitumumab 轉化手術率最高",
    ],
)
def test_words_ending_in_n_and_sample_without_a_number_pass(title: str) -> None:
    assert problems(title, paper_text(PAPER)[1]) == []


# --- #447 review item 8: false refusals ---------------------------------------------------------------------------------

# A paper in the journal Cancer whose own text uses "cancer" as a word; entry_text() writes the journal line.
CANCER_PAPER: dict[str, Any] = {**PAPER, "journal": "Cancer", "bottomLine": "大腸癌 cancer screening：糞便潛血篩檢"}


@pytest.mark.parametrize("title", ["Cancer 篩檢：糞便潛血追蹤", "大腸 cancer：糞便潛血篩檢", "CANCER 篩檢與大腸鏡"])
def test_a_one_word_journal_used_as_an_ordinary_word_in_the_source_passes(title: str) -> None:
    _, sources = paper_text(CANCER_PAPER)
    assert "journal: Cancer" in sources
    assert problems(title, sources, "Cancer") == []


@pytest.mark.parametrize(
    ("title", "journal"),
    [
        ("Cancer 期刊：糞便潛血篩檢", "Cancer"),
        ("《Cancer》：糞便潛血篩檢", "Cancer"),
        ("刊於 Cancer：糞便潛血篩檢", "Cancer"),
        ("Cancer. 75(3) 糞便潛血篩檢", "Cancer"),
        ("Gut 期刊：微菌相與大腸癌手術", "Gut"),
        ("Surgery 雜誌：腹腔鏡大腸切除", "Surgery"),
        ("發表於 Lancet：大腸癌篩檢", "Lancet"),
    ],
)
def test_a_one_word_journal_named_as_a_journal_is_refused(title: str, journal: str) -> None:
    # The source uses the word as an ordinary word too, so only the journal marker refuses it.
    _, sources = paper_text({**CANCER_PAPER, "journal": journal, "bottomLine": f"大腸癌 {journal.lower()} 篩檢"})
    assert f"contains the journal {journal}" in problems(title, sources, journal)


def test_a_citation_with_year_and_volume_names_the_journal() -> None:
    _, sources = paper_text({**CANCER_PAPER, "journal": "Gut", "bottomLine": "gut microbiome 微菌相"})
    found = problems("Gut 2026;75:123：微菌相", sources, "Gut")
    assert "contains the journal Gut" in found and "contains a year" in found


def test_a_one_word_journal_the_source_only_has_as_its_journal_is_refused() -> None:
    """When the word appears nowhere but in the journal line, a title with it is naming the journal."""
    _, sources = paper_text({**PAPER, "journal": "Gut"})
    assert problems("Gut 研究：panitumumab 轉化手術率最高", sources, "Gut") == ["contains the journal Gut"]


@pytest.mark.parametrize(
    ("title", "journal", "refused"),
    [
        ("Gutenberg 計畫：肝轉移", "Gut", False),  # a longer word is not the journal
        ("OncolRes 研究：肝轉移", "Oncol Res", True),  # several words, any punctuation or none between them
        ("Oncol-Res 研究：肝轉移", "Oncol Res", True),
        ("ONCOL. RES. 研究：肝轉移", "Oncol Res", True),
        ("Oncol Research 研究：肝轉移", "Oncol Res", False),
        ("Dis Colon Rectum：肝轉移", "Dis Colon Rectum", True),
    ],
)
def test_journal_words_are_matched_whole(title: str, journal: str, refused: bool) -> None:
    assert (f"contains the journal {journal}" in problems(title, "", journal)) is refused


@pytest.mark.parametrize(
    "title",
    [
        "mCRC 三線：regorafenib 對比最佳支持療法",
        "mCRC 三線：regorafenib 對比最佳支持治療",
        "mCRC 三線：regorafenib 對比最佳支持性照護",
        "三線：vs best supportive care",
        "三線：vs Best-Supportive Care",
    ],
)
def test_best_supportive_care_is_not_a_recommendation(title: str) -> None:
    assert problems(title, "regorafenib versus placebo") == []


@pytest.mark.parametrize(
    ("title", "phrase"),
    [
        ("mCRC 三線：regorafenib 為最佳治療", "最佳"),
        ("mCRC 三線：regorafenib 為最佳選擇", "最佳"),
        ("最佳支持療法之外：最佳治療", "最佳"),  # the mask covers the treatment name only
        ("三線：best option regorafenib", "best"),
    ],
)
def test_best_on_its_own_is_still_refused(title: str, phrase: str) -> None:
    # A source with best supportive care does not allow 最佳 or "best" used on their own.
    found = problems(title, "regorafenib versus best supportive care（最佳支持療法）")
    assert found == [f"recommendation wording not in the source: {phrase}"]


@pytest.mark.parametrize(
    "title",
    [
        "納入 3 項試驗的統合分析：肝轉移",
        "納入三項試驗統合分析：肝轉移",
        "納入 12 篇研究：肝轉移切除",
        "納入 3 項隨機對照試驗",
    ],
)
def test_a_count_of_trials_in_the_source_passes(title: str) -> None:
    assert problems(title, "a meta-analysis of 3 trials and 12 studies") == []


@pytest.mark.parametrize(
    ("title", "found"),
    [
        ("納入 241 位病人：肝轉移", "contains a case count"),
        ("納入兩百四十一位：肝轉移", "contains a case count"),
        ("納入 241 例：肝轉移", "contains a case count"),
        ("納入 5 項試驗的統合分析", "numbers not in the source: 5"),  # a trial count still needs its number
    ],
)
def test_a_sample_size_after_na_ru_is_still_refused(title: str, found: str) -> None:
    assert found in problems(title, "241 patients from 3 trials")


# --- the Newsroom hook ------------------------------------------------------------------------------------------------


class FakeConn:
    """Records updates. The hook's select of the event's first revision returns `revision` (None: there is none)."""

    def __init__(self, fail: bool = False, revision: str | None = "rev-1") -> None:
        self.updates: list[tuple[Any, ...]] = []
        self.fail = fail
        self.revision = revision

    def transaction(self) -> "FakeConn":
        return self

    def __enter__(self) -> "FakeConn":
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def execute(self, query: str, params: tuple[Any, ...]) -> Any:
        if self.fail:
            raise RuntimeError("check constraint")
        if query.startswith("select"):
            row = (self.revision,) if self.revision else None
            return type("Cur", (), {"fetchone": lambda _: row})()
        self.updates.append((query, params))
        return type("Cur", (), {"rowcount": 1})()


EVENT_DRAFT = {
    "headline": "PERIQxA 試驗：膿瘍引流後使用抗生素未顯著降低瘻管",
    "what_happened": "多中心隨機雙盲試驗中，瘻管發生率為 12% 與 14%，差異未達統計顯著。",
    "why_it_matters": "肛門膿瘍引流後是否常規給抗生素，一直沒有定論。",
    "clinical_relevance": "目前資料不支持引流後常規給予 amoxicillin/clavulanic acid 預防瘻管。",
    "evidence_limitations": "僅為早期結果。",
    "claims": [{"evidence_quote": "anal fistula developed in 12% of patients"}],
}


def test_the_newsroom_hook_stores_a_passing_title_and_charges_its_cost() -> None:
    from newsroom.pipeline import DISPLAY_TITLE_TOOL, write_display_title

    seen: list[dict[str, Any]] = []

    def caller(prompt: str, schema: dict[str, Any]) -> tuple[dict[str, Any], float]:
        seen.append(schema)
        return {"display_title": "肛門膿瘍引流後：抗生素未減少瘻管"}, 0.002

    conn = FakeConn()
    assert write_display_title(conn, caller, "e1", EVENT_DRAFT, "source text") == (True, 0.002)
    assert seen == [DISPLAY_TITLE_TOOL]
    query, params = conn.updates[0]
    assert params == ["肛門膿瘍引流後：抗生素未減少瘻管", "e1", "rev-1"]
    assert query.endswith("and current_revision_id = %s")


@pytest.mark.parametrize(
    "reply",
    [{"display_title": "瘻管發生率 21% 與 14%"}, {"display_title": "最佳抗生素：膿瘍引流後"}, {}, {"headline": "x"}],
)
def test_the_newsroom_hook_stores_nothing_when_the_check_fails(reply: dict[str, Any]) -> None:
    from newsroom.pipeline import write_display_title

    conn = FakeConn()  # refused, retried once, refused again: two calls charged
    assert write_display_title(conn, lambda p, s: (reply, 0.001), "e1", EVENT_DRAFT, "source") == (False, 0.002)
    assert conn.updates == []


def test_the_newsroom_hook_never_raises() -> None:
    from newsroom.pipeline import write_display_title

    def down(prompt: str, schema: dict[str, Any]) -> tuple[dict[str, Any], float]:
        raise ConnectionError("api down")

    assert write_display_title(FakeConn(), down, "e1", EVENT_DRAFT, "") == (False, 0.0)
    ok = {"display_title": "肛門膿瘍引流後：抗生素未減少瘻管"}
    assert write_display_title(FakeConn(fail=True), lambda p, s: (ok, 0.0), "e1", EVENT_DRAFT, "") == (False, 0.0)


def test_an_event_title_is_stored_only_against_the_revision_it_was_written_from() -> None:
    from newsroom.pipeline import write_display_title

    with pytest.raises(ValueError, match="revision"):
        display_title.store(FakeConn(), "event", "e1", "肛門膿瘍引流後：抗生素未減少瘻管")
    # A paper or story has no revision, so its write is unchanged.
    conn = FakeConn()
    assert display_title.store(conn, "paper", "p1", "肝轉移：轉化手術")
    assert "current_revision_id" not in conn.updates[0][0]
    # No first revision to pin the title to: nothing is written.
    ok = {"display_title": "肛門膿瘍引流後：抗生素未減少瘻管"}
    conn = FakeConn(revision=None)
    assert write_display_title(conn, lambda p, s: (ok, 0.001), "e1", EVENT_DRAFT, "") == (False, 0.001)
    assert conn.updates == []


def test_a_failed_store_is_logged_by_its_type_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """#447 review item 7: a write that fails is told apart from a refusal, without the title or the error text."""
    import newsroom.pipeline as pipeline

    secret = "password=hunter2 肛門膿瘍引流後"

    def broken(*args: Any) -> bool:
        raise RuntimeError(secret)

    monkeypatch.setattr(pipeline, "store_display_title", broken)
    ok = {"display_title": "肛門膿瘍引流後：抗生素未減少瘻管"}
    assert pipeline.write_display_title(FakeConn(), lambda p, s: (ok, 0.001), "e1", EVENT_DRAFT, "") == (False, 0.001)
    out, err = capsys.readouterr()
    assert out == "display title not stored: RuntimeError\n" and err == ""
    assert "hunter2" not in out and ok["display_title"] not in out


def test_an_event_with_no_first_revision_is_not_written_and_not_logged_as_a_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """#447 review item 7: the revision lookup finds nothing, so store() is never called. Without the
    `revision is not None` guard, revision[0] raises and the store-failure line is printed."""
    import newsroom.pipeline as pipeline

    calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(pipeline, "store_display_title", lambda *args: calls.append(args) or True)
    ok = {"display_title": "肛門膿瘍引流後：抗生素未減少瘻管"}
    conn = FakeConn(revision=None)
    assert pipeline.write_display_title(conn, lambda p, s: (ok, 0.001), "e1", EVENT_DRAFT, "") == (False, 0.001)
    assert calls == [] and conn.updates == []
    assert capsys.readouterr().out == ""


# --- one retry told the rules, and a count of items left without a short title -----------------------------------------

# Refused for n=, the journal and 43.2, which the source does not have. The item text has none of the three either.
REFUSED = "Oncol Res n=76：轉化率 43.2%"


def scripted(*replies: str, calls: list[str]) -> display_title.Caller:
    """A model that answers `replies` in order and records every prompt."""
    queue = list(replies)

    def call(prompt: str) -> str:
        calls.append(prompt)
        return queue.pop(0)

    return call


def test_a_valid_first_title_is_stored_after_one_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(display_title, "_rows", lambda conn, kind, only: [{**PAPER, "id": "p1"}])
    conn, calls = FakeConn(), []
    report = display_title.fill(conn, "paper", scripted(GOOD, calls=calls))
    assert report == {"written": ["p1"], "skipped": {}, "no_valid_short_title": 0}
    assert [params for _, params in conn.updates] == [[GOOD, "p1"]]
    assert len(calls) == 1 and "上一個標題沒有通過檢查" not in calls[0]


def test_a_refused_title_is_retried_once_told_the_rules_but_not_the_title() -> None:
    item, sources = paper_text(PAPER)
    calls: list[str] = []
    assert generate(scripted(REFUSED, GOOD, calls=calls), item, sources, "Oncol Res") == (GOOD, [])
    first, retry = calls
    assert retry.startswith(first)  # the same item and rules, then why the first one failed
    for rule in ("- contains n=", "- contains the journal\n", "- numbers not in the source"):
        assert rule in retry
    # Rule names only: nothing the refused title said, not even the number or the journal it was refused for.
    for leaked in (REFUSED, "43.2", "Oncol Res"):
        assert leaked not in retry


def test_both_paths_store_the_retried_title(monkeypatch: pytest.MonkeyPatch) -> None:
    from newsroom.pipeline import write_display_title

    # The backfill (fill, and fill_new through it).
    monkeypatch.setattr(display_title, "_rows", lambda conn, kind, only: [{**PAPER, "id": "p1"}])
    conn, calls = FakeConn(), []
    report = display_title.fill(conn, "paper", scripted(REFUSED, GOOD, calls=calls))
    assert report == {"written": ["p1"], "skipped": {}, "no_valid_short_title": 0}
    assert [params for _, params in conn.updates] == [[GOOD, "p1"]] and len(calls) == 2

    # The Newsroom hook: both calls are charged.
    ok = "肛門膿瘍引流後：抗生素未減少瘻管"
    replies, prompts = [{"display_title": "最佳抗生素：膿瘍引流後"}, {"display_title": ok}], []

    def caller(prompt: str, schema: dict[str, Any]) -> tuple[dict[str, Any], float]:
        prompts.append(prompt)
        return replies.pop(0), 0.001

    conn = FakeConn()
    assert write_display_title(conn, caller, "e1", EVENT_DRAFT, "source") == (True, 0.002)
    assert [params for _, params in conn.updates] == [[ok, "e1", "rev-1"]]
    assert "- recommendation wording not in the source" in prompts[1] and "最佳抗生素" not in prompts[1]


def test_a_title_refused_twice_is_not_tried_a_third_time(monkeypatch: pytest.MonkeyPatch) -> None:
    item, sources = paper_text(PAPER)
    calls: list[str] = []
    title, found = generate(scripted(REFUSED, RAW_TITLE, GOOD, calls=calls), item, sources, "Oncol Res")
    assert title is None and len(calls) == 2  # a third call would have returned GOOD
    assert found[0] == f"{len(RAW_TITLE)} characters, more than 30"  # why the retry, the last candidate, failed

    monkeypatch.setattr(display_title, "_rows", lambda conn, kind, only: [{**PAPER, "id": "p1"}])
    conn, calls = FakeConn(), []
    report = display_title.fill(conn, "paper", scripted(REFUSED, REFUSED, GOOD, calls=calls))
    assert report["written"] == [] and report["no_valid_short_title"] == 1 and "p1" in report["skipped"]
    assert conn.updates == [] and len(calls) == 2


def test_a_failed_call_is_not_retried() -> None:
    calls: list[str] = []

    def down(prompt: str) -> str:
        calls.append(prompt)
        raise TimeoutError("api down")

    assert generate(down, "item", "sources") == (None, ["generation failed: TimeoutError"])
    assert len(calls) == 1
    # A retry whose call fails ends there too.
    calls = []

    def then_down(prompt: str) -> str:
        calls.append(prompt)
        if len(calls) == 2:
            raise TimeoutError("api down")
        return REFUSED

    assert generate(then_down, "item", "sources") == (None, ["generation failed: TimeoutError"])
    assert len(calls) == 2


def _draft_one_event(
    monkeypatch: pytest.MonkeyPatch, route: str, titles: list[dict[str, Any]], conn: "FakeConn"
) -> tuple[dict[str, Any], list[str], list[str]]:
    """draft_and_gate on one candidate that passes the gate, every database step stubbed except the title write."""
    import newsroom.pipeline as pipeline
    from newsroom.editorial import BatchRunReport, BudgetGuard, DraftResult
    from newsroom.publisher import NewsroomFlags

    from test_newsroom_pipeline import TODAY, TRIAL_URL, _draft, _fetcher

    cand = {"dedup_key": "k1", "canonical_url": TRIAL_URL, "title": "PERIQxA", "event_type": "trial"}

    def batch(candidates: list[dict[str, Any]], **kwargs: Any) -> BatchRunReport:
        kwargs["fetcher"](TRIAL_URL)
        result = DraftResult(ok=True, candidate_key="k1", status="drafted", draft=_draft(), estimated_cost_usd=0.01)
        return BatchRunReport(status="ok", selected_count=1, drafts=[result])

    gate = SimpleNamespace(passed=True, route=route, risk_tier="low", violations=[])
    published: list[str] = []
    monkeypatch.setattr(pipeline, "budget_for_today", lambda conn, today: BudgetGuard())
    monkeypatch.setattr(pipeline, "load_new_candidates", lambda conn, limit, today: [dict(cand)])
    monkeypatch.setattr(pipeline, "run_editorial_batch", batch)
    monkeypatch.setattr(pipeline, "evaluate_event_gate", lambda draft, ctx, auto_publish_enabled: gate)
    monkeypatch.setattr(pipeline, "check_before_publish", lambda conn, cand, category, today, draft: None)
    monkeypatch.setattr(pipeline, "store_event", lambda *args, **kwargs: "e1")
    monkeypatch.setattr(pipeline, "apply_review_action", lambda conn, **kwargs: published.append(kwargs["event_id"]))
    prompts: list[str] = []

    def title_caller(prompt: str, schema: dict[str, Any]) -> tuple[dict[str, Any], float]:
        prompts.append(prompt)
        return titles.pop(0), 0.001

    registry: Any = None
    out = pipeline.draft_and_gate(
        conn,
        today=TODAY,
        fetcher=_fetcher,
        model_caller=lambda prompt, schema: ({}, 0.0),
        model_name="test-model",
        flags=NewsroomFlags(collect_enabled=True, draft_enabled=True, auto_publish_enabled=True),
        registry=registry,
        title_caller=title_caller,
    )
    return out, prompts, published


@pytest.mark.parametrize(("route", "kept_as"), [("allow_auto_candidate", "published"), ("draft", "stored_draft")])
def test_an_event_refused_twice_goes_on_without_a_title_and_is_counted_once(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], route: str, kept_as: str
) -> None:
    import newsroom.pipeline as pipeline

    bad = {"display_title": "瘻管發生率 21% 與 14%"}  # 21 is not in the source
    good = {"display_title": "肛門膿瘍引流後：抗生素未減少瘻管"}
    conn = FakeConn()
    out, prompts, published = _draft_one_event(monkeypatch, route, [bad, dict(bad), good], conn)

    assert out["counts"] == {kept_as: 1, "no_valid_short_title": 1}  # once per event, not once per call
    assert out["events"] == [
        {"id": "e1", "risk_tier": "low", "published": kept_as == "published", "display_title": False}
    ]
    assert published == (["e1"] if kept_as == "published" else [])
    assert conn.updates == [] and len(prompts) == 2  # nothing stored, and no third call
    assert out["estimated_cost_usd"] == pytest.approx(0.012)  # the draft and both title calls
    summary = pipeline.run_summary({"draft": out}, "ok")["draft"]
    assert summary["no_valid_short_title"] == 1 and summary[kept_as] == 1
    assert capsys.readouterr().out == ""  # nothing logged here, least of all a title


def test_an_event_with_a_title_is_not_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    import newsroom.pipeline as pipeline

    good = {"display_title": "肛門膿瘍引流後：抗生素未減少瘻管"}
    conn = FakeConn()
    out, prompts, _ = _draft_one_event(monkeypatch, "allow_auto_candidate", [good], conn)
    assert out["counts"] == {"published": 1} and out["events"][0]["display_title"] is True
    assert [params for _, params in conn.updates] == [[good["display_title"], "e1", "rev-1"]] and len(prompts) == 1
    assert pipeline.run_summary({"draft": out}, "ok")["draft"]["no_valid_short_title"] == 0


def test_the_backfill_command_ends_with_the_count_alone(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import contextlib
    import json

    import anthropic
    import psycopg

    rows = {"paper": [{**PAPER, "id": "p1"}, {**PAPER, "id": "p2"}], "news": [], "event": []}
    replies = [REFUSED, REFUSED, GOOD]  # p1 is refused twice, p2 passes at once
    monkeypatch.setattr(display_title, "ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kwargs: object())
    monkeypatch.setattr(display_title, "claude", lambda client: lambda prompt: replies.pop(0))
    monkeypatch.setattr(display_title, "_rows", lambda conn, kind, only: rows[kind])
    monkeypatch.setattr(psycopg, "connect", lambda *args, **kwargs: contextlib.nullcontext(FakeConn()))

    assert display_title.main(["--database-url", "postgresql://unused"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert json.loads(lines[-1]) == {"job": "display-title", "no_valid_short_title": 1}
    assert json.loads(lines[0])["paper"]["no_valid_short_title"] == 1


def test_the_importer_clears_titles_on_exactly_the_columns_they_are_written_from() -> None:
    """#439 item 4: import_content.DISPLAY_TITLE_SOURCES must list what paper_text() and news_text() read."""
    from import_content import COLUMNS, DISPLAY_TITLE_SOURCES, PAPER_COLUMNS_IN_NEWS_TITLES

    from display_title import news_text

    def other(value: Any) -> Any:
        if isinstance(value, dict):
            return {**value, "takeaway": "另一個"}
        if isinstance(value, list):
            return [{"text": "另一段"}] if value and isinstance(value[0], dict) else ["另一個"]
        return value + 1 if isinstance(value, int) else f"{value}！"

    camel = {"study_type": "studyType", "bottom_line": "bottomLine"}
    paper = {camel.get(c, c): f"{c} 值" for c in COLUMNS["papers"]} | {
        "year": 2026,
        "summary": {"title": "t", "takeaway": "k", "meaning": "m"},
    }
    for column in COLUMNS["papers"]:
        if column == "doi":  # the abstract is fetched by it, not read from the row
            assert column in DISPLAY_TITLE_SOURCES["papers"]
            continue
        key = camel.get(column, column)
        changed = paper_text({**paper, key: other(paper[key])}) != paper_text(paper)
        assert changed == (column in DISPLAY_TITLE_SOURCES["papers"]), column

    story = {c: f"{c} 值" for c in COLUMNS["news"]} | {"key": ["k"], "body": [{"text": "b"}], "headline": ["h"]}
    story["bottomLine"] = "結論"
    for column in COLUMNS["news"]:
        if column == "paper_id":  # the paper's bottom line and journal come with it
            assert column in DISPLAY_TITLE_SOURCES["news"]
            continue
        changed = news_text({**story, column: other(story[column])}) != news_text(story)
        assert changed == (column in DISPLAY_TITLE_SOURCES["news"]), column
    assert news_text({**story, "bottomLine": "另一個"}) != news_text(story)
    assert set(PAPER_COLUMNS_IN_NEWS_TITLES) == {"bottom_line", "journal"}  # journal: the check's journal rule


def test_paper_watch_hooks_do_nothing_without_a_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(display_title.DATABASE_ENV, raising=False)
    display_title.fill_new("paper", ["chiang-liver-limited"])  # returns without calling anything


def test_a_failed_paper_watch_hook_prints_the_type_only(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Probe item 8: the message may quote a connection string or the item's text."""
    import psycopg

    secret = "postgresql://user:hunter2@db 肝轉移"

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError(secret)

    monkeypatch.setenv(display_title.DATABASE_ENV, "postgresql://unused")
    monkeypatch.setattr(display_title, "ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(psycopg, "connect", broken)
    display_title.fill_new("paper", ["p1"])
    out = capsys.readouterr().out
    assert out == "  [Display title] paper not written: RuntimeError\n"
    assert "hunter2" not in out and "肝轉移" not in out


# --- PR #450 follow-up: numeral characters, recommendation words, length -------------------------------------------------


@pytest.mark.parametrize(
    ("title", "absent"),
    [
        ("北京研究：肝轉移轉化手術", "京"),  # 京 has a numeric value (10^16) but stands alone before no unit
        ("陸續發表：肝轉移追蹤", "陸"),
        ("參與試驗：肝轉移轉化手術", "參"),
        ("壹：肝轉移轉化手術", "壹"),
        ("一種新術式：肝轉移切除", "一種"),
        ("二級預防：大腸癌篩檢", "二級預防"),
        ("首要終點：肝轉移轉化手術率", "首要"),
        ("regorafenib 對比標準治療：mCRC 三線", "標準治療"),
        ("標準治療：肝轉移轉化手術", "標準治療"),
    ],
)
def test_lone_numerals_and_removed_phrases_pass_with_a_source_without_them(title: str, absent: str) -> None:
    assert absent not in CONCLUSION
    assert problems(title, CONCLUSION) == []


def test_one_kind_and_levels_of_prevention_are_words_but_three_kinds_is_a_number() -> None:
    for title in ("一種新術式：肝轉移", "二級預防：大腸癌篩檢", "一級預防：大腸癌", "三級预防：大肠癌"):
        assert problems(title, CONCLUSION) == [], title
    assert problems("七種藥物：肝轉移", CONCLUSION) == ["numbers not in the source: 7"]
    assert problems("三種藥物：肝轉移", "two drugs") == ["numbers not in the source: 3"]
    assert problems("二級併發症：肝轉移", "") == ["numbers not in the source: 2"]  # 二級 without 預防 is a count


@pytest.mark.parametrize(
    ("title", "message"),
    [
        ("肝轉移：三·成可轉化", "numbers not in the source: 30"),
        ("肝轉移：三️成可轉化", "numbers not in the source: 30"),  # VS16 (Mn)
        ("肝轉移：三́成可轉化", "numbers not in the source: 30"),  # a combining accent
        ("肝轉移：高兩 倍", "numbers not in the source: 2"),
        ("肝轉移：高兩 倍", "numbers not in the source: 2"),  # NBSP
        ("肝轉移：高兩　倍", "numbers not in the source: 2"),  # full-width space
        ("肝轉移：高兩​倍", "numbers not in the source: 2"),  # ZWSP is refused as hidden, and read through
        ("十 例肝轉移：轉化手術", "numbers not in the source: 10"),
        ("十\n例肝轉移：轉化手術", "numbers not in the source: 10"),
        ("參 位肝轉移：轉化手術", "numeral characters not in the source: 參"),
        ("參・位肝轉移：轉化手術", "numeral characters not in the source: 參"),
        ("參️位肝轉移：轉化手術", "numeral characters not in the source: 參"),
        ("壹 拾 參位：肝轉移", "numeral characters not in the source: 參 壹 拾"),
    ],
)
def test_what_stands_between_a_numeral_and_its_unit_is_read_through(title: str, message: str) -> None:
    assert message in problems(title, CONCLUSION)


@pytest.mark.parametrize(
    "title",
    [
        "廿分鐘內：肝轉移切除",
        "卅天內再手術：肝轉移",
        "陸月追蹤：肝轉移",
        "參週後：肝轉移",
        "卌歲以下：肝轉移",
        "參個中心：肝轉移",
        "參％可轉化：肝轉移",
        "參%可轉化：肝轉移",
    ],
)
def test_a_lone_numeral_character_before_a_unit_is_refused(title: str) -> None:
    found = problems(title, CONCLUSION)
    assert len(found) == 1 and found[0].startswith("numeral characters not in the source: ")


@pytest.mark.parametrize("title", ["十分重要：肝轉移追蹤", "一個中心：肝轉移切除", "三分鐘看懂：肝轉移"])
def test_numerals_the_conversion_reads_are_not_refused_by_the_wider_unit_list(title: str) -> None:
    # 十分 is "very", 一個 "a": the wider unit list applies only to the numeral characters _arabic() does not read.
    assert not any(f.startswith("numeral characters") for f in problems(title, CONCLUSION))


@pytest.mark.parametrize(
    ("title", "sources", "found"),
    [
        ("壹拾：肝轉移", CONCLUSION, ["numeral characters not in the source: 壹 拾"]),  # a run, no unit needed
        ("壹拾：肝轉移", "壹拾參", ["numeral characters not in the source: 壹 拾"]),  # a longer run is another number
        ("壹拾：肝轉移", "共壹拾", []),
        ("參位：肝轉移", "參與", ["numeral characters not in the source: 參"]),  # 參 as a word allows no count
        ("參位：肝轉移", "共 參 位", []),
        ("二十億元：肝轉移手術成本", "20 dollars", ["numbers not in the source: 2000000000"]),
        ("二十億元：肝轉移手術成本", "二十億元", []),
    ],
)
def test_numeral_runs_and_counts_compare_with_the_same_expression_in_the_source(
    title: str, sources: str, found: list[str]
) -> None:
    assert problems(title, sources) == found


@pytest.mark.parametrize(
    "title", ["Ⅻ位肝轉移：轉化手術", "Ⅻ 位肝轉移：轉化手術", "ⅻ位肝轉移：轉化手術", "Ⅲ例：肝轉移切除"]
)
def test_a_roman_numeral_before_a_unit_is_refused(title: str) -> None:
    """Probe item 7: NFKC made Ⅻ the letters XII, so "Ⅻ 位" passed. Roman numerals are now numeral characters."""
    found = problems(title, CONCLUSION)
    assert len(found) == 1 and found[0].startswith("numeral characters not in the source: ")


def test_a_roman_numeral_as_a_stage_or_in_the_source_passes() -> None:
    assert problems("Ⅳ期大腸癌：肝轉移切除", CONCLUSION) == []  # 期 is not a unit
    assert problems("Ⅻ位肝轉移：轉化手術", "共 Ⅻ 位") == []


@pytest.mark.parametrize(
    ("title", "phrase"),
    [
        ("肝轉移：最好的一線標靶", "最好"),
        ("肝轉移：最-好的一線標靶", "最好"),
        ("肝轉移：最·好的一線標靶", "最好"),
        ("肝轉移：最️好的一線標靶", "最好"),
        ("肝轉移：最_好的一線標靶", "最好"),
        ("肝轉移：最 好的一線標靶", "最好"),
        ("肝轉移：最́好的一線標靶", "最好"),
        ("肝轉移：最理想的一線標靶", "最理想"),
        ("肝轉移：宜使用 panitumumab", "宜使用"),
        ("肝轉移：應該使用 panitumumab", "應該使用"),
        ("肝轉移：建議—採用 panitumumab", "建議採用"),
        ("肝轉移：金-標準 panitumumab", "金標準"),
        ("肝轉移：金标准 panitumumab", "金标准"),
        ("肝轉移：optimal 一線標靶", "optimal"),
        ("肝轉移：OPTIMAL 一線標靶", "optimal"),
        ("肝轉移：ｏｐｔｉｍａｌ 一線標靶", "optimal"),  # full-width, NFKC
        ("肝轉移：opti-mal 一線標靶", "optimal"),
        ("肝轉移：optímal 一線標靶", "optimal"),
        ("肝轉移：為optimal一線標靶", "optimal"),  # Chinese on both sides is a word boundary
        ("肝轉移：superior 轉化率", "superior"),
        ("肝轉移：Superior 轉化率", "superior"),
    ],
)
def test_more_recommendation_words_are_refused_however_they_are_split(title: str, phrase: str) -> None:
    assert problems(title, CONCLUSION) == [f"recommendation wording not in the source: {phrase}"]


@pytest.mark.parametrize(
    "title", ["suboptimal 劑量：肝轉移", "bestow：肝轉移轉化手術", "bestseller：肝轉移", "lab-estimate：肝轉移"]
)
def test_english_recommendation_words_match_whole_words_only(title: str) -> None:
    assert problems(title, CONCLUSION) == []


def test_suboptimal_passes_and_optimally_is_refused() -> None:
    assert problems("suboptimal 劑量：肝轉移", CONCLUSION) == []
    assert problems("optimally 給藥：肝轉移", CONCLUSION) == ["recommendation wording not in the source: optimally"]
    assert problems("superiorly 給藥：肝轉移", CONCLUSION) == ["recommendation wording not in the source: superiorly"]
    assert problems("optimally 給藥：肝轉移", "dosed optimally") == []


def test_the_best_supportive_care_mask_still_holds_with_the_new_words() -> None:
    assert problems("regorafenib 對比最佳支持療法", "regorafenib versus placebo") == []
    found = problems("最佳支持療法之外：最好治療", "regorafenib versus best supportive care")
    assert found == ["recommendation wording not in the source: 最好"]


@pytest.mark.parametrize("char", ["឴", "឵", "͏"])
def test_invisible_combining_marks_are_hidden_characters(char: str) -> None:
    assert problems(f"肝轉移{char}轉化手術", "") == [f"control or format characters: U+{ord(char):04X}"]


def test_an_overlong_title_is_refused_before_any_other_rule_reads_it(monkeypatch: pytest.MonkeyPatch) -> None:
    def unreachable(text: str) -> str:
        raise AssertionError("an overlong title reached the patterns")

    monkeypatch.setattr(display_title, "_arabic", unreachable)
    huge = "肝" * 100_000
    assert problems(huge, CONCLUSION) == ["100000 characters, more than 30", "display width 100000, more than 22"]
    english = "a" * 31 + "肝"  # display width 16.5: only the code points are too many
    assert problems(english, CONCLUSION) == ["32 characters, more than 30"]


def test_a_share_is_at_most_twenty_numerals_on_either_side() -> None:
    assert display_title._FRACTION.fullmatch("1" * 20 + "分之" + "一" * 20)
    assert not display_title._FRACTION.fullmatch("1" * 21 + "分之1")
    assert not display_title._FRACTION.fullmatch("1分之" + "一" * 21)


# --- display width 22 and 30 code points; one rewrite, then the original title, never a cut -----------------------------

MIXED_22 = "術後 PPOI：alvimopan 未縮短住院天數/再入院率"  # 30 code points, display width 22
TOO_WIDE = "PPOI 預防：alvimopan 縮短住院天數未達顯著差異之外"  # 32 code points, display width 24.5
SHORT = "PPOI：術後腸麻痺預防"
ENGLISH = "Alvimopan shortens postoperative ileus"  # display width 19, but 38 code points


def test_display_width_counts_wide_characters_and_emoji_as_one_and_others_as_half() -> None:
    width = display_title.width
    assert width("肝" * 22) == 22
    assert width(MIXED_22) == 22 and len(MIXED_22) == 30
    assert width(SHORT) == 10  # PPOI 2, the full-width colon 1 as written, seven CJK 7
    assert width("肝轉移🎯轉化手術") == 8  # the emoji is East Asian wide
    assert width("肝️") == 1 and width("é") == 0.5  # combining marks are 0
    assert width("ｏｐｔ") == 3  # full-width letters are 1 each as written, though NFKC makes them ASCII
    assert width("肝​\n轉") == 2  # hidden characters are not counted (and are refused anyway)
    assert width(ENGLISH) == 19 and len(ENGLISH) == 38


def test_display_width_counts_each_character_as_written() -> None:
    """PR #450 review: full-width punctuation is 1 as written, not 0.5 after NFKC."""
    width = display_title.width
    assert width("，") == 1 and width("：") == 1 and width("（") == 1 and width("）") == 1
    assert width("❤️") == 1 and width("❤") == 0.5  # U+2764 U+FE0F, an emoji presentation sequence, is 1 in all
    assert width("肝❤️轉") == 3
    assert width("™") == 1 and width("㈱") == 2  # the NFKC expansion when it is wider: TM, (株)
    # Keycap sequences ([0-9#*] + optional U+FE0F + U+20E3) and Regional Indicator flag pairs count as one glyph (1).
    assert width("1\ufe0f\u20e3") == 1 and width("1\u20e3") == 1
    assert width("#\ufe0f\u20e3") == 1 and width("*\ufe0f\u20e3") == 1
    assert width("肝1\ufe0f\u20e3轉") == 3
    assert width("🇯🇵") == 1 and width("🇯🇵🇹🇼") == 2 and width("肝🇯🇵轉") == 3
    assert width("🇯🇵\ufe0f") == 1
    assert width("🇯") == 0.5 and width("🇯🇵🇯") == 1.5


def test_a_title_narrow_only_after_nfkc_is_refused() -> None:
    title = "肝轉移切除後輔助化療，無病存活較長，總存活相近"  # 21 CJK characters and two full-width commas
    as_nfkc = sum(display_title._east_asian(c) for c in unicodedata.normalize("NFKC", title))
    assert len(title) == 23 and as_nfkc == 22 and display_title.width(title) == 23
    assert problems(title, "") == ["display width 23, more than 22"]


def test_a_title_of_display_width_22_passes() -> None:
    assert problems(MIXED_22, "") == []
    assert problems("肝" * 22, "") == []
    assert problems("肝轉移🎯轉化手術", "") == []
    assert problems(MIXED_22 + "。", "") == ["31 characters, more than 30", "display width 23, more than 22"]


def test_a_too_wide_title_is_rewritten_once_and_the_rewrite_is_kept() -> None:
    calls: list[str] = []
    assert generate(scripted(TOO_WIDE, SHORT, calls=calls), "item", "", original=MIXED_22) == (SHORT, [])
    assert len(calls) == 2
    assert "- 32 characters, more than 30" in calls[1] and "- display width more than 22\n" in calls[1]
    assert TOO_WIDE not in calls[1] and "display width 24" not in calls[1]  # a fixed rule name, not the measure


def test_a_rewrite_still_too_long_falls_back_to_the_original_title() -> None:
    calls: list[str] = []
    assert generate(scripted(TOO_WIDE, TOO_WIDE, SHORT, calls=calls), "item", "", original=SHORT) == (SHORT, [])
    assert len(calls) == 2  # no third call
    # An original that is too long as well: nothing, never a cut title.
    title, found = generate(scripted(TOO_WIDE, TOO_WIDE, calls=[]), "item", "", original=TOO_WIDE)
    assert title is None and found == ["32 characters, more than 30", "display width 24.5, more than 22"]
    # The original must pass the other rules too.
    assert generate(scripted(TOO_WIDE, TOO_WIDE, calls=[]), "item", "", original="2026 年 PPOI：術後腸麻痺")[0] is None
    # A rewrite refused for another rule is not replaced by the original.
    assert generate(scripted(TOO_WIDE, "最佳 PPOI 預防", calls=[]), "item", "", original=SHORT) == (
        None,
        ["recommendation wording not in the source: 最佳"],
    )


def test_an_english_title_narrow_enough_but_over_30_code_points_is_never_stored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(display_title, "_rows", lambda conn, kind, only: [{**PAPER, "id": "p1"}])
    conn, calls = FakeConn(), []
    report = display_title.fill(conn, "paper", scripted(ENGLISH, ENGLISH, calls=calls))
    # Rewritten once, still too long; the original title (regimen and journal) is too long too: null.
    assert report == {"written": [], "skipped": {"p1": "38 characters, more than 30"}, "no_valid_short_title": 1}
    assert conn.updates == [] and len(calls) == 2

    # With a summary, the page's original title is its summary title, which fits and passes: it is stored.
    summary = {"title": "肝轉移：panitumumab 轉化手術", "takeaway": "轉化手術率較高", "meaning": ""}
    monkeypatch.setattr(display_title, "_rows", lambda conn, kind, only: [{**PAPER, "id": "p1", "summary": summary}])
    conn = FakeConn()
    report = display_title.fill(conn, "paper", scripted(ENGLISH, ENGLISH, calls=[]))
    assert report == {"written": ["p1"], "skipped": {}, "no_valid_short_title": 0}
    assert [params for _, params in conn.updates] == [[summary["title"], "p1"]]


def test_original_titles_are_the_ones_the_page_shows() -> None:
    assert display_title.original_title("paper", PAPER) == f"{PAPER['regimen']}（Oncol Res 2026）"
    with_summary = {**PAPER, "summary": {"title": "標題", "takeaway": "重點"}}
    assert display_title.original_title("paper", with_summary) == "標題"
    no_takeaway = {**PAPER, "summary": {"title": "標題"}}
    assert display_title.original_title("paper", no_takeaway) == f"{PAPER['regimen']}（Oncol Res 2026）"
    assert display_title.original_title("news", {"headline": ["肝轉移", "轉化手術"]}) == "肝轉移轉化手術"
    assert display_title.original_title("event", {"headline": "PERIQxA 試驗"}) == "PERIQxA 試驗"


def test_the_newsroom_hook_falls_back_to_the_event_headline() -> None:
    from newsroom.pipeline import write_display_title

    long_reply = {"display_title": "肛門膿瘍引流後：抗生素未減少瘻管且住院天數與再入院率均無差異"}
    draft = {**EVENT_DRAFT, "headline": "PERIQxA：抗生素未減少瘻管"}
    conn = FakeConn()
    assert write_display_title(conn, lambda p, s: (long_reply, 0.001), "e1", draft, "") == (True, 0.002)
    assert [params for _, params in conn.updates] == [["PERIQxA：抗生素未減少瘻管", "e1", "rev-1"]]
    # EVENT_DRAFT's own headline is display width 24: nothing is stored.
    conn = FakeConn()
    assert write_display_title(conn, lambda p, s: (long_reply, 0.001), "e1", EVENT_DRAFT, "") == (False, 0.002)
    assert conn.updates == []


# --- storage (Supabase local) -----------------------------------------------------------------------------------------


def _connect():
    if not DB_URL:
        pytest.fail("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    import psycopg

    return psycopg.connect(DB_URL)


def _insert_paper(conn: Any, pid: str) -> None:
    topic = conn.execute("select key from app.topics order by key limit 1").fetchone()
    assert topic is not None
    conn.execute(
        "insert into app.papers (id, slug, topic_key, year, journal, study_type, regimen, endpoint, result,"
        " bottom_line, source, reviewed_at, detail_html)"
        " values (%s, %s, %s, 2026, 'Oncol Res', 'Retrospective', %s, 'ORR', 'ORR 69.7%%', %s, 'abstract', %s, '')",
        (pid, pid, topic[0], PAPER["regimen"], CONCLUSION, date(2026, 12, 8)),
    )


@needs_db
def test_fill_stores_a_checked_title_and_leaves_null_when_refused() -> None:
    ids = ["display-title-good", "display-title-raw"]
    with _connect() as conn, conn.transaction(force_rollback=True):
        for pid in ids:
            _insert_paper(conn, pid)

        assert display_title.fill(conn, "paper", stub(GOOD), only=ids[:1]) == {
            "written": ids[:1],
            "skipped": {},
            "no_valid_short_title": 0,
        }
        # Within the length and width limits, so the refusal is the n= rule's and the original title is not tried.
        with_n = "panitumumab n=76 轉化手術率最高"
        assert display_title.too_long(with_n) == []
        refused = display_title.fill(conn, "paper", stub(with_n), only=ids[1:])
        assert refused == {"written": [], "skipped": {"display-title-raw": "contains n="}, "no_valid_short_title": 1}
        stored = conn.execute("select id, display_title from app.papers where id = any(%s) order by id", (ids,))
        assert stored.fetchall() == [("display-title-good", GOOD), ("display-title-raw", None)]

        # A stored title is never overwritten, and a filled row is not asked again.
        assert display_title.store(conn, "paper", "display-title-good", "另一個標題") is False
        assert display_title.fill(conn, "paper", stub(GOOD), only=ids[:1]) == {
            "written": [],
            "skipped": {},
            "no_valid_short_title": 0,
        }
        # The public view exposes it as its last column.
        cols = conn.execute(
            "select column_name from information_schema.columns where table_schema = 'app'"
            " and table_name = 'public_papers' order by ordinal_position"
        ).fetchall()
        assert cols[-1] == ("display_title",)


@needs_db
def test_the_database_refuses_a_title_over_30_characters() -> None:
    import psycopg

    with _connect() as conn, conn.transaction(force_rollback=True):
        _insert_paper(conn, "display-title-long")
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute("update app.papers set display_title = %s where id = 'display-title-long'", ("肝" * 31,))
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute("update app.papers set display_title = '' where id = 'display-title-long'")
        for table in ("news", "news_events"):
            check = conn.execute(
                "select pg_get_constraintdef(c.oid) from pg_constraint c join pg_class t on t.oid = c.conrelid"
                " join pg_namespace n on n.oid = t.relnamespace"
                " where n.nspname = 'app' and t.relname = %s and pg_get_constraintdef(c.oid) like '%%display_title%%'",
                (table,),
            ).fetchone()
            assert check is not None and "30" in check[0]


@needs_db
def test_the_newsroom_run_titles_an_event_before_publishing_and_a_revision_clears_it() -> None:
    from newsroom.pipeline import run
    from newsroom.publisher import NewsroomFlags, apply_review_action

    from test_newsroom_pipeline import ITEMS, NOW, TODAY, _body, _caller, _draft, _fetcher

    factory, draft_calls = _caller(_draft())
    title_calls: list[str] = []

    def title_factory():
        def call(prompt: str, schema: dict[str, Any]) -> tuple[dict[str, Any], float]:
            title_calls.append(prompt)
            return {"display_title": "肛門膿瘍引流後：抗生素未減少瘻管"}, 0.002

        return call

    with _connect() as conn, conn.transaction(force_rollback=True):
        out = run(
            conn,
            flags=NewsroomFlags(collect_enabled=True, draft_enabled=True, auto_publish_enabled=True),
            today=TODAY,
            poll=lambda: [{"number": 7, "body": _body(ITEMS[:1]), "author_association": "OWNER"}],
            repo="o/inbox",
            fetcher=_fetcher,
            model_caller=factory,
            title_caller=title_factory,
            now=NOW,
        )
        event = out["draft"]["events"][0]
        assert event["published"] is True and event["display_title"] is True
        # One draft and one title: the title is charged to the budget but is not counted as a draft.
        assert len(draft_calls) == 1 and len(title_calls) == 1
        assert out["draft"]["drafted"] == 1 and out["draft"]["estimated_cost_usd"] == pytest.approx(0.012)
        public = conn.execute("select display_title from app.public_news_events where id = %s", (event["id"],))
        assert public.fetchone() == ("肛門膿瘍引流後：抗生素未減少瘻管",)

        apply_review_action(
            conn,
            event_id=event["id"],
            action="revise",
            actor_label="test",
            reason="數字更正",
            idempotency_key=f"test-revise:{event['id']}",
        )
        cleared = conn.execute("select display_title from app.news_events where id = %s", (event["id"],))
        assert cleared.fetchone() == (None,)


@needs_db
def test_a_refused_title_leaves_the_published_event_with_null() -> None:
    from newsroom.pipeline import run
    from newsroom.publisher import NewsroomFlags

    from test_newsroom_pipeline import ITEMS, NOW, TODAY, _body, _caller, _draft, _fetcher

    factory, _ = _caller(_draft())

    def raw_factory():
        return lambda prompt, schema: ({"display_title": "PERIQxA (n=200), 2026: antibiotics"}, 0.0)

    with _connect() as conn, conn.transaction(force_rollback=True):
        out = run(
            conn,
            flags=NewsroomFlags(collect_enabled=True, draft_enabled=True, auto_publish_enabled=True),
            today=TODAY,
            poll=lambda: [{"number": 7, "body": _body(ITEMS[:1]), "author_association": "OWNER"}],
            repo="o/inbox",
            fetcher=_fetcher,
            model_caller=factory,
            title_caller=raw_factory,
            now=NOW,
        )
        event = out["draft"]["events"][0]
        assert event["published"] is True and event["display_title"] is False
        assert out["draft"]["counts"]["no_valid_short_title"] == 1
        assert out["summary"]["draft"]["no_valid_short_title"] == 1
        row = conn.execute("select headline, display_title from app.public_news_events where id = %s", (event["id"],))
        assert row.fetchone() == (_draft()["headline"], None)


def _published_event(conn: Any) -> str:
    """One event published by the Newsroom run, with no display title yet."""
    from newsroom.pipeline import run
    from newsroom.publisher import NewsroomFlags

    from test_newsroom_pipeline import ITEMS, NOW, TODAY, _body, _caller, _draft, _fetcher

    factory, _ = _caller(_draft())
    out = run(
        conn,
        flags=NewsroomFlags(collect_enabled=True, draft_enabled=True, auto_publish_enabled=True),
        today=TODAY,
        poll=lambda: [{"number": 7, "body": _body(ITEMS[:1]), "author_association": "OWNER"}],
        repo="o/inbox",
        fetcher=_fetcher,
        model_caller=factory,
        now=NOW,
    )
    event = out["draft"]["events"][0]
    assert event["published"] is True and event["display_title"] is False
    return event["id"]


def _revise(conn: Any, event_id: str, key: str) -> None:
    from newsroom.publisher import apply_review_action

    apply_review_action(
        conn, event_id=event_id, action="revise", actor_label="test", reason="數字更正", idempotency_key=key
    )


@needs_db
def test_the_backfill_does_not_write_a_title_for_a_revision_that_was_replaced_meanwhile() -> None:
    """#439 item 3: the event is revised between the backfill's read and its write."""
    title = "肛門膿瘍引流後：抗生素未減少瘻管"
    with _connect() as conn, conn.transaction(force_rollback=True):
        event_id = _published_event(conn)

        def revised_during_the_call(prompt: str) -> str:
            _revise(conn, event_id, f"test-race:{event_id}")
            return title

        report = display_title.fill(conn, "event", revised_during_the_call, only=[event_id])
        assert report["written"] == [] and "revised since it was read" in report["skipped"][event_id]
        stored = conn.execute("select display_title from app.news_events where id = %s", (event_id,))
        assert stored.fetchone() == (None,)

        # Read again, the current revision gets its title.
        assert display_title.fill(conn, "event", stub(title), only=[event_id]) == {
            "written": [event_id],
            "skipped": {},
            "no_valid_short_title": 0,
        }


@needs_db
def test_the_newsroom_hook_does_not_title_an_event_revised_during_the_call() -> None:
    from newsroom.pipeline import write_display_title

    from test_newsroom_pipeline import _draft

    reply = {"display_title": "肛門膿瘍引流後：抗生素未減少瘻管"}
    with _connect() as conn, conn.transaction(force_rollback=True):
        event_id = _published_event(conn)

        def revised_during_the_call(prompt: str, schema: dict[str, Any]) -> tuple[dict[str, Any], float]:
            _revise(conn, event_id, f"test-hook-race:{event_id}")
            return reply, 0.001

        assert write_display_title(conn, revised_during_the_call, event_id, _draft(), "") == (False, 0.001)
        stored = conn.execute("select display_title from app.news_events where id = %s", (event_id,))
        assert stored.fetchone() == (None,)


# --- #458: an Arabic number before 千, 百 or 十 with no 萬 or 億 ----------------------------------------------------


@pytest.mark.parametrize(
    ("written", "value"),
    [
        ("2千人", "2000人"),
        ("3百人", "300人"),
        ("5千3百人", "5300人"),
        ("2千3百5十人", "2350人"),
        ("3十位", "30位"),
        ("2 千人", "2000人"),
        ("1萬2千", "12000"),  # still read as one quantity with 萬 (PR #450)
    ],
)
def test_458_a_digit_before_qian_bai_shi_is_read_by_value(written: str, value: str) -> None:
    unread: list[str] = []
    assert display_title._arabic(written, unread) == value
    assert unread == []


@pytest.mark.parametrize("written", ["2千3", "2.5千", "12千", "2千萬", "3百5", "2百3千"])
def test_458_a_form_that_would_be_a_guess_is_not_read(written: str) -> None:
    unread: list[str] = []
    assert display_title._arabic(f"共{written}人", unread) == "共#人"
    assert unread == [written]


@pytest.mark.parametrize(
    ("title", "sources"),
    [
        ("肝轉移3百人：轉化手術", "共 300 人"),
        ("肝轉移300人：轉化手術", "共3百人"),
        ("肝轉移5千3百人：轉化手術", "共 5300 人"),
    ],
)
def test_458_the_value_matches_either_way(title: str, sources: str) -> None:
    assert problems(title, sources) == []


def test_458_two_thousand_is_no_longer_read_as_21000() -> None:
    """2000 is refused as a count that looks like a year, as "2000人" and "兩千人" already are; it is not 21000."""
    assert problems("肝轉移2千人：轉化手術", "共 2000 人") == ["contains a year"]
    assert "21000" not in display_title._arabic("2千人")
    assert problems("肝轉移3百人：轉化手術", "共 3100 人") == ["numbers not in the source: 300"]


@pytest.mark.parametrize(
    ("title", "unread"), [("肝轉移2千3人：轉化手術", "2千3"), ("肝轉移2.5千人：轉化手術", "2.5千")]
)
def test_458_an_unread_form_is_refused_whatever_the_source_says(title: str, unread: str) -> None:
    assert problems(title, "共 2300 人，2500 人") == [f"numbers not in the source: {unread}"]
