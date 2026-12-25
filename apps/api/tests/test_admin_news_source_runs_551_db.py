"""The #551 migration of app.admin_news_source_runs (raw_items and dropped appended) against the real database.

Each test opens one transaction on the test database as its owner, seeds summary rows, runs the migration file exactly as
it is on disk and rolls everything back at the end, so the database is left as it was whether or not it already had the
migration. Needs GUTHUB_TEST_DATABASE_URL; skips without it unless GUTHUB_REQUIRE_DB=1.
"""

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)

MIGRATION = (
    Path(__file__).resolve().parents[3] / "supabase/migrations/20261216020000_admin_news_source_runs_raw_dropped.sql"
)
VIEW = "app.admin_news_source_runs"
OLD_COLUMNS = [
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
]
NEW_COLUMNS = [("raw_items", "integer"), ("dropped", "jsonb")]
CLIENT_ROLES = ("anon", "authenticated", "service_role")
STARTED = datetime(2026, 12, 15, 23, 30, tzinfo=UTC)
DROPPED = {"invalid": 0, "not_crc": 30, "not_research": 0, "no_abstract": 0}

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
    # #464 later appended two columns, which create or replace cannot take away. On a database that has them, drop the
    # view first (rolled back with the rest); the file then creates it and states its grants.
    if len(columns(conn)) > len(OLD_COLUMNS + NEW_COLUMNS):
        conn.execute("drop view app.admin_news_source_runs")
    conn.execute(MIGRATION.read_bytes())


