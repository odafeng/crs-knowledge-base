"""Tests for automatic Paper Watch -> /news/ story generation (K2 #252)."""

import copy
import json
import sys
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
