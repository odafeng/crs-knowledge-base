"""The #464 migration (skip counts appended to the two admin Newsroom views) against the real database.

Each test opens one transaction on the test database as its owner, seeds summary rows, runs the migration file exactly as
it is on disk and rolls everything back at the end, so the database is left as it was whether or not it already had the
migration. Needs GUTHUB_TEST_DATABASE_URL; skips without it unless GUTHUB_REQUIRE_DB=1.
"""

import os
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from guthub_api.newsroom_admin import _runs, evaluate

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)

MIGRATION = (
    Path(__file__).resolve().parents[3] / "supabase/migrations/20261226030000_admin_news_stale_undated_counts.sql"
)
SOURCE_RUNS = "admin_news_source_runs"
RUN_SUMMARIES = "admin_news_run_summaries"
VIEWS = [SOURCE_RUNS, RUN_SUMMARIES]
OLD_COLUMNS = {
    SOURCE_RUNS: [
        ("run_id", "uuid"),
        ("started_at", "timestamp with time zone"),
        ("run_status", "text"),
        ("direct_setup_failed", "boolean"),
        ("source_id", "text"),
        ("fetched", "boolean"),
        ("parsed_items", "integer"),
        ("new_items", "integer"),
        ("baseline_items", "integer"),
        ("known_items", "integer"),
        ("source_name", "text"),
        ("source_type", "text"),
        ("raw_items", "integer"),
        ("dropped", "jsonb"),
    ],
    RUN_SUMMARIES: [
        ("id", "uuid"),
        ("started_at", "timestamp with time zone"),
        ("status", "text"),
        ("auto_publish", "boolean"),
        ("issues_seen", "integer"),
        ("issues_invalid", "integer"),
        ("issues_new", "integer"),
        ("issues_with_items", "integer"),
        ("items", "integer"),
        ("items_known", "integer"),
        ("candidates_inserted", "integer"),
        ("sources_fetched", "integer"),
        ("sources_with_items", "integer"),
        ("draft_status", "text"),
        ("drafted", "integer"),
        ("published", "integer"),
        ("held", "integer"),
        ("rejected", "integer"),
        ("budget_stopped", "integer"),
        ("budget_cap", "text"),
        ("drafts_today", "integer"),
        ("no_valid_short_title", "integer"),
    ],
}
NEW_COLUMNS = {
    SOURCE_RUNS: [("stale_items", "integer"), ("undated_items", "integer")],
    RUN_SUMMARIES: [("items_stale", "integer"), ("items_undated", "integer"), ("items_future", "integer")],
}
SOURCE_KEYS = ("stale", "undated")
INBOX_KEYS = ("items_stale", "items_undated", "items_future")
CLIENT_ROLES = ("anon", "authenticated", "service_role")
STARTED = datetime(2026, 12, 25, 23, 30, tzinfo=UTC)
SOURCE = "sh464-src"
DROPPED = {"invalid": 0, "not_crc": 30, "not_research": 0, "no_abstract": 0}
# Every number differs, so a column that read another column's key would show. No skip counts: a row from before them.
ENTRY: dict[str, Any] = {"fetched": 1, "raw": 31, "parsed": 32, "new": 33, "baseline": 34, "known": 35}
INTAKE: dict[str, Any] = {
    "issues_seen": 11,
    "issues_invalid": 12,
    "issues_new": 13,
    "issues_with_items": 14,
    "items": 15,
    "items_known": 16,
    "candidates_inserted": 17,
}
SUMMARY: dict[str, Any] = {
    "job": "newsroom-pipeline",
    "event": "run_summary",
    "status": "ok",
    "auto_publish": 0,
    "intake": INTAKE,
    "sources": {SOURCE: {**ENTRY, "dropped": DROPPED}},
    "sources_fetched": 18,
    "sources_with_items": 19,
    "direct_setup_failed": 0,
    "draft": {
        "status": "budget_stopped",
        "drafted": 20,
        "published": 21,
        "held": 22,
        "rejected": 23,
        "budget_stopped": 24,
        "budget_cap": "daily_drafts",
        "drafts_today": 25,
        "no_valid_short_title": 26,
    },
}
# The columns after the generated id and started_at.
OLD_VALUES = {
    SOURCE_RUNS: ("ok", False, SOURCE, True, 32, 33, 34, 35, None, None, 31, DROPPED),
    RUN_SUMMARIES: ("ok", False, *range(11, 20), "budget_stopped", *range(20, 25), "daily_drafts", 25, 26),
}
BAD_VALUES = ["3", "text", -1, 1.5, True, None, [3], {"n": 3}, 1234567890, 12345678901]
BAD_IDS = ["digits", "text", "negative", "fraction", "bool", "null", "array", "object", "ten-digits", "eleven-digits"]

type Conn = psycopg.Connection[Any]


@pytest.fixture
def db() -> Iterator[Conn]:
    """One transaction on the test database that is always rolled back."""
    assert DB_URL
    conn = psycopg.connect(DB_URL)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