def columns(conn: Conn) -> list[tuple[str, str]]:
    rows = conn.execute(
        "select column_name::text, data_type::text from information_schema.columns"
        " where table_schema = 'app' and table_name = 'admin_news_source_runs' order by ordinal_position"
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


def add_run(conn: Conn, sources: Any) -> None:
    summary = {"job": "newsroom-pipeline", "event": "run_summary", "status": "ok", "sources": sources}
    conn.execute(
        "insert into app.news_runs (stage, started_at, finished_at, status, summary)"
        " values ('summary', %s, %s, 'ok', %s)",
        (STARTED, STARTED, Jsonb(summary)),
    )


def entry(**extra: Any) -> dict[str, Any]:
    return {"fetched": 1, "parsed": 0, "new": 0, "baseline": 0, "known": 0, **extra}


def read(conn: Conn, source_id: str) -> tuple[Any, Any]:
    row = conn.execute(
        "select raw_items, dropped from app.admin_news_source_runs where source_id = %s and started_at = %s",
        (source_id, STARTED),
    ).fetchone()
    assert row is not None
    return row[0], row[1]


def one(conn: Conn, **extra: Any) -> tuple[Any, Any]:
    """Apply the migration, add one run listing sh551-src with these keys, and read the two new columns back."""
    apply(conn)
    add_run(conn, {"sh551-src": entry(**extra)})
    return read(conn, "sh551-src")


# --- raw_items --------------------------------------------------------------------------------------------------------


def test_raw_items_is_null_when_the_key_is_missing(db: Conn) -> None:
    assert one(db)[0] is None


def test_raw_items_is_0_when_raw_is_0(db: Conn) -> None:
    assert one(db, raw=0)[0] == 0


def test_raw_items_reads_a_count(db: Conn) -> None:
    assert one(db, raw=30) == (30, None)


def test_a_negative_raw_is_null(db: Conn) -> None:
    assert one(db, raw=-1)[0] is None


def test_a_fractional_raw_is_null(db: Conn) -> None:
    assert one(db, raw=1.5)[0] is None


def test_a_string_raw_is_null(db: Conn) -> None:
    assert one(db, raw="30")[0] is None


@pytest.mark.parametrize(
    "raw", [12345678901, True, None, [3], {"n": 3}], ids=["eleven-digits", "bool", "null", "list", "object"]
)
def test_any_other_raw_is_null(db: Conn, raw: Any) -> None:
    assert one(db, raw=raw)[0] is None


# --- dropped ----------------------------------------------------------------------------------------------------------


def test_dropped_reads_whitelisted_counts(db: Conn) -> None:
    assert one(db, raw=30, dropped=DROPPED) == (30, DROPPED)


def test_an_empty_dropped_object_reads_as_it_is(db: Conn) -> None:
    assert one(db, raw=0, dropped={}) == (0, {})


def test_dropped_is_null_when_the_key_is_missing(db: Conn) -> None:
    assert one(db, raw=30)[1] is None


def test_a_reason_outside_the_whitelist_makes_dropped_null(db: Conn) -> None:
    assert one(db, raw=33, dropped={**DROPPED, "duplicate": 3})[1] is None


def test_a_string_count_makes_dropped_null(db: Conn) -> None:
    assert one(db, raw=30, dropped={**DROPPED, "not_crc": "30"})[1] is None


def test_a_negative_count_makes_dropped_null(db: Conn) -> None:
    assert one(db, raw=30, dropped={**DROPPED, "invalid": -1})[1] is None


def test_a_fractional_count_makes_dropped_null(db: Conn) -> None:
    assert one(db, raw=30, dropped={**DROPPED, "not_crc": 29.5})[1] is None


@pytest.mark.parametrize(
    "count", [True, None, [1], {"n": 1}, 12345678901], ids=["bool", "null", "list", "object", "eleven-digits"]
)
def test_any_other_count_makes_dropped_null(db: Conn, count: Any) -> None:
    assert one(db, raw=30, dropped={**DROPPED, "not_crc": count})[1] is None


@pytest.mark.parametrize(
    "dropped", [[30], "not_crc", 30, True, None], ids=["array", "string", "number", "bool", "null"]
)
def test_a_dropped_that_is_not_an_object_is_null(db: Conn, dropped: Any) -> None:
    assert one(db, raw=30, dropped=dropped)[1] is None


def test_malformed_rows_never_make_the_view_raise_and_old_columns_read_as_before(db: Conn) -> None:
    apply(db)
    add_run(
        db,
        {
            "sh551-a": {"fetched": "1", "parsed": -1, "new": 1.5, "raw": "x", "dropped": {"not_crc": {"deep": [1]}}},
            "sh551-b": {"fetched": 1, "parsed": 4, "new": 2, "baseline": 1, "known": 1, "raw": 9, "dropped": "{}"},
            "sh551-scalar": 5,
            "Not A Source": {"raw": 3},
        },
    )
    rows = db.execute(
        "select source_id, fetched, parsed_items, new_items, baseline_items, known_items, raw_items, dropped"
        " from app.admin_news_source_runs where started_at = %s order by source_id",
        (STARTED,),
    ).fetchall()
    assert rows == [("sh551-a", False, 0, 0, 0, 0, None, None), ("sh551-b", True, 4, 2, 1, 1, 9, None)]


# --- shape, grants, idempotence ---------------------------------------------------------------------------------------


def test_the_old_columns_keep_their_names_types_and_order_and_two_are_appended(db: Conn) -> None:
    before = columns(db)
    assert before[: len(OLD_COLUMNS)] == OLD_COLUMNS
    apply(db)
    assert columns(db) == OLD_COLUMNS + NEW_COLUMNS


def test_reloptions_and_client_role_privileges_are_the_same_before_and_after(db: Conn) -> None:
    """Quincy's condition 2: replacing the view changes neither its options nor who may read it; anon may not."""
    before = access(db)
    apply(db)
    after = access(db)
    assert after == before
    reloptions, owner, anon, authenticated, service_role, guthub_api = after
    assert (anon, authenticated, service_role, guthub_api) == ((False,), (False,), (False,), (True,))
    assert reloptions is None and owner


def test_guthub_api_can_still_select_the_new_columns(db: Conn) -> None:
    apply(db)
    add_run(db, {"sh551-src": entry(raw=30, dropped=DROPPED)})
    db.execute("set local role guthub_api")
    row = db.execute(
        "select raw_items, dropped from app.admin_news_source_runs where source_id = 'sh551-src'"
    ).fetchone()
    assert row == (30, DROPPED)


def test_the_migration_applies_twice_and_changes_no_data(db: Conn) -> None:
    def snapshot() -> list[Any]:
        return [
            db.execute(
                "select coalesce(jsonb_agg(to_jsonb(t) order by t::text), '[]') from app.news_runs t"
            ).fetchone(),
            db.execute(
                "select coalesce(jsonb_agg(to_jsonb(t) order by t::text), '[]') from app.news_source_registry t"
            ).fetchone(),
            db.execute(
                "select coalesce(jsonb_agg(to_jsonb(t) order by t::text), '[]') from app.newsroom_alert_mail t"
            ).fetchone(),
        ]

    before = snapshot()
    apply(db)
    apply(db)
    assert snapshot() == before
    assert columns(db) == OLD_COLUMNS + NEW_COLUMNS
