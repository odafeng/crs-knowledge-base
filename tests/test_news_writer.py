"""Tests for automatic Paper Watch -> /news/ story generation (K2 #252)."""

import copy
import json
import os
import sys
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import import_content
import pytest

import news_writer
from publish import KB, PublishError, mark_reviewed, publish_news, unpublish_story
from test_publish import kb  # noqa: F401

PAPER: dict[str, Any] = {
    "id": "bw-nejm-2025",
    "regimen": "EC+mFOLFOX6 vs SOC (1L)",
    "studyType": "Phase 3 RCT (updated)",
    "n": 479,
    "endpoint": "PFS by BICR + OS",
    "result": "mPFS 12.8 vs 7.1 mo; mOS 30.3 vs 15.1 mo, HR 0.49 (95% CI 0.38-0.63), ORR 61% vs 40%",
    "bottomLine": "一線 EC + mFOLFOX6 顯著延長中位存活至 30.3 個月",
    "journal": "NEJM",
    "year": 2025,
}


def _story(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "bw-nejm-2025",
        "paperId": "bw-nejm-2025",
        "publishedAt": "2026-11-24",
        "headline": ["BREAKWATER：", "一線 EC + mFOLFOX6 ", "mOS 達 30.3 個月"],
        "dek": "收案 479 位的 Phase 3 RCT 顯示，一線 EC + mFOLFOX6 的 mOS 為 30.3 個月，對照組為 15.1 個月（HR 0.49）。",
        "key": {"label": "中位整體存活（mOS）", "value": "30.3", "unit": "個月"},
        "figures": [
            {
                "kind": "compare",
                "armA": "EC + mFOLFOX6",
                "armB": "SOC",
                "rows": [
                    {"label": "mOS", "unit": "個月", "a": 30.3, "b": 15.1},
                    {"label": "mPFS", "unit": "個月", "a": 12.8, "b": 7.1},
                ],
            },
            {
                "kind": "interval",
                "label": "整體存活 HR",
                "point": 0.49,
                "low": 0.38,
                "high": 0.63,
                "note": "95% CI",
            },
        ],
        "figureNote": "數字出處：NEJM 2025，Phase 3 RCT。",
        "body": [
            {
                "heading": "發生了什麼",
                "text": "這項收案 479 位的 Phase 3 RCT 比較一線 EC + mFOLFOX6 與標準治療，mOS 為 30.3 對 15.1 個月，ORR 為 61% 對 40%。",
            },
            {
                "heading": "為什麼重要",
                "text": "在存活指標達到 HR 0.49（95% CI 0.38–0.63），為一線治療提供明確隨機對照證據。",
            },
            {
                "heading": "限制",
                "text": "仍須留意追蹤時間與族群篩選條件。",
            },
            {
                "heading": "對臨床的意義",
                "text": "可作為臨床團隊討論一線合併方案時的核心參考依據。",
            },
        ],
        "review": {"status": "auto", "publishedAt": "2026-11-24"},
    }
    return base | changes


def test_well_formed_story_passes_validation_and_number_gate() -> None:
    assert news_writer.problems(_story(), PAPER) == []
    without_note = _story()
    del without_note["figureNote"]
    assert news_writer.problems(without_note, PAPER) == []


def test_unsupported_number_in_any_field_is_refused() -> None:
    bad_dek = _story(dek="死亡風險降低 51%，共 479 人。")
    assert any("51" in err for err in news_writer.problems(bad_dek, PAPER))

    bad_fig = _story(figures=[{"kind": "numbers", "stats": [{"label": "ORR", "value": "62", "unit": "%"}]}])
    assert any("62" in err for err in news_writer.problems(bad_fig, PAPER))


@pytest.mark.parametrize(
    ("change", "fragment"),
    [
        ({"id": "Bad_ID"}, "id must match"),
        ({"headline": ["單段"]}, "2-4 non-empty strings"),
        ({"dek": ""}, "dek must be 1-180"),
        ({"body": [{"heading": "摘要", "text": "內容"}, {"heading": "限制", "text": "內容"}]}, "發生了什麼"),
        ({"body": [{"heading": "發生了什麼", "text": "內容"}, {"heading": "限制", "text": "內容"}]}, "為什麼重要"),
        ({"dek": "見 <b>原文</b>"}, "raw HTML"),
        (
            {"figures": [{"kind": "interval", "label": "HR", "point": 0.49, "low": 0.05, "high": 0.63}]},
            "0.1 <= low <= point <= high <= 8.0",
        ),
        (
            {"figures": [{"kind": "meters", "rows": [{"label": "ORR", "percent": 120}]}]},
            "between 0 and 100",
        ),
        (
            {
                "figures": [
                    {
                        "kind": "compare",
                        "armA": "A",
                        "armB": "B",
                        "rows": [{"label": "mOS", "unit": "個月", "a": 0, "b": 0}],
                    }
                ]
            },
            "positive maximum",
        ),
    ],
)
def test_malformed_story_is_refused(change: dict[str, Any], fragment: str) -> None:
    errs = news_writer.validate_story(_story(**change))
    assert any(fragment in e for e in errs), errs


