"""The #552 migration (app.news_candidates.gated_at, appended to app.admin_news_gate_queue) against the real database.

Each test opens one transaction on the test database as its owner, runs the migration file exactly as it is on disk and
rolls everything back at the end, so the database is left as it was. Needs GUTHUB_TEST_DATABASE_URL; skips without it
unless GUTHUB_REQUIRE_DB=1.
"""

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)

MIGRATION = Path(__file__).resolve().parents[3] / "supabase/migrations/20261216030000_news_candidates_gated_at.sql"
VIEW = "app.admin_news_gate_queue"
# The view as 20261208030000_newsroom_run_summary_alerts.sql created it.
OLD_COLUMNS = [
    ("id", "uuid"),
    ("source_id", "text"),
    ("title", "text"),
    ("canonical_url", "text"),
    ("event_type", "text"),
    ("status", "text"),
    ("gate_route", "text"),
    ("rejection_reason", "text"),
    ("created_at", "timestamp with time zone"),
    ("updated_at", "timestamp with time zone"),
]
NEW_COLUMN = ("gated_at", "timestamp with time zone")
CLIENT_ROLES = ("anon", "authenticated", "service_role")
UPDATED = datetime(2026, 12, 10, 1, 0, tzinfo=UTC)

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
    conn.execute(MIGRATION.read_bytes())


def view_columns(conn: Conn) -> list[tuple[str, str]]:
    rows = conn.execute(
        "select column_name::text, data_type::text from information_schema.columns"
        " where table_schema = 'app' and table_name = 'admin_news_gate_queue' order by ordinal_position"
    ).fetchall()
    return [(name, kind) for name, kind in rows]


def access(conn: Conn) -> tuple[Any, ...]:
    """The view's reloptions, and whether each client role and guthub_api may select from it."""
    row = conn.execute("select reloptions from pg_class where oid = %s::regclass", (VIEW,)).fetchone()
    assert row is not None
    roles = [*CLIENT_ROLES, "guthub_api"]
    privileges = [conn.execute("select has_table_privilege(%s, %s, 'select')", (r, VIEW)).fetchone() for r in roles]
    return (row[0], *privileges)


def add_candidate(conn: Conn, key: str, status: str, route: str | None) -> None:
    conn.execute(
        "insert into app.news_candidates (dedup_key, canonical_url, title, event_type, status, gate_route, updated_at)"
        " values (%s, %s, 'gated-at test', 'trial', %s, %s, %s)",
        (f"gated-at-552:{key}", f"https://example.test/gated-at-552/{key}", status, route, UPDATED),
    )


def test_gated_at_is_a_nullable_timestamptz_without_a_default(db: Conn) -> None:
    apply(db)
    row = db.execute(
        "select data_type::text, is_nullable::text, column_default from information_schema.columns"
        " where table_schema = 'app' and table_name = 'news_candidates' and column_name = 'gated_at'"
    ).fetchone()
    assert row == ("timestamp with time zone", "YES", None)


def test_rows_that_exist_when_the_migration_runs_keep_gated_at_null(db: Conn) -> None:
    """Nothing is backfilled: drop the column (and with it the view), run the file again, read the rows back."""
    add_candidate(db, "held", "held", "classification_hold")
    add_candidate(db, "rejected", "rejected", "gate_reject")
    add_candidate(db, "baseline", "rejected", None)
    db.execute("alter table app.news_candidates drop column gated_at cascade")
    assert db.execute("select to_regclass(%s)", (VIEW,)).fetchone() == (None,)
    apply(db)
    rows = db.execute(
        "select dedup_key, gated_at, updated_at from app.news_candidates where dedup_key like 'gated-at-552:%'"
        " order by dedup_key"
    ).fetchall()
    assert rows == [
        ("gated-at-552:baseline", None, UPDATED),
        ("gated-at-552:held", None, UPDATED),
        ("gated-at-552:rejected", None, UPDATED),
    ]
    assert view_columns(db) == [*OLD_COLUMNS, NEW_COLUMN]
    # The view the file created reads the rows, and the grants it re-states are the only ones there are.
    listed = db.execute(
        "select title, gated_at from app.admin_news_gate_queue where canonical_url like 'https://example.test/gated-at-552/%'"
    ).fetchall()
    assert listed == [("gated-at test", None), ("gated-at test", None)]
    assert access(db) == (None, (False,), (False,), (False,), (True,))


def test_the_old_columns_keep_their_names_types_and_order_and_gated_at_is_appended(db: Conn) -> None:
    apply(db)
    columns = view_columns(db)
    assert columns[:10] == OLD_COLUMNS
    assert columns[10] == NEW_COLUMN and len(columns) == 11


def test_the_view_has_no_options_and_only_guthub_api_may_read_it(db: Conn) -> None:
    apply(db)
    reloptions, anon, authenticated, service_role, guthub_api = access(db)
    assert reloptions is None
    assert (anon, authenticated, service_role, guthub_api) == ((False,), (False,), (False,), (True,))


def test_guthub_api_can_select_gated_at_but_not_the_table(db: Conn) -> None:
    apply(db)
    add_candidate(db, "listed", "held", "gate_hold")
    db.execute("update app.news_candidates set gated_at = %s where dedup_key = 'gated-at-552:listed'", (UPDATED,))
    db.execute("set local role guthub_api")
    row = db.execute(
        "select gated_at from app.admin_news_gate_queue where canonical_url = 'https://example.test/gated-at-552/listed'"
    ).fetchone()
    assert row == (UPDATED,)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        db.execute("select gated_at from app.news_candidates")


def test_the_migration_applies_twice_and_changes_no_data(db: Conn) -> None:
    add_candidate(db, "twice", "held", "classification_hold")

    def snapshot() -> Any:
        return db.execute(
            "select coalesce(jsonb_agg(to_jsonb(t) order by t.id), '[]') from app.news_candidates t"
        ).fetchone()

    before = snapshot()
    apply(db)
    apply(db)
    assert snapshot() == before
    assert view_columns(db) == [*OLD_COLUMNS, NEW_COLUMN]
