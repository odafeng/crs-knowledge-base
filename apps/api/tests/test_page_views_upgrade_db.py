"""The page-view hardening migration (ADR-0055) on a database still in the #480 shape, holding what #480 could store.

Each test creates a throwaway database next to the test database (as scripts/assert-db-catalog.test.sh does), gives it
only the app schema and the original page-view migration, stores rows the way the #480 endpoint could, then applies
20261212010000_page_views_hardening.sql in one transaction, as supabase db push does. The rest of the migrations are
left out: they need Supabase's own schemas, which a new database does not have, and none of them touch page views.

Needs GUTHUB_TEST_DATABASE_URL with a role that may create databases; skips without it unless GUTHUB_REQUIRE_DB=1.
"""

import os
import re
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from psycopg import errors, sql

from guthub_api.page_views import CONTROL, NOT_COUNTED, PUBLIC_PAGES, counted

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)

MIGRATIONS = Path(__file__).resolve().parents[3] / "supabase/migrations"
ORIGINAL = MIGRATIONS / "20261211010000_page_views.sql"
HARDENING = MIGRATIONS / "20261212010000_page_views_hardening.sql"
VISITOR = "a" * 32


@pytest.fixture
def old_database() -> Iterator[psycopg.Connection[Any]]:
    """A new database with app.page_views as #480 left it, connected as the test database's own role."""
    assert DB_URL
    name = f"guthub_pv_upgrade_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(DB_URL, autocommit=True) as admin:
        admin.execute(sql.SQL("create database {}").format(sql.Identifier(name)))
    try:
        with psycopg.connect(urlunsplit(urlsplit(DB_URL)._replace(path=f"/{name}")), autocommit=True) as conn:
            conn.execute("create schema app")
            with conn.transaction():
                conn.execute(ORIGINAL.read_bytes())
            yield conn
    finally:
        with psycopg.connect(DB_URL, autocommit=True) as admin:
            admin.execute(sql.SQL("drop database if exists {} with (force)").format(sql.Identifier(name)))


def store(conn: psycopg.Connection[Any], path: str, viewed_at: str = "2026-12-11 10:23:45.678901+00") -> bool:
    """Stores a view as the #480 endpoint could; False when even the original schema refuses the path."""
    try:
        with conn.transaction():
            conn.execute(
                "insert into app.page_views (viewed_at, day, path, visitor) values (%s, '2026-12-11', %s, %s)",
                (viewed_at, path, VISITOR),
            )
    except errors.CheckViolation:
        return False
    return True


def upgrade(conn: psycopg.Connection[Any]) -> None:
    with conn.transaction():
        conn.execute(HARDENING.read_bytes())


def paths(conn: psycopg.Connection[Any]) -> list[str]:
    return [path for (path,) in conn.execute("select path from app.page_views order by id").fetchall()]


def test_an_old_database_with_rows_the_new_checks_refuse_upgrades(old_database: psycopg.Connection[Any]) -> None:
    conn = old_database
    kept = ["/papers/keynote-177/", "/updates", "/news/events/azur1-dostarlimab", "/"]
    control = ["/papers/a\x7fb/", "/papers/a\x01b/", "/papers/a\x80b/", "/papers/a\x9fb/", "/a\x7f"]
    outside = ["/auth/x/", "/foo/", "/wp-login.php", "/account/", "/papers/KEYNOTE-177/", "/updates//"]
    for path in kept + control + outside:
        assert store(conn, path), path
    # Whitespace never got in: the original pattern refused it. NEL (\x85) is whitespace in some locales only.
    assert not store(conn, "/papers/a\tb/")
    store(conn, "/papers/a\x85b/")
    store(conn, "/topics/", viewed_at="2026-12-11 09:00:00+00")  # already a whole hour
    on_the_hour = conn.execute("select id, xmin::text from app.page_views where path = '/topics/'").fetchone()

    upgrade(conn)

    # Public pages stay as they were stored, with or without the slash; nothing else is left.
    assert paths(conn) == [*kept, "/topics/"]
    stamps = conn.execute("select distinct viewed_at at time zone 'UTC' from app.page_views where path <> '/topics/'")
    assert [str(at) for (at,) in stamps.fetchall()] == ["2026-12-11 10:00:00"]
    # Only rows not on the hour were rewritten.
    assert conn.execute("select id, xmin::text from app.page_views where path = '/topics/'").fetchone() == on_the_hour
    # And the new checks hold from now on, each on its own: a whole hour with a C1 character, a public path off the hour.
    hour = "2026-12-11 11:00:00+00"
    assert store(conn, "/topics/", viewed_at=hour)
    for character in ("\x7f", "\x80", "\x9f"):
        assert not store(conn, f"/papers/a{character}b/", viewed_at=hour), repr(character)
    assert not store(conn, "/topics/")  # viewed_at to the microsecond


def test_the_migration_keeps_exactly_the_paths_counted_keeps(old_database: psycopg.Connection[Any]) -> None:
    """The migration's expression and PUBLIC_PAGES in page_views.py must agree on every public page.

    If this fails after a new page was added to PUBLIC_PAGES and the migration has already run in production, do not
    edit the migration: keep this test to the pages the migration knew.
    """
    conn = old_database
    samples = [re.sub(r"\[\w+\]", "sample-1", page) for page in PUBLIC_PAGES]
    candidates = [
        *samples,
        *(page.rstrip("/") for page in samples if page != "/"),
        *(f"{prefix}x/" for prefix in NOT_COUNTED),
        *(f"{page}extra/" for page in samples),
        *(page.replace("sample-1", "Sample-1") for page in samples if "sample-1" in page),
        *(page.replace("sample-1", "-x") for page in samples if "sample-1" in page),
    ]
    for path in candidates:
        assert store(conn, path), path

    upgrade(conn)

    expected = [path for path in candidates if counted(path) is not None and not CONTROL.search(path)]
    assert set(samples) <= set(expected)  # every public page is among them
    assert paths(conn) == expected