@pytest.mark.parametrize(
    ("headline", "accepted"),
    [
        (["甲" * 30, "乙" * 30], True),
        (["甲" * 30, "乙" * 31], False),
        # The space the page puts between two Latin segments counts (#550): 59 + 1 is 60, 60 + 1 is 61.
        (["甲" * 29 + "A", "B" + "乙" * 28], True),
        (["甲" * 29 + "A", "B" + "乙" * 29], False),
        # A segment that already carries the space, as headline_segments stores it, is counted once.
        (["甲" * 29 + "A ", "B" + "乙" * 28], True),
        (["AB", "C"], True),
        (["甲乙", "丙"], False),
    ],
)
def test_headline_length_is_the_length_of_the_page_title(headline: list[str], accepted: bool) -> None:
    errs = news_writer.validate_story(_story(headline=headline))
    assert errs == ([] if accepted else ["headline combined length must be 4-60 characters"])


def test_less_than_sign_in_statistics_is_not_html() -> None:
    story = _story(dek="一線治療 mOS 30.3 個月（P<0.49）。")
    assert news_writer.validate_story(story) == []


def test_is_newsworthy_and_select_candidates() -> None:
    published = [
        {"kb_id": "retro-2026", "ai_score": 4, "ai_suggested_js": {"studyType": "Retrospective cohort"}},
        {"kb_id": "phase2-2026", "ai_score": 4, "ai_suggested_js": {"studyType": "Phase 2 RCT"}},
        {"kb_id": "cohort-breakthrough", "ai_score": 5, "ai_suggested_js": {"studyType": "Prospective cohort"}},
        {"kb_id": "phase3-2026", "ai_score": 5, "ai_suggested_js": {"studyType": "Phase 3 RCT"}},
    ]
    assert not news_writer.is_newsworthy({"studyType": "Retrospective cohort"}, score=4)
    assert news_writer.is_newsworthy({"studyType": "Prospective cohort"}, score=5)
    assert news_writer.is_newsworthy({"studyType": "Phase 3 RCT"}, score=4)
    # A plain RCT (no phase, #316) is a major study too.
    assert news_writer.is_newsworthy({"studyType": "RCT"}, score=4)
    # Score-3 trials and guidelines get a story (ADR-0058) ...
    assert news_writer.is_newsworthy({"studyType": "RCT"}, score=3)
    assert news_writer.is_newsworthy({"studyType": "Phase 3 RCT"}, score=3)
    assert news_writer.is_newsworthy({"studyType": "Phase 2 single-arm"}, score=3)
    assert news_writer.is_newsworthy({"studyType": "Pooled analysis of RCTs"}, score=3)
    # A pooled analysis without "RCT" in its type, so only the Pooled analysis marker can admit it (#517 L-1).
    assert news_writer.is_newsworthy({"studyType": "Pooled analysis"}, score=3)
    assert news_writer.is_newsworthy({"studyType": "Guideline"}, score=3)
    # ... but score-3 meta-analyses, cohorts and early-phase studies do not.
    assert not news_writer.is_newsworthy({"studyType": "Meta-analysis"}, score=3)
    assert not news_writer.is_newsworthy({"studyType": "Retrospective cohort"}, score=3)
    assert not news_writer.is_newsworthy({"studyType": "Phase 1-2"}, score=3)
    # Below 3 nothing gets a story, whatever the design.
    assert not news_writer.is_newsworthy({"studyType": "Phase 3 RCT"}, score=2)
    # Without a score only a major design counts, so a cohort gets nothing.
    assert not news_writer.is_newsworthy({"studyType": "Prospective cohort"}, score=None)
    # Capped at MAX_STORIES_PER_RUN (2), score 5 Phase 3 first, then score 5 cohort
    assert news_writer.select_candidates(published) == ["phase3-2026", "cohort-breakthrough"]


def test_story_id_for_sanitizes_and_avoids_collisions() -> None:
    assert news_writer.story_id_for("BW_NEJM_2025", set()) == "bw-nejm-2025"
    assert news_writer.story_id_for("bw-nejm-2025", {"bw-nejm-2025"}) == "bw-nejm-2025-2"
    assert news_writer.story_id_for("bw-nejm-2025", {"bw-nejm-2025", "bw-nejm-2025-2"}) == "bw-nejm-2025-3"


