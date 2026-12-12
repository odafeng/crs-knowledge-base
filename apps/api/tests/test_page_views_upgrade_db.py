"""The page-view hardening migration (ADR-0055) on a database still in the #480 shape, holding what #480 could store.

Each test creates a throwaway database next to the test database (as scripts/assert-db-catalog.test.sh does), gives it
only the app schema and the original page-view migration, stores rows the way the #480 endpoint could, then applies
20261212010000_page_views_hardening.sql in one transaction, as supabase db push does. The rest of the migrations are
left out: they need Supabase's own schemas, which a new database does not have, and none of them touch page views.

Needs GUTHUB_TEST_DATABASE_URL with a role that may create databases; skips without it unless GUTHUB_REQUIRE_DB=1.
"""

import os
import re
import time
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from psycopg import errors, sql

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)

MIGRATIONS = Path(__file__).resolve().parents[3] / "supabase/migrations"
ORIGINAL = MIGRATIONS / "20261211010000_page_views.sql"
HARDENING = MIGRATIONS / "20261212010000_page_views_hardening.sql"
VISITOR = "a" * 32

# Frozen snapshot of the migration as written, do not update when PUBLIC_PAGES changes. These are the pages the
# one-time cleanup in 20261212010000_page_views_hardening.sql keeps, [name] standing for MIGRATION_SEGMENT, and the
# prefixes it was written to drop. From then on the path allowlist lives only in PUBLIC_PAGES (ADR-0055).
MIGRATION_PAGES = (
    "/",
    "/about/",
    "/conferences/",
    "/corrections/",
    "/drugs/",
    "/drugs/[slug]/",
    "/forum/",
    "/forum/[id]/",
    "/forum/new/",
    "/login/",
    "/mcrc/",
    "/mcrc/[slug]/",
    "/news/",
    "/news/[id]/",
    "/news/events/[id]/",
    "/papers/[slug]/",
    "/privacy/",
    "/robotic/",
    "/robotic/[slug]/",
    "/specialties/[domain]/",
    "/subscribe/",
    "/topics/",
    "/tumor-board/",
    "/tumor-board/[slug]/",
    "/updates/",
)
MIGRATION_SEGMENT = "[a-z0-9][a-z0-9-]*"
MIGRATION_NOT_COUNTED = ("/auth/", "/unsubscribe/", "/account/", "/admin/")


def database_url(name: str) -> str:
    assert DB_URL
    return urlunsplit(urlsplit(DB_URL)._replace(path=f"/{name}"))


@pytest.fixture
def old_database() -> Iterator[psycopg.Connection[Any]]:
    """A new database with app.page_views as #480 left it, connected as the test database's own role."""
    assert DB_URL
    name = f"guthub_pv_upgrade_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(DB_URL, autocommit=True) as admin:
        admin.execute(sql.SQL("create database {}").format(sql.Identifier(name)))
    try:
        with psycopg.connect(database_url(name), autocommit=True) as conn:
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


def test_the_migration_cleanup_matches_its_frozen_snapshot(old_database: psycopg.Connection[Any]) -> None:
    """The one-time cleanup keeps the pages in MIGRATION_PAGES and deletes every other path, nothing more or less.

    The snapshot is the migration as written, not PUBLIC_PAGES: adding a page to PUBLIC_PAGES must not touch the
    migration or this test. The expression in the file must be the snapshot, and running it must keep exactly the
    snapshot's pages (with or without the trailing slash) and delete the rest.
    """
    assert len(MIGRATION_PAGES) == 25
    pages = [re.sub(r"\[\w+\]", lambda _: MIGRATION_SEGMENT, page) for page in MIGRATION_PAGES]
    statement = re.search(r"delete from app\.page_views\s+where \(case.*?\);", HARDENING.read_text(), re.DOTALL)
    assert statement, "the cleanup of paths outside the public pages is gone"
    # The literals after '%/' and '/' in the case expression, concatenated as SQL does.
    expression = "".join(re.findall(r"'([^']*)'", statement[0])[2:])
    assert expression.startswith("^(") and expression.endswith(")$"), expression
    # The same pages in the same order as the snapshot, nothing added, dropped or changed.
    assert expression[2:-2].split("|") == pages
    alternatives = "|".join(pages)

    conn = old_database
    samples = [re.sub(r"\[\w+\]", "sample-1", page) for page in MIGRATION_PAGES]
    bare = [page.rstrip("/") for page in samples if page != "/"]
    outside = [*(f"{prefix}x/" for prefix in MIGRATION_NOT_COUNTED), "/wp-login.php", "/some-future-page/"]
    candidates = [
        *samples,
        *bare,
        *outside,
        *(f"{page}extra/" for page in samples),
        *(page.replace("sample-1", "Sample-1") for page in samples if "sample-1" in page),
        *(page.replace("sample-1", "-x") for page in samples if "sample-1" in page),
    ]
    for path in candidates:
        assert store(conn, path), path

    upgrade(conn)

    snapshot = re.compile(f"^({alternatives})$")
    expected = [path for path in candidates if snapshot.match(path if path.endswith("/") else f"{path}/")]
    assert set(samples + bare) <= set(expected)  # every page in the snapshot, with or without the slash
    assert not set(outside) & set(expected)
    assert paths(conn) == expected