def apply(conn: Conn) -> None:
    # #618 later appended future_items to app.admin_news_source_runs, which create or replace cannot take away. On a
    # database that has it, drop that view first (rolled back with the rest); the file then creates it and states its
    # grants.
    if len(columns(conn, SOURCE_RUNS)) > len(OLD_COLUMNS[SOURCE_RUNS] + NEW_COLUMNS[SOURCE_RUNS]):
        conn.execute("drop view app.admin_news_source_runs")
    conn.execute(MIGRATION.read_bytes())


def columns(conn: Conn, view: str) -> list[tuple[str, str]]:
    rows = conn.execute(
        "select column_name::text, data_type::text from information_schema.columns"
        " where table_schema = 'app' and table_name = %s order by ordinal_position",
        (view,),
    ).fetchall()
    return [(name, kind) for name, kind in rows]


def access(conn: Conn, view: str) -> tuple[Any, ...]:
    """The view's reloptions and owner, and whether each client role and guthub_api may select from it."""
    name = f"app.{view}"
    row = conn.execute(
        "select reloptions, relowner::regrole::text from pg_class where oid = %s::regclass", (name,)
    ).fetchone()
    assert row is not None
    roles = [*CLIENT_ROLES, "guthub_api"]
    privileges = [conn.execute("select has_table_privilege(%s, %s, 'select')", (r, name)).fetchone() for r in roles]
    return (*row, *privileges)


def add_run(conn: Conn, summary: Any) -> None:
    conn.execute(
        "insert into app.news_runs (stage, started_at, finished_at, status, summary)"
        " values ('summary', %s, %s, 'ok', %s)",
        (STARTED, STARTED, Jsonb(summary)),
    )


def with_source(**extra: Any) -> dict[str, Any]:
    return {**SUMMARY, "sources": {SOURCE: {**ENTRY, "dropped": DROPPED, **extra}}}


def with_intake(**extra: Any) -> dict[str, Any]:
    return {**SUMMARY, "intake": {**INTAKE, **extra}}


def read(conn: Conn, view: str, names: list[tuple[str, str]]) -> list[Any]:
    """These columns of the seeded runs' rows."""
    query = f"select {', '.join(name for name, _ in names)} from app.{view} where started_at = %s"
    return conn.execute(query, (STARTED,)).fetchall()  # pyright: ignore[reportArgumentType, reportCallIssue]


def new_values(conn: Conn, view: str, summary: Any) -> list[Any]:
    """Apply the migration, add one run with this summary and read the view's new columns."""
    apply(conn)
    add_run(conn, summary)
    return read(conn, view, NEW_COLUMNS[view])


# --- app.admin_news_source_runs ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("counts", [(0, 0), (4, 3), (999999999, 1)])
def test_a_sources_counts_are_read(db: Conn, counts: tuple[int, int]) -> None:
    summary = with_source(**dict(zip(SOURCE_KEYS, counts, strict=True)))
    assert new_values(db, SOURCE_RUNS, summary) == [counts]


def test_a_source_entry_from_before_the_counts_reads_as_0(db: Conn) -> None:
    assert new_values(db, SOURCE_RUNS, SUMMARY) == [(0, 0)]


@pytest.mark.parametrize("value", BAD_VALUES, ids=BAD_IDS)
@pytest.mark.parametrize("key", SOURCE_KEYS)
def test_any_other_source_value_reads_as_0_and_leaves_the_other_count(db: Conn, key: str, value: Any) -> None:
    expected = tuple(0 if k == key else 7 for k in SOURCE_KEYS)
    assert new_values(db, SOURCE_RUNS, with_source(**{**dict.fromkeys(SOURCE_KEYS, 7), key: value})) == [expected]


def test_a_source_entry_that_is_not_an_object_never_makes_the_view_raise(db: Conn) -> None:
    """Such an entry has no row, as before; the valid source beside it is still read."""
    bad = {"sh464-a": 5, "sh464-b": "text", "sh464-c": None, "sh464-d": [{"stale": 3}], "sh464-e": True}
    summary = {**SUMMARY, "sources": {**bad, SOURCE: {**ENTRY, "stale": 4, "undated": 3}}}
    assert new_values(db, SOURCE_RUNS, summary) == [(4, 3)]


@pytest.mark.parametrize("sources", ["text", 5, True, None, [], [{"stale": 3}]])
def test_sources_that_are_not_an_object_give_no_rows(db: Conn, sources: Any) -> None:
    assert new_values(db, SOURCE_RUNS, {**SUMMARY, "sources": sources}) == []


# --- app.admin_news_run_summaries -------------------------------------------------------------------------------------


@pytest.mark.parametrize("counts", [(0, 0, 0), (4, 3, 2), (999999999, 1, 5)])
def test_the_inbox_counts_are_read(db: Conn, counts: tuple[int, int, int]) -> None:
    summary = with_intake(**dict(zip(INBOX_KEYS, counts, strict=True)))
    assert new_values(db, RUN_SUMMARIES, summary) == [counts]