def test_resolve_story_id_reuses_existing_id_on_redo() -> None:
    taken = {"bw-nejm-2025", "other-story"}
    existing = {"bw-nejm-2025": "bw-nejm-2025"}
    assert news_writer.resolve_story_id("bw-nejm-2025", taken, existing, redo=True) == "bw-nejm-2025"
    assert news_writer.resolve_story_id("bw-nejm-2025", taken, existing, redo=False) == "bw-nejm-2025-2"


def test_interval_figure_requires_source_confirmed_95_ci() -> None:
    paper_90 = PAPER | {
        "result": "mPFS 12.8 vs 7.1 mo; mOS 30.3 vs 15.1 mo, HR 0.49 (90% CI 0.38-0.63), ORR 61% vs 40%"
    }
    story_90 = _story(
        figures=[
            {"kind": "interval", "label": "整體存活 HR", "point": 0.49, "low": 0.38, "high": 0.63, "note": "90% CI"}
        ],
        body=[
            {"heading": "發生了什麼", "text": "收案 479 位的 Phase 3 RCT，mOS 30.3 vs 15.1 個月。"},
            {"heading": "為什麼重要", "text": "整體存活 HR 0.49（90% CI 0.38–0.63）。"},
        ],
    )
    errs = news_writer.problems(story_90, paper_90)
    assert any("95% CI" in e for e in errs), errs

    # Even if <entry> mentions 95% CI elsewhere, an interval figure noting 90% CI is refused.
    paper_mixed = PAPER | {"result": PAPER["result"] + "; 90% CI 0.38-0.63"}
    errs_mixed = news_writer.problems(story_90, paper_mixed)
    assert any("90%" in e for e in errs_mixed), errs_mixed


def test_draft_retries_once_when_first_attempt_has_unsupported_number(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts: list[list[str] | None] = []
    bad = _story(dek="死亡風險降低 51%。")
    good = _story()

    def fake_write(_client: Any, _paper: dict[str, Any], _sid: str, _today: str, refused: list[str] | None = None):
        attempts.append(refused)
        return copy.deepcopy(bad if refused is None else good)

    monkeypatch.setattr(news_writer, "write", fake_write)
    story, found = news_writer.draft(object(), PAPER, "bw-nejm-2025", "2026-11-24")  # type: ignore[arg-type]
    assert found == []
    assert story == good
    assert len(attempts) == 2
    assert attempts[0] is None
    assert attempts[1] and any("51" in msg for msg in attempts[1])


def test_publish_news_integrates_with_load_kb_review_and_unpublish(kb: KB) -> None:  # noqa: F811
    data = kb.load()
    paper = next(p for t in data.values() for p in t.get("papers", []) if p["id"] == "kn177")
    story = _story(
        id="kn177-auto-test",
        paperId="kn177",
        headline=[f"{paper['regimen']}：", f"{paper['journal']} {paper['year']} 重點更新"],
        dek=f"{paper['journal']} {paper['year']} 針對 MSI-H 轉移性大腸癌的治療結果。",
        key={"label": "發表年份", "value": str(paper["year"]), "unit": "年"},
        figures=[],
        figureNote=f"數字出處：{paper['journal']} {paper['year']}。",
        body=[
            {
                "heading": "發生了什麼",
                "text": f"這篇發表於 {paper['journal']} {paper['year']} 的研究評估了一線免疫治療。",
            },
            {"heading": "對臨床的意義", "text": "提供 MSI-H 病人一線治療選擇的重要實證。"},
        ],
    )
    publish_news(story, kb)
    built = import_content.build_rows(kb.root)
    assert built.errors == []
    assert any(n["id"] == "kn177-auto-test" and n["review_status"] == "auto" for n in built.tables["news"])

    # Duplicate paperId is refused unless replace=True
    with pytest.raises(PublishError, match="已有對應新聞"):
        publish_news(story | {"id": "kn177-auto-test-2"}, kb)

    # Admin can mark reviewed and unpublish the auto-generated story
    assert mark_reviewed("news", "kn177-auto-test", kb) == "review news kn177-auto-test"
    saved = json.loads(kb.news_json.read_text(encoding="utf-8"))
    assert next(s for s in saved if s["id"] == "kn177-auto-test")["review"]["status"] == "accepted"
    assert unpublish_story("kn177-auto-test", kb) == "news kn177-auto-test"


def test_write_news_for_new_is_non_fatal_and_filters_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], str | None]] = []

    def fake_run(_url: str, only: list[str] | None = None, *, today: str | None = None, **_kw: Any) -> dict[str, Any]:
        calls.append((only or [], today))
        return {"written": []}

    monkeypatch.setattr(news_writer, "run", fake_run)
    monkeypatch.setattr(news_writer, "ANTHROPIC_API_KEY", "key")
    monkeypatch.setenv(news_writer.DATABASE_ENV, "postgresql://db")

    news_writer.write_news_for_new(
        [
            {"kb_id": "retro-1", "ai_score": 4, "ai_suggested_js": {"studyType": "Retrospective cohort"}},
            {"kb_id": "rct-1", "ai_score": 5, "ai_suggested_js": {"studyType": "Phase 3 RCT"}},
        ],
        today="2026-11-24",
    )
    assert calls == [(["rct-1"], "2026-11-24")]

    # Exceptions must never propagate out to fail Paper Watch
    monkeypatch.setattr(news_writer, "run", lambda *_a, **_kw: (_ for _ in ()).throw(RuntimeError("boom")))
    news_writer.write_news_for_new(
        [{"kb_id": "rct-2", "ai_score": 5, "ai_suggested_js": {"studyType": "Phase 3 RCT"}}],
        today="2026-11-24",
    )


