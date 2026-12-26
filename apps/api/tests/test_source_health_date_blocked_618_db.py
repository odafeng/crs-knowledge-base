"""The #618 migration (future_items appended to app.admin_news_source_runs) and the date_blocked check of the source
health mail, against the real database.

The migration tests open one transaction as the owner, run the migration file as it is on disk and roll back. The mail
tests connect as guthub_api and send to a local stand-in for Resend. Needs GUTHUB_TEST_DATABASE_URL; skips without it
unless GUTHUB_REQUIRE_DB=1. Every run time and evaluation time is fixed.
"""

import json
import os
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import quote

import psycopg
import pytest
from psycopg.types.json import Jsonb

from guthub_api.daily import TAIPEI
from guthub_api.source_health import send_source_health_alerts

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)
API_DB_URL = f"{DB_URL}{'&' if '?' in DB_URL else '?'}options={quote('-c role=guthub_api')}"

MIGRATION = (
    Path(__file__).resolve().parents[3] / "supabase/migrations/20261226040000_admin_news_source_runs_future_items.sql"
)
VIEW = "admin_news_source_runs"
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
    ("raw_items", "integer"),
    ("dropped", "jsonb"),
    ("stale_items", "integer"),
    ("undated_items", "integer"),
]
CLIENT_ROLES = ("anon", "authenticated", "service_role")
BAD_VALUES = ["3", "text", -1, 1.5, True, None, [3], {"n": 3}, 1234567890, 12345678901]

NOW = datetime(2026, 12, 8, 23, 30, tzinfo=UTC)  # 07:30 on 12-09 in Taipei
DAY = NOW.astimezone(TAIPEI).date()
NEWS = "sh-test-news"
TRIALS = "sh-test-trials"
STARTED = datetime(2026, 12, 25, 23, 30, tzinfo=UTC)

type Conn = psycopg.Connection[Any]


def owner() -> Conn:
    assert DB_URL
    return psycopg.connect(DB_URL, autocommit=True)


def at(day: str, hm: str = "07:30") -> datetime:
    return datetime.fromisoformat(f"{day}T{hm}").replace(tzinfo=TAIPEI)


def add_run(
    conn: Conn, started: datetime, sources: Any, status: str = "ok", intake: dict[str, Any] | None = None
) -> None:
    summary: dict[str, Any] = {"job": "newsroom-pipeline", "event": "run_summary", "status": status, "sources": sources}
    if intake is not None:
        summary["intake"] = intake
    conn.execute(
        "insert into app.news_runs (stage, started_at, finished_at, status, summary) values ('summary', %s, %s, %s, %s)",
        (started, started, status, Jsonb(summary)),
    )


def ok(new: int = 0) -> dict[str, int]:
    """Fetched, three items got past the date rules."""
    return {"fetched": 1, "raw": 3, "parsed": 3, "new": new, "baseline": 0, "known": 3 - new}


def date_blocked(**skips: int) -> dict[str, int]:
    """Fetched, every item skipped by a date rule (three stale by default)."""
    return {"fetched": 1, "raw": 3, "parsed": 3, "new": 0, "baseline": 0, "known": 0, **{"stale": 3, **skips}}


def failed() -> dict[str, int]:
    return {"fetched": 0, "raw": 0, "parsed": 0, "new": 0, "baseline": 0, "known": 0}


def clean(conn: Conn) -> None:
    conn.execute("delete from app.news_runs where stage = 'summary'")
    conn.execute("delete from app.newsroom_alert_mail")
    conn.execute("delete from app.news_source_registry where id like 'sh-test-%'")


# --- the migration ----------------------------------------------------------------------------------------------------


@pytest.fixture
def db() -> Iterator[Conn]:
    assert DB_URL
    conn = psycopg.connect(DB_URL)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


