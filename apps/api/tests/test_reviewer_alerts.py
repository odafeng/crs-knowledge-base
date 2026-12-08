"""Repeated 401s on the reviewer token route (ADR-0022): the rule, the source hash, and what the request path does.

No database: the pool is a stand-in that keeps the two tables in memory and records every statement and parameter,
so a token, header or address that reached it would show. test_reviewer_alerts_db.py repeats the rule, the dedupe and
the mail against the real database.
"""

import logging
from collections import Counter
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

import psycopg
import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from psycopg_pool import ConnectionPool, PoolTimeout
from pydantic import SecretStr

from guthub_api import maintenance, reviewer_alerts
from guthub_api.db import get_conn
from guthub_api.main import API_PREFIX, create_app
from guthub_api.reviewer_alerts import (
    ALERT,
    BUMP,
    EVICT,
    FAIL,
    FLUSH,
    FLUSH_LOCK_TIMEOUT,
    KEEP_SOURCES,
    SHUTDOWN_LOCK_TIMEOUT,
    THRESHOLD,
    TRACKED,
    WINDOW,
    due,
    record_failure,
    render,
    source_key,
    worth_a_mail,
)
from guthub_api.settings import Settings
from guthub_api.surgeon_reviewer import QUEUE, ROUTE

if TYPE_CHECKING:
    from fastapi import FastAPI

QUEUE_URL = f"{API_PREFIX}{ROUTE}"
CONFIGURED = "cfg-Lq8Zr3Wt6Yb1Nm4Vx7Kc0Hs5Df2Gj9Pa"
# Distinctive values a leak would carry: the guessed token, a header and the caller's address.
PRESENTED = "GUESSED-zz9q-PRESENTED-TOKEN-0x5eed-do-not-store"
AGENT = "Scanner/PRESENTED-HEADER-VALUE"
ADDRESS = "203.0.113.77"
T0 = datetime(2026, 12, 8, 2, 0, tzinfo=UTC)  # 10:00 in Taipei


class Store:
    """The three tables as the SQL keeps them: the last five 401 times and the consecutive count per source, the day's
    alert per source, and the skip counts per writer."""

    def __init__(self) -> None:
        self.sources: dict[bytes, tuple[list[datetime], int]] = {}
        self.alerts: dict[tuple[bytes, Any], int] = {}
        self.skips: dict[Any, Counter[str]] = {}
        self.params: list[Any] = []
        self.flush_error: Exception | None = None
        # begin, commit and rollback, the lock timeout set, and the lock timeout in force at each FLUSH
        self.events: list[str] = []


class FakeConn:
    """An autocommit connection: transaction() is BEGIN ... COMMIT, and SET LOCAL lasts until it ends (outside one,
    Postgres only warns and sets nothing)."""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.in_transaction = False
        self.lock_timeout: str | None = None

    @contextmanager
    def transaction(self) -> Generator[None]:
        self.store.events.append("begin")
        self.in_transaction = True
        try:
            yield
        except BaseException:
            self.store.events.append("rollback")
            raise
        else:
            self.store.events.append("commit")
        finally:
            self.in_transaction, self.lock_timeout = False, None

    def execute(self, statement: str, params: Any = None) -> "FakeCursor":
        self.store.params.append(params)
        sources = self.store.sources
        if statement.startswith("set local lock_timeout"):
            if self.in_transaction:
                self.lock_timeout = statement.split("'")[1]
                self.store.events.append(f"lock_timeout={self.lock_timeout}")
            return FakeCursor(None)
        if statement == BUMP:
            if params["source"] not in sources:
                return FakeCursor(None)
            return self.fail(params)
        if statement == EVICT:
            stale = sorted((recent[-1], s) for s, (recent, _) in sources.items() if recent[-1] < params["cutoff"])
            for _, source in stale[: params["limit"]]:
                del sources[source]
            return FakeCursor(None, rowcount=len(stale[: params["limit"]]))
        if statement == TRACKED:
            return FakeCursor({"n": min(len(sources), params["cap"])})
        if statement == FAIL:
            return self.fail(params)
        if statement == ALERT:
            key = (params["source"], params["day"])
            inserted = key not in self.store.alerts
            self.store.alerts[key] = max(self.store.alerts.get(key, 0), params["failures"])
            return FakeCursor({"inserted": inserted})
        if statement == FLUSH:
            self.store.events.append(f"flush lock_timeout={self.lock_timeout}")
            if self.store.flush_error is not None:
                raise self.store.flush_error
            counts = self.store.skips.setdefault(params["writer"], Counter())
            counts.update({k: v for k, v in params.items() if k != "writer"})
            return FakeCursor(None)
        if statement.startswith("delete from app.reviewer_auth_failures"):
            sources.pop(params[0], None)
            return FakeCursor(None)
        raise AssertionError(statement)

    def fail(self, params: dict[str, Any]) -> "FakeCursor":
        recent, failures = self.store.sources.get(params["source"], ([], 0))
        recent, failures = [*recent, params["now"]][-5:], failures + 1
        self.store.sources[params["source"]] = (recent, failures)
        return FakeCursor({"recent": recent, "failures": failures})