class _FakeAnthropic:
    """Stands in for the Anthropic client: returns one canned structured-output response, never calls the API."""

    def __init__(self, raw: dict[str, Any]) -> None:
        response = SimpleNamespace(stop_reason="end_turn", content=[SimpleNamespace(type="text", text=json.dumps(raw))])
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=lambda **_kw: response))


def test_drafted_story_is_marked_auto_not_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(news_writer, "USAGE", SimpleNamespace(record=lambda *_a: None))
    story = _story()
    raw = {k: story[k] for k in ("headline", "dek", "key", "figures", "figureNote", "body")}
    drafted, found = news_writer.draft(_FakeAnthropic(raw), PAPER, "bw-nejm-2025", "2026-11-24")  # type: ignore[arg-type]
    assert found == []
    # Auto-published stories are unreviewed (ADR-0033); only an admin marks one "accepted" (#517 L-2).
    assert drafted["review"] == {"status": "auto", "publishedAt": "2026-11-24"}


@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        # The 12/18 headline: stored as "後線 EC" + "mOS 9.0 個月", which every plain join read as "ECmOS".
        (["歐洲真實世界彙整：", "後線 EC", "mOS 9.0 個月"], ["歐洲真實世界彙整：", "後線 EC ", "mOS 9.0 個月"]),
        # The 12/14 ADAGE headline (#547).
        (["ADAGE：", "年長者輔助化療加 oxaliplatin", "grade 3-5 毒性 58.4%"],
         ["ADAGE：", "年長者輔助化療加 oxaliplatin ", "grade 3-5 毒性 58.4%"]),
        # The model's own trailing space survives instead of being stripped, and is never doubled.
        (["一線 EC + mFOLFOX6 ", "mOS 達 30.3 個月"], ["一線 EC + mFOLFOX6 ", "mOS 達 30.3 個月"]),
        (["一線 EC   ", "  mOS"], ["一線 EC ", "mOS"]),
        # Chinese, punctuation, % and fullwidth boundaries are left alone; empty segments go.
        (["BREAKWATER：", "", "一線", "加化療"], ["BREAKWATER：", "一線", "加化療"]),
        (["58.4%", "grade"], ["58.4%", "grade"]),
        (["中文", "English"], ["中文", "English"]),
        (["ORR ３", "4"], ["ORR ３", "4"]),
        # The last segment gets no trailing space.
        (["A", "B"], ["A ", "B"]),
    ],
)  # fmt: skip
def test_headline_segments_keep_latin_words_apart(parts: list[str], expected: list[str]) -> None:
    assert news_writer.headline_segments(parts) == expected


def test_drafted_headline_keeps_latin_words_apart(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(news_writer, "USAGE", SimpleNamespace(record=lambda *_a: None))
    story = _story()
    raw = {k: story[k] for k in ("headline", "dek", "key", "figures", "figureNote", "body")}
    raw["headline"] = ["BREAKWATER：", "一線 EC", "mOS 達 30.3 個月"]
    drafted = news_writer.write(_FakeAnthropic(raw), PAPER, "bw-nejm-2025", "2026-11-24")  # type: ignore[arg-type]
    assert "".join(drafted["headline"]) == "BREAKWATER：一線 EC mOS 達 30.3 個月"


def _forbid(*_a: Any, **_kw: Any) -> Any:
    pytest.fail("must not be called")


@pytest.mark.parametrize(
    ("only", "fragment"),
    [
        ([], "--only needs at least one paper id (an empty --only would scan every paper)"),
        ([""], "--only got a blank paper id"),
        (["  "], "--only got a blank paper id"),
        (["p1", ""], "--only got a blank paper id"),
    ],
)
def test_main_refuses_empty_or_blank_only_before_other_checks(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], only: list[str], fragment: str
) -> None:
    # No database URL and no API key: the --only error must still be the one reported (#517 L-3).
    monkeypatch.setattr(news_writer, "run", _forbid)
    monkeypatch.setattr(news_writer, "ANTHROPIC_API_KEY", "")
    monkeypatch.delenv(news_writer.DATABASE_ENV, raising=False)
    with pytest.raises(SystemExit) as exc:
        news_writer.main(["--only", *only])
    assert exc.value.code == 2
    assert fragment in capsys.readouterr().err


