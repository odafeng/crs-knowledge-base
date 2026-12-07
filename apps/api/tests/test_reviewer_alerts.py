"""Repeated 401s on the reviewer token route (ADR-0022): the rule, the source hash, and what the request path does.

No database: the pool is a stand-in that keeps the two tables in memory and records every statement and parameter,
so a token, header or address that reached it would show. test_reviewer_alerts_db.py repeats the rule, the dedupe and
the mail against the real database.
"""

import logging
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from pydantic import SecretStr

from guthub_api import maintenance, reviewer_alerts
from guthub_api.db import get_conn
from guthub_api.main import API_PREFIX, create_app
from guthub_api.reviewer_alerts import ALERT, FAIL, THRESHOLD, WINDOW, due, render, source_key
from guthub_api.settings import Settings
from guthub_api.surgeon_reviewer import QUEUE, ROUTE

QUEUE_URL = f"{API_PREFIX}{ROUTE}"
CONFIGURED = "cfg-Lq8Zr3Wt6Yb1Nm4Vx7Kc0Hs5Df2Gj9Pa"
# Distinctive values a leak would carry: the guessed token, a header and the caller's address.
PRESENTED = "GUESSED-zz9q-PRESENTED-TOKEN-0x5eed-do-not-store"
AGENT = "Scanner/PRESENTED-HEADER-VALUE"
ADDRESS = "203.0.113.77"
T0 = datetime(2026, 12, 8, 2, 0, tzinfo=UTC)  # 10:00 in Taipei


class Store:
    """The two tables as the SQL keeps them: the last five 401 times and the consecutive count per source, and the
    day's alert per source."""

    def __init__(self) -> None:
        self.sources: dict[bytes, tuple[list[datetime], int]] = {}
        self.alerts: dict[tuple[bytes, Any], int] = {}
        self.params: list[Any] = []


class FakeConn:
    def __init__(self, store: Store) -> None:
        self.store = store

    @contextmanager
    def transaction(self) -> Generator[None]:
        yield

    def execute(self, statement: str, params: Any = None) -> "FakeCursor":
        self.store.params.append(params)
        if statement == FAIL:
            recent, failures = self.store.sources.get(params["source"], ([], 0))
            recent, failures = [*recent, params["now"]][-5:], failures + 1
            self.store.sources[params["source"]] = (recent, failures)
            return FakeCursor({"recent": recent, "failures": failures})
        if statement == ALERT:
            key = (params["source"], params["day"])
            inserted = key not in self.store.alerts
            self.store.alerts[key] = max(self.store.alerts.get(key, 0), params["failures"])
            return FakeCursor({"inserted": inserted})
        if statement.startswith("delete from app.reviewer_auth_failures"):
            self.store.sources.pop(params[0], None)
            return FakeCursor(None)
        raise AssertionError(statement)


class FakeCursor:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self.row = row

    def fetchone(self) -> dict[str, Any] | None:
        return self.row


class FakePool:
    def __init__(self, error: Exception | None = None) -> None:
        self.store = Store()
        self.error = error
        self.used = 0

    @contextmanager
    def connection(self, timeout: float | None = None) -> Iterator[FakeConn]:
        self.used += 1
        if self.error is not None:
            raise self.error
        yield FakeConn(self.store)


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


def make_client(pool: FakePool | None, token: str | None = CONFIGURED) -> TestClient:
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
        assert value.encode() not in b"".join(p["source"] for p in pool.store.params if isinstance(p, dict))
    # Only these parameters ever reach the database.
    assert {key for p in pool.store.params if isinstance(p, dict) for key in p} <= {
        "source",
        "now",
        "day",
        "failures",
        "first",
        "last",
    }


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


# --- the mail ---------------------------------------------------------------------------------------------------------


def alert(n: int, failures: int = 5) -> dict[str, Any]:
    source = bytes([n]) * 32
    return {"source_hash": source, "day": T0.date(), "failures": failures, "first_at": T0, "last_at": T0 + WINDOW}


def test_the_mail_carries_the_alert_id_counts_window_and_hash_prefix_only() -> None:
    mail = render([alert(0xAB, failures=7)], ["admin@example.test"])
    assert mail["to"] == ["admin@example.test"]
    assert mail["text"].splitlines() == [
        "alert: reviewer_auth_failures",
        f"route: GET {QUEUE_URL}",
        "threshold: 5 consecutive 401s within 15 minutes",
        "sources: 1",
        "",
        "source abababababab: 401s=7 window=2026-12-08 10:00..2026-12-08 10:15 (Asia/Taipei)",
    ]
    assert ("ab" * 32) not in mail["text"] and mail["html"].startswith("<pre>")


def test_a_flood_of_sources_lists_twenty_and_counts_the_rest() -> None:
    lines = render([alert(n) for n in range(25)], ["admin@example.test"])["text"].splitlines()
    assert lines[3] == "sources: 25"
    assert len([line for line in lines if line.startswith("source ")]) == 20
    assert lines[-1] == "and 5 more sources"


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
    monkeypatch.setattr(
        maintenance, "send_reviewer_alerts", lambda url, key: calls.append((url, key)) or {"status": reviewer}
    )
    assert maintenance.main(["comment-digest", "--date", "2026-12-07"]) == code
    assert calls == [("postgresql://unused", "re_test")]
    assert f'"reviewer": {{"status": "{reviewer}"}}' in capsys.readouterr().out