def columns(conn: Conn) -> list[tuple[str, str]]:
    rows = conn.execute(
        "select column_name::text, data_type::text from information_schema.columns"
        " where table_schema = 'app' and table_name = %s order by ordinal_position",
        (VIEW,),
    ).fetchall()
    return [(name, kind) for name, kind in rows]


def access(conn: Conn) -> tuple[Any, ...]:
    name = f"app.{VIEW}"
    row = conn.execute(
        "select reloptions, relowner::regrole::text from pg_class where oid = %s::regclass", (name,)
    ).fetchone()
    assert row is not None
    roles = [*CLIENT_ROLES, "guthub_api"]
    return (*row, *[conn.execute("select has_table_privilege(%s, %s, 'select')", (r, name)).fetchone() for r in roles])


def seed(conn: Conn, entry: Any) -> None:
    conn.execute(
        "insert into app.news_runs (stage, started_at, finished_at, status, summary) values ('summary', %s, %s, 'ok', %s)",
        (STARTED, STARTED, Jsonb({"status": "ok", "sources": {"sh618-src": entry}})),
    )


def future_of(conn: Conn) -> list[Any]:
    return conn.execute(
        "select future_items from app.admin_news_source_runs where started_at = %s", (STARTED,)
    ).fetchall()


def before_618(conn: Conn) -> None:
    """The view as #464 left it, inside the test's rolled-back transaction."""
    conn.execute("drop view app.admin_news_source_runs")
    old = MIGRATION.with_name("20261226030000_admin_news_stale_undated_counts.sql")
    conn.execute(old.read_bytes())


ENTRY = {"fetched": 1, "raw": 5, "parsed": 4, "new": 1, "baseline": 0, "known": 0, "stale": 2, "undated": 1}


def test_future_items_is_appended_and_the_old_columns_keep_their_names_types_and_order(db: Conn) -> None:
    before_618(db)
    assert columns(db) == OLD_COLUMNS
    db.execute(MIGRATION.read_bytes())
    assert columns(db) == [*OLD_COLUMNS, ("future_items", "integer")]


@pytest.mark.parametrize("value", [0, 4, 999999999])
def test_a_sources_future_count_is_read(db: Conn, value: int) -> None:
    seed(db, {**ENTRY, "future": value})
    assert future_of(db) == [(value,)]


def test_a_source_entry_from_before_the_count_reads_as_0(db: Conn) -> None:
    seed(db, ENTRY)
    assert future_of(db) == [(0,)]


@pytest.mark.parametrize("value", BAD_VALUES)
def test_any_other_future_value_reads_as_0(db: Conn, value: Any) -> None:
    seed(db, {**ENTRY, "future": value})
    assert future_of(db) == [(0,)]


def test_the_old_columns_read_the_same_before_and_after(db: Conn) -> None:
    before_618(db)
    seed(db, {**ENTRY, "future": 6})
    names = ", ".join(name for name, _ in OLD_COLUMNS)
    query = f"select {names} from app.admin_news_source_runs where started_at = %s"
    before = db.execute(query, (STARTED,)).fetchall()  # pyright: ignore[reportArgumentType, reportCallIssue]
    db.execute(MIGRATION.read_bytes())
    assert db.execute(query, (STARTED,)).fetchall() == before  # pyright: ignore[reportArgumentType, reportCallIssue]
    assert future_of(db) == [(6,)]


def test_reloptions_owner_and_privileges_are_the_same_before_and_after(db: Conn) -> None:
    before_618(db)
    before = access(db)
    db.execute(MIGRATION.read_bytes())
    after = access(db)
    assert after == before
    reloptions, own, anon, authenticated, service_role, api = after
    assert (anon, authenticated, service_role, api) == ((False,), (False,), (False,), (True,))
    assert reloptions is None and own


def test_guthub_api_can_select_future_items(db: Conn) -> None:
    seed(db, {**ENTRY, "future": 6})
    db.execute("set local role guthub_api")
    assert future_of(db) == [(6,)]