def test_main_passes_only_ids_or_none_to_run(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[list[str] | None] = []

    def fake_run(_url: str, only: list[str] | None = None, **_kw: Any) -> dict[str, Any]:
        calls.append(only)
        return {"written": [], "skipped": {}}

    monkeypatch.setattr(news_writer, "run", fake_run)
    monkeypatch.setattr(news_writer, "ANTHROPIC_API_KEY", "fake-key")
    assert news_writer.main(["--only", "p1", "p2", "--database-url", "x"]) == 0
    assert news_writer.main(["--database-url", "x"]) == 0
    assert calls == [["p1", "p2"], None]


def test_run_refuses_empty_only_before_touching_db_or_api(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(connect=_forbid))
    monkeypatch.setattr(news_writer, "Anthropic", _forbid)
    with pytest.raises(ValueError, match="only"):
        news_writer.run("postgresql://unused", only=[])


class _FakeConn:
    def __enter__(self) -> "_FakeConn":
        return self

    def __exit__(self, *_exc: Any) -> None:
        return None

    def execute(self, _sql: str) -> SimpleNamespace:
        return SimpleNamespace(fetchone=lambda: ("postgres",))


def test_run_with_only_writes_named_paper_even_if_not_newsworthy(monkeypatch: pytest.MonkeyPatch) -> None:
    drafted: list[str] = []
    saved: list[str] = []

    def fake_draft(_client: Any, paper: dict[str, Any], sid: str, _today: str) -> tuple[dict[str, Any], list[str]]:
        drafted.append(paper["id"])
        return _story(id=sid, paperId=paper["id"]), []

    papers = [
        {"id": "cohort-1", "studyType": "Retrospective cohort"},
        {"id": "rct-1", "studyType": "Phase 3 RCT"},
    ]
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(connect=lambda *_a, **_kw: _FakeConn()))
    monkeypatch.setattr(news_writer, "Anthropic", lambda **_kw: object())
    monkeypatch.setattr(news_writer, "_load_db_state", lambda _conn: (papers, set(), {}))
    monkeypatch.setattr(news_writer, "draft", fake_draft)
    monkeypatch.setattr(news_writer, "save", lambda story, _conn, **_kw: saved.append(story["paperId"]))

    # An operator naming a paper skips the newsworthiness check (ADR-0058); other papers are untouched.
    report = news_writer.run("postgresql://unused", only=["cohort-1"], today="2026-12-13")
    assert drafted == saved == ["cohort-1"]
    assert report["written"] == [{"id": "cohort-1", "paperId": "cohort-1"}]


# --- run() over a fake database (#521) --------------------------------------------------------------------------------

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not DB_URL and os.environ.get("GUTHUB_REQUIRE_DB") != "1", reason="no test database")


def _db_row(paper_id: str, study_type: str = "Phase 3 RCT", *, withdrawn: bool = False, backfill: bool = False):
    """An app.papers row with PAPER's numbers, so the real draft and number gate accept the canned story."""
    return {
        "id": paper_id,
        "regimen": PAPER["regimen"],
        "study_type": study_type,
        "n": PAPER["n"],
        "endpoint": PAPER["endpoint"],
        "result": PAPER["result"],
        "bottom_line": PAPER["bottomLine"],
        "journal": PAPER["journal"],
        "year": PAPER["year"],
        "summary": None,
        # Columns export_kb also reads; _load_db_state's own select does not ask for them.
        "topic_key": import_content.TOPICS[0].key,
        "doi": None,
        "source": "abstract",
        "reviewed_at": date(2026, 12, 1),
        "added_at": None,
        "source_file": None,
        "detail_html": "",
        "review_status": "auto",
        "review_published_at": date(2026, 12, 1),
        "backfill": backfill,
        "_withdrawn": withdrawn,
    }


ROWS = [
    _db_row("ok-rct"),
    _db_row("ok-cohort", "Retrospective cohort"),
    # Newsworthy designs: only the SQL filter keeps these two out.
    _db_row("withdrawn-rct", withdrawn=True),
    _db_row("backfill-rct", backfill=True),
    _db_row("has-news-rct"),
]
NEWS = [{"id": "has-news-rct", "paper_id": "has-news-rct"}]
RAW = {k: _story()[k] for k in ("headline", "dek", "key", "figures", "figureNote", "body")}


