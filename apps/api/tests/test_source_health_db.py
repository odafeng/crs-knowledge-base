"""The Newsroom source health alert (ADR-0050) against the real database, connected as guthub_api.

Needs GUTHUB_TEST_DATABASE_URL; skips without it unless GUTHUB_REQUIRE_DB=1. Mail goes to a local stand-in for Resend.
Every run time and evaluation time is fixed; only the database's own sent_at reads a clock.
"""

import json
import os
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import quote

import psycopg
import pytest
from psycopg import errors
from psycopg.types.json import Jsonb

from guthub_api.daily import TAIPEI
from guthub_api.source_health import send_source_health_alerts

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)
API_DB_URL = f"{DB_URL}{'&' if '?' in DB_URL else '?'}options={quote('-c role=guthub_api')}"
NOW = datetime(2026, 12, 8, 23, 30, tzinfo=UTC)  # 07:30 on 12-09 in Taipei
DAY = NOW.astimezone(TAIPEI).date()
NEWS = "sh-test-news"
TRIALS = "sh-test-trials"


def owner() -> psycopg.Connection[Any]:
    assert DB_URL
    return psycopg.connect(DB_URL, autocommit=True)


def clean(conn: psycopg.Connection[Any]) -> None:
    conn.execute("delete from app.news_runs where stage = 'summary'")
    conn.execute("delete from app.newsroom_alert_mail")
    conn.execute("delete from app.news_source_registry where id like 'sh-test-%'")