def test_the_migration_applies_twice_and_changes_no_data(db: Conn) -> None:
    seed(db, {**ENTRY, "future": 6})

    def snapshot() -> list[Any]:
        return db.execute("select to_jsonb(t) from app.news_runs t order by t.id").fetchall()

    before = snapshot()
    db.execute(MIGRATION.read_bytes())
    db.execute(MIGRATION.read_bytes())
    assert snapshot() == before
    assert columns(db) == [*OLD_COLUMNS, ("future_items", "integer")]
    assert future_of(db) == [(6,)]


# --- the mail ---------------------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def empty() -> Iterator[None]:
    with owner() as conn:
        clean(conn)
        for sid, source_type in ((NEWS, "news"), (TRIALS, "trial_registry")):
            conn.execute(
                "insert into app.news_source_registry (id, name, source_type, base_url, terms_reviewed_at,"
                " trust_tier, enabled) values (%s, %s, %s, 'https://example.test/feed', '2026-12-01', 'tier2', true)",
                (sid, f"Test {sid}", source_type),
            )
        yield
        clean(conn)


@pytest.fixture
def admin() -> Iterator[uuid.UUID]:
    uid = uuid.uuid4()
    with owner() as conn:
        conn.execute("insert into auth.users (id, email) values (%s, %s)", (uid, f"sh-{uid}@example.test"))
        conn.execute("insert into app.accounts (id, display_name, is_admin) values (%s, 'S', true)", (uid,))
        yield uid
        conn.execute("delete from auth.users where id = %s", (uid,))