class _FakeDB:
    """A psycopg connection over in-memory app.papers / app.news rows that records every SQL statement.

    Like PostgreSQL it drops withdrawn rows only when the query says `withdrawn_at is null`, and backfill rows only
    when it says `not backfill`, so a query that loses either condition loads those papers.
    """

    def __init__(self, papers: list[dict[str, Any]], news: list[dict[str, Any]], writer: str | None = "postgres"):
        self.papers, self.news, self.writer = papers, news, writer
        self.sql: list[str] = []

    def __enter__(self) -> "_FakeDB":
        return self

    def __exit__(self, *_exc: Any) -> None:
        return None

    @contextmanager
    def cursor(self, row_factory: Any = None) -> Generator["_FakeDB"]:
        yield self

    def execute(self, sql: str, *_params: Any) -> SimpleNamespace:
        flat = " ".join(sql.split())
        self.sql.append(flat)
        rows: list[dict[str, Any]] = []
        if "from app.papers" in flat:
            rows = [
                {k: v for k, v in r.items() if not k.startswith("_")}
                for r in self.papers
                if not (r["_withdrawn"] and "withdrawn_at is null" in flat)
                and not (r["backfill"] and "not backfill" in flat)
            ]
        elif "from app.news" in flat:
            rows = list(self.news)
        return SimpleNamespace(fetchall=lambda: rows, fetchone=lambda: (self.writer,) if self.writer else None)

    def paper_queries(self) -> list[str]:
        return [s for s in self.sql if "app.papers" in s]


class _CountingAnthropic:
    """_FakeAnthropic that counts requests, so a test can say how many LLM calls a run would have paid for."""

    def __init__(self) -> None:
        self.calls = 0
        create = _FakeAnthropic(RAW).beta.messages.create

        def counted(**kw: Any) -> Any:
            self.calls += 1
            return create(**kw)

        self.beta = SimpleNamespace(messages=SimpleNamespace(create=counted))


def _fake_backends(monkeypatch: pytest.MonkeyPatch, db: _FakeDB) -> _CountingAnthropic:
    client = _CountingAnthropic()
    monkeypatch.setitem(sys.modules, "psycopg", SimpleNamespace(connect=lambda *_a, **_kw: db))
    monkeypatch.setitem(sys.modules, "psycopg.rows", SimpleNamespace(dict_row=object()))
    monkeypatch.setattr(news_writer, "Anthropic", lambda **_kw: client)
    monkeypatch.setattr(news_writer, "USAGE", SimpleNamespace(record=lambda *_a: None))
    return client


def _run(
    monkeypatch: pytest.MonkeyPatch, only: list[str] | None, rows: list[dict[str, Any]] = ROWS
) -> tuple[dict[str, Any], list[str], list[str], _FakeDB, _CountingAnthropic]:
    """run() with fake psycopg and Anthropic but the real _load_db_state, draft and number gate; save is recorded."""
    db = _FakeDB(rows, NEWS)
    client = _fake_backends(monkeypatch, db)
    drafted: list[str] = []
    saved: list[str] = []
    real_draft = news_writer.draft

    def recording_draft(cl: Any, paper: dict[str, Any], sid: str, today: str) -> tuple[dict[str, Any], list[str]]:
        drafted.append(paper["id"])
        return real_draft(cl, paper, sid, today)

    monkeypatch.setattr(news_writer, "draft", recording_draft)
    monkeypatch.setattr(news_writer, "save", lambda story, _conn, **_kw: saved.append(story["paperId"]))
    report = news_writer.run("postgresql://unused", only, today="2026-12-13")
    return report, drafted, saved, db, client


def test_load_db_state_asks_for_unwithdrawn_non_backfill_papers_once() -> None:
    db = _FakeDB(ROWS, NEWS)
    papers, taken, existing = news_writer._load_db_state(db)
    [query] = db.paper_queries()
    assert query.startswith("select id, regimen, study_type, n, endpoint, result, bottom_line, journal, year, summary")
    assert " from app.papers where withdrawn_at is null and not backfill " in query
    assert [p["id"] for p in papers] == ["ok-rct", "ok-cohort", "has-news-rct"]
    # Database column names become the contract's, which is_newsworthy and entry_text read.
    assert papers[0]["studyType"] == "Phase 3 RCT" and papers[0]["bottomLine"] == PAPER["bottomLine"]
    assert "study_type" not in papers[0] and "bottom_line" not in papers[0]
    assert taken == {"has-news-rct"} and existing == {"has-news-rct": "has-news-rct"}


