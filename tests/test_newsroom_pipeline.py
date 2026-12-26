"""Tests for the Newsroom pipeline job (N1 #286): inbox intake -> draft -> event gate -> stored or published event."""

import json
import os
from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Any

import newsroom.pipeline as pipeline
import pytest
from newsroom.pipeline import event_context, run
from newsroom.publisher import NewsroomFlags

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
TODAY = date(2026, 11, 29)
# The direct-source tests date their items around TODAY; a fixed run time keeps them inside CANDIDATE_MAX_AGE_DAYS.
NOW = datetime(2026, 11, 29, 1, 0, tzinfo=UTC)
TRIAL_URL = "https://journals.example.org/periqxa-2026"
OTHER_URL = "https://journals.example.org/knee-2026"
SOURCE = (
    "<html><body><h1>PERIQxA trial</h1><p>In this multicentre randomised double-blind trial after perianal abscess "
    "drainage, anal fistula developed in 12% of patients given amoxicillin/clavulanic acid and in 14% of patients "
    "given placebo. The difference was not statistically significant.</p></body></html>"
)
OTHER_SOURCE = (
    "<html><body><p>A cohort study of knee arthroplasty patients reported shorter hospital stay with a new pain "
    "protocol across 200 patients in three orthopaedic centres.</p></body></html>"
)


def _body(items: list[dict[str, Any]], *, batch_id: str = "radar-2026-11-29-18", test_mode: bool = False) -> str:
    payload = {
        "schema_version": "1.1",
        "taxonomy_version": "1.0",
        "producer": "chatgpt-news-radar",
        "batch_id": batch_id,
        "test_mode": test_mode,
        "publish_allowed": not test_mode,
        "items": items,
    }
    return f"Batch.\n\n```json\n{json.dumps(payload)}\n```\n"


ITEMS = [
    {
        "external_id": "periqxa-2026",
        "title": "PERIQxA: antibiotics after perianal abscess drainage",
        "canonical_url": TRIAL_URL,
        "event_type": "trial",
        "published_at": "2026-11-28",
        "evidence_status": "peer_reviewed",
        "primary_domain_hint": "anorectal-diseases",
    },
    {
        "external_id": "knee-2026",
        "title": "Knee arthroplasty pain protocol",
        "canonical_url": OTHER_URL,
        "event_type": "clinical",
        "published_at": "2026-11-28",
    },
]


def _draft(numbers: str = "12% 與 14%") -> dict[str, Any]:
    return {
        "headline": "PERIQxA 試驗：膿瘍引流後使用抗生素未顯著降低瘻管",
        "what_happened": f"多中心隨機雙盲試驗中，瘻管發生率為 {numbers}，差異未達統計顯著。",
        "why_it_matters": "肛門膿瘍引流後是否常規給抗生素，一直沒有定論，這項試驗提供了直接證據。",
        "clinical_relevance": "目前資料不支持引流後常規給予 amoxicillin/clavulanic acid 預防瘻管。",
        "evidence_limitations": "僅為早期結果，追蹤時間有限。",
        "primary_domain": "anorectal-diseases",
        "secondary_domains": [],
        "classification_confidence": "high",
        "claims": [
            {
                "claim_text": "瘻管發生率兩組相近",
                "evidence_quote": "anal fistula developed in 12% of patients given amoxicillin/clavulanic acid",
                "source_url": TRIAL_URL,
            }
        ],
    }


def _fetcher(url: str) -> bytes:
    return {TRIAL_URL: SOURCE, OTHER_URL: OTHER_SOURCE}[url].encode()


def _caller(draft: dict[str, Any]):
    calls: list[str] = []

    def factory():
        def call(prompt: str, schema: dict[str, Any]) -> tuple[dict[str, Any], float]:
            calls.append(prompt)
            return draft, 0.01

        return call, "test-model"

    return factory, calls


def test_unknown_evidence_status_falls_back_to_the_strictest_ceiling() -> None:
    cand = {"event_type": "trial", "canonical_url": TRIAL_URL, "title": "t", "raw_metadata": {"geography": "mars"}}
    ctx = event_context(cand, "text", TODAY, needs_manual=False)
    assert ctx.evidence_status == "press_release"
    assert ctx.geography == "global"


def test_collect_flag_off_reads_nothing() -> None:
    class Conn:
        def execute(self, *args: Any) -> None:
            self.args = args

    polled: list[bool] = []
    factory, calls = _caller(_draft())
    out = run(
        Conn(),
        flags=NewsroomFlags(),
        today=TODAY,
        poll=lambda: polled.append(True) or [],
        repo="o/inbox",
        fetcher=_fetcher,
        model_caller=factory,
        now=NOW,
    )
    assert out["intake"] == "disabled"
    assert polled == [] and calls == []


class RecordingConn:
    """Stands in for the database where a run only records itself."""

    def __init__(self, fail_on: str | None = None) -> None:
        self.runs: list[tuple[str, str, dict[str, Any]]] = []
        self.fail_on = fail_on

    def execute(self, query: str, params: tuple[Any, ...] = ()) -> None:
        if "insert into app.news_runs" in query:
            stage, status, summary = params[0], params[1], params[5].obj
            if stage == self.fail_on:
                raise RuntimeError("insert failed for https://secret.example/path")
            self.runs.append((stage, status, summary))


def test_a_run_ends_with_one_numbers_only_summary_row_and_log_line(capsys: pytest.CaptureFixture[str]) -> None:
    conn = RecordingConn()
    factory, _ = _caller(_draft())
    out = run(conn, flags=NewsroomFlags(), today=TODAY, poll=lambda: [], repo="o/inbox", fetcher=_fetcher,
              model_caller=factory, now=NOW)  # fmt: skip
    assert [(stage, status) for stage, status, _ in conn.runs] == [("intake", "disabled"), ("summary", "disabled")]
    (line,) = capsys.readouterr().out.splitlines()
    logged = json.loads(line)
    assert logged == conn.runs[-1][2] == out["summary"]
    assert logged["event"] == "run_summary" and logged["draft"]["status"] == "not_run"
    assert logged["auto_publish"] == 0