class FakeCursor:
    def __init__(self, row: dict[str, Any] | None, rowcount: int = -1) -> None:
        self.row = row
        self.rowcount = rowcount

    def fetchone(self) -> dict[str, Any] | None:
        return self.row


class FakePool:
    """The shared pool as recording sees it: how many connections are idle, how many requests wait for one, and what
    a checkout gets. `timeouts` records the timeout of every checkout."""

    def __init__(self, error: Exception | None = None, available: int = 1, waiting: int = 0) -> None:
        self.store = Store()
        self.error = error
        self.available = available
        self.waiting = waiting
        self.used = 0
        self.timeouts: list[float | None] = []
        self.conns: list[FakeConn] = []

    def get_stats(self) -> dict[str, int]:
        return {"pool_available": self.available, "requests_waiting": self.waiting}

    @contextmanager
    def connection(self, timeout: float | None = None) -> Iterator[FakeConn]:
        self.used += 1
        self.timeouts.append(timeout)
        if self.error is not None:
            raise self.error
        self.conns.append(FakeConn(self.store))
        yield self.conns[-1]

    def close(self) -> None:
        pass


class QueueConn:
    """The queue read itself: an empty queue."""

    @contextmanager
    def transaction(self) -> Generator[None]:
        yield

    def execute(self, statement: str, params: Any = None) -> "Rows":
        assert statement in (QUEUE, "set transaction read only")
        return Rows()


class Rows:
    def fetchall(self) -> list[Any]:
        return []


def make_client(pool: FakePool | ConnectionPool[Any] | None, token: str | None = CONFIGURED) -> TestClient:
    app = create_app(
        Settings(environment="test", surgeon_roster_url=None, reviewer_token=SecretStr(token) if token else None)
    )
    app.state.pool = pool
    app.dependency_overrides[get_conn] = QueueConn
    return TestClient(app)


def guess(client: TestClient, address: str = ADDRESS, token: str = PRESENTED) -> int:
    headers = {"Authorization": f"Bearer {token}", "User-Agent": AGENT, "X-Forwarded-For": f"10.9.9.9, {address}"}
    return client.get(QUEUE_URL, headers=headers).status_code


def read(client: TestClient, address: str = ADDRESS) -> int:
    headers = {"Authorization": f"Bearer {CONFIGURED}", "X-Forwarded-For": address}
    return client.get(QUEUE_URL, headers=headers).status_code


def logged(caplog: pytest.LogCaptureFixture) -> str:
    return caplog.text + "".join(repr(vars(r)) for r in caplog.records)


def lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "guthub_api.reviewer_alerts"]