def test_run_scan_drafts_and_saves_only_newsworthy_loaded_papers(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    report, drafted, saved, db, client = _run(monkeypatch, None)
    # withdrawn-rct and backfill-rct are Phase 3 RCTs, yet never drafted or saved: they are never loaded (#521 L-1).
    assert drafted == saved == ["ok-rct"]
    assert client.calls == 1
    assert report["written"] == [{"id": "ok-rct", "paperId": "ok-rct"}]
    assert report["skipped"] == {"has-news-rct": "already has news story"}
    assert report["dryRun"] is False
    assert "unprocessed" not in report
    assert len(db.paper_queries()) == 1
    assert capsys.readouterr().err == ""


def test_run_scan_with_nothing_newsworthy_writes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    rows = [_db_row("ok-cohort", "Retrospective cohort"), _db_row("withdrawn-rct", withdrawn=True)]
    report, drafted, saved, _db, client = _run(monkeypatch, None, rows)
    assert drafted == saved == []
    assert client.calls == 0
    assert report["written"] == [] and report["skipped"] == {}


@pytest.mark.parametrize(
    ("only", "written", "unprocessed"),
    [
        (["withdrawn-rct"], [], ["withdrawn-rct"]),
        (["backfill-rct"], [], ["backfill-rct"]),
        (["withdrawn-rct", "ok-rct"], ["ok-rct"], ["withdrawn-rct"]),
        (["backfill-rct", "withdrawn-rct", "ok-rct"], ["ok-rct"], ["backfill-rct", "withdrawn-rct"]),
    ],
)
def test_run_only_never_reaches_withdrawn_or_backfill_papers(
    monkeypatch: pytest.MonkeyPatch, only: list[str], written: list[str], unprocessed: list[str]
) -> None:
    report, drafted, saved, _db, client = _run(monkeypatch, only)
    assert drafted == saved == written
    assert client.calls == len(written)
    assert [w["paperId"] for w in report["written"]] == written
    assert report["unprocessed"] == unprocessed


@pytest.mark.parametrize("only", [None, ["ok-rct", "withdrawn-rct"]])
@pytest.mark.parametrize("writer", ["postgres", "json", None])
def test_dry_run_reads_and_drafts_but_never_saves(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], only: list[str] | None, writer: str | None
) -> None:
    db = _FakeDB(ROWS, NEWS, writer)
    client = _fake_backends(monkeypatch, db)
    monkeypatch.setattr(news_writer, "save", _forbid)
    # Dry run does not need the postgres content writer, but it still reads the database and calls the LLM.
    report = news_writer.run("postgresql://unused", only, dry_run=True, today="2026-12-13")
    assert client.calls == 1
    assert len(db.paper_queries()) == 1
    assert report["dryRun"] is True
    assert report["written"] == [{"id": "ok-rct", "paperId": "ok-rct"}]
    printed = capsys.readouterr()
    assert json.loads(printed.out)["story"]["paperId"] == "ok-rct"
    if only is None:
        assert "unprocessed" not in report
        assert printed.err == ""
    else:
        assert report["unprocessed"] == ["withdrawn-rct"]
        assert "'withdrawn-rct'" in printed.err


@pytest.mark.parametrize("writer", ["json", None])
def test_run_refuses_to_write_unless_content_writer_is_postgres(
    monkeypatch: pytest.MonkeyPatch, writer: str | None
) -> None:
    db = _FakeDB(ROWS, NEWS, writer)
    _fake_backends(monkeypatch, db)
    monkeypatch.setattr(news_writer, "draft", _forbid)
    monkeypatch.setattr(news_writer, "save", _forbid)
    with pytest.raises(ValueError, match="not 'postgres'; nothing was written"):
        news_writer.run("postgresql://unused", ["ok-rct"], today="2026-12-13")
    assert db.paper_queries() == []


