"""Repeated 401s on the reviewer token route (ADR-0022) against the real database, connected as guthub_api: the rule,
the once-a-day dedupe, what is stored, the persisted skip counts, and the daily mail.

Needs GUTHUB_TEST_DATABASE_URL; skips without it unless GUTHUB_REQUIRE_DB=1. Mail goes to a local stand-in for Resend.
"""

import json
import logging
import os
import threading
import time
import uuid
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any, LiteralString, cast
from urllib.parse import quote

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb
from pydantic import SecretStr

from guthub_api import reviewer_alerts
from guthub_api.db import Conn, open_pool
from guthub_api.main import API_PREFIX, create_app
from guthub_api.newsroom_admin import send_newsroom_alerts
from guthub_api.reviewer_alerts import (
    ALERT_ID,
    KEEP_SOURCES,
    _flush,
    flush_at_shutdown,
    record_failure,
    record_success,
    send_reviewer_alerts,
)
from guthub_api.settings import Settings
from guthub_api.surgeon_reviewer import ROUTE

if TYPE_CHECKING:
    from fastapi import FastAPI

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)
API_DB_URL = f"{DB_URL}{'&' if '?' in DB_URL else '?'}options={quote('-c role=guthub_api')}"
QUEUE_URL = f"{API_PREFIX}{ROUTE}"
CONFIGURED = "cfg-Lq8Zr3Wt6Yb1Nm4Vx7Kc0Hs5Df2Gj9Pa"
PRESENTED = "GUESSED-zz9q-PRESENTED-TOKEN-0x5eed-do-not-store"
AGENT = "Scanner/PRESENTED-HEADER-VALUE"
ADDRESS = "203.0.113.77"
KEY = "re_test_key"
T0 = datetime(2026, 12, 8, 2, 0, tzinfo=UTC)  # 10:00 on 12-08 in Taipei
MORNING = datetime(2026, 12, 8, 23, 30, tzinfo=UTC)  # 07:30 on 12-09 in Taipei, when the comment-digest job runs
A, B = b"\xaa" * 32, b"\xbb" * 32


def owner() -> psycopg.Connection[Any]:
    assert DB_URL
    return psycopg.connect(DB_URL, autocommit=True)


def clean(conn: psycopg.Connection[Any]) -> None:
    conn.execute("delete from app.reviewer_auth_failures")
    conn.execute("delete from app.reviewer_auth_alerts")
    conn.execute("delete from app.newsroom_alert_mail")
    conn.execute("delete from app.reviewer_auth_skips")


