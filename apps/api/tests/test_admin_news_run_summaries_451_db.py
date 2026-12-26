"""The #451 migration of app.admin_news_run_summaries (no_valid_short_title appended) against the real database.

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

from guthub_api.newsroom_admin import _runs

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)

MIGRATION = (
    Path(__file__).resolve().parents[3]
    / "supabase/migrations/20261226020000_admin_news_run_summaries_no_valid_short_title.sql"
)
MIGRATION_464 = MIGRATION.with_name("20261226030000_admin_news_stale_undated_counts.sql")
VIEW = "app.admin_news_run_summaries"
OLD_COLUMNS = [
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
]
NEW_COLUMNS = [("no_valid_short_title", "integer")]
CLIENT_ROLES = ("anon", "authenticated", "service_role")
STARTED = datetime(2026, 12, 25, 23, 30, tzinfo=UTC)
# Every number differs, so a column that read another column's key would show.
SUMMARY: dict[str, Any] = {
    "job": "newsroom-pipeline",
    "event": "run_summary",
    "status": "ok",
    "auto_publish": 0,
    "intake": {
        "issues_seen": 11,
        "issues_invalid": 12,
        "issues_new": 13,
        "issues_with_items": 14,
        "items": 15,
        "items_known": 16,
        "candidates_inserted": 17,
    },
    "sources_fetched": 18,
    "sources_with_items": 19,
    "draft": {
        "status": "budget_stopped",
        "drafted": 20,
        "published": 21,
        "held": 22,
        "rejected": 23,
        "budget_stopped": 24,
        "budget_cap": "daily_drafts",
        "drafts_today": 25,
    },
}
OLD_VALUES = ("ok", False, *range(11, 20), "budget_stopped", *range(20, 25), "daily_drafts", 25)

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
    # #464 later appended three columns, which create or replace cannot take away. On a database that has them, drop the
    # view first (rolled back with the rest); the file then creates it and states its grants.
    if len(columns(conn)) > len(OLD_COLUMNS + NEW_COLUMNS):
        conn.execute("drop view app.admin_news_run_summaries")
    conn.execute(MIGRATION.read_bytes())


def columns(conn: Conn) -> list[tuple[str, str]]:
    rows = conn.execute(
        "select column_name::text, data_type::text from information_schema.columns"
        " where table_schema = 'app' and table_name = 'admin_news_run_summaries' order by ordinal_position"
    ).fetchall()
    return [(name, kind) for name, kind in rows]


def access(conn: Conn) -> tuple[Any, ...]:
    """The view's reloptions and owner, and whether each client role and guthub_api may select from it."""
    row = conn.execute(
        "select reloptions, relowner::regrole::text from pg_class where oid = %s::regclass", (VIEW,)
    ).fetchone()
    assert row is not None
    roles = [*CLIENT_ROLES, "guthub_api"]
    privileges = [conn.execute("select has_table_privilege(%s, %s, 'select')", (r, VIEW)).fetchone() for r in roles]
    return (*row, *privileges)


def add_run(conn: Conn, summary: Any) -> None:
    conn.execute(
        "insert into app.news_runs (stage, started_at, finished_at, status, summary)"
        " values ('summary', %s, %s, 'ok', %s)",
        (STARTED, STARTED, Jsonb(summary)),
    )


def with_draft(**extra: Any) -> dict[str, Any]:
    return {**SUMMARY, "draft": {**SUMMARY["draft"], **extra}}


def old_values(conn: Conn) -> list[Any]:
    """The columns the view had before #451, except the generated id and started_at."""
    names = ", ".join(name for name, _ in OLD_COLUMNS[2:])
    query = f"select {names} from app.admin_news_run_summaries where started_at = %s"
    return conn.execute(query, (STARTED,)).fetchall()  # pyright: ignore[reportArgumentType, reportCallIssue]


def one(conn: Conn, summary: Any) -> Any:
    """Apply the migration, add one run with this summary and read its whole row; return the new column."""
    apply(conn)
    add_run(conn, summary)
    row = conn.execute("select * from app.admin_news_run_summaries where started_at = %s", (STARTED,)).fetchone()
    assert row is not None
    return row[-1]