@pytest.fixture(autouse=True)
def empty() -> Iterator[None]:
    with owner() as conn:
        clean(conn)
        for sid, source_type in ((NEWS, "news"), (TRIALS, "trial_registry")):
            conn.execute(
                "insert into app.news_source_registry (id, name, source_type, base_url, terms_reviewed_at,"
                " trust_tier, enabled, last_error) values (%s, %s, %s, 'https://example.test/feed', '2026-12-01',"
                " 'tier2', true, 'HTTP 500 from https://example.test/feed?token=secret')",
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
def resend() -> Iterator[tuple[str, list[dict[str, Any]], list[int]]]:
    requests: list[dict[str, Any]] = []
    statuses: list[int] = []
    accepted: dict[str, bytes] = {}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler protocol
            raw = self.rfile.read(int(self.headers["content-length"]))
            key = self.headers.get("Idempotency-Key") or ""
            requests.append({"key": key, "body": json.loads(raw)})
            # Like Resend: a key it already accepted answers 409 when the body differs.
            status = statuses.pop(0) if statuses else 409 if accepted.get(key, raw) != raw else 200
            if status == 200:
                accepted[key] = raw
            self.send_response(status)
            self.send_header("content-length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", requests, statuses
    server.shutdown()


def at(day: str, hm: str = "07:30") -> datetime:
    return datetime.fromisoformat(f"{day}T{hm}").replace(tzinfo=TAIPEI)


def add_run(conn: psycopg.Connection[Any], started: datetime, sources: Any, status: str = "ok", **extra: Any) -> None:
    summary = {"job": "newsroom-pipeline", "event": "run_summary", "status": status, "sources": sources, **extra}
    conn.execute(
        "insert into app.news_runs (stage, started_at, finished_at, status, summary) values ('summary', %s, %s, %s, %s)",
        (started, started, status, Jsonb(summary)),
    )


def entry(fetched: int = 1, new: int = 0) -> dict[str, int]:
    return {"fetched": fetched, "parsed": 3 if fetched else 0, "new": new, "baseline": 0, "known": 3 - new}


def healthy(conn: psycopg.Connection[Any]) -> None:
    """Both sources fetched and found something new in the last two days."""
    add_run(conn, at("2026-12-07", "18:30"), {NEWS: entry(new=1), TRIALS: entry(new=1)})
    for hm in ("07:30", "12:30", "18:30"):
        add_run(conn, at("2026-12-08", hm), {NEWS: entry(), TRIALS: entry()})


def flagged(conn: psycopg.Connection[Any]) -> None:
    """The news source last had new data on 12-04 and its last three fetches failed; the registry is fine."""
    add_run(conn, at("2026-12-04"), {NEWS: entry(new=2), TRIALS: entry(new=1)})
    add_run(conn, at("2026-12-07", "18:30"), {NEWS: entry(), TRIALS: entry(new=1)})
    for hm in ("07:30", "12:30", "18:30"):
        add_run(conn, at("2026-12-08", hm), {NEWS: entry(fetched=0), TRIALS: entry()})


# --- the view ---------------------------------------------------------------------------------------------------------


def test_the_view_reads_counts_safely_and_exposes_no_text_from_the_run_or_registry() -> None:
    with owner() as conn:
        add_run(
            conn,
            at("2026-12-08"),
            {
                NEWS: {"fetched": 1, "parsed": 4, "new": 2, "baseline": 1, "known": 1},
                # Malformed: each reads as 0 or false instead of raising.
                TRIALS: {"fetched": "1", "parsed": -1, "new": 1.5, "baseline": "x", "known": 12345678901},
                "Not A Source": {"fetched": 1},
                "sh-test-scalar": 5,
            },
            direct_setup_failed=0,
        )
        add_run(conn, at("2026-12-08", "12:30"), ["not", "an", "object"], status="partial", direct_setup_failed=1)
        add_run(conn, at("2026-12-08", "18:30"), {}, status="disabled")
    with psycopg.connect(API_DB_URL) as conn:
        cur = conn.execute("select * from app.admin_news_source_runs order by source_id")
        columns = [c.name for c in cur.description or []]
        rows = cur.fetchall()
    assert columns == [
        "run_id",
        "started_at",
        "run_status",
        "direct_setup_failed",
        "source_id",
        "fetched",
        "parsed_items",
        "new_items",
        "baseline_items",
        "known_items",
        "source_name",
        "source_type",
    ]
    assert [row[2:] for row in rows] == [
        ("ok", False, NEWS, True, 4, 2, 1, 1, f"Test {NEWS}", "news"),
        ("ok", False, TRIALS, False, 0, 0, 0, 0, f"Test {TRIALS}", "trial_registry"),
    ]
    assert "secret" not in repr(rows) and "example.test" not in repr(rows)


def test_guthub_api_reads_the_view_but_not_the_runs_or_the_registry() -> None:
    with psycopg.connect(API_DB_URL) as conn:
        conn.execute("select * from app.admin_news_source_runs").fetchall()
        for table in ("news_runs", "news_source_registry"):
            with conn.transaction(force_rollback=True), pytest.raises(errors.InsufficientPrivilege):
                conn.execute(f"select * from app.{table}")  # pyright: ignore[reportArgumentType]


def test_the_mail_table_accepts_source_health_and_still_rejects_unknown_ids() -> None:
    with owner() as conn:
        conn.execute(
            "insert into app.newsroom_alert_mail (alert_id, day, payload) values ('source_health', %s, '{}')", (DAY,)
        )
        with pytest.raises(errors.CheckViolation):
            conn.execute(
                "insert into app.newsroom_alert_mail (alert_id, day, payload) values ('bogus', %s, '{}')", (DAY,)
            )


# --- the mail ---------------------------------------------------------------------------------------------------------


def test_nothing_is_evaluated_where_the_newsroom_never_ran_or_collection_is_off(resend: Any) -> None:
    base, requests, _ = resend
    assert send_source_health_alerts(API_DB_URL, "key", base, now=NOW) == {"status": "not-running"}
    with owner() as conn:
        flagged(conn)
        add_run(conn, NOW - timedelta(hours=1), {}, status="disabled")
    assert send_source_health_alerts(API_DB_URL, "key", base, now=NOW) == {"status": "disabled"}
    assert requests == []


def test_healthy_sources_mail_nothing_and_a_dry_run_stores_nothing(admin: uuid.UUID, resend: Any) -> None:
    base, requests, _ = resend
    with owner() as conn:
        healthy(conn)
    assert send_source_health_alerts(API_DB_URL, "key", base, now=NOW) == {"status": "nothing", "flagged": 0}
    with owner() as conn:
        assert conn.execute("delete from app.news_runs where stage = 'summary'").rowcount == 4
        flagged(conn)
    assert send_source_health_alerts(API_DB_URL, None, base, now=NOW) == {
        "status": "dry-run",
        "flagged": 1,
        "retry": False,
    }
    assert requests == []
    with owner() as conn:
        assert conn.execute("select count(*) from app.newsroom_alert_mail").fetchone() == (0,)


def test_a_flagged_source_is_mailed_once_a_day_and_a_retry_sends_the_stored_payload(
    admin: uuid.UUID, resend: Any
) -> None:
    base, requests, statuses = resend
    with owner() as conn:
        flagged(conn)

    # Resend refuses the first send: the mail stays stored and unsent.
    statuses.append(500)
    assert send_source_health_alerts(API_DB_URL, "key", base, now=NOW) == {
        "status": "failed",
        "flagged": 1,
        "http_status": 500,
    }
    with owner() as conn:
        stored = conn.execute(
            "select payload, sent_at from app.newsroom_alert_mail where alert_id = 'source_health' and day = %s", (DAY,)
        ).fetchone()
    assert stored is not None and stored[1] is None
    payload = stored[0]
    assert f"sh-{admin}@example.test" in payload["to"]
    assert payload["text"].splitlines()[6:] == [
        # Already four days without new data at 07:30 yesterday, so continuing; the failures started this morning.
        f"【續】{NEWS}: 仍無新資料，自 2026-12-04 起（5 天，預期 3 天內）",
        f"【新】{NEWS}: 連續 3 次抓取失敗，自 2026-12-08 07:30 起",
    ]
    assert "example.test" not in payload["text"] and "secret" not in payload["text"]

    # The source recovers before the retry: the retry still sends the stored mail, unchanged and with the same key.
    with owner() as conn:
        add_run(conn, NOW - timedelta(minutes=30), {NEWS: entry(new=1), TRIALS: entry()})
    assert send_source_health_alerts(API_DB_URL, "key", base, now=NOW) == {"status": "sent", "flagged": 0}
    assert [r["key"] for r in requests] == [f"source-health/{DAY}"] * 2
    assert requests[0]["body"] == requests[1]["body"] == payload

    # Once sent, the same day mails nothing more, even when a source is flagged again.
    with owner() as conn:
        for minutes in (20, 10, 5):
            add_run(conn, NOW - timedelta(minutes=minutes), {NEWS: entry(), TRIALS: entry(fetched=0)})
    assert send_source_health_alerts(API_DB_URL, "key", base, now=NOW) == {"status": "nothing", "flagged": 1}
    assert len(requests) == 2


def test_a_mail_resend_took_but_never_recorded_is_retried_with_its_stored_payload(
    admin: uuid.UUID, resend: Any
) -> None:
    base, requests, _ = resend
    with owner() as conn:
        flagged(conn)
    assert send_source_health_alerts(API_DB_URL, "key", base, now=NOW)["status"] == "sent"
    # The answer timed out after Resend took the mail, so the row was never marked; the next run sends the same body,
    # which Resend's idempotency answers with 200 instead of a 409.
    with owner() as conn:
        conn.execute("update app.newsroom_alert_mail set sent_at = null")
        add_run(conn, NOW - timedelta(minutes=5), {NEWS: entry(fetched=0), TRIALS: entry(fetched=0)})
    assert send_source_health_alerts(API_DB_URL, "key", base, now=NOW)["status"] == "sent"
    assert len(requests) == 2 and requests[0] == requests[1]