def test_the_database_holds_no_path_allowlist_after_the_upgrade(old_database: psycopg.Connection[Any]) -> None:
    """The path allowlist lives only in PUBLIC_PAGES (ADR-0055): a new page never needs a migration.

    The database keeps the length and format check from #480 and the control-character check, nothing that names pages.
    """
    conn = old_database
    upgrade(conn)

    checks = conn.execute(
        "select conname from pg_constraint where conrelid = 'app.page_views'::regclass and contype = 'c' order by 1"
    ).fetchall()
    assert [name for (name,) in checks] == [
        "page_views_path_check",
        "page_views_path_no_control",
        "page_views_viewed_at_hour",
        "page_views_visitor_check",
    ]
    # Well-formed paths outside the public pages, up to the 200-character limit, are stored as they are.
    outside = ["/some-future-page/", "/wp-login.php/", "/papers/KEYNOTE-177/", "/" + "x" * 199]
    for path in outside:
        assert store(conn, path, viewed_at="2026-12-11 11:00:00+00"), path
    assert paths(conn) == outside


def waiting_for_the_table(conn: psycopg.Connection[Any]) -> bool:
    """True while some session queues for an access exclusive lock on app.page_views."""
    row = conn.execute(
        "select count(*) from pg_locks where relation = 'app.page_views'::regclass"
        " and mode = 'AccessExclusiveLock' and not granted"
    ).fetchone()
    assert row
    return row[0] > 0


def test_the_migration_waits_for_an_open_insert_and_truncates_it(old_database: psycopg.Connection[Any]) -> None:
    """A view the #480 API is still writing when the migration starts holds it up, then is cut to the hour.

    Connection A stores a row to the microsecond and keeps its transaction open. The migration, on its own connection,
    must queue for the table instead of finishing without that row. Once A commits, the migration completes and A's row
    is on the hour. The waits are bounded so a broken migration fails the test instead of hanging it.
    """
    url = database_url(old_database.info.dbname)
    with ThreadPoolExecutor(max_workers=1) as pool, psycopg.connect(url) as writer:
        writer.execute(
            "insert into app.page_views (viewed_at, day, path, visitor) values (%s, '2026-12-11', '/topics/', %s)",
            ("2026-12-11 10:23:45.678901+00", VISITOR),
        )

        def migrate() -> None:
            with psycopg.connect(url, autocommit=True) as conn:
                upgrade(conn)

        running = pool.submit(migrate)
        deadline = time.monotonic() + 5
        while not waiting_for_the_table(old_database):
            if running.done():
                running.result()  # raises what the migration raised
                pytest.fail("the migration finished while a write was still open")
            assert time.monotonic() < deadline, "the migration never queued for the table"
            time.sleep(0.05)
        time.sleep(0.5)
        assert not running.done(), "the migration stopped waiting while the write was still open"

        writer.commit()
        running.result(timeout=30)

    rows = old_database.execute("select path, (viewed_at at time zone 'UTC')::text from app.page_views").fetchall()
    assert rows == [("/topics/", "2026-12-11 10:00:00")]


def table_state(conn: psycopg.Connection[Any]) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    """The checks on app.page_views and its rows, as another connection sees them."""
    checks = conn.execute(
        "select conname, pg_get_constraintdef(oid) from pg_constraint"
        " where conrelid = 'app.page_views'::regclass order by 1"
    ).fetchall()
    rows = conn.execute("select id, path, viewed_at from app.page_views order by id").fetchall()
    return checks, rows


def test_the_migration_gives_up_on_a_held_table_after_its_lock_timeout(old_database: psycopg.Connection[Any]) -> None:
    """With the table held, the migration fails on its lock timeout and leaves the table as it was (ADR-0055).

    The 10-second timeout is cut to 1 second to keep the test short. The whole file runs in one transaction, as the
    Supabase CLI sends it, while connection B holds an uncommitted insert. statement_timeout on the migration's own
    connection bounds the test if the lock timeout stops working: the migration is then cancelled after 15 seconds
    and the test fails instead of hanging.
    """
    text = HARDENING.read_text()
    assert text.count("lock_timeout = '10s'") == 1, "the migration's lock timeout is gone or set twice"
    quick = text.replace("lock_timeout = '10s'", "lock_timeout = '1s'")
    conn = old_database
    # Rows the migration would change if it ran: one off the hour, one outside the public pages.
    assert store(conn, "/topics/") and store(conn, "/foo/")
    before = table_state(conn)
    url = database_url(conn.info.dbname)

    with psycopg.connect(url) as holder:
        holder.execute(
            "insert into app.page_views (viewed_at, day, path, visitor) values (%s, '2026-12-11', '/topics/', %s)",
            ("2026-12-11 10:23:45.678901+00", VISITOR),
        )
        try:
            with psycopg.connect(url, autocommit=True) as migrator:
                migrator.execute("set statement_timeout = '15s'")
                started = time.monotonic()
                with pytest.raises(errors.LockNotAvailable), migrator.transaction():
                    migrator.execute(quick.encode())
                elapsed = time.monotonic() - started
        finally:
            holder.rollback()

    assert 0.8 <= elapsed < 5, elapsed
    assert table_state(conn) == before