# --- no_valid_short_title ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("count", [0, 3, 999999999])
def test_a_count_is_read(db: Conn, count: int) -> None:
    assert one(db, with_draft(no_valid_short_title=count)) == count


def test_a_row_from_before_the_count_reads_as_0(db: Conn) -> None:
    assert one(db, SUMMARY) == 0


@pytest.mark.parametrize(
    "value",
    ["3", "a title", -1, 1.5, True, None, [3], {"n": 3}, 1234567890, 12345678901],
    ids=["digits", "text", "negative", "fraction", "bool", "null", "array", "object", "ten-digits", "eleven-digits"],
)
def test_any_other_value_reads_as_0(db: Conn, value: Any) -> None:
    assert one(db, with_draft(no_valid_short_title=value)) == 0


@pytest.mark.parametrize("draft", ["text", 5, True, None, [], [{"no_valid_short_title": 3}]])
def test_a_draft_that_is_not_an_object_reads_as_0(db: Conn, draft: Any) -> None:
    assert one(db, {**SUMMARY, "draft": draft}) == 0


@pytest.mark.parametrize("summary", [{}, {"no_valid_short_title": 3}, [], [SUMMARY], "text", 5, None])
def test_a_malformed_summary_reads_as_0(db: Conn, summary: Any) -> None:
    assert one(db, summary) == 0


# --- the old columns, grants, idempotence -----------------------------------------------------------------------------


def test_the_old_columns_keep_their_names_types_and_order_and_one_is_appended(db: Conn) -> None:
    before = columns(db)
    assert before[: len(OLD_COLUMNS)] == OLD_COLUMNS
    apply(db)
    assert columns(db) == OLD_COLUMNS + NEW_COLUMNS


def test_the_old_columns_read_the_same_before_and_after(db: Conn) -> None:
    add_run(db, with_draft(no_valid_short_title=3))
    before = old_values(db)
    assert before == [OLD_VALUES]
    apply(db)
    assert old_values(db) == before


def test_reloptions_owner_and_privileges_are_the_same_before_and_after(db: Conn) -> None:
    before = access(db)
    apply(db)
    after = access(db)
    assert after == before
    reloptions, owner, anon, authenticated, service_role, guthub_api = after
    assert (anon, authenticated, service_role, guthub_api) == ((False,), (False,), (False,), (True,))
    assert reloptions is None and owner


def test_guthub_api_can_select_the_new_column(db: Conn) -> None:
    apply(db)
    add_run(db, with_draft(no_valid_short_title=3))
    db.execute("set local role guthub_api")
    row = db.execute(
        "select no_valid_short_title from app.admin_news_run_summaries where started_at = %s", (STARTED,)
    ).fetchone()
    assert row == (3,)


def test_the_admin_read_returns_the_count_as_guthub_api(db: Conn) -> None:
    """newsroom_admin._runs(), the daily check's read: 0 for a row without the key, the count for one with it."""
    apply(db)
    # #618 later appended future_items to app.admin_news_source_runs, which the #464 file's create or replace cannot
    # take away. Drop that view first (rolled back with the rest); the #464 file creates it again with its grants.
    db.execute("drop view if exists app.admin_news_source_runs")
    db.execute(MIGRATION_464.read_bytes())  # _runs() also reads the columns #464 appended
    add_run(db, SUMMARY)
    add_run(db, with_draft(no_valid_short_title=3))
    db.execute("set local role guthub_api")
    runs = [r for r in _runs(db.cursor(row_factory=dict_row), STARTED) if r.started_at == STARTED]
    assert sorted(r.no_valid_short_title for r in runs) == [0, 3]
    # Apart from the count the two runs read the same, so nothing evaluate() looks at has moved.
    first, second = (replace(r, no_valid_short_title=0) for r in runs)
    assert first == second


def test_the_migration_applies_twice_and_changes_no_data(db: Conn) -> None:
    def snapshot() -> list[Any]:
        return db.execute("select to_jsonb(t) from app.news_runs t order by t.id").fetchall()

    add_run(db, with_draft(no_valid_short_title=3))
    before = snapshot()
    apply(db)
    apply(db)
    assert snapshot() == before
    assert columns(db) == OLD_COLUMNS + NEW_COLUMNS
