"""Display titles for the home page headline (ADR-0051).

The rule check and generation need nothing: the model is a stub that returns a fixed candidate, so every run is the
same and nothing goes over the network. The storage tests need Supabase local (GUTHUB_TEST_DATABASE_URL) and run in a
rolled-back transaction.
"""

import os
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

    title, found = generate(stub(raw), item, sources, paper["journal"])
    assert title is None
    assert "no Chinese characters" in found and "contains n=" in found and "contains a year" in found
    assert "contains the journal Oncol Res" in found
    assert any(f.startswith(f"{len(raw)} characters") for f in found)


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
    assert title is None and "recommendation wording not in the source: 最佳" in found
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
        ("回溯 2016-2024：panitumumab 轉化手術率最高", "contains a year"),
        ("ONCOL. RES. 研究：panitumumab 轉化手術率最高", "contains the journal Oncol Res"),
    ],
)
def test_each_rule_refuses_on_its_own(title: str, message: str) -> None:
    sources = "76 2016 2024 1999 " + CONCLUSION
    assert message in problems(title, sources, "Oncol Res")


def test_thirty_characters_is_the_limit() -> None:
    assert problems("肝" * 30, "") == []
    assert len(GOOD) == 30 and problems(GOOD + "。", paper_text(PAPER)[1]) == ["31 characters, more than 30"]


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
        "肝轉移：" + "二" * 21,
        "肝轉移：" + "二 " * 21,  # the spaces go before the run is measured
        "肝轉移：三點" + "五" * 21,
        HUGE,
        HUGE_SPACED,
    ],
)
def test_an_overlong_numeral_run_in_the_title_is_refused(title: str) -> None:
    found = problems(title, title)  # even when the source has the same run: it cannot be compared by value
    assert any(OVERLONG in f for f in found)
    assert generate(stub(title), "", title) == (None, found)


def test_a_numeral_run_of_twenty_is_still_a_number() -> None:
    run = "二" * 20
    assert problems(f"肝轉移：{run}位", f"{run} 位") == []
    assert problems(f"肝轉移：{run}位", "") == [f"numbers not in the source: {'2' * 20}"]


def test_the_newsroom_hook_survives_an_overlong_numeral_run() -> None:
    from newsroom.pipeline import write_display_title

    draft = {**EVENT_DRAFT, "what_happened": HUGE}
    ok = {"display_title": "肛門膿瘍引流後：抗生素未減少瘻管"}
    assert write_display_title(FakeConn(), lambda p, s: (ok, 0.001), "e1", draft, HUGE_SPACED) == (True, 0.001)
    bad = {"display_title": "肛門膿瘍：" + "二" * 21}  # refused twice: the retry is charged too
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
        ("肝轉移：標準·治療 panitumumab", "標準治療"),
        ("肝轉移：bést panitumumab", "best"),  # NFKC makes it bést; the accent is still dropped
        ("肝轉移：PREFERRED panitumumab", "preferred"),
    ],
)
def test_punctuation_and_combining_marks_do_not_split_recommendation_wording(title: str, phrase: str) -> None:
    assert problems(title, CONCLUSION) == [f"recommendation wording not in the source: {phrase}"]


def test_recommendation_wording_in_the_source_counts_however_either_side_punctuates_it() -> None:
    assert {"最優", "首要", "標準治療", "preferred", "最优", "标准治疗"} <= set(RECOMMENDATION_PHRASES)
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
    assert "no Chinese characters" in found  # why the retry, the last candidate, failed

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
    monkeypatch.setattr(pipeline, "load_new_candidates", lambda conn, limit: [dict(cand)])
    monkeypatch.setattr(pipeline, "run_editorial_batch", batch)
    monkeypatch.setattr(pipeline, "evaluate_event_gate", lambda draft, ctx, auto_publish_enabled: gate)
    monkeypatch.setattr(pipeline, "check_before_publish", lambda conn, cand, category, today: None)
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
        refused = display_title.fill(conn, "paper", stub(RAW_TITLE), only=ids[1:])
        assert refused["written"] == [] and "contains n=" in refused["skipped"]["display-title-raw"]
        assert refused["no_valid_short_title"] == 1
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

    from test_newsroom_pipeline import ITEMS, TODAY, _body, _caller, _draft, _fetcher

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

    from test_newsroom_pipeline import ITEMS, TODAY, _body, _caller, _draft, _fetcher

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

    from test_newsroom_pipeline import ITEMS, TODAY, _body, _caller, _draft, _fetcher

    factory, _ = _caller(_draft())
    out = run(
        conn,
        flags=NewsroomFlags(collect_enabled=True, draft_enabled=True, auto_publish_enabled=True),
        today=TODAY,
        poll=lambda: [{"number": 7, "body": _body(ITEMS[:1]), "author_association": "OWNER"}],
        repo="o/inbox",
        fetcher=_fetcher,
        model_caller=factory,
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
