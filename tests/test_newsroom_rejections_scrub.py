"""#523: the migration that rewrites stored draft.rejections lists to ids and route codes only. A static check of the
SQL text, then the migration run inside a rolled-back transaction against the test database (skipped without
GUTHUB_TEST_DATABASE_URL unless GUTHUB_REQUIRE_DB=1)."""

import json
import os
import re
from pathlib import Path
from typing import Any, LiteralString, cast

import pytest

MIGRATION = (
    Path(__file__).resolve().parent.parent / "supabase/migrations/20261213010000_newsroom_scrub_draft_rejections.sql"
)


def _code() -> str:
    return re.sub(r"--[^\n]*", "", MIGRATION.read_text(encoding="utf-8")).lower()


def test_the_scrub_migration_only_updates_the_rejections_of_news_runs() -> None:
    code = _code()
    assert not re.search(r"\b(delete|drop|truncate|alter|insert|create|grant|revoke)\b", code)
    assert re.findall(r"\bupdate\s+([\w.]+)", code) == ["app.news_runs"]
    # One assignment, to the rejections path alone: every other summary key is left as it is.
    assert re.findall(r"\bset\s+(\w+)\s*=", code) == ["summary"]
    assert "set summary = jsonb_set(r.summary, '{rejections}', s.rejections)" in code
    # Only rows that hold a rejections array, and only when the rewrite changes something.
    where = code.split("update app.news_runs", 1)[1].split("where", 1)[1]
    assert "jsonb_typeof(r.summary -> 'rejections') = 'array'" in where
    assert "r.summary -> 'rejections' is distinct from s.rejections" in where
    # The rewritten stops carry these keys and nothing else: no url, and no reason outside a held duplicate.
    assert set(re.findall(r"'(\w+)',\s*(?:x\s*->|case\b)", code)) == {"candidate", "status", "route", "reason", "event"}
    assert "'url'" not in code
    assert code.count("'reason', x -> 'reason'") == 1
    assert code.index("when x ->> 'status' = 'held_duplicate'") < code.index("'reason', x -> 'reason'")
    assert code.index("'reason', x -> 'reason'") < code.index("else jsonb_build_object")


# --- Database path -----------------------------------------------------------------------------------------------------

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not DB_URL and os.environ.get("GUTHUB_REQUIRE_DB") != "1", reason="no test database")

URL = "https://leak.example/a?token=abc123"
OLD_STOPS = [
    {"url": URL, "status": "rejected", "reason": "primary source fetch failed: HTTP 403 外洩標題"},
    {"url": URL, "status": "held", "reason": "classification confidence low"},
    {"url": URL, "status": "gate_hold", "reason": "PERIQxA 41% not in the source"},
    {"url": URL, "status": "gate_reject", "reason": "reason leak"},
    {
        "candidate": "evt:dup",
        "status": "held_duplicate",
        "reason": "duplicate_story_key: event 2026-12-01-abc",
        "event": "2026-12-08-held",
    },
]
NEW_STOPS = [
    {"candidate": None, "status": "rejected", "route": "editorial_reject"},
    {"candidate": None, "status": "held", "route": "classification_hold"},
    {"candidate": None, "status": "gate_hold", "route": "gate_hold"},
    {"candidate": None, "status": "gate_reject", "route": "gate_reject"},
    {
        "candidate": "evt:dup",
        "status": "held_duplicate",
        "reason": "duplicate_story_key: event 2026-12-01-abc",
        "event": "2026-12-08-held",
    },
]
OTHER_KEYS: dict[str, Any] = {
    "status": "ok",
    "stopped_reason": None,
    "candidates": 6,
    "drafted": 4,
    "counts": {"rejected": 1, "held_classification": 1, "gate_hold": 1, "gate_reject": 1, "held_duplicate": 1},
    "events": [{"id": "2026-12-08-pub", "risk_tier": "low", "published": True, "display_title": True}],
    "estimated_cost_usd": 0.05,
}


def _connect():
    if not DB_URL:
        pytest.fail("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    import psycopg

    return psycopg.connect(DB_URL)


def _insert(conn: Any, stage: str, summary: dict[str, Any]) -> str:
    from psycopg.types.json import Jsonb

    row = conn.execute(
        "insert into app.news_runs (stage, status, summary) values (%s, 'ok', %s) returning id", (stage, Jsonb(summary))
    ).fetchone()
    assert row is not None
    return str(row[0])


def _row(conn: Any, run_id: str) -> tuple[dict[str, Any], str]:
    row = conn.execute("select summary, ctid::text from app.news_runs where id = %s", (run_id,)).fetchone()
    assert row is not None
    return row[0], row[1]


@needs_db
def test_the_scrub_migration_rewrites_old_rejections_and_leaves_everything_else() -> None:
    sql = cast("LiteralString", MIGRATION.read_text(encoding="utf-8"))
    current = [{"candidate": "evt:new", "status": "gate_hold", "route": "gate_hold"}]
    with _connect() as conn, conn.transaction(force_rollback=True):
        old = _insert(conn, "draft", {**OTHER_KEYS, "rejections": OLD_STOPS})
        new = _insert(conn, "draft", {**OTHER_KEYS, "rejections": current})
        empty = _insert(conn, "draft", {**OTHER_KEYS, "rejections": []})
        summary = _insert(conn, "summary", {"job": "newsroom-pipeline", "draft": {"held_duplicate": 1}})
        untouched = {run_id: _row(conn, run_id) for run_id in (new, empty, summary)}

        conn.execute(sql)
        scrubbed, old_ctid = _row(conn, old)
        assert scrubbed == {**OTHER_KEYS, "rejections": NEW_STOPS}
        text = json.dumps(scrubbed["rejections"], ensure_ascii=False)
        for leaked in ("http", "leak.example", "token=abc123", "403", "外洩標題", "PERIQxA", "41%", "reason leak"):
            assert leaked not in text
        # Rows already in the new shape, with an empty list or with no list at all are not even rewritten.
        assert {run_id: _row(conn, run_id) for run_id in untouched} == untouched

        # Running it again changes no row.
        assert conn.execute(sql).rowcount == 0
        assert _row(conn, old) == (scrubbed, old_ctid)
        assert {run_id: _row(conn, run_id) for run_id in untouched} == untouched