def test_the_summary_carries_counts_and_source_ids_but_no_title_url_or_reason() -> None:
    out = {
        "today": "2026-12-08",
        "auto_publish": True,
        "intake": {
            "issues": 4,
            "outcomes": {"ingested": 1, "duplicate_noop": 2},
            "candidates_inserted": 2,
            "invalid": ["#7: items[0] canonical_url/url must be https://, got 'http://leak.example/a'"],
            "issues_untrusted": 0,
            "issues_invalid": 1,
            "issues_new": 1,
            "issues_with_items": 1,
            "items": 3,
            "items_known": 1,
        },
        "direct": {
            "sources": {
                "fda-oncology": {"ok": False, "items": 0, "new": 0, "baseline": 0, "known": 0, "error": "HTTP 403 x"},
                "onclive": {"ok": True, "items": 12, "new": 1, "baseline": 0, "known": 11},
            },
            "candidates_inserted": 1,
            "failed": ["fda-oncology"],
        },
        "draft": {
            "status": "budget_stopped",
            "candidates": 5,
            "drafted": 2,
            "budget_cap": "daily_drafts",
            "drafts_today": 3,
            "counts": {"published": 1, "gate_hold": 1, "rejected": 1, "budget_stopped": 2},
            "events": [{"id": "2026-12-08-abc", "risk_tier": "low", "published": True}],
            "rejections": [{"url": "https://leak.example/b", "status": "gate_hold", "reason": "PERIQxA 41%"}],
        },
    }
    summary = pipeline.run_summary(out, "budget_stopped")
    text = json.dumps(summary, ensure_ascii=False)
    for leaked in ("http", "leak.example", "PERIQxA", "HTTP 403", "#7", "2026-12-08-abc"):
        assert leaked not in text
    assert summary["intake"] == {
        "issues_seen": 4, "issues_untrusted": 0, "issues_invalid": 1, "issues_new": 1, "issues_with_items": 1,
        "items": 3, "items_known": 1, "items_stale": 0, "items_undated": 0, "items_future": 0,
        "candidates_inserted": 2,
    }  # fmt: skip
    assert summary["sources"]["fda-oncology"] == {
        "fetched": 0, "raw": 0, "parsed": 0, "new": 0, "baseline": 0, "known": 0, "stale": 0, "undated": 0, "undated_allowed": 0,
        "future": 0,
    }  # fmt: skip
    assert summary["sources_fetched"] == 1 and summary["sources_with_items"] == 1
    assert summary["draft"] == {
        "status": "budget_stopped", "candidates": 5, "drafted": 2, "published": 1, "stored_draft": 0, "held": 1,
        "rejected": 1, "budget_stopped": 2, "not_selected": 0, "no_valid_short_title": 0,
        "budget_cap": "daily_drafts", "drafts_today": 3,
        "gate_routes": {"editorial_reject": 1, "classification_hold": 0, "gate_hold": 1, "gate_reject": 0},
        "held_duplicate": 0,
        "source_pending": 0,
        "no_conclusion": 0,
    }  # fmt: skip
    assert summary["auto_publish"] == 1

    def numbers_or_names(value: Any) -> bool:
        if isinstance(value, dict):
            return all(isinstance(k, str) and numbers_or_names(v) for k, v in value.items())
        return isinstance(value, int) or (isinstance(value, str) and len(value) <= 20 and " " not in value)

    assert numbers_or_names(summary)


def test_the_summary_names_the_budget_cap_from_a_fixed_set_and_the_auto_publish_flag() -> None:
    def summary(cap: Any, auto_publish: Any) -> dict[str, Any]:
        out = {"auto_publish": auto_publish, "draft": {"status": "budget_stopped", "budget_cap": cap}}
        return pipeline.run_summary(out, "budget_stopped")

    assert summary("monthly", True)["draft"]["budget_cap"] == "monthly"
    assert summary("monthly", True)["auto_publish"] == 1
    assert summary("spent https://leak.example", "yes")["draft"]["budget_cap"] == "none"
    assert summary(None, False)["auto_publish"] == 0 and summary(None, "yes")["auto_publish"] == 0
    assert pipeline.run_summary({}, "failed")["draft"]["budget_cap"] == "none"


# --- gate_route counts (#483) -----------------------------------------------------------------------------------------

GATE_ROUTES = ["editorial_reject", "classification_hold", "gate_hold", "gate_reject"]
# What the summary held before #483; the alert view and the source health view read these keys.
SUMMARY_KEYS = {
    "job", "event", "today", "status", "auto_publish", "intake", "sources", "sources_fetched", "sources_with_items",
    "direct_candidates_inserted", "direct_setup_failed", "draft",
}  # fmt: skip
DRAFT_KEYS = {
    "status", "candidates", "drafted", "published", "stored_draft", "held", "rejected", "budget_stopped",
    "not_selected", "no_valid_short_title", "budget_cap", "drafts_today",
}  # fmt: skip
LEAKS = ("http", "leak.example", "token=abc123", "外洩標題", "PERIQxA", "reason leak", "41%", "2026-12-12-leak")


def _gate_out() -> dict[str, Any]:
    """A draft stage that stopped candidates on every gate route, beside counts that are no gate route, with titles,
    URLs, tokens and reasons wherever the stage keeps them."""
    url = "https://leak.example/a?token=abc123"
    return {
        "today": "2026-12-12",
        "auto_publish": True,
        "intake": {"invalid": [f"#9: items[0] title 外洩標題 at {url}"]},
        "draft": {
            "status": "ok",
            "candidates": 14,
            "drafted": 10,
            "counts": {
                "rejected": 2,
                "held_classification": 1,
                "gate_hold": 3,
                "gate_reject": 1,
                "held_duplicate": 4,
                "published": 1,
                "stored_draft": 1,
                "not_selected": 5,
                "budget_stopped": 1,
                "no_valid_short_title": 1,
            },  # fmt: skip
            "events": [{"id": "2026-12-12-leak", "risk_tier": "low", "published": True, "display_title": True}],
            "rejections": [
                {"url": url, "status": "gate_hold", "reason": "PERIQxA 41% reason leak"},
                {
                    "candidate": "外洩標題",
                    "status": "held_duplicate",
                    "reason": "reason leak",
                    "event": "2026-12-12-leak",
                },
            ],
        },
    }


def test_the_summary_counts_each_gate_route_and_they_add_up_to_held_and_rejected() -> None:
    draft = pipeline.run_summary(_gate_out(), "ok")["draft"]
    assert draft["gate_routes"] == {"editorial_reject": 2, "classification_hold": 1, "gate_hold": 3, "gate_reject": 1}
    assert list(draft["gate_routes"]) == GATE_ROUTES
    # held_duplicate is stored by the duplicate check, not stopped by a gate route: in neither total.
    assert (draft["held"], draft["rejected"]) == (4, 3)
    assert sum(draft["gate_routes"].values()) == draft["held"] + draft["rejected"]


@pytest.mark.parametrize(
    "out",
    [
        {},
        {"draft": "disabled"},
        {"draft": {"status": "ok", "counts": {"published": 2, "held_duplicate": 1, "not_selected": 3}}},
        {"draft": {"counts": {"rejected": "2", "held_classification": -1, "gate_hold": True, "gate_reject": None}}},
    ],
)
def test_every_gate_route_is_listed_as_0_without_a_gate_stop(out: dict[str, Any]) -> None:
    draft = pipeline.run_summary(out, "ok")["draft"]
    assert draft["gate_routes"] == dict.fromkeys(GATE_ROUTES, 0)
    assert draft["held"] == draft["rejected"] == 0


def test_the_gate_route_counts_only_add_a_key_to_the_summary() -> None:
    summary = pipeline.run_summary(_gate_out(), "ok")
    assert set(summary) == SUMMARY_KEYS
    # gate_routes (#483), held_duplicate (#523), source_pending (ADR-0059) and no_conclusion (ADR-0060) are the only
    # draft keys added since.
    assert set(summary["draft"]) == DRAFT_KEYS | {"gate_routes", "held_duplicate", "source_pending", "no_conclusion"}
    assert summary["draft"] == {
        "status": "ok", "candidates": 14, "drafted": 10, "published": 1, "stored_draft": 1, "held": 4, "rejected": 3,
        "budget_stopped": 1, "not_selected": 5, "no_valid_short_title": 1, "budget_cap": "none", "drafts_today": 0,
        "gate_routes": {"editorial_reject": 2, "classification_hold": 1, "gate_hold": 3, "gate_reject": 1},
        "held_duplicate": 4, "source_pending": 0, "no_conclusion": 0,
    }  # fmt: skip