@pytest.fixture(autouse=True)
def empty(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(reviewer_alerts, "_skips", reviewer_alerts._Skips())
    with owner() as conn:
        clean(conn)
        yield
        clean(conn)


@pytest.fixture
def api() -> Iterator[Conn]:
    with psycopg.Connection[DictRow].connect(API_DB_URL, autocommit=True, row_factory=dict_row) as conn:
        yield conn


@pytest.fixture
def admin() -> Iterator[str]:
    uid = uuid.uuid4()
    email = f"r-{uid}@example.test"
    with owner() as conn:
        conn.execute("insert into auth.users (id, email) values (%s, %s)", (uid, email))
        conn.execute("insert into app.accounts (id, display_name, is_admin) values (%s, 'R', true)", (uid,))
        yield email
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


def fail(api: Conn, source: bytes, *offsets: float, start: datetime = T0) -> list[bool]:
    alerted: list[bool] = []
    for m in offsets:
        counted = record_failure(api, source, start + timedelta(minutes=m))
        assert counted is not None
        alerted.append(counted[1])
    return alerted


def tracked() -> list[tuple[Any, ...]]:
    with owner() as conn:
        return conn.execute(
            "select source_hash, failures from app.reviewer_auth_failures order by source_hash"
        ).fetchall()


def skips() -> list[tuple[Any, ...]]:
    with owner() as conn:
        return conn.execute("select busy_401, busy_200, at_cap from app.reviewer_auth_skips order by writer").fetchall()


def skip(api: Conn, writer: Any = None, **counts: int) -> None:
    """Skips counted in a process, then flushed on a connection, as the next recording would."""
    if writer is not None:
        reviewer_alerts.WRITER = writer
    for reason, n in counts.items():
        for _ in range(n):
            reviewer_alerts._skips.add(reason)
    _flush(api)


def alerts() -> list[tuple[Any, ...]]:
    with owner() as conn:
        return conn.execute(
            "select source_hash, day, failures, first_at, last_at from app.reviewer_auth_alerts order by day, source_hash"
        ).fetchall()


# --- the rule ---------------------------------------------------------------------------------------------------------


def test_four_401s_are_no_alert_and_the_fifth_within_fifteen_minutes_is(api: Conn) -> None:
    assert fail(api, A, 0, 1, 2, 3) == [False] * 4
    assert alerts() == []
    assert fail(api, A, 4) == [True]
    assert alerts() == [(A, date(2026, 12, 8), 5, T0, T0 + timedelta(minutes=4))]


def test_five_401s_spread_over_more_than_fifteen_minutes_are_no_alert(api: Conn) -> None:
    assert fail(api, A, 0, 5, 10, 15, 20) == [False] * 5
    assert fail(api, B, 0, 4, 8, 12, 15.5) == [False] * 5
    assert alerts() == []
    with owner() as conn:
        # Only the last five times are kept, however long the run.
        assert conn.execute("select cardinality(recent), failures from app.reviewer_auth_failures where source_hash = %s",
                            (A,)).fetchone() == (5, 5)  # fmt: skip


def test_a_slow_start_does_not_hide_a_burst(api: Conn) -> None:
    assert fail(api, A, 0, 14, 16, 17, 18) == [False] * 5  # 0..18 is more than 15 minutes
    assert fail(api, A, 19) == [True]  # 14..19 is not
    assert alerts()[0][2:] == (6, T0 + timedelta(minutes=14), T0 + timedelta(minutes=19))


def test_an_accepted_token_resets_the_count(api: Conn) -> None:
    fail(api, A, 0, 1, 2, 3)
    record_success(api, A)
    assert fail(api, A, 4, 5, 6, 7) == [False] * 4
    assert alerts() == []
    with owner() as conn:
        assert conn.execute("select failures from app.reviewer_auth_failures").fetchall() == [(4,)]


# --- once per source and Taiwan day -----------------------------------------------------------------------------------


def test_a_source_is_alerted_at_most_once_per_taiwan_day(api: Conn) -> None:
    assert fail(api, A, 0, 1, 2, 3, 4, 5, 6) == [False] * 4 + [True, False, False]
    record_success(api, A)
    assert fail(api, A, 180, 181, 182, 183, 184) == [False] * 5  # a second burst the same Taipei day
    assert alerts() == [(A, date(2026, 12, 8), 7, T0, T0 + timedelta(minutes=184))]
    # 23:58 on 12-08 and 00:02 on 12-09 in Taipei: a new day, a new alert.
    late = datetime(2026, 12, 8, 15, 58, tzinfo=UTC)
    assert fail(api, A, 0, 1, 2, 3, start=late) == [False] * 4
    assert fail(api, A, 4, start=late) == [True]
    assert [(row[0], row[1]) for row in alerts()] == [(A, date(2026, 12, 8)), (A, date(2026, 12, 9))]


def test_different_sources_are_independent(api: Conn) -> None:
    for minute in range(4):
        fail(api, A, minute)
        fail(api, B, minute)
    record_success(api, B)
    assert fail(api, A, 4) == [True]
    assert fail(api, B, 4) == [False]
    assert [row[0] for row in alerts()] == [A]


# --- through the route, and what is stored ----------------------------------------------------------------------------


@pytest.fixture
def client() -> Iterator[TestClient]:
    settings = Settings(
        environment="test",
        database_url=API_DB_URL,  # pyright: ignore[reportArgumentType]
        surgeon_roster_url=None,
        reviewer_token=SecretStr(CONFIGURED),
    )
    with TestClient(create_app(settings)) as test_client:
        # db.py opens the pool without waiting, so its first connection is still being made in the background. A 401
        # never waits for one and would be skipped as busy: every test starts with the pool's connection idle.
        cast("FastAPI", test_client.app).state.pool.wait(timeout=10)
        yield test_client


def test_the_client_starts_with_the_pools_connection_idle_so_the_first_401_is_recorded(client: TestClient) -> None:
    stats = cast("FastAPI", client.app).state.pool.get_stats()
    assert stats["pool_available"] >= 1 and stats.get("requests_waiting", 0) == 0
    headers = {"Authorization": f"Bearer {PRESENTED}", "X-Forwarded-For": ADDRESS}
    assert client.get(QUEUE_URL, headers=headers).status_code == 401
    assert [row[1] for row in tracked()] == [1]
    assert not reviewer_alerts._skips.pending  # not skipped as busy_401


def test_guesses_through_the_route_store_no_token_header_or_address(
    client: TestClient, admin: str, resend: tuple[str, list[dict[str, Any]], list[int]]
) -> None:
    headers = {"Authorization": f"Bearer {PRESENTED}", "User-Agent": AGENT, "X-Forwarded-For": f"10.9.9.9, {ADDRESS}"}
    for _ in range(6):
        response = client.get(QUEUE_URL, headers=headers)
        assert response.status_code == 401 and response.headers["WWW-Authenticate"] == "Bearer"
    [(source, day, failures, *_)] = alerts()
    assert len(source) == 32 and failures == 6 and day
    base, requests, _ = resend
    assert send_reviewer_alerts(API_DB_URL, KEY, base)["status"] == "sent"
    [mail] = requests
    assert f"source {source.hex()[:12]}: 401s=6 " in mail["body"]["text"] and admin in mail["body"]["to"]
    assert source.hex() not in mail["body"]["text"]
    with owner() as conn:
        dumped = repr(conn.execute("select * from app.reviewer_auth_failures").fetchall())
        dumped += repr(conn.execute("select * from app.reviewer_auth_alerts").fetchall())
        dumped += repr(conn.execute("select * from app.newsroom_alert_mail").fetchall())
    dumped += json.dumps(requests)
    for value in (PRESENTED, CONFIGURED, AGENT, "Scanner", ADDRESS, "10.9.9.9"):
        assert value not in dumped
        assert value.encode() not in source
    # An accepted token from the same source ends its count.
    accepted = client.get(QUEUE_URL, headers={"Authorization": f"Bearer {CONFIGURED}", "X-Forwarded-For": ADDRESS})
    assert accepted.status_code == 200, accepted.text
    with owner() as conn:
        assert conn.execute("select count(*) from app.reviewer_auth_failures").fetchone() == (0,)


def test_the_tables_hold_only_hashes_times_and_counts() -> None:
    with owner() as conn:
        columns = conn.execute(
            "select table_name, column_name from information_schema.columns where table_schema = 'app'"
            " and table_name in ('reviewer_auth_failures', 'reviewer_auth_alerts') order by 1, 2"
        ).fetchall()
    assert columns == [
        ("reviewer_auth_alerts", "created_at"),
        ("reviewer_auth_alerts", "day"),
        ("reviewer_auth_alerts", "failures"),
        ("reviewer_auth_alerts", "first_at"),
        ("reviewer_auth_alerts", "last_at"),
        ("reviewer_auth_alerts", "mail_day"),
        ("reviewer_auth_alerts", "source_hash"),
        ("reviewer_auth_failures", "failures"),
        ("reviewer_auth_failures", "recent"),
        ("reviewer_auth_failures", "source_hash"),
        ("reviewer_auth_failures", "updated_at"),
    ]
    with owner() as conn:
        assert [row[0] for row in conn.execute(
            "select column_name from information_schema.columns where table_schema = 'app'"
            " and table_name = 'reviewer_auth_skips' order by 1"
        ).fetchall()] == ["at_cap", "busy_200", "busy_401", "writer"]  # fmt: skip


def test_a_source_must_be_a_32_byte_hash(api: Conn) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        record_failure(api, ADDRESS.encode(), T0)


# --- the bounded counter table ----------------------------------------------------------------------------------------


def test_at_the_cap_a_new_source_is_not_tracked_and_tracked_sources_keep_counting(
    api: Conn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reviewer_alerts, "MAX_SOURCES", 3)
    sources = [bytes([n]) * 32 for n in (1, 2, 3)]
    for source in sources:
        fail(api, source, 0)
    assert record_failure(api, b"\x04" * 32, T0 + timedelta(minutes=1)) is None
    assert [row[0] for row in tracked()] == sources
    assert fail(api, sources[0], 1, 2, 3, 4) == [False, False, False, True]
    assert tracked()[0] == (sources[0], 5)
    assert [row[0] for row in alerts()] == [sources[0]]


def test_at_the_cap_stale_rows_are_evicted_oldest_first_in_a_bounded_batch(
    api: Conn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reviewer_alerts, "MAX_SOURCES", 4)
    monkeypatch.setattr(reviewer_alerts, "EVICT_BATCH", 2)
    stale = [bytes([n]) * 32 for n in (1, 2, 3)]
    for n, source in enumerate(stale):  # untouched for a day and 3, 2 and 1 hours
        fail(api, source, 0, start=T0 - KEEP_SOURCES - timedelta(hours=3 - n))
    fail(api, A, 0, start=T0 - timedelta(hours=23))
    fail(api, A, 0)  # a tracked source: nothing evicted
    assert len(tracked()) == 4
    fail(api, B, 0)  # a new source at the cap: the two oldest stale rows go, without the daily job
    assert [row[0] for row in tracked()] == [stale[2], A, B]


# The eviction as `delete ... where source_hash in (select ... limit ... for update skip locked)`. A nested-loop semi
# join runs that subquery again for every row of the outer scan; each run skips the rows the delete already removed
# and locks the next batch, so far more than the limit go.
IN_SUBQUERY = (
    "delete from app.reviewer_auth_failures where source_hash in ("
    " select source_hash from app.reviewer_auth_failures where updated_at < %(cutoff)s"
    " order by updated_at limit %(limit)s for update skip locked)"
)
# Leaves the planner only nested loops without a materialize node, for this transaction alone.
NESTED_LOOP_ONLY = (
    "set local enable_hashjoin = off",
    "set local enable_mergejoin = off",
    "set local enable_hashagg = off",
    "set local enable_sort = off",
    "set local enable_material = off",
)


def test_at_the_cap_the_eviction_deletes_at_most_a_batch_even_in_a_nested_loop_plan(
    api: Conn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reviewer_alerts, "MAX_SOURCES", 200)
    monkeypatch.setattr(reviewer_alerts, "EVICT_BATCH", 2)
    with owner() as conn:  # 200 rows a day stale, oldest first in the heap as well, and planner statistics on them
        conn.execute(
            "insert into app.reviewer_auth_failures (source_hash, recent, failures, updated_at)"
            " select sha256(int4send(n)), array[t], 1, t from generate_series(1, 200) as n,"
            " lateral (select %s::timestamptz + n * interval '1 second' as t) as at",
            (T0 - 2 * KEEP_SOURCES,),
        )
        conn.execute("analyze app.reviewer_auth_failures")
        oldest = [row[0] for row in conn.execute(
            "select source_hash from app.reviewer_auth_failures order by updated_at limit 2"
        ).fetchall()]  # fmt: skip
    evict = {"cutoff": T0 - KEEP_SOURCES, "limit": 2}

    def plan(sql: LiteralString) -> str:
        return "\n".join(row["QUERY PLAN"] for row in api.execute("explain (costs off) " + sql, evict).fetchall())

    # These settings do provoke the trap: the old form plans a nested-loop semi join and deletes more than the limit.
    with api.transaction(force_rollback=True):
        for setting in NESTED_LOOP_ONLY:
            api.execute(setting)
        assert "Nested Loop Semi Join" in plan(IN_SUBQUERY)
        assert api.execute(IN_SUBQUERY, evict).rowcount > 2
    assert len(tracked()) == 200

    with api.transaction():
        for setting in NESTED_LOOP_ONLY:
            api.execute(setting)
        assert "CTE stale" in plan(reviewer_alerts.EVICT)
        assert fail(api, B, 0) == [False]  # a new source at the cap: exactly one batch of the oldest goes
    left = {row[0] for row in tracked()}
    assert len(left) == 200 - 2 + 1
    assert B in left
    assert not left & set(oldest)


def test_below_the_cap_stale_rows_wait_for_the_daily_job(api: Conn, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reviewer_alerts, "MAX_SOURCES", 3)
    old = b"\x01" * 32
    fail(api, old, 0, start=T0 - timedelta(days=2))
    fail(api, B, 0)
    assert [row[0] for row in tracked()] == [old, B]


def test_at_the_cap_stale_rows_make_room(api: Conn, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reviewer_alerts, "MAX_SOURCES", 2)
    fail(api, b"\x01" * 32, 0, start=T0 - timedelta(days=2))
    fail(api, A, 0)
    assert fail(api, B, 0) == [False]
    assert [row[0] for row in tracked()] == [A, B]


def test_at_the_cap_an_oldest_row_under_a_day_old_refuses_the_new_source(
    api: Conn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reviewer_alerts, "MAX_SOURCES", 2)
    old = b"\x01" * 32
    fail(api, old, 0, start=T0 - KEEP_SOURCES + timedelta(minutes=1))
    fail(api, A, 0)
    assert record_failure(api, B, T0) is None
    assert [row[0] for row in tracked()] == [old, A]
    assert fail(api, B, 2) == [False]  # two minutes later the oldest is a day stale: evicted, B recorded
    assert [row[0] for row in tracked()] == [A, B]


def test_the_eviction_skips_rows_another_recording_holds(api: Conn, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reviewer_alerts, "MAX_SOURCES", 1)
    old = b"\x01" * 32
    fail(api, old, 0, start=T0 - timedelta(days=2))
    with owner() as other, other.transaction():
        other.execute("select 1 from app.reviewer_auth_failures where source_hash = %s for update", (old,))
        started = time.monotonic()
        assert record_failure(api, B, T0) is None  # does not wait for the locked row, and leaves it
        assert time.monotonic() - started < 1
    assert [row[0] for row in tracked()] == [old]


# --- never waiting on the shared pool ---------------------------------------------------------------------------------


def hold_idle(client: TestClient) -> list[Any]:
    """Check out every idle connection of the app's pool, as a burst of other requests would."""
    pool = cast("FastAPI", client.app).state.pool
    held: list[Any] = []
    while pool.get_stats()["pool_available"] > 0:
        held.append(pool.getconn())
    return held


def release(client: TestClient, held: list[Any]) -> None:
    for conn in held:
        cast("FastAPI", client.app).state.pool.putconn(conn)


def test_a_401_with_no_idle_connection_answers_at_once_and_skips(
    client: TestClient, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(reviewer_alerts, "_skips", reviewer_alerts._Skips())
    headers = {"Authorization": f"Bearer {PRESENTED}", "X-Forwarded-For": ADDRESS}
    held = hold_idle(client)
    try:
        started = time.monotonic()
        response = client.get(QUEUE_URL, headers=headers)
        assert time.monotonic() - started < 1  # #422 waited up to 2 s here
        assert response.status_code == 401 and response.headers["WWW-Authenticate"] == "Bearer"
    finally:
        release(client, held)
    assert tracked() == [] and skips() == []
    assert "reviewer 401 recording skipped busy_401=1 busy_200=0 at_cap=0" in caplog.text
    assert client.get(QUEUE_URL, headers=headers).status_code == 401
    assert [row[1] for row in tracked()] == [1]  # an idle connection again: recorded
    assert skips() == [(1, 0, 0)]  # and the skip saved with the same checkout


def test_an_accepted_token_with_no_idle_connection_skips_the_reset(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(reviewer_alerts, "_skips", reviewer_alerts._Skips())
    for _ in range(3):
        client.get(QUEUE_URL, headers={"Authorization": f"Bearer {PRESENTED}", "X-Forwarded-For": ADDRESS})
    accepted = {"Authorization": f"Bearer {CONFIGURED}", "X-Forwarded-For": ADDRESS}
    held = hold_idle(client)
    try:
        # The queue read itself still gets a connection (the pool grows); only the reset is skipped.
        assert client.get(QUEUE_URL, headers=accepted).status_code == 200
    finally:
        release(client, held)
    assert [row[1] for row in tracked()] == [3]
    assert client.get(QUEUE_URL, headers=accepted).status_code == 200
    assert tracked() == []
    assert skips() == [(0, 1, 0)]


# --- the skip flush and a row lock ------------------------------------------------------------------------------------


@contextmanager
def skips_row_locked() -> Iterator[None]:
    """Hold this process's row in app.reviewer_auth_skips, as the daily job's reset does until it commits. Should a
    flush wait for it regardless, the server ends this session after 10 s: the test fails on its timing, never hangs."""
    with owner() as other:
        other.execute("set idle_in_transaction_session_timeout = '10s'")
        with other.transaction():
            other.execute(
                "select 1 from app.reviewer_auth_skips where writer = %s for update", (reviewer_alerts.WRITER,)
            )
            yield


def lock_timeouts(client: TestClient) -> list[Any]:
    """The lock_timeout on every idle connection of the app's pool."""
    held = hold_idle(client)
    try:
        return [conn.execute("show lock_timeout").fetchone() for conn in held]
    finally:
        release(client, held)


def test_a_flush_meeting_a_row_lock_gives_up_in_the_request_and_keeps_the_counts_and_the_401(
    client: TestClient, api: Conn, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(reviewer_alerts, "WRITER", uuid.uuid4())
    default = api.execute("show lock_timeout").fetchone()
    assert default != {"lock_timeout": "10ms"}
    skip(api, busy_200=1)  # this process's row, saved by an earlier flush
    reviewer_alerts._skips.add("busy_401")
    headers = {"Authorization": f"Bearer {PRESENTED}", "X-Forwarded-For": ADDRESS}
    with skips_row_locked():
        started = time.monotonic()
        response = client.get(QUEUE_URL, headers=headers)
        assert time.monotonic() - started < 1  # 10 ms for the row, not until the job commits
        assert response.status_code == 401 and response.headers["WWW-Authenticate"] == "Bearer"
    assert [row[1] for row in tracked()] == [1]  # the 401 committed in its own transaction
    assert skips() == [(0, 1, 0)]  # the flush rolled back
    assert reviewer_alerts._skips.pending == Counter(busy_401=1)  # and its counts wait for the next connection
    assert "reviewer 401 skip counts not saved error=LockNotAvailable" in caplog.text
    timeouts = lock_timeouts(client)
    assert timeouts and all(t == default for t in timeouts)  # back in the pool without the 10 ms
    assert client.get(QUEUE_URL, headers=headers).status_code == 401  # the lock released: saved
    assert [row[1] for row in tracked()] == [2]
    assert skips() == [(1, 1, 0)] and not reviewer_alerts._skips.pending


def test_the_shutdown_flush_waits_up_to_1s_for_a_locked_row_then_keeps_the_counts(
    api: Conn, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(reviewer_alerts, "WRITER", uuid.uuid4())
    default = api.execute("show lock_timeout").fetchone()
    skip(api, busy_200=1)
    reviewer_alerts._skips.add("at_cap")
    pool = open_pool(API_DB_URL)
    try:
        pool.wait(timeout=10)
        with skips_row_locked():
            started = time.monotonic()
            flush_at_shutdown(pool)  # never raises
            waited = time.monotonic() - started
        assert 0.9 <= waited < 5  # its 1 s, neither the request's 10 ms nor until the job commits
        assert skips() == [(0, 1, 0)]
        assert reviewer_alerts._skips.pending == Counter(at_cap=1)
        assert "reviewer 401 skip counts not saved error=LockNotAvailable" in caplog.text
        flush_at_shutdown(pool)
        assert skips() == [(0, 1, 1)] and not reviewer_alerts._skips.pending
        with pool.connection() as conn:
            assert conn.execute("show lock_timeout").fetchone() == default
    finally:
        pool.close()


def test_the_lock_timeout_ends_with_the_flush_transaction(api: Conn) -> None:
    default = api.execute("show lock_timeout").fetchone()
    assert default != {"lock_timeout": "10ms"}
    skip(api, busy_401=1)
    assert skips() == [(1, 0, 0)]
    assert api.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
    assert api.execute("show lock_timeout").fetchone() == default


# --- the daily mail ---------------------------------------------------------------------------------------------------


def test_one_mail_a_day_lists_every_source_not_mailed_yet(
    api: Conn, admin: str, resend: tuple[str, list[dict[str, Any]], list[int]]
) -> None:
    base, requests, _ = resend
    fail(api, A, 0, 1, 2, 3, 4)
    fail(api, B, 0, 1, 2, 3, 4, 5, 6)
    assert send_reviewer_alerts(API_DB_URL, KEY, base, now=MORNING) == {
        "status": "sent",
        "sources": 2,
        "skipped": {"busy_401": 0, "busy_200": 0, "at_cap": 0},
        "sent": ["2026-12-09"],
        "failed": [],
    }
    [mail] = requests
    assert mail["key"] == "reviewer-alert/2026-12-09"
    lines = mail["body"]["text"].splitlines()
    assert lines[0] == "alert: reviewer_auth_failures" and lines[3] == "sources: 2"
    assert lines[4] == "skipped since the previous mail: busy_401=0 busy_200=0 at_cap=0"
    assert lines[6:] == [
        "source aaaaaaaaaaaa: 401s=5 window=2026-12-08 10:00..2026-12-08 10:04 (Asia/Taipei)",
        "source bbbbbbbbbbbb: 401s=7 window=2026-12-08 10:00..2026-12-08 10:06 (Asia/Taipei)",
    ]
    assert admin in mail["body"]["to"]
    # A source due later the same day waits for tomorrow's mail; the day's mail is not sent twice.
    fail(api, A, 0, 1, 2, 3, 4, start=MORNING)
    assert send_reviewer_alerts(API_DB_URL, KEY, base, now=MORNING + timedelta(hours=1))["status"] == "nothing"
    assert len(requests) == 1
    result = send_reviewer_alerts(API_DB_URL, KEY, base, now=MORNING + timedelta(days=1))
    assert result["status"] == "sent" and result["sources"] == 1
    assert requests[-1]["key"] == "reviewer-alert/2026-12-10" and "sources: 1" in requests[-1]["body"]["text"]


def test_a_failed_send_is_retried_with_the_stored_payload_and_key(
    api: Conn, admin: str, resend: tuple[str, list[dict[str, Any]], list[int]]
) -> None:
    base, requests, statuses = resend
    fail(api, A, 0, 1, 2, 3, 4)
    statuses.append(500)
    assert send_reviewer_alerts(API_DB_URL, KEY, base, now=MORNING)["status"] == "failed"
    fail(api, B, 0, 1, 2, 3, 4, start=MORNING)  # due after the mail was stored: not added to it
    assert send_reviewer_alerts(API_DB_URL, KEY, base, now=MORNING + timedelta(minutes=10))["status"] == "sent"
    first, again = requests
    assert first == again  # same key, same body: no Resend 409
    # A mail never accepted is still retried on a later day, before that day's own mail.
    with owner() as conn:
        conn.execute("update app.newsroom_alert_mail set sent_at = null")
    requests.clear()
    assert send_reviewer_alerts(API_DB_URL, KEY, base, now=MORNING + timedelta(days=1))["sent"] == [
        "2026-12-09",
        "2026-12-10",
    ]
    assert [r["key"] for r in requests] == ["reviewer-alert/2026-12-09", "reviewer-alert/2026-12-10"]
    assert requests[0]["body"] == first["body"]


def test_without_admins_nothing_is_stored(api: Conn, resend: tuple[str, list[dict[str, Any]], list[int]]) -> None:
    base, requests, _ = resend
    with owner() as conn:
        if conn.execute("select count(*) from app.feedback_recipients()").fetchone() != (0,):
            pytest.skip("other admin accounts exist in this database")
    fail(api, A, 0, 1, 2, 3, 4)
    skip(api, at_cap=2)
    assert send_reviewer_alerts(API_DB_URL, KEY, base, now=MORNING) == {
        "status": "no-recipients",
        "sources": 1,
        "skipped": {"busy_401": 0, "busy_200": 0, "at_cap": 2},
    }
    assert requests == []
    assert [row[0] for row in alerts()] == [A]
    assert skips() == [(0, 0, 2)]  # not reset: nothing carries them yet


def test_a_dry_run_sends_stores_and_prunes_nothing(
    api: Conn, admin: str, resend: tuple[str, list[dict[str, Any]], list[int]]
) -> None:
    base, requests, _ = resend
    fail(api, A, 0, 1, 2, 3, 4)
    fail(api, B, 0, start=T0 - timedelta(days=3))
    skip(api, busy_401=4)
    assert send_reviewer_alerts(API_DB_URL, None, base, now=MORNING) == {
        "status": "dry-run",
        "sources": 1,
        "retry": 0,
        "skipped": {"busy_401": 4, "busy_200": 0, "at_cap": 0},
    }
    assert requests == []
    with owner() as conn:
        assert conn.execute("select count(*) from app.newsroom_alert_mail").fetchone() == (0,)
        assert conn.execute("select count(*) from app.reviewer_auth_failures").fetchone() == (2,)
    assert skips() == [(4, 0, 0)]


# --- the skip counts in the daily mail --------------------------------------------------------------------------------


def skip_line(mail: dict[str, Any]) -> str:
    [line] = [x for x in mail["body"]["text"].splitlines() if x.startswith("skipped ")]
    return line


def test_instances_counts_add_up_and_the_mail_reads_and_resets_them(
    api: Conn, admin: str, resend: tuple[str, list[dict[str, Any]], list[int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    base, requests, _ = resend
    monkeypatch.setattr(reviewer_alerts, "WRITER", uuid.uuid4())
    skip(api, busy_401=2, at_cap=1)
    skip(api, busy_200=1)  # the same process again: its own row grows
    skip(api, writer=uuid.uuid4(), busy_401=3, at_cap=4)  # another instance
    assert sorted(skips()) == [(2, 1, 1), (3, 0, 4)]
    fail(api, A, 0, 1, 2, 3, 4)
    result = send_reviewer_alerts(API_DB_URL, KEY, base, now=MORNING)
    assert result["status"] == "sent" and result["skipped"] == {"busy_401": 5, "busy_200": 1, "at_cap": 5}
    [mail] = requests
    assert skip_line(mail) == "skipped since the previous mail: busy_401=5 busy_200=1 at_cap=5"
    assert skips() == []  # reset with the mail that carries them
    skip(api, busy_401=1)  # counted after the mail: tomorrow's
    assert send_reviewer_alerts(API_DB_URL, KEY, base, now=MORNING + timedelta(hours=1))["status"] == "nothing"
    assert skips() == [(1, 0, 0)]
    send_reviewer_alerts(API_DB_URL, KEY, base, now=MORNING + timedelta(days=1))
    assert skip_line(requests[-1]) == "skipped since the previous mail: busy_401=1 busy_200=0 at_cap=0"


def test_skipped_401s_or_at_cap_alone_are_mailed(
    api: Conn, admin: str, resend: tuple[str, list[dict[str, Any]], list[int]]
) -> None:
    base, requests, _ = resend
    skip(api, at_cap=7)
    assert send_reviewer_alerts(API_DB_URL, KEY, base, now=MORNING)["status"] == "sent"
    [mail] = requests
    assert "sources: 0" in mail["body"]["text"].splitlines()
    assert skip_line(mail) == "skipped since the previous mail: busy_401=0 busy_200=0 at_cap=7"
    assert skips() == []


def test_skipped_resets_alone_wait_for_the_next_mail(
    api: Conn, admin: str, resend: tuple[str, list[dict[str, Any]], list[int]]
) -> None:
    base, requests, _ = resend
    skip(api, busy_200=2)
    assert send_reviewer_alerts(API_DB_URL, KEY, base, now=MORNING) == {"status": "nothing"}
    assert requests == [] and skips() == [(0, 2, 0)]
    fail(api, A, 0, 1, 2, 3, 4, start=MORNING)
    send_reviewer_alerts(API_DB_URL, KEY, base, now=MORNING + timedelta(days=1))
    assert skip_line(requests[0]) == "skipped since the previous mail: busy_401=0 busy_200=2 at_cap=0"


def test_a_failed_send_keeps_the_counts_in_the_stored_mail(
    api: Conn, admin: str, resend: tuple[str, list[dict[str, Any]], list[int]]
) -> None:
    base, requests, statuses = resend
    skip(api, busy_401=9)
    statuses.append(500)
    assert send_reviewer_alerts(API_DB_URL, KEY, base, now=MORNING)["status"] == "failed"
    assert skips() == []  # moved into the stored payload, not lost
    skip(api, busy_401=1)  # after the mail was stored: not added to it
    assert send_reviewer_alerts(API_DB_URL, KEY, base, now=MORNING + timedelta(minutes=10))["status"] == "sent"
    first, again = requests
    assert first == again  # the identical payload, counts included
    assert skip_line(again) == "skipped since the previous mail: busy_401=9 busy_200=0 at_cap=0"
    assert skips() == [(1, 0, 0)]


def test_a_mail_stored_by_another_run_first_leaves_the_counts(
    api: Conn, admin: str, resend: tuple[str, list[dict[str, Any]], list[int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    base, _, _ = resend
    skip(api, at_cap=3)
    render = reviewer_alerts.render

    def racing(*args: Any) -> dict[str, Any]:
        # Another run of the job stores today's mail between this run's read and its insert.
        with owner() as conn:
            conn.execute(
                "insert into app.newsroom_alert_mail (alert_id, day, payload) values (%s, %s, '{}')",
                (ALERT_ID, date(2026, 12, 9)),
            )
        return render(*args)

    monkeypatch.setattr(reviewer_alerts, "render", racing)
    send_reviewer_alerts(API_DB_URL, KEY, base, now=MORNING)
    assert skips() == [(0, 0, 3)]  # the reset rolled back with the insert that lost


def test_old_rows_are_pruned(api: Conn, admin: str, resend: tuple[str, list[dict[str, Any]], list[int]]) -> None:
    base, _, _ = resend
    fail(api, A, 0, 1, 2, 3, 4, start=MORNING - timedelta(days=40))  # an alert from 40 days ago
    fail(api, A, 0, start=MORNING - timedelta(days=2))  # then untouched for two days: no streak left
    fail(api, B, 0, start=MORNING - timedelta(hours=1))
    send_reviewer_alerts(API_DB_URL, KEY, base, now=MORNING)
    with owner() as conn:
        assert conn.execute("select source_hash from app.reviewer_auth_failures").fetchall() == [(B,)]
    assert alerts() == []


def test_the_newsroom_job_never_retries_the_reviewer_mail(
    resend: tuple[str, list[dict[str, Any]], list[int]],
) -> None:
    base, requests, _ = resend
    payload = {"from": "x", "to": ["a@example.test"], "subject": "s", "text": "t", "html": "h"}
    with owner() as conn:
        conn.execute("delete from app.news_runs where stage = 'summary'")
        conn.execute(
            "insert into app.news_runs (stage, started_at, finished_at, status, summary)"
            " values ('summary', %s, %s, 'ok', %s)",
            (MORNING, MORNING, Jsonb({"sources_with_items": 1, "auto_publish": 0})),
        )
        conn.execute(
            "insert into app.newsroom_alert_mail (alert_id, day, payload) values (%s, %s, %s)",
            (ALERT_ID, date(2026, 12, 9), Jsonb(payload)),
        )
        try:
            send_newsroom_alerts(API_DB_URL, "https://guthub.tw", KEY, base, now=MORNING)
            assert [r for r in requests if r["key"].endswith(f"/{ALERT_ID}/2026-12-09")] == []
            assert conn.execute(
                "select sent_at from app.newsroom_alert_mail where alert_id = %s", (ALERT_ID,)
            ).fetchone() == (None,)
        finally:
            conn.execute("delete from app.news_runs where stage = 'summary'")


def test_an_unknown_alert_id_is_still_refused() -> None:
    with owner() as conn, pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            "insert into app.newsroom_alert_mail (alert_id, day, payload) values ('reviewer_other', %s, '{}')",
            (date(2026, 12, 9),),
        )