def test_run_lists_and_warns_about_unprocessed_only_ids(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    only = ["nope", " ok-rct", "withdrawn-rct", "has-news-rct", "ok-rct", "nope", "backfill-rct "]
    report, drafted, saved, _db, _client = _run(monkeypatch, only)
    assert drafted == saved == ["ok-rct"]
    assert report["skipped"] == {"has-news-rct": "already has news story"}
    # In --only order, once each; neither the written nor the skipped id is listed (#521 L-2).
    assert report["unprocessed"] == ["nope", " ok-rct", "withdrawn-rct", "backfill-rct "]
    err = capsys.readouterr().err
    assert err.count("\n") == 1
    assert "--only ids not processed" in err
    for paper_id in report["unprocessed"]:
        assert repr(paper_id) in err
    # Only " ok-rct" strips to a loaded paper; "backfill-rct" is not loaded, so its spaces are not the reason.
    assert err.rstrip("\n").endswith("; has leading/trailing whitespace: ' ok-rct'")


def test_run_with_every_only_id_handled_lists_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    report, _drafted, _saved, _db, _client = _run(monkeypatch, ["ok-rct", "has-news-rct"])
    assert report["unprocessed"] == []
    assert capsys.readouterr().err == ""


def test_run_only_with_one_spaced_id_drafts_nothing_and_names_the_spaces(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # " ok-rct" is not the paper id "ok-rct": ids are compared as given, never stripped first (#525 review).
    report, drafted, saved, _db, client = _run(monkeypatch, [" ok-rct"])
    assert drafted == saved == []
    assert client.calls == 0
    assert report["written"] == [] and report["skipped"] == {}
    assert report["unprocessed"] == [" ok-rct"]
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and repr(" ok-rct") in err
    assert err.rstrip("\n").endswith("; has leading/trailing whitespace: ' ok-rct'")


def test_main_exits_0_and_prints_the_unprocessed_ids(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    report = {"written": [], "skipped": {}, "unprocessed": ["nope"], "at": "2026-12-13T00:00:00+00:00", "dryRun": False}
    calls: list[tuple[str, list[str] | None]] = []

    def fake_run(url: str, only: list[str] | None = None, **_kw: Any) -> dict[str, Any]:
        calls.append((url, only))
        return report

    monkeypatch.setattr(news_writer, "run", fake_run)
    monkeypatch.setattr(news_writer, "ANTHROPIC_API_KEY", "fake-key")
    # An unprocessed --only id is a warning, not a failure: the exit code stays 0 (#521).
    assert news_writer.main(["--database-url", "postgresql://unused", "--only", "nope"]) == 0
    assert calls == [("postgresql://unused", ["nope"])]
    (line,) = capsys.readouterr().out.splitlines()
    printed = json.loads(line)
    assert printed == {"job": "news-writer", **report}
    assert printed["unprocessed"] == ["nope"]


def test_main_without_only_prints_no_unprocessed_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    report = {"written": [], "skipped": {}, "at": "2026-12-13T00:00:00+00:00", "dryRun": False}
    monkeypatch.setattr(news_writer, "run", lambda _url, only=None, **_kw: report)
    monkeypatch.setattr(news_writer, "ANTHROPIC_API_KEY", "fake-key")
    assert news_writer.main(["--database-url", "postgresql://unused"]) == 0
    (line,) = capsys.readouterr().out.splitlines()
    printed = json.loads(line)
    # The key exists only when --only named ids (#521).
    assert printed == {"job": "news-writer", **report} and "unprocessed" not in printed


def test_publish_path_cannot_write_news_for_a_withdrawn_paper(tmp_path: Path) -> None:
    # save() publishes inside content_session, whose KB is export_kb's copy of the database taken under the writer
    # lock. A paper withdrawn after run() loaded it is not in that copy, so publish_news refuses and nothing is written.
    db = _FakeDB(ROWS, [])
    import_content.export_kb(db, tmp_path)
    assert any("from app.papers where withdrawn_at is null" in q for q in db.paper_queries())
    exported = KB(root=tmp_path)
    with pytest.raises(PublishError, match="找不到來源文獻 `withdrawn-rct`"):
        publish_news(_story(id="withdrawn-rct", paperId="withdrawn-rct"), exported)
    assert json.loads(exported.news_json.read_text(encoding="utf-8")) == []
    # The same copy accepts a story for a paper that is not withdrawn, so the refusal above is about withdrawal.
    publish_news(_story(id="ok-rct", paperId="ok-rct"), exported)
    assert [s["paperId"] for s in json.loads(exported.news_json.read_text(encoding="utf-8"))] == ["ok-rct"]


@needs_db
def test_load_db_state_skips_withdrawn_and_backfill_papers_in_postgres() -> None:
    if not DB_URL:
        pytest.fail("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    import psycopg

    cases = {
        "news-writer-ok": (None, False),
        "news-writer-withdrawn": (datetime(2026, 12, 1, tzinfo=UTC), False),
        "news-writer-backfill": (None, True),
    }
    with psycopg.connect(DB_URL) as conn, conn.transaction(force_rollback=True):
        topic = conn.execute("select key from app.topics order by key limit 1").fetchone()
        assert topic is not None
        for paper_id, (withdrawn_at, backfill) in cases.items():
            conn.execute(
                "insert into app.papers (id, slug, topic_key, year, journal, study_type, regimen, endpoint, result,"
                " bottom_line, source, reviewed_at, detail_html, withdrawn_at, backfill)"
                " values (%s, %s, %s, 2026, 'NEJM', 'Phase 3 RCT', 'X', 'OS', 'HR 0.5', '結論', 'abstract', %s, '',"
                " %s, %s)",
                (paper_id, paper_id, topic[0], date(2026, 12, 1), withdrawn_at, backfill),
            )
        papers, _taken, _existing = news_writer._load_db_state(conn)
    loaded = {p["id"] for p in papers}
    assert "news-writer-ok" in loaded
    assert not loaded & {"news-writer-withdrawn", "news-writer-backfill"}