def test_the_gate_route_counts_carry_no_title_url_or_reason(capsys: pytest.CaptureFixture[str]) -> None:
    out = _gate_out()
    summary = pipeline.run_summary(out, "ok")
    # A draft stage that kept its candidates as rows instead of a count still yields numbers only.
    out["draft"]["candidates"] = [{"title": "外洩標題", "canonical_url": "https://leak.example/b?token=abc123"}]
    rows = pipeline.run_summary(out, "ok")
    assert rows["draft"]["candidates"] == 0
    conn = RecordingConn()
    pipeline._emit_summary(conn, summary)
    (line,) = capsys.readouterr().out.splitlines()
    assert json.loads(line) == conn.runs[0][2] == summary
    for text in (json.dumps(summary, ensure_ascii=False), json.dumps(rows, ensure_ascii=False), line):
        for leaked in LEAKS:
            assert leaked not in text
    assert "rejections" not in line and "events" not in line
    assert all(isinstance(v, int) for v in json.loads(line)["draft"]["gate_routes"].values())


# --- held_duplicate count (#523) --------------------------------------------------------------------------------------


def test_the_summary_counts_held_duplicates_apart_from_the_gate_routes() -> None:
    out = _gate_out()
    out["draft"]["counts"]["held_duplicate"] = 2
    draft = pipeline.run_summary(out, "ok")["draft"]
    assert draft["held_duplicate"] == 2
    # Not a gate route and in neither total: the four routes and held + rejected are what they were without it.
    assert draft["gate_routes"] == {"editorial_reject": 2, "classification_hold": 1, "gate_hold": 3, "gate_reject": 1}
    assert (draft["held"], draft["rejected"]) == (4, 3)
    assert sum(draft["gate_routes"].values()) == draft["held"] + draft["rejected"]


@pytest.mark.parametrize(
    "out",
    [
        {},
        {"draft": "disabled"},
        {"draft": {"status": "ok", "counts": {"published": 2, "gate_hold": 1}}},
        {"draft": {"counts": {"held_duplicate": "2"}}},
        {"draft": {"counts": {"held_duplicate": -1}}},
        {"draft": {"counts": {"held_duplicate": True}}},
    ],
)
def test_the_held_duplicate_count_is_0_without_one(out: dict[str, Any]) -> None:
    assert pipeline.run_summary(out, "ok")["draft"]["held_duplicate"] == 0


def test_the_held_duplicate_count_carries_no_title_url_or_reason(capsys: pytest.CaptureFixture[str]) -> None:
    summary = pipeline.run_summary(_gate_out(), "ok")
    pipeline._emit_summary(RecordingConn(), summary)
    (line,) = capsys.readouterr().out.splitlines()
    assert json.loads(line)["draft"]["held_duplicate"] == 4
    for leaked in LEAKS:
        assert leaked not in line
    assert "rejections" not in line


HELD_EVENT = "2026-12-12-leak"
MATCHED_EVENT = "2026-12-01-abc"


def _stop_on_every_route(monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, Any], list[tuple[str, str | None]]]:
    """draft_and_gate over one candidate per stop (editorial, classification, gate hold twice, gate reject, duplicate),
    one published and one not ranked. Every candidate has a URL with a token and a Chinese title, every reason names
    them, the gate's says "PERIQxA 41%". Returns the stage's output and each (dedup key, route) mark_candidate got."""
    from types import SimpleNamespace

    from newsroom.duplicates import DUPLICATE_STORY_KEY, DuplicateHit
    from newsroom.editorial import BatchRunReport, BudgetGuard, DraftResult

    keys = ["editorial", "classified", "hold-1", "hold-2", "reject", "duplicate", "passed", "unranked"]
    candidates = [
        {"dedup_key": k, "canonical_url": f"https://leak.example/{k}?token=abc123", "title": f"外洩標題 {k}"}
        for k in keys
    ]
    statuses = {"editorial": "rejected", "classified": "held_classification"}
    gate_routes = {"hold-1": "hold", "hold-2": "hold", "reject": "reject"}

    def batch(cands: list[dict[str, Any]], **kwargs: Any) -> BatchRunReport:
        drafts = []
        for cand in cands[:-1]:  # the last one is not picked by the ranking
            kwargs["fetcher"](cand["canonical_url"])
            status = statuses.get(cand["dedup_key"], "drafted")
            draft = None if status == "rejected" else _draft()
            reason = f"reason leak {cand['title']} {cand['canonical_url']}"
            drafts.append(DraftResult(ok=draft is not None, candidate_key=cand["dedup_key"], status=status,
                                      draft=draft, estimated_cost_usd=0.01, reason=reason))  # fmt: skip
        return BatchRunReport(status="ok", selected_count=len(drafts), drafts=drafts)

    def gate(draft: dict[str, Any], ctx: Any, auto_publish_enabled: bool) -> Any:
        route = gate_routes.get(ctx.key)
        if route is not None:
            return SimpleNamespace(
                passed=False, route=route, risk_tier="reject", violations=["PERIQxA 41% reason leak"]
            )
        return SimpleNamespace(passed=True, route="allow_auto_candidate", risk_tier="low", violations=[])

    def duplicate(conn: Any, cand: dict[str, Any], category: str, today: date, draft: Any) -> Any:
        return DuplicateHit(DUPLICATE_STORY_KEY, (MATCHED_EVENT,)) if cand["dedup_key"] == "duplicate" else None

    marked: list[tuple[str, str | None]] = []
    monkeypatch.setattr(pipeline, "budget_for_today", lambda conn, today: BudgetGuard())
    monkeypatch.setattr(pipeline, "load_new_candidates", lambda conn, limit, today: [dict(c) for c in candidates])
    monkeypatch.setattr(pipeline, "run_editorial_batch", batch)
    monkeypatch.setattr(
        pipeline, "event_context", lambda cand, text, today, needs_manual: SimpleNamespace(key=cand["dedup_key"],
                                                                                           category="clinical")
    )  # fmt: skip
    monkeypatch.setattr(pipeline, "evaluate_event_gate", gate)
    monkeypatch.setattr(pipeline, "check_before_publish", duplicate)
    monkeypatch.setattr(pipeline, "store_event", lambda *args, **kwargs: HELD_EVENT)
    monkeypatch.setattr(pipeline, "apply_review_action", lambda conn, **kwargs: None)
    monkeypatch.setattr(
        pipeline, "mark_candidate", lambda conn, key, status, reason, route=None: marked.append((key, route))
    )
    registry: Any = None
    out = pipeline.draft_and_gate(
        RecordingConn(),
        today=TODAY,
        fetcher=lambda url: b"<p>PERIQxA text</p>",
        model_caller=lambda prompt, schema: ({}, 0.0),
        model_name="test-model",
        flags=NewsroomFlags(collect_enabled=True, draft_enabled=True, auto_publish_enabled=True),
        registry=registry,
    )
    return out, marked