def test_a_run_from_before_the_inbox_counts_reads_as_0(db: Conn) -> None:
    assert new_values(db, RUN_SUMMARIES, SUMMARY) == [(0, 0, 0)]


@pytest.mark.parametrize("value", BAD_VALUES, ids=BAD_IDS)
@pytest.mark.parametrize("key", INBOX_KEYS)
def test_any_other_inbox_value_reads_as_0_and_leaves_the_other_counts(db: Conn, key: str, value: Any) -> None:
    expected = tuple(0 if k == key else 7 for k in INBOX_KEYS)
    assert new_values(db, RUN_SUMMARIES, with_intake(**{**dict.fromkeys(INBOX_KEYS, 7), key: value})) == [expected]


@pytest.mark.parametrize("intake", ["text", 5, True, None, [], [{"items_stale": 3}]])
def test_an_intake_that_is_not_an_object_reads_as_0(db: Conn, intake: Any) -> None:
    assert new_values(db, RUN_SUMMARIES, {**SUMMARY, "intake": intake}) == [(0, 0, 0)]


@pytest.mark.parametrize("summary", [{}, {"items_stale": 3}, [], [SUMMARY], "text", 5, None])
def test_a_malformed_summary_reads_as_0(db: Conn, summary: Any) -> None:
    assert new_values(db, RUN_SUMMARIES, summary) == [(0, 0, 0)]


def test_the_admin_read_returns_the_inbox_counts_as_guthub_api_and_no_alert_changes(db: Conn) -> None:
    """newsroom_admin._runs(): 0 for a row without the keys, the counts for one with them; evaluate() reads neither."""
    apply(db)
    add_run(db, SUMMARY)
    add_run(db, with_intake(items_stale=4, items_undated=3, items_future=2))
    db.execute("set local role guthub_api")
    runs = [r for r in _runs(db.cursor(row_factory=dict_row), STARTED) if r.started_at == STARTED]
    assert sorted((r.items_stale, r.items_undated, r.items_future) for r in runs) == [(0, 0, 0), (4, 3, 2)]
    without = [replace(r, items_stale=0, items_undated=0, items_future=0) for r in runs]
    assert without[0] == without[1]
    alerts = [evaluate(rs, events_published=0, held=0, rejected=0, now=STARTED) for rs in (runs, without)]
    assert alerts[0] == alerts[1]


# --- the old columns, grants, idempotence -----------------------------------------------------------------------------


@pytest.mark.parametrize("view", VIEWS)
def test_the_old_columns_keep_their_names_types_and_order_and_the_new_are_appended(db: Conn, view: str) -> None:
    before = columns(db, view)
    assert before[: len(OLD_COLUMNS[view])] == OLD_COLUMNS[view]
    apply(db)
    assert columns(db, view) == OLD_COLUMNS[view] + NEW_COLUMNS[view]


@pytest.mark.parametrize("view", VIEWS)
def test_the_old_columns_read_the_same_before_and_after(db: Conn, view: str) -> None:
    add_run(db, SUMMARY)
    before = read(db, view, OLD_COLUMNS[view][2:])
    assert before == [OLD_VALUES[view]]
    apply(db)
    assert read(db, view, OLD_COLUMNS[view][2:]) == before


@pytest.mark.parametrize("view", VIEWS)
def test_reloptions_owner_and_privileges_are_the_same_before_and_after(db: Conn, view: str) -> None:
    before = access(db, view)
    apply(db)
    after = access(db, view)
    assert after == before
    reloptions, owner, anon, authenticated, service_role, guthub_api = after
    assert (anon, authenticated, service_role, guthub_api) == ((False,), (False,), (False,), (True,))
    assert reloptions is None and owner


def test_guthub_api_can_select_the_new_columns(db: Conn) -> None:
    apply(db)
    summary = {**with_source(stale=4, undated=3), "intake": {**INTAKE, "items_stale": 5, "items_undated": 6}}
    add_run(db, summary)
    db.execute("set local role guthub_api")
    assert read(db, SOURCE_RUNS, NEW_COLUMNS[SOURCE_RUNS]) == [(4, 3)]
    assert read(db, RUN_SUMMARIES, NEW_COLUMNS[RUN_SUMMARIES]) == [(5, 6, 0)]


def test_the_migration_applies_twice_and_changes_no_data(db: Conn) -> None:
    def snapshot() -> list[Any]:
        return [
            db.execute("select to_jsonb(t) from app.news_runs t order by t.id").fetchall(),
            db.execute("select to_jsonb(t) from app.news_source_registry t order by t.id").fetchall(),
        ]

    add_run(db, with_source(stale=4, undated=3))
    before = snapshot()
    apply(db)
    apply(db)
    assert snapshot() == before
    for view in VIEWS:
        assert columns(db, view) == OLD_COLUMNS[view] + NEW_COLUMNS[view]