@pytest.fixture
def resend() -> Iterator[tuple[str, list[dict[str, Any]]]]:
    requests: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler protocol
            raw = self.rfile.read(int(self.headers["content-length"]))
            requests.append({"key": self.headers.get("Idempotency-Key") or "", "body": json.loads(raw)})
            self.send_response(200)
            self.send_header("content-length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", requests
    server.shutdown()


def history(news: list[dict[str, int]], intakes: list[dict[str, Any] | None] | None = None) -> None:
    """Three runs on 12-08, the news source as given, the trials source always fine and new on its first run."""
    times = [at("2026-12-08", hm) for hm in ("07:30", "12:30", "18:30")]
    with owner() as conn:
        add_run(conn, at("2026-12-06"), {NEWS: ok(new=1), TRIALS: ok(new=1)})
        for i, (when, entry) in enumerate(zip(times, news, strict=True)):
            add_run(conn, when, {NEWS: entry, TRIALS: ok()}, intake=intakes[i] if intakes else None)


def lines(requests: list[dict[str, Any]]) -> list[str]:
    return requests[-1]["body"]["text"].splitlines()[6:]


def test_two_blocked_runs_in_a_row_mail_the_source_once_a_day(admin: uuid.UUID, resend: Any) -> None:
    base, requests = resend
    history([ok(), date_blocked(), date_blocked(stale=2, future=1)])
    assert send_source_health_alerts(API_DB_URL, "key", base, now=NOW) == {"status": "sent", "flagged": 1, "info": []}
    assert lines(requests) == [
        f"【新】{NEWS}: 連續 2 次整批被日期規則擋下，自 2026-12-08 12:30 起（最近一次 stale 2、undated 0、future 1）"
    ]
    assert send_source_health_alerts(API_DB_URL, "key", base, now=NOW)["status"] == "nothing"
    assert len(requests) == 1


def test_one_blocked_run_mails_nothing(admin: uuid.UUID, resend: Any) -> None:
    base, requests = resend
    history([ok(), ok(), date_blocked()])
    assert send_source_health_alerts(API_DB_URL, "key", base, now=NOW) == {
        "status": "nothing",
        "flagged": 0,
        "info": [],
    }
    assert requests == []


def test_a_normal_run_in_between_resets_the_streak(admin: uuid.UUID, resend: Any) -> None:
    base, requests = resend
    history([date_blocked(), ok(), date_blocked()])
    assert send_source_health_alerts(API_DB_URL, "key", base, now=NOW)["status"] == "nothing"
    assert requests == []


def test_a_failed_fetch_between_blocked_runs_breaks_the_streak(admin: uuid.UUID, resend: Any) -> None:
    base, requests = resend
    history([date_blocked(), failed(), date_blocked()])
    result = send_source_health_alerts(API_DB_URL, "key", base, now=NOW)
    assert result["status"] == "nothing" and requests == []


def test_future_only_blocks_count(admin: uuid.UUID, resend: Any) -> None:
    base, requests = resend
    history([ok(), date_blocked(stale=0, future=3), date_blocked(stale=0, future=2)])
    assert send_source_health_alerts(API_DB_URL, "key", base, now=NOW)["status"] == "sent"
    assert "future 2" in lines(requests)[0]


def test_old_rows_without_skip_counts_mail_nothing(admin: uuid.UUID, resend: Any) -> None:
    base, requests = resend
    old = {"fetched": 1, "parsed": 3, "new": 0, "baseline": 0, "known": 0}
    history([ok(), old, old])
    assert send_source_health_alerts(API_DB_URL, "key", base, now=NOW)["status"] == "nothing"
    assert requests == []


def test_malformed_skip_counts_read_as_0_and_mail_nothing(admin: uuid.UUID, resend: Any) -> None:
    base, requests = resend
    bad = {"fetched": 1, "parsed": 3, "new": 0, "baseline": 0, "known": 0, "stale": "3", "future": -2}
    history([ok(), bad, bad])
    assert send_source_health_alerts(API_DB_URL, "key", base, now=NOW)["status"] == "nothing"


def test_the_inbox_blocked_twice_in_a_row_is_mailed(admin: uuid.UUID, resend: Any) -> None:
    base, requests = resend
    blocked = {"items": 0, "items_known": 0, "items_stale": 2, "items_undated": 0, "items_future": 1}
    history([ok(), ok(), ok()], [{"items": 2}, blocked, blocked])
    assert send_source_health_alerts(API_DB_URL, "key", base, now=NOW) == {"status": "sent", "flagged": 1, "info": []}
    assert lines(requests) == [
        "【新】inbox: 連續 2 次整批被日期規則擋下，自 2026-12-08 12:30 起（最近一次 stale 2、undated 0、future 1）"
    ]


def test_an_inbox_with_no_new_batch_is_not_blocked(admin: uuid.UUID, resend: Any) -> None:
    base, requests = resend
    history([ok(), ok(), ok()], [{"items": 0}, {"items": 0}, {"items": 0}])
    assert send_source_health_alerts(API_DB_URL, "key", base, now=NOW)["status"] == "nothing"
    assert requests == []


def test_a_dry_run_reports_the_finding_and_stores_nothing(admin: uuid.UUID, resend: Any) -> None:
    base, requests = resend
    history([ok(), date_blocked(), date_blocked()])
    assert send_source_health_alerts(API_DB_URL, None, base, now=NOW)["status"] == "dry-run"
    with owner() as conn:
        assert conn.execute("select count(*) from app.newsroom_alert_mail").fetchone() == (0,)
    assert requests == []


def test_the_next_day_marks_a_continuing_streak_as_continued(admin: uuid.UUID, resend: Any) -> None:
    base, requests = resend
    history([date_blocked(), date_blocked(), date_blocked()])
    assert send_source_health_alerts(API_DB_URL, "key", base, now=NOW)["status"] == "sent"
    later = NOW + timedelta(days=1)
    assert send_source_health_alerts(API_DB_URL, "key", base, now=later)["status"] == "sent"
    blocked_lines = [ln for ln in lines(requests) if "整批被日期規則擋下" in ln]
    assert len(blocked_lines) == 1 and blocked_lines[0].startswith("【續】")
    assert len(requests) == 2