def test_draft_and_gate_counts_reach_the_summary_by_gate_route(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from collections import Counter

    out, marked = _stop_on_every_route(monkeypatch)
    assert out["counts"] == {
        "rejected": 1, "held_classification": 1, "gate_hold": 2, "gate_reject": 1, "held_duplicate": 1,
        "published": 1, "not_selected": 1,
    }  # fmt: skip
    summary = pipeline.run_summary({"today": "2026-12-12", "draft": out}, "ok")
    routes = summary["draft"]["gate_routes"]
    assert routes == {"editorial_reject": 1, "classification_hold": 1, "gate_hold": 2, "gate_reject": 1}
    # The very routes written to app.news_candidates, which /admin/newsroom/ and the alert mail count.
    assert routes == Counter(route for _key, route in marked if route is not None)
    assert sum(routes.values()) == summary["draft"]["held"] + summary["draft"]["rejected"] == 5
    # The duplicate the stage held reaches the summary under its own count, outside the routes (#523).
    assert summary["draft"]["held_duplicate"] == 1
    pipeline._emit_summary(RecordingConn(), summary)
    (line,) = capsys.readouterr().out.splitlines()
    for leaked in LEAKS:
        assert leaked not in line


def test_draft_rejections_keep_candidate_ids_and_route_codes_only(monkeypatch: pytest.MonkeyPatch) -> None:
    out, marked = _stop_on_every_route(monkeypatch)
    # #523: no URL and no reason text; the reason stays in app.news_candidates.rejection_reason.
    assert out["rejections"] == [
        {"candidate": "editorial", "status": "rejected", "route": "editorial_reject"},
        {"candidate": "classified", "status": "held", "route": "classification_hold"},
        {"candidate": "hold-1", "status": "gate_hold", "route": "gate_hold"},
        {"candidate": "hold-2", "status": "gate_hold", "route": "gate_hold"},
        {"candidate": "reject", "status": "gate_reject", "route": "gate_reject"},
        # A held duplicate has no route: its fixed reason code with the matched ids, and the held event (ADR-0049).
        {
            "candidate": "duplicate",
            "status": "held_duplicate",
            "reason": f"duplicate_story_key: event {MATCHED_EVENT}",
            "event": HELD_EVENT,
        },
    ]
    # Each stop names the route mark_candidate wrote for that candidate.
    written = {key: route for key, route in marked if route is not None}
    assert {r["candidate"]: r["route"] for r in out["rejections"] if "route" in r} == written
    text = json.dumps(out["rejections"], ensure_ascii=False)
    for leaked in ("http", "leak.example", "token=abc123", "外洩標題", "PERIQxA", "41%", "reason leak"):
        assert leaked not in text


def test_a_summary_row_that_cannot_be_stored_does_not_stop_the_run(capsys: pytest.CaptureFixture[str]) -> None:
    conn = RecordingConn(fail_on="summary")
    factory, _ = _caller(_draft())
    out = run(conn, flags=NewsroomFlags(), today=TODAY, poll=lambda: [], repo="o/inbox", fetcher=_fetcher,
              model_caller=factory, now=NOW)  # fmt: skip
    assert out["intake"] == "disabled"
    logged = json.loads(capsys.readouterr().out)
    assert logged["summary_row"] == "not stored: RuntimeError" and "secret.example" not in json.dumps(logged)


def test_main_prints_only_the_summary_line(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    import contextlib

    import psycopg

    monkeypatch.setenv(pipeline.DATABASE_ENV, "postgresql://unused")
    monkeypatch.setenv(pipeline.INBOX_REPO_ENV, "o/inbox")
    for flag in ("NEWSROOM_COLLECT_ENABLED", "NEWSROOM_DRAFT_ENABLED", "NEWSROOM_AUTO_PUBLISH_ENABLED"):
        monkeypatch.delenv(flag, raising=False)
    monkeypatch.setattr(psycopg, "connect", lambda *a, **k: contextlib.nullcontext(RecordingConn()))
    locks: list[tuple[str, str]] = []

    @contextlib.contextmanager
    def free_run_lock(url: str, key: str) -> Iterator[bool]:
        # Always free here; the lock against a real database is tested in test_overlap_locks.py (#571).
        locks.append((url, key))
        yield True

    monkeypatch.setattr(pipeline, "try_run_lock", free_run_lock)
    assert pipeline.main() == 0
    assert locks == [("postgresql://unused", pipeline.NEWSROOM_PIPELINE_LOCK)]
    (line,) = capsys.readouterr().out.splitlines()
    assert json.loads(line)["event"] == "run_summary"


needs_db = pytest.mark.skipif(not DB_URL and os.environ.get("GUTHUB_REQUIRE_DB") != "1", reason="no test database")


def _connect():
    if not DB_URL:
        pytest.fail("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    import psycopg

    return psycopg.connect(DB_URL)


@needs_db
def test_shadow_run_stores_a_gated_event_as_a_draft_and_publishes_nothing() -> None:
    issues = [
        {"number": 3, "body": _body(ITEMS), "user": {"login": "radar"}, "author_association": "OWNER"},
        {"number": 4, "body": "no json here", "user": {"login": "radar"}, "author_association": "OWNER"},
        {
            "number": 5,
            "body": _body([], batch_id="radar-test", test_mode=True),
            "user": {"login": "radar"},
            "author_association": "OWNER",
        },
    ]
    factory, calls = _caller(_draft())
    with _connect() as conn, conn.transaction(force_rollback=True):
        out = run(
            conn,
            flags=NewsroomFlags(collect_enabled=True, draft_enabled=True),
            today=TODAY,
            poll=lambda: issues,
            repo="o/inbox",
            fetcher=_fetcher,
            model_caller=factory,
            now=NOW,
        )
        assert out["intake"]["candidates_inserted"] == 2
        assert out["intake"]["outcomes"] == {"ingested": 1, "isolated_test": 1}
        assert len(out["intake"]["invalid"]) == 1

        # The knee study is not colorectal: it is closed without a paid draft.
        assert len(calls) == 1
        assert out["draft"]["counts"] == {"stored_draft": 1, "not_selected": 1}
        assert out["draft"]["rejections"] == []
        event = out["draft"]["events"][0]
        assert event["risk_tier"] == "low" and event["published"] is False

        row = conn.execute(
            "select status, category, evidence_status from app.news_events where id = %s", (event["id"],)
        ).fetchone()
        assert row == ("draft", "trial", "peer_reviewed")
        assert conn.execute("select count(*) from app.public_news_events").fetchone() == (0,)
        assert conn.execute("select verified from app.news_claims").fetchall() == [(True,)]
        assert conn.execute(
            "select domain_slug, is_primary from app.news_event_domains where event_id = %s", (event["id"],)
        ).fetchall() == [("anorectal-diseases", True)]
        statuses = dict(conn.execute("select canonical_url, status from app.news_candidates").fetchall())
        assert statuses == {TRIAL_URL: "drafted", OTHER_URL: "rejected"}

        # A second run of the same inbox is a no-op: nothing is drafted or paid for again.
        again = run(
            conn,
            flags=NewsroomFlags(collect_enabled=True, draft_enabled=True),
            today=TODAY,
            poll=lambda: issues,
            repo="o/inbox",
            fetcher=_fetcher,
            model_caller=factory,
            now=NOW,
        )
        assert again["intake"]["outcomes"] == {"duplicate_noop": 2}
        assert again["draft"]["candidates"] == 0 and len(calls) == 1
        runs = conn.execute("select stage, status from app.news_runs order by started_at, stage").fetchall()
        assert ("draft", "ok") in runs and ("intake", "partial") in runs


@needs_db
def test_auto_publish_flag_publishes_a_passing_event_and_the_gate_blocks_an_invented_number() -> None:
    published_revalidations: list[bool] = []
    with _connect() as conn, conn.transaction(force_rollback=True):
        factory, _ = _caller(_draft())
        out = run(
            conn,
            flags=NewsroomFlags(collect_enabled=True, draft_enabled=True, auto_publish_enabled=True),
            today=TODAY,
            poll=lambda: [
                {"number": 7, "body": _body(ITEMS[:1]), "user": {"login": "radar"}, "author_association": "OWNER"}
            ],
            repo="o/inbox",
            fetcher=_fetcher,
            model_caller=factory,
            revalidate_fn=lambda: published_revalidations.append(True),
            now=NOW,
        )
        event = out["draft"]["events"][0]
        assert event["published"] is True and published_revalidations == [True]
        assert conn.execute("select id, review_status from app.public_news_events").fetchall() == [
            (event["id"], "auto")
        ]

        # A second intake of the same trial is the same story: attach it, do not draft it again.
        noop = run(
            conn,
            flags=NewsroomFlags(collect_enabled=True, draft_enabled=True, auto_publish_enabled=True),
            today=TODAY,
            poll=lambda: [
                {
                    "number": 8,
                    "body": _body([{**ITEMS[0], "external_id": "periqxa-dup"}], batch_id="radar-2"),
                    "user": {"login": "radar"},
                    "author_association": "OWNER",
                }
            ],
            repo="o/inbox",
            fetcher=_fetcher,
            model_caller=factory,
            now=NOW,
        )
        assert noop["draft"]["candidates"] == 0
        assert conn.execute("select count(*) from app.public_news_events").fetchone() == (1,)

        bad, _ = _caller(_draft(numbers="12% 與 41%"))
        other_url = "https://journals.example.org/abscess-b-2026"
        blocked = run(
            conn,
            flags=NewsroomFlags(collect_enabled=True, draft_enabled=True, auto_publish_enabled=True),
            today=TODAY,
            poll=lambda: [
                {
                    "number": 9,
                    "body": _body(
                        [
                            {
                                "external_id": "abscess-b-2026",
                                "title": "XYZ-441 stent for obstructing left-sided colon cancer, a cohort study",
                                "canonical_url": other_url,
                                "event_type": "trial",
                                "published_at": "2026-11-28",
                                "evidence_status": "peer_reviewed",
                                "primary_domain_hint": "anorectal-diseases",
                            }
                        ],
                        batch_id="radar-3",
                    ),
                    "user": {"login": "radar"},
                    "author_association": "OWNER",
                }
            ],
            repo="o/inbox",
            fetcher=lambda url: SOURCE.encode() if url in (TRIAL_URL, other_url) else OTHER_SOURCE.encode(),
            model_caller=bad,
            now=NOW,
        )
        assert blocked["draft"]["counts"] == {"gate_hold": 1}
        (stopped,) = blocked["draft"]["rejections"]
        reason = conn.execute(
            "select status, rejection_reason, dedup_key, gate_route from app.news_candidates"
            " where external_id = 'abscess-b-2026'"
        ).fetchone()
        assert reason is not None and reason[0] == "rejected" and "41" in reason[1]
        # The stage row names the candidate and the route; its URL and the reason stay in app.news_candidates (#523).
        assert stopped == {"candidate": reason[2], "status": "gate_hold", "route": reason[3]}
        assert reason[3] == "gate_hold" and "41" not in json.dumps(stopped) and "http" not in json.dumps(stopped)
        assert conn.execute("select count(*) from app.public_news_events").fetchone() == (1,)


@needs_db
def test_an_outsider_issue_is_skipped_and_a_failed_draft_still_charges_the_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import newsroom.pipeline as pipeline

    def paid_factory():
        def call(prompt: str, schema: dict[str, Any]) -> tuple[dict[str, Any], float]:
            return _draft(), 0.5

        return call, "test-model"

    def db_down(*args: Any, **kwargs: Any) -> str:
        raise RuntimeError("db down")

    with _connect() as conn, conn.transaction(force_rollback=True):
        outsider = run(
            conn,
            flags=NewsroomFlags(collect_enabled=True),
            today=TODAY,
            poll=lambda: [{"number": 9, "body": _body(ITEMS), "author_association": "NONE"}],
            repo="o/inbox",
            fetcher=_fetcher,
            model_caller=paid_factory,
            now=NOW,
        )
        assert outsider["intake"]["candidates_inserted"] == 0
        assert "untrusted author" in outsider["intake"]["invalid"][0]

        # The model was paid, then storing the event failed: the run is still recorded with what it cost.
        monkeypatch.setattr(pipeline, "store_event", db_down)
        with pytest.raises(RuntimeError, match="db down"):
            run(
                conn,
                flags=NewsroomFlags(collect_enabled=True, draft_enabled=True),
                today=TODAY,
                poll=lambda: [{"number": 10, "body": _body(ITEMS[:1]), "author_association": "OWNER"}],
                repo="o/inbox",
                fetcher=_fetcher,
                model_caller=paid_factory,
                now=NOW,
            )
        failed = conn.execute(
            "select estimated_cost_usd, drafts_created from app.news_runs where stage = 'draft' and status = 'failed'"
        ).fetchone()
        assert failed is not None and float(failed[0]) == 0.5 and failed[1] == 1
        assert pipeline.budget_for_today(conn, TODAY).monthly_spent_usd == 0.5
        # The run that raised still left its numbers-only summary. Both runs share this transaction, so their rows
        # carry the same started_at (now() is the transaction's start) and cannot be told apart by ordering on it.
        summaries = conn.execute(
            "select status, summary->'draft'->>'status' from app.news_runs where stage = 'summary'"
            " and started_at = now()"
        ).fetchall()
        assert sorted(summaries) == [("failed", "failed"), ("partial", "disabled")]


@needs_db
def test_a_source_that_cannot_be_fetched_is_logged_with_its_reason() -> None:
    # #336: the first live event stopped here, and the run log only said "rejected: 1".
    def blocked(url: str) -> bytes:
        raise OSError("HTTP 403 Forbidden")

    factory, calls = _caller(_draft())
    with _connect() as conn, conn.transaction(force_rollback=True):
        out = run(
            conn,
            flags=NewsroomFlags(collect_enabled=True, draft_enabled=True),
            today=TODAY,
            poll=lambda: [{"number": 11, "body": _body(ITEMS[:1]), "author_association": "OWNER"}],
            repo="o/inbox",
            fetcher=blocked,
            model_caller=factory,
            now=NOW,
        )
        assert out["draft"]["counts"] == {"rejected": 1} and calls == []
        (stopped,) = out["draft"]["rejections"]
        row = conn.execute(
            "select dedup_key, rejection_reason, gate_route from app.news_candidates where canonical_url = %s",
            (TRIAL_URL,),
        ).fetchone()
        assert row is not None
        # The reason is on the candidate row; the stage row keeps the candidate's key and route only (#523).
        assert "primary source fetch failed" in row[1] and "403" in row[1]
        assert stopped == {"candidate": row[0], "status": "rejected", "route": "editorial_reject"} and row[2] == (
            "editorial_reject"
        )
        assert "403" not in json.dumps(stopped) and "http" not in json.dumps(stopped)


TSCRS_OLD = "https://www.crs.org.tw/zh-tw/news/view-131"
TSCRS_NEW = "https://www.crs.org.tw/zh-tw/news/view-140"


def _society(url: str, title: str) -> Any:
    from newsroom.sources import CandidateEvent, make_dedup_key

    return CandidateEvent(
        source_id="tw-crs-society",
        title=title,
        canonical_url=url,
        event_type="guideline",
        milestone_stage="announcement",
        dedup_key=make_dedup_key(canonical_url=url, event_type="guideline"),
        published_at="2026-11-28",
        geography="taiwan",
    )


def _collector(events: list[Any], *, failing: str | None = None):
    from newsroom.sources import SourceHealth

    def collect():
        health = [SourceHealth(source_id="tw-crs-society", ok=True, items_collected=len(events),
                               last_success_at="2026-11-29T00:00:00+00:00")]  # fmt: skip
        if failing:
            health.append(SourceHealth(source_id=failing, ok=False, last_error="HTTP 401",
                                       last_error_at="2026-11-29T00:00:00+00:00"))  # fmt: skip
        return events, health

    return collect


@needs_db
def test_direct_sources_start_from_a_baseline_and_then_feed_new_items_beside_the_inbox() -> None:
    # N15 #345: the six direct sources were built but never called; every candidate came from the inbox.
    factory, calls = _caller(_draft())
    flags = NewsroomFlags(collect_enabled=True, draft_enabled=False)
    with _connect() as conn, conn.transaction(force_rollback=True):
        conn.execute("update app.news_source_registry set last_success_at = null, last_error = null")
        first = run(
            conn,
            flags=flags,
            today=TODAY,
            poll=lambda: [],
            repo="o/inbox",
            fetcher=_fetcher,
            model_caller=factory,
            collect=_collector([_society(TSCRS_OLD, "大腸直腸外科醫學會年會")], failing="fda-oncology"),
            now=NOW,
        )
        # The first poll lists what was already there: kept as baseline, never drafted.
        assert first["direct"]["sources"]["tw-crs-society"] == {
            "ok": True, "items": 1, "raw": 1, "new": 0, "baseline": 1, "known": 0, "stale": 0, "undated": 0, "undated_allowed": 0,
            "future": 0,
        }  # fmt: skip
        assert first["direct"]["failed"] == ["fda-oncology"]
        assert first["direct"]["sources"]["fda-oncology"]["error"] == "HTTP 401"
        assert conn.execute("select last_error from app.news_source_registry where id = 'fda-oncology'").fetchone() == (
            "HTTP 401",
        )

        # Later: one new society item, the same old one again, and the inbox citing the new item's URL with a slash.
        inbox = [{**ITEMS[0], "external_id": "tscrs-140", "canonical_url": TSCRS_NEW + "/", "title": "TSCRS 指引"}]
        second = run(
            conn,
            flags=flags,
            today=TODAY,
            poll=lambda: [{"number": 21, "body": _body(inbox, batch_id="b-21"), "author_association": "OWNER"}],
            repo="o/inbox",
            fetcher=_fetcher,
            model_caller=factory,
            collect=_collector(
                [_society(TSCRS_OLD, "大腸直腸外科醫學會年會"), _society(TSCRS_NEW, "大腸直腸癌治療共識")]
            ),
            now=NOW,
        )
        assert second["intake"]["candidates_inserted"] == 1
        # Both are known: the old one from the baseline, the new one from the inbox under another spelling.
        assert second["direct"]["sources"]["tw-crs-society"]["known"] == 2
        assert second["direct"]["candidates_inserted"] == 0

        third = run(
            conn,
            flags=flags,
            today=TODAY,
            poll=lambda: [],
            repo="o/inbox",
            fetcher=_fetcher,
            model_caller=factory,
            collect=_collector([_society("https://www.crs.org.tw/zh-tw/news/view-141", "直腸癌新指引")]),
            now=NOW,
        )
        assert third["direct"]["candidates_inserted"] == 1
        row = conn.execute(
            "select status, source_id, raw_metadata->>'evidence_status', raw_metadata->>'geography'"
            " from app.news_candidates where canonical_url = 'https://www.crs.org.tw/zh-tw/news/view-141'"
        ).fetchone()
        assert row == ("new", "tw-crs-society", "guideline", "taiwan")
        assert conn.execute(
            "select status, rejection_reason from app.news_candidates where canonical_url = %s", (TSCRS_OLD,)
        ).fetchone() == ("rejected", pipeline.BASELINE_REASON)
        stages = [r[0] for r in conn.execute("select stage from app.news_runs order by started_at")]
        assert stages.count("collect") == 3
        assert calls == []


@needs_db
def test_a_source_that_listed_nothing_at_first_still_has_its_next_item_drafted() -> None:
    factory, _ = _caller(_draft())
    flags = NewsroomFlags(collect_enabled=True, draft_enabled=False)
    with _connect() as conn, conn.transaction(force_rollback=True):
        conn.execute("update app.news_source_registry set last_success_at = null")
        for events in ([], [_society(TSCRS_NEW, "大腸直腸癌治療共識")]):
            out = run(conn, flags=flags, today=TODAY, poll=lambda: [], repo="o/inbox", fetcher=_fetcher,
                      model_caller=factory, collect=_collector(events), now=NOW)  # fmt: skip
        assert out["direct"]["sources"]["tw-crs-society"]["new"] == 1


@needs_db
def test_direct_sources_that_cannot_start_leave_the_inbox_path_running() -> None:
    def broken():
        raise RuntimeError("registry unavailable")

    factory, _ = _caller(_draft())
    with _connect() as conn, conn.transaction(force_rollback=True):
        out = run(conn, flags=NewsroomFlags(collect_enabled=True, draft_enabled=False), today=TODAY,
                  poll=lambda: [{"number": 22, "body": _body(ITEMS[:1], batch_id="b-22"), "author_association": "OWNER"}],
                  repo="o/inbox", fetcher=_fetcher, model_caller=factory, collect=broken, now=NOW)  # fmt: skip
        assert out["intake"]["candidates_inserted"] == 1
        assert out["direct"] == {"error": "RuntimeError: registry unavailable"}


def test_a_pdf_source_is_drafted_from_its_text(monkeypatch: pytest.MonkeyPatch) -> None:
    import nhi_rules

    monkeypatch.setattr(pipeline, "fetch_primary_source", lambda url: b"%PDF-1.7 binary")
    monkeypatch.setattr(nhi_rules, "pdf_text", lambda body: "9.69 免疫檢查點抑制劑 大腸直腸癌")
    assert pipeline.default_fetcher("https://info.nhi.gov.tw/x.pdf").decode() == "9.69 免疫檢查點抑制劑 大腸直腸癌"
    # A PDF from any other host is never handed to the PDF parser.
    assert pipeline.default_fetcher("https://example.org/x.pdf") == b"%PDF-1.7 binary"
    monkeypatch.setattr(pipeline, "fetch_primary_source", lambda url: b"<html>page</html>")
    assert pipeline.default_fetcher("https://example.org/") == b"<html>page</html>"


@needs_db
def test_a_new_news_source_keeps_recent_items_on_its_first_poll_and_its_evidence_status() -> None:
    from newsroom.pipeline import collect_direct
    from newsroom.sources import CandidateEvent, SourceHealth, make_dedup_key

    def news(url: str, title: str, published: str) -> Any:
        return CandidateEvent(
            source_id="onclive",
            title=title,
            canonical_url=url,
            event_type="regulatory",
            milestone_stage="announcement",
            dedup_key=make_dedup_key(canonical_url=url, event_type="regulatory"),
            published_at=published,
            geography="us",
            raw_metadata={"evidence_status": "press_release"},
        )

    fresh, old = "https://www.onclive.com/view/arr-217-test", "https://www.onclive.com/view/old-test"

    def collect():
        health = [SourceHealth(source_id="onclive", ok=True, items_collected=2,
                               last_success_at="2026-12-04T00:00:00+00:00")]  # fmt: skip
        return [
            news(fresh, "FDA Grants Fast Track Designation to ARR-217 in R/R mCRC", "2026-12-03"),
            news(old, "Medicare coverage update for an older colorectal assay", "2026-11-20"),
        ], health

    with _connect() as conn, conn.transaction(force_rollback=True):
        conn.execute("update app.news_source_registry set last_success_at = null where id = 'onclive'")
        out = collect_direct(conn, collect, date(2026, 12, 4), datetime(2026, 12, 4, 1, 0, tzinfo=UTC))
        assert out["sources"]["onclive"] == {
            "ok": True, "items": 2, "raw": 2, "new": 1, "baseline": 1, "known": 0, "stale": 0, "undated": 0, "undated_allowed": 0,
            "future": 0,
        }  # fmt: skip
        rows = dict(
            conn.execute(
                "select canonical_url, status || ':' || (raw_metadata->>'evidence_status') from app.news_candidates"
                " where canonical_url in (%s, %s)",
                (fresh, old),
            ).fetchall()
        )
        # A Fast Track story is a press release, not an approval, even though its event type is regulatory.
        assert rows == {fresh: "new:press_release", old: "rejected:press_release"}


@needs_db
def test_two_outlets_reporting_arr217_become_one_candidate() -> None:
    from newsroom.pipeline import collect_direct
    from newsroom.sources import CandidateEvent, SourceHealth, make_dedup_key

    def ev(source_id: str, title: str, url: str, published: str = "2026-12-03") -> Any:
        return CandidateEvent(
            source_id=source_id,
            title=title,
            canonical_url=url,
            event_type="regulatory",
            milestone_stage="announcement",
            dedup_key=make_dedup_key(canonical_url=url, event_type="regulatory"),
            published_at=published,
            geography="us",
            raw_metadata={"evidence_status": "press_release"},
        )

    onclive_url = "https://www.onclive.com/view/fda-grants-fast-track-designation-to-arr-217-in-r-r-mcrc"
    targeted_url = "https://www.targetedonc.com/view/arr-217-fast-track-relapsed-mcrc"
    onclive = ev("onclive", "FDA Grants Fast Track Designation to ARR-217 in R/R mCRC", onclive_url)
    targeted = ev(
        "targetedonc",
        "ARR-217 Receives FDA Fast Track Designation in Relapsed Metastatic Colorectal Cancer",
        targeted_url,
        "2026-12-02",
    )

    def collect_both():
        health = [
            SourceHealth(source_id="onclive", ok=True, items_collected=1, last_success_at="2026-12-04T00:00:00+00:00"),
            SourceHealth(
                source_id="targetedonc", ok=True, items_collected=1, last_success_at="2026-12-04T00:00:00+00:00"
            ),
        ]
        return [onclive, targeted], health

    with _connect() as conn, conn.transaction(force_rollback=True):
        conn.execute(
            "update app.news_source_registry set last_success_at = null where id in ('onclive', 'targetedonc')"
        )
        out = collect_direct(conn, collect_both, date(2026, 12, 4), datetime(2026, 12, 4, 1, 0, tzinfo=UTC))
        # One story, two outlets: one new candidate. The earlier Targeted Oncology item is canonical
        # (same authority, earlier date); OncLive is kept as a related URL.
        assert out["candidates_inserted"] == 1
        rows = list(
            conn.execute(
                "select canonical_url, status, raw_metadata from app.news_candidates"
                " where canonical_url in (%s, %s) or raw_metadata->'related_urls' ? %s"
                " or raw_metadata->'related_urls' ? %s",
                (onclive_url, targeted_url, onclive_url, targeted_url),
            ).fetchall()
        )
        assert len(rows) == 1
        url, status, meta = rows[0]
        assert status == "new"
        assert url == targeted_url
        assert onclive_url in (meta or {}).get("related_urls", [])
        assert (meta or {}).get("story_key") == "drug:arr-217|fast-track"


@needs_db
def test_a_news_radar_delivery_is_counted_in_the_summary_and_the_alert_view() -> None:
    from test_newsroom_intake import RADAR_ITEMS, radar_body

    # The radar items are dated 2026-12-05..07, so the run is pinned to the day after the delivery (#462).
    radar_now = datetime(2026, 12, 9, 3, 0, tzinfo=UTC)

    issues = [
        {"number": 31, "body": radar_body(RADAR_ITEMS, batch_id="guthub-radar-2026-12-08-0700"),
         "author_association": "OWNER"},
        {"number": 32, "body": radar_body([], batch_id="guthub-radar-2026-12-08-1200"), "author_association": "MEMBER"},
        {"number": 33, "body": radar_body(RADAR_ITEMS[:1], batch_id="guthub-radar-x"), "author_association": "NONE"},
    ]  # fmt: skip
    factory, calls = _caller(_draft())
    flags = NewsroomFlags(collect_enabled=True, draft_enabled=False)
    with _connect() as conn, conn.transaction(force_rollback=True):
        out = run(conn, flags=flags, today=TODAY, poll=lambda: issues, repo="o/inbox", fetcher=_fetcher,
                  model_caller=factory, now=radar_now)  # fmt: skip
        assert out["summary"]["intake"] == {
            "issues_seen": 3, "issues_untrusted": 1, "issues_invalid": 0, "issues_new": 2, "issues_with_items": 1,
            "items": 3, "items_known": 0, "items_stale": 0, "items_undated": 0, "items_future": 0,
            "candidates_inserted": 3,
        }  # fmt: skip
        assert out["summary"]["status"] == "partial" and out["summary"]["draft"]["status"] == "disabled"
        stored = conn.execute(
            "select summary::text from app.news_runs where stage = 'summary' order by started_at desc limit 1"
        ).fetchone()
        assert stored is not None and "http" not in stored[0] and "Fast Track" not in stored[0]
        # The second delivery of the same inbox is all duplicates: nothing new, so nothing for the alert to see.
        again = run(conn, flags=flags, today=TODAY, poll=lambda: issues, repo="o/inbox", fetcher=_fetcher,
                    model_caller=factory, now=radar_now)  # fmt: skip
        assert again["summary"]["intake"]["issues_new"] == 0 and again["summary"]["intake"]["items"] == 0
        row = conn.execute(
            "select issues_with_items, items, candidates_inserted, draft_status, auto_publish, budget_cap"
            " from app.admin_news_run_summaries order by started_at desc, id limit 2"
        ).fetchall()
        assert sorted(row) == [(0, 0, 0, "disabled", False, "none"), (1, 3, 3, "disabled", False, "none")]
        assert calls == []


@needs_db
def test_held_and_gate_stopped_candidates_are_marked_for_the_admin_list() -> None:
    bad, _ = _caller(_draft(numbers="12% 與 41%"))
    with _connect() as conn, conn.transaction(force_rollback=True):
        out = run(
            conn,
            flags=NewsroomFlags(collect_enabled=True, draft_enabled=True, auto_publish_enabled=True),
            today=TODAY,
            poll=lambda: [{"number": 41, "body": _body(ITEMS), "author_association": "OWNER"}],
            repo="o/inbox",
            fetcher=_fetcher,
            model_caller=bad,
            now=NOW,
        )
        assert out["draft"]["counts"] == {"gate_hold": 1, "not_selected": 1}
        assert out["summary"]["draft"]["held"] == 1
        routes = dict(conn.execute("select canonical_url, gate_route from app.news_candidates").fetchall())
        # The gate's hold is listed; the knee study closed as not selected is not.
        assert routes == {TRIAL_URL: "gate_hold", OTHER_URL: None}
        listed = conn.execute("select canonical_url, gate_route from app.admin_news_gate_queue").fetchall()
        assert listed == [(TRIAL_URL, "gate_hold")]


# --- the gate time (#552) ---------------------------------------------------------------------------------------------

LONG_AGO = datetime(2001, 1, 1, tzinfo=UTC)
MARK_ROUTES = [
    ("rejected", "editorial_reject"),
    ("held", "classification_hold"),
    ("held", "gate_hold"),
    ("rejected", "gate_reject"),
]


def _new_candidate(conn: Any, key: str) -> None:
    conn.execute(
        "insert into app.news_candidates (dedup_key, canonical_url, title, event_type) values (%s, %s, %s, 'trial')",
        (key, f"https://journals.example.org/{key}", key),
    )


def _gate_state(conn: Any, key: str) -> tuple[Any, ...]:
    row = conn.execute(
        "select status, gate_route, gated_at from app.news_candidates where dedup_key = %s", (key,)
    ).fetchone()
    assert row is not None
    return tuple(row)


def _set_gated_at(conn: Any, key: str, at: datetime) -> None:
    """Move gated_at into the past, so a value the next mark keeps is told apart from one it sets to now()."""
    conn.execute("update app.news_candidates set gated_at = %s where dedup_key = %s", (at, key))


def _db_now(conn: Any) -> datetime:
    row = conn.execute("select now()").fetchone()
    assert row is not None
    return row[0]


@needs_db
@pytest.mark.parametrize(("status", "route"), MARK_ROUTES, ids=[route for _, route in MARK_ROUTES])
def test_mark_candidate_sets_gated_at_only_when_turned_held_or_rejected(status: str, route: str) -> None:
    with _connect() as conn, conn.transaction(force_rollback=True):
        now = _db_now(conn)
        _new_candidate(conn, "gated-552")
        assert _gate_state(conn, "gated-552") == ("new", None, None)
        pipeline.mark_candidate(conn, "gated-552", status, "first reason", route)
        assert _gate_state(conn, "gated-552") == (status, route, now)

        # Marked again with the same status and route: the time it was first stopped is kept.
        _set_gated_at(conn, "gated-552", LONG_AGO)
        pipeline.mark_candidate(conn, "gated-552", status, "another reason", route)
        assert _gate_state(conn, "gated-552") == (status, route, LONG_AGO)


@needs_db
def test_mark_candidate_keeps_gated_at_when_the_new_status_is_neither_held_nor_rejected() -> None:
    with _connect() as conn, conn.transaction(force_rollback=True):
        _new_candidate(conn, "gated-552")
        pipeline.mark_candidate(conn, "gated-552", "held", "first reason", "gate_hold")
        _set_gated_at(conn, "gated-552", LONG_AGO)
        pipeline.mark_candidate(conn, "gated-552", "new", None)
        assert _gate_state(conn, "gated-552") == ("new", None, LONG_AGO)


@needs_db
def test_a_held_candidate_rejected_by_another_route_gets_a_new_gated_at() -> None:
    """Condition A of #552: held by classification_hold, then rejected by the gate in a later round."""
    with _connect() as conn, conn.transaction(force_rollback=True):
        now = _db_now(conn)
        _new_candidate(conn, "gated-552")
        pipeline.mark_candidate(conn, "gated-552", "held", "needs a person", "classification_hold")
        _set_gated_at(conn, "gated-552", LONG_AGO)
        pipeline.mark_candidate(conn, "gated-552", "rejected", "an invented number", "gate_reject")
        assert _gate_state(conn, "gated-552") == ("rejected", "gate_reject", now)


@needs_db
def test_a_route_change_with_the_same_status_gets_a_new_gated_at() -> None:
    with _connect() as conn, conn.transaction(force_rollback=True):
        now = _db_now(conn)
        _new_candidate(conn, "gated-552")
        pipeline.mark_candidate(conn, "gated-552", "rejected", "off topic", "editorial_reject")
        _set_gated_at(conn, "gated-552", LONG_AGO)
        pipeline.mark_candidate(conn, "gated-552", "rejected", "an invented number", "gate_reject")
        assert _gate_state(conn, "gated-552") == ("rejected", "gate_reject", now)


@needs_db
def test_a_baseline_candidate_is_inserted_without_a_gated_at() -> None:
    from newsroom.pipeline import collect_direct
    from newsroom.sources import CandidateEvent, SourceHealth, make_dedup_key

    url = "https://www.onclive.com/view/gated-at-552-baseline"
    event = CandidateEvent(
        source_id="onclive",
        title="An old FDA item seen on the first poll",
        canonical_url=url,
        event_type="regulatory",
        milestone_stage="announcement",
        dedup_key=make_dedup_key(canonical_url=url, event_type="regulatory"),
        published_at="2026-11-25",
        raw_metadata={"evidence_status": "press_release"},
    )
    health = [
        SourceHealth(source_id="onclive", ok=True, items_collected=1, last_success_at="2026-12-04T00:00:00+00:00")
    ]
    with _connect() as conn, conn.transaction(force_rollback=True):
        conn.execute("update app.news_source_registry set last_success_at = null where id = 'onclive'")
        out = collect_direct(
            conn, lambda: ([event], health), date(2026, 12, 4), datetime(2026, 12, 4, 1, 0, tzinfo=UTC)
        )
        assert out["sources"]["onclive"]["baseline"] == 1
        row = conn.execute(
            "select status, gate_route, gated_at from app.news_candidates where canonical_url = %s", (url,)
        ).fetchone()
        assert row == ("rejected", None, None)


def test_adr_0048_records_the_gate_time() -> None:
    from pathlib import Path

    adr = Path(__file__).resolve().parent.parent / "docs/adr/0048-newsroom-run-counts-and-staleness-alerts.md"
    text = " ".join(adr.read_text(encoding="utf-8").split())
    assert "### Gate time (#552)" in text
    assert "in the same UPDATE that sets the status" in text
    assert "A change of route alone counts as a new stop" in text
    assert "A NULL row is never counted." in text
    assert "Nothing is backfilled" in text