@pytest.fixture(autouse=True)
def fresh_skips(monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test starts with no skips counted and the skip log not yet written."""
    monkeypatch.setattr(reviewer_alerts, "_skips", reviewer_alerts._Skips())


# --- the rule ---------------------------------------------------------------------------------------------------------


def minutes(*offsets: float) -> list[datetime]:
    return [T0 + timedelta(minutes=m) for m in offsets]


def test_four_401s_within_the_window_are_not_yet_an_alert_and_the_fifth_is() -> None:
    assert THRESHOLD == 5
    assert timedelta(minutes=15) == WINDOW
    assert not due(minutes(0, 1, 2, 3))
    assert due(minutes(0, 1, 2, 3, 4))


def test_five_401s_spread_over_more_than_the_window_are_no_alert() -> None:
    assert not due(minutes(0, 5, 10, 15, 20))
    assert not due(minutes(0, 4, 8, 12, 15.01))
    assert due(minutes(0, 4, 8, 12, 15))  # the newest exactly 15 minutes after the oldest still counts


def test_only_the_last_five_401s_count_so_a_slow_start_does_not_hide_a_burst() -> None:
    assert due(minutes(0, 14, 16, 17, 18, 19)[-5:])
    assert due(minutes(14, 16, 17, 18, 19))


def test_the_order_two_instances_wrote_does_not_matter() -> None:
    assert due(minutes(1, 0, 3, 2, 4))


# --- the source -------------------------------------------------------------------------------------------------------


def source_of(headers: dict[str, str], token: str = CONFIGURED) -> bytes:
    seen: list[bytes] = []
    app = create_app(Settings(environment="test", surgeon_roster_url=None))

    @app.get("/probe")
    def probe(request: Request) -> None:
        seen.append(reviewer_alerts.source_hash(source_key(token), request))

    TestClient(app).get("/probe", headers=headers)
    return seen[0]


def test_the_source_is_the_address_cloud_run_appended_not_what_the_caller_wrote_before_it() -> None:
    assert source_of({"X-Forwarded-For": "1.1.1.1, 203.0.113.7"}) == source_of({"X-Forwarded-For": "203.0.113.7"})
    assert source_of({"X-Forwarded-For": "203.0.113.7"}) != source_of({"X-Forwarded-For": "203.0.113.8"})


def test_an_ipv6_source_counts_per_64() -> None:
    a = source_of({"X-Forwarded-For": "2001:db8:1:2::1"})
    assert a == source_of({"X-Forwarded-For": "2001:db8:1:2:ffff::9"})
    assert a != source_of({"X-Forwarded-For": "2001:db8:1:3::1"})


def test_the_source_is_a_keyed_hash_that_changes_with_the_configured_token() -> None:
    headers = {"X-Forwarded-For": ADDRESS}
    hashed = source_of(headers)
    assert len(hashed) == 32 and ADDRESS.encode() not in hashed
    assert hashed != source_of(headers, token=CONFIGURED[::-1])
    assert source_key(CONFIGURED) != CONFIGURED.encode()


# --- the request path -------------------------------------------------------------------------------------------------


def test_five_wrong_tokens_from_one_source_record_one_alert(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    pool = FakePool()
    client = make_client(pool)
    for _ in range(4):
        assert guess(client) == 401
    assert pool.store.alerts == {}
    assert guess(client) == 401
    [(source, day)] = pool.store.alerts
    assert pool.store.alerts[(source, day)] == 5
    [line] = [r.getMessage() for r in caplog.records if r.name == "guthub_api.reviewer_alerts"]
    assert line == f"reviewer 401 alert due source={source.hex()[:12]} failures=5"
    for _ in range(3):
        assert guess(client) == 401
    assert pool.store.alerts == {(source, day): 8}  # the same day's alert, its count raised, no second log line
    assert len([r for r in caplog.records if r.name == "guthub_api.reviewer_alerts"]) == 1


def test_an_accepted_token_resets_the_count() -> None:
    pool = FakePool()
    client = make_client(pool)
    for _ in range(4):
        assert guess(client) == 401
    assert read(client) == 200
    assert pool.store.sources == {}
    for _ in range(4):
        assert guess(client) == 401
    assert pool.store.alerts == {}
    [(_recent, failures)] = pool.store.sources.values()
    assert failures == 4


def test_an_accepted_token_resets_only_its_own_source_and_sources_are_independent() -> None:
    pool = FakePool()
    client = make_client(pool)
    for _ in range(4):
        guess(client, address="198.51.100.1")
        guess(client, address="198.51.100.2")
    assert read(client, address="198.51.100.2") == 200
    guess(client, address="198.51.100.1")
    guess(client, address="198.51.100.2")
    assert len(pool.store.alerts) == 1 and len(pool.store.sources) == 2


def test_nothing_is_recorded_where_the_route_does_not_exist_or_there_is_no_database() -> None:
    pool = FakePool()
    assert guess(make_client(pool, token=None)) == 404
    assert pool.used == 0
    assert guess(make_client(None)) == 401


def test_neither_token_nor_any_header_or_address_reaches_the_store_or_the_logs(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    pool = FakePool()
    client = make_client(pool)
    for _ in range(6):
        guess(client)
    read(client)
    stored = repr(pool.store.params) + repr(pool.store.sources) + repr(pool.store.alerts)
    text = logged(caplog)
    for value in (PRESENTED, CONFIGURED, AGENT, ADDRESS, "10.9.9.9", "Scanner"):
        assert value not in stored
        assert value not in text
        assert value.encode() not in b"".join(
            p["source"] for p in pool.store.params if isinstance(p, dict) and "source" in p
        )
    # Only these parameters ever reach the database.
    assert {key for p in pool.store.params if isinstance(p, dict) for key in p} <= {
        "source",
        "now",
        "day",
        "failures",
        "first",
        "last",
        "cutoff",
        "limit",
        "cap",
    }
    assert pool.store.skips == {}  # nothing skipped, so no flush


@pytest.mark.parametrize(
    "error",
    [psycopg.OperationalError("connection refused"), psycopg.errors.InsufficientPrivilege("denied"), KeyError()],
)
def test_a_recording_failure_does_not_change_the_401(caplog: pytest.LogCaptureFixture, error: Exception) -> None:
    caplog.set_level(logging.DEBUG)
    plain = make_client(None).get(QUEUE_URL, headers={"Authorization": f"Bearer {PRESENTED}"})
    broken = make_client(FakePool(error)).get(QUEUE_URL, headers={"Authorization": f"Bearer {PRESENTED}"})
    assert broken.status_code == plain.status_code == 401
    assert broken.headers["WWW-Authenticate"] == plain.headers["WWW-Authenticate"] == "Bearer"
    assert broken.json()["error"] | {"requestId": None} == plain.json()["error"] | {"requestId": None}
    [line] = [r.getMessage() for r in caplog.records if r.name == "guthub_api.reviewer_alerts"]
    assert line == f"reviewer 401 count not recorded status=401 error={type(error).__name__}"
    assert PRESENTED not in logged(caplog) and "connection refused" not in logged(caplog)


def test_a_reset_failure_does_not_change_the_200(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    assert read(make_client(FakePool(psycopg.OperationalError("down")))) == 200
    [line] = [r.getMessage() for r in caplog.records if r.name == "guthub_api.reviewer_alerts"]
    assert line == "reviewer 401 count not recorded status=200 error=OperationalError"


# --- never waiting on the shared pool ---------------------------------------------------------------------------------


SKIPPED = "reviewer 401 recording skipped busy_401={} busy_200={} at_cap={}"


@pytest.mark.parametrize(("available", "waiting"), [(0, 0), (1, 1), (3, 2)])
def test_a_401_is_not_recorded_while_no_connection_is_idle_or_a_request_waits(
    caplog: pytest.LogCaptureFixture, available: int, waiting: int
) -> None:
    caplog.set_level(logging.DEBUG)
    plain = make_client(None).get(QUEUE_URL, headers={"Authorization": f"Bearer {PRESENTED}"})
    pool = FakePool(available=available, waiting=waiting)
    busy = make_client(pool).get(QUEUE_URL, headers={"Authorization": f"Bearer {PRESENTED}"})
    assert busy.status_code == plain.status_code == 401
    assert busy.headers["WWW-Authenticate"] == "Bearer"
    assert busy.json()["error"] | {"requestId": None} == plain.json()["error"] | {"requestId": None}
    assert pool.used == 0  # never asked the pool, so never waited on it
    assert lines(caplog) == [SKIPPED.format(1, 0, 0)]


def test_an_accepted_token_does_not_wait_either(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    pool = FakePool(available=0)
    assert read(make_client(pool)) == 200
    assert pool.used == 0
    assert lines(caplog) == [SKIPPED.format(0, 1, 0)]


def test_a_checkout_waits_at_most_the_race_timeout() -> None:
    pool = FakePool()
    client = make_client(pool)
    guess(client)
    read(client)
    assert pool.timeouts == [reviewer_alerts.RACE_TIMEOUT] * 2
    assert reviewer_alerts.RACE_TIMEOUT <= 0.01


def test_only_one_recording_runs_at_a_time_and_the_rest_skip(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    pool = FakePool()
    client = make_client(pool)
    assert reviewer_alerts.RECORDERS == 1
    assert reviewer_alerts._recorders.acquire(blocking=False)  # another request's recording is running
    try:
        assert guess(client) == 401
        assert read(client) == 200
    finally:
        reviewer_alerts._recorders.release()
    assert pool.used == 0
    assert lines(caplog) == [SKIPPED.format(1, 0, 0)]  # the second skip waits for the next line
    assert guess(client) == 401
    assert pool.used == 1  # released: the next one records


def test_losing_the_idle_connection_to_another_thread_is_a_skip_not_an_error(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    assert guess(make_client(FakePool(PoolTimeout("couldn't get a connection after 0.01 sec")))) == 401
    assert lines(caplog) == [SKIPPED.format(1, 0, 0)]


def test_skips_are_logged_as_counts_at_most_once_a_minute(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.DEBUG)
    clock = [1000.0]
    monkeypatch.setattr(reviewer_alerts, "monotonic", lambda: clock[0])
    client = make_client(FakePool(available=0))
    for _ in range(50):
        guess(client, address="2001:db8:77::1")
    read(client)
    assert lines(caplog) == [SKIPPED.format(1, 0, 0)]
    clock[0] += 59
    guess(client)
    assert len(lines(caplog)) == 1
    clock[0] += 1
    guess(client)
    assert lines(caplog) == [SKIPPED.format(1, 0, 0), SKIPPED.format(51, 1, 0)]
    text = logged(caplog)
    for value in (PRESENTED, CONFIGURED, AGENT, ADDRESS, "2001:db8", "10.9.9.9"):
        assert value not in text


def test_a_real_pool_without_an_idle_connection_answers_at_once(caplog: pytest.LogCaptureFixture) -> None:
    """The installed psycopg_pool: its stats carry the two numbers read, and a pool with nothing idle is never asked
    (asked, this closed pool would raise PoolClosed, logged as a recording error)."""
    caplog.set_level(logging.DEBUG)
    pool: ConnectionPool[Any] = ConnectionPool("postgresql://127.0.0.1:1/none", open=False)
    assert {"pool_available", "requests_waiting"} <= set(pool.get_stats())
    assert guess(make_client(pool)) == 401
    assert lines(caplog) == [SKIPPED.format(1, 0, 0)]


def test_the_reset_runs_before_the_queue_read_takes_its_connection() -> None:
    """So a pool with one idle connection lends it to the reset first, instead of looking busy."""
    order: list[str] = []
    pool = FakePool()
    client = make_client(pool)

    def queue_conn() -> Iterator[QueueConn]:
        order.append("queue read")
        yield QueueConn()

    original = pool.connection

    @contextmanager
    def connection(timeout: float | None = None) -> Iterator[FakeConn]:
        order.append("reset")
        with original(timeout) as conn:
            yield conn

    pool.connection = connection  # pyright: ignore[reportAttributeAccessIssue]
    cast("FastAPI", client.app).dependency_overrides[get_conn] = queue_conn
    assert read(client) == 200
    assert order == ["reset", "queue read"]


# --- the bounded counter table ----------------------------------------------------------------------------------------


def test_at_the_cap_a_new_source_is_not_tracked_and_tracked_sources_keep_counting(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(reviewer_alerts, "MAX_SOURCES", 3)
    pool = FakePool()
    client = make_client(pool)
    for n in range(3):
        assert guess(client, address=f"198.51.100.{n}") == 401
    assert guess(client, address="2001:db8:ffff::1") == 401  # a fourth source: not tracked
    assert len(pool.store.sources) == 3
    assert lines(caplog) == [SKIPPED.format(0, 0, 1)]
    for _ in range(4):
        assert guess(client, address="198.51.100.0") == 401
    assert len(pool.store.alerts) == 1  # a tracked source still reaches its alert at the cap


def test_record_failure_returns_none_for_an_untracked_source(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reviewer_alerts, "MAX_SOURCES", 1)
    conn: Any = FakeConn(Store())
    assert record_failure(conn, b"a" * 32, T0) == (1, False)
    assert record_failure(conn, b"b" * 32, T0) is None
    assert record_failure(conn, b"a" * 32, T0) == (2, False)


def test_below_the_cap_a_new_source_evicts_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reviewer_alerts, "MAX_SOURCES", 3)
    store = Store()
    conn: Any = FakeConn(store)
    stale = b"s" * 32
    store.sources[stale] = ([T0 - KEEP_SOURCES - timedelta(hours=1)], 1)
    assert record_failure(conn, b"n" * 32, T0) == (1, False)
    assert set(store.sources) == {stale, b"n" * 32}  # the stale row waits for the daily job
    assert not any(isinstance(p, dict) and "cutoff" in p for p in store.params)


def test_at_the_cap_rows_a_day_stale_are_evicted_oldest_first_in_a_bounded_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(reviewer_alerts, "MAX_SOURCES", 4)
    monkeypatch.setattr(reviewer_alerts, "EVICT_BATCH", 2)
    store = Store()
    conn: Any = FakeConn(store)
    stale = [bytes([n]) * 32 for n in range(3)]
    for n, source in enumerate(stale):  # untouched for a day and 3, 2 and 1 hours
        store.sources[source] = ([T0 - KEEP_SOURCES - timedelta(hours=3 - n)], 1)
    fresh = b"f" * 32
    store.sources[fresh] = ([T0 - timedelta(hours=1)], 1)
    assert record_failure(conn, fresh, T0) == (2, False)  # a tracked source at the cap: nothing evicted
    assert len(store.sources) == 4
    assert record_failure(conn, b"n" * 32, T0) == (1, False)  # a new one: the two oldest stale rows go
    assert set(store.sources) == {stale[2], fresh, b"n" * 32}


def test_at_the_cap_with_the_oldest_row_under_a_day_old_a_new_source_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(reviewer_alerts, "MAX_SOURCES", 2)
    store = Store()
    conn: Any = FakeConn(store)
    record_failure(conn, b"o" * 32, T0 - KEEP_SOURCES + timedelta(minutes=1))  # 23 h 59 min ago
    record_failure(conn, b"f" * 32, T0)
    assert record_failure(conn, b"n" * 32, T0) is None
    assert set(store.sources) == {b"o" * 32, b"f" * 32}
    assert record_failure(conn, b"n" * 32, T0 + timedelta(minutes=2)) == (1, False)  # now a day stale: evicted
    assert set(store.sources) == {b"f" * 32, b"n" * 32}


# --- the skip counts, persisted ---------------------------------------------------------------------------------------


def test_skips_wait_in_memory_and_go_to_the_database_with_the_next_connection() -> None:
    pool = FakePool(available=0)
    client = make_client(pool)
    for _ in range(3):
        guess(client)
    read(client)
    assert pool.used == 0 and pool.store.skips == {}
    assert reviewer_alerts._skips.pending == Counter(busy_401=3, busy_200=1)
    pool.available = 1
    assert guess(client) == 401
    assert pool.store.skips == {reviewer_alerts.WRITER: Counter(busy_401=3, busy_200=1, at_cap=0)}
    assert pool.used == 1  # the same checkout as the recording
    assert not reviewer_alerts._skips.pending
    guess(client)
    assert sum(1 for p in pool.store.params if isinstance(p, dict) and "writer" in p) == 1  # nothing pending: no flush


def test_an_accepted_token_flushes_too() -> None:
    pool = FakePool(available=0)
    client = make_client(pool)
    guess(client)
    pool.available = 1
    assert read(client) == 200
    assert pool.store.skips == {reviewer_alerts.WRITER: Counter(busy_401=1, busy_200=0, at_cap=0)}


def test_at_cap_is_saved_with_the_checkout_that_found_the_table_full(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reviewer_alerts, "MAX_SOURCES", 1)
    pool = FakePool()
    client = make_client(pool)
    guess(client, address="198.51.100.1")
    guess(client, address="198.51.100.2")
    assert pool.used == 2
    assert pool.store.skips == {reviewer_alerts.WRITER: Counter(busy_401=0, busy_200=0, at_cap=1)}


def test_a_failed_flush_keeps_the_counts_for_the_next_connection(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    pool = FakePool(available=0)
    client = make_client(pool)
    guess(client)
    pool.available = 1
    pool.store.flush_error = psycopg.OperationalError("down")
    assert guess(client) == 401
    assert pool.store.skips == {}
    [_recorded] = pool.store.sources.values()  # the 401 itself was still counted
    assert "reviewer 401 skip counts not saved error=OperationalError" in lines(caplog)
    pool.store.flush_error = None
    guess(client)
    assert pool.store.skips == {reviewer_alerts.WRITER: Counter(busy_401=1, busy_200=0, at_cap=0)}


def test_the_flush_is_its_own_transaction_after_the_401s_with_a_10ms_lock_timeout() -> None:
    assert FLUSH_LOCK_TIMEOUT == "set local lock_timeout = '10ms'"
    pool = FakePool(available=0)
    client = make_client(pool)
    guess(client)
    pool.available = 1
    assert guess(client) == 401
    # The 401 commits first; the flush, with the timeout set inside it, commits on its own.
    assert pool.store.events == ["begin", "commit", "begin", "lock_timeout=10ms", "flush lock_timeout=10ms", "commit"]
    [conn] = pool.conns
    assert conn.lock_timeout is None  # back to the pool without it


def test_a_flush_lock_timeout_keeps_the_counts_pending_and_the_401_counted(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    pool = FakePool(available=0)
    client = make_client(pool)
    guess(client)
    pool.available = 1
    pool.store.flush_error = psycopg.errors.LockNotAvailable("canceling statement due to lock timeout")
    assert guess(client) == 401
    assert pool.store.events == ["begin", "commit", "begin", "lock_timeout=10ms", "flush lock_timeout=10ms", "rollback"]
    [(_, failures)] = pool.store.sources.values()
    assert failures == 1  # the 401's transaction committed before the flush began
    assert pool.store.skips == {}
    assert reviewer_alerts._skips.pending == Counter(busy_401=1)
    assert "reviewer 401 skip counts not saved error=LockNotAvailable" in lines(caplog)
    assert pool.conns[-1].lock_timeout is None
    pool.store.flush_error = None
    guess(client)
    assert pool.store.skips == {reviewer_alerts.WRITER: Counter(busy_401=1, busy_200=0, at_cap=0)}


def test_the_shutdown_flush_waits_up_to_1s_for_the_row_and_keeps_the_counts_on_a_timeout(
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert SHUTDOWN_LOCK_TIMEOUT == "set local lock_timeout = '1s'"
    caplog.set_level(logging.DEBUG)
    pool = FakePool()
    pool.store.flush_error = psycopg.errors.LockNotAvailable("canceling statement due to lock timeout")
    reviewer_alerts._skips.add("busy_401")
    reviewer_alerts.flush_at_shutdown(cast("Any", pool))  # never raises
    assert pool.store.events == ["begin", "lock_timeout=1s", "flush lock_timeout=1s", "rollback"]
    assert reviewer_alerts._skips.pending == Counter(busy_401=1)
    assert "reviewer 401 skip counts not saved error=LockNotAvailable" in lines(caplog)
    pool.store.flush_error = None
    reviewer_alerts.flush_at_shutdown(cast("Any", pool))
    assert pool.store.events[-3:] == ["lock_timeout=1s", "flush lock_timeout=1s", "commit"]
    assert pool.store.skips == {reviewer_alerts.WRITER: Counter(busy_401=1, busy_200=0, at_cap=0)}
    assert not reviewer_alerts._skips.pending


def test_instances_write_their_own_rows_and_the_counts_add_up(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = FakePool()
    client = make_client(pool)
    for writer, skipped in (("instance-a", 2), ("instance-b", 3)):
        monkeypatch.setattr(reviewer_alerts, "WRITER", writer)
        for _ in range(skipped):
            reviewer_alerts._skips.add("busy_401")
        guess(client)
    assert pool.store.skips == {
        "instance-a": Counter(busy_401=2, busy_200=0, at_cap=0),
        "instance-b": Counter(busy_401=3, busy_200=0, at_cap=0),
    }
    assert sum(c["busy_401"] for c in pool.store.skips.values()) == 5


def test_the_shutdown_saves_what_is_still_pending(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    reviewer_alerts.flush_at_shutdown(None)
    pool = FakePool()
    reviewer_alerts.flush_at_shutdown(cast("Any", pool))
    assert pool.used == 0  # nothing pending: no checkout
    reviewer_alerts._skips.add("busy_401")
    reviewer_alerts.flush_at_shutdown(cast("Any", pool))
    assert pool.timeouts == [reviewer_alerts.SHUTDOWN_TIMEOUT]
    assert pool.store.skips == {reviewer_alerts.WRITER: Counter(busy_401=1, busy_200=0, at_cap=0)}
    broken = FakePool(PoolTimeout("closed"))
    reviewer_alerts._skips.add("busy_401")
    reviewer_alerts.flush_at_shutdown(cast("Any", broken))  # never raises
    assert "reviewer 401 skip counts not saved at shutdown error=PoolTimeout" in lines(caplog)


def test_the_app_saves_pending_skips_when_it_shuts_down(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = FakePool()
    monkeypatch.setattr("guthub_api.main.open_pool", lambda url: pool)
    settings = Settings(
        environment="test",
        database_url="postgresql://unused",  # pyright: ignore[reportArgumentType]
        surgeon_roster_url=None,
        reviewer_token=SecretStr(CONFIGURED),
    )
    with TestClient(create_app(settings)):
        reviewer_alerts._skips.add("at_cap")
    assert pool.store.skips == {reviewer_alerts.WRITER: Counter(busy_401=0, busy_200=0, at_cap=1)}


# --- the mail ---------------------------------------------------------------------------------------------------------


def alert(n: int, failures: int = 5) -> dict[str, Any]:
    source = bytes([n]) * 32
    return {"source_hash": source, "day": T0.date(), "failures": failures, "first_at": T0, "last_at": T0 + WINDOW}


NO_SKIPS = {"busy_401": 0, "busy_200": 0, "at_cap": 0}


def test_the_mail_carries_the_alert_id_counts_window_and_hash_prefix_only() -> None:
    mail = render([alert(0xAB, failures=7)], NO_SKIPS, ["admin@example.test"])
    assert mail["to"] == ["admin@example.test"]
    assert mail["text"].splitlines() == [
        "alert: reviewer_auth_failures",
        f"route: GET {QUEUE_URL}",
        "threshold: 5 consecutive 401s within 15 minutes",
        "sources: 1",
        "skipped since the previous mail: busy_401=0 busy_200=0 at_cap=0",
        "",
        "source abababababab: 401s=7 window=2026-12-08 10:00..2026-12-08 10:15 (Asia/Taipei)",
    ]
    assert ("ab" * 32) not in mail["text"] and mail["html"].startswith("<pre>")


def test_a_flood_of_sources_lists_twenty_and_counts_the_rest() -> None:
    lines = render([alert(n) for n in range(25)], NO_SKIPS, ["admin@example.test"])["text"].splitlines()
    assert lines[3] == "sources: 25"
    assert len([line for line in lines if line.startswith("source ")]) == 20
    assert lines[-1] == "and 5 more sources"


def test_the_mail_carries_the_skip_counts_even_with_no_source() -> None:
    mail = render([], {"busy_401": 12, "busy_200": 3, "at_cap": 40}, ["admin@example.test"])
    assert mail["text"].splitlines()[3:] == [
        "sources: 0",
        "skipped since the previous mail: busy_401=12 busy_200=3 at_cap=40",
    ]


@pytest.mark.parametrize(
    ("skipped", "worth"),
    [
        (NO_SKIPS, False),
        ({"busy_401": 0, "busy_200": 9, "at_cap": 0}, False),  # skipped resets alone wait for the next mail
        ({"busy_401": 1, "busy_200": 0, "at_cap": 0}, True),
        ({"busy_401": 0, "busy_200": 0, "at_cap": 1}, True),
    ],
)
def test_skipped_401s_or_a_full_table_are_worth_a_mail_on_their_own(skipped: dict[str, int], worth: bool) -> None:
    assert worth_a_mail(skipped) is worth


def test_an_unreachable_database_is_reported_by_type_and_never_raises(caplog: pytest.LogCaptureFixture) -> None:
    secret = "postgresql://user:s3cret-password@127.0.0.1:1/none?connect_timeout=1"
    with caplog.at_level(logging.WARNING):
        result = reviewer_alerts.send_reviewer_alerts(secret, "re_key_never_logged", now=T0)
    assert result["status"] == "failed" and result["error"]
    assert "s3cret-password" not in logged(caplog) and "re_key_never_logged" not in logged(caplog)


@pytest.mark.parametrize(("reviewer", "code"), [("sent", 0), ("nothing", 0), ("failed", 1)])
def test_the_morning_job_mails_reviewer_alerts_and_fails_when_they_fail(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], reviewer: str, code: int
) -> None:
    monkeypatch.setenv("GUTHUB_DATABASE_URL", "postgresql://unused")
    monkeypatch.setenv("GUTHUB_RESEND_API_KEY", "re_test")
    calls: list[tuple[str, str | None]] = []
    monkeypatch.setattr(maintenance, "send_digests", lambda *a: {"status": "sent"})
    monkeypatch.setattr(maintenance, "send_feedback_digest", lambda *a: {"status": "nothing"})
    monkeypatch.setattr(maintenance, "send_newsroom_alerts", lambda *a: {"status": "nothing"})
    monkeypatch.setattr(maintenance, "send_source_health_alerts", lambda *a: {"status": "nothing"})
    monkeypatch.setattr(
        maintenance, "send_reviewer_alerts", lambda url, key: calls.append((url, key)) or {"status": reviewer}
    )
    assert maintenance.main(["comment-digest", "--date", "2026-12-07"]) == code
    assert calls == [("postgresql://unused", "re_test")]
    assert f'"reviewer": {{"status": "{reviewer}"}}' in capsys.readouterr().out
