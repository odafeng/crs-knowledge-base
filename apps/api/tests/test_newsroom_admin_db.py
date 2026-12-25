"""The Newsroom admin list and alert mail (ADR-0048) against the real database, connected as guthub_api.

Needs GUTHUB_TEST_DATABASE_URL; skips without it unless GUTHUB_REQUIRE_DB=1. Mail goes to a local stand-in for Resend.
"""

import importlib
import json
import os
import sys
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Literal, Self
from urllib.parse import quote

import jwt
import psycopg
import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from psycopg import errors
from psycopg.abc import Params
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from guthub_api.auth import TokenVerifier
from guthub_api.daily import TAIPEI
from guthub_api.main import API_PREFIX, create_app
from guthub_api.newsroom_admin import _runs, evaluate, send_newsroom_alerts
from guthub_api.settings import Settings

SPEC = yaml.safe_load((Path(__file__).resolve().parents[3] / "contracts/openapi.yaml").read_text())
DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)
API_DB_URL = f"{DB_URL}{'&' if '?' in DB_URL else '?'}options={quote('-c role=guthub_api')}"
ISSUER = "http://auth.test/auth/v1"
KEY = ec.generate_private_key(ec.SECP256R1())
ORIGIN = "https://guthub.tw"
EVENT_ID = "alert-test-event"


def bearer(user: uuid.UUID) -> dict[str, str]:
    now = int(time.time())
    claims = {"sub": str(user), "aud": "authenticated", "iss": ISSUER, "role": "authenticated", "iat": now}
    return {"Authorization": f"Bearer {jwt.encode({**claims, 'exp': now + 600}, KEY, algorithm='ES256')}"}


def owner() -> psycopg.Connection[Any]:
    assert DB_URL
    return psycopg.connect(DB_URL, autocommit=True)


def clean(conn: psycopg.Connection[Any]) -> None:
    conn.execute("delete from app.news_runs where stage = 'summary'")
    conn.execute("delete from app.news_candidates where dedup_key like 'alert-test:%'")
    conn.execute("delete from app.newsroom_alert_mail")
    conn.execute("delete from app.news_events where id = %s", (EVENT_ID,))


@pytest.fixture(autouse=True)
def empty() -> Iterator[None]:
    with owner() as conn:
        clean(conn)
        yield
        clean(conn)


@pytest.fixture
def accounts() -> Iterator[tuple[uuid.UUID, uuid.UUID]]:
    admin, reader = uuid.uuid4(), uuid.uuid4()
    with owner() as conn:
        for uid, is_admin in ((admin, True), (reader, False)):
            conn.execute("insert into auth.users (id, email) values (%s, %s)", (uid, f"n-{uid}@example.test"))
            conn.execute(
                "insert into app.accounts (id, display_name, is_admin) values (%s, %s, %s)", (uid, "N", is_admin)
            )
        yield admin, reader
        conn.execute("delete from auth.users where id = any(%s)", ([admin, reader],))


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app(Settings(environment="test", database_url=API_DB_URL))  # pyright: ignore[reportArgumentType]
    with TestClient(app) as test_client:
        app.state.verifier = TokenVerifier(ISSUER, lambda _token: KEY.public_key())
        yield test_client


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


def add_run(conn: psycopg.Connection[Any], started: datetime, status: str = "ok", **numbers: Any) -> None:
    intake = {k: numbers.pop(k, 0) for k in ("issues_with_items", "issues_invalid", "items", "items_known")}
    intake["candidates_inserted"] = numbers.pop("candidates_inserted", 0)
    # Written only when given: rows from before #462 have no such keys.
    intake |= {k: numbers.pop(k) for k in ("items_stale", "items_undated", "items_future") if k in numbers}
    summary = {
        "job": "newsroom-pipeline",
        "event": "run_summary",
        "status": status,
        "intake": intake,
        "sources_fetched": numbers.pop("sources_fetched", 5),
        "sources_with_items": numbers.pop("sources_with_items", 1),
        "auto_publish": numbers.pop("auto_publish", 1),
        "draft": {
            "status": numbers.pop("draft_status", "ok"),
            "published": numbers.pop("published", 0),
            "budget_cap": numbers.pop("budget_cap", "none"),
            "drafts_today": numbers.pop("drafts_today", 0),
            # Written only when given: rows from before #450 have no such key.
            **{key: numbers.pop(key) for key in ("no_valid_short_title",) if key in numbers},
        },
    }
    assert not numbers
    conn.execute(
        "insert into app.news_runs (stage, started_at, finished_at, status, summary) values ('summary', %s, %s, %s, %s)",
        (started, started, status, Jsonb(summary)),
    )


def add_candidate(
    conn: psycopg.Connection[Any],
    key: str,
    route: str | None,
    status: str = "rejected",
    gated_at: datetime | None | Literal["now"] = "now",
) -> None:
    """A candidate stopped now unless `gated_at` says when (None: a row from before #552)."""
    conn.execute(
        "insert into app.news_candidates (dedup_key, canonical_url, title, event_type, status, rejection_reason,"
        " gate_route, gated_at) values (%s, %s, %s, 'trial', %s, %s, %s,"
        " case when %s then now() else %s::timestamptz end)",
        (
            f"alert-test:{key}",
            f"https://example.test/{key}",
            f"<b>{key}</b>",
            status,
            f"reason {key}",
            route,
            gated_at == "now",
            None if gated_at == "now" else gated_at,
        ),
    )


def gate_times(key: str) -> tuple[Any, ...]:
    with owner() as conn:
        row = conn.execute(
            "select updated_at, gated_at from app.news_candidates where dedup_key = %s", (f"alert-test:{key}",)
        ).fetchone()
    assert row is not None
    return row


def newsroom(module: str) -> Any:
    """A module of the pipeline package at the repository root (newsroom/), so a test drives the pipeline's own SQL
    against the rows this API job counts. sys.path is restored after the import."""
    saved = list(sys.path)
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    try:
        return importlib.import_module(f"newsroom.{module}")
    finally:
        sys.path[:] = saved


def publish_event(conn: psycopg.Connection[Any], first_published: datetime) -> None:
    conn.execute(
        "insert into app.news_events (id, dedup_key, category, geography, evidence_status, risk_tier, status,"
        " published_at, first_published_at) values (%s, %s, 'clinical', 'global', 'peer_reviewed', 'low',"
        " 'published', '2026-12-01', %s)",
        (EVENT_ID, f"dedup-{EVENT_ID}", first_published),
    )
    rev = conn.execute(
        "insert into app.news_revisions (event_id, revision_number, headline, what_happened, why_it_matters,"
        " clinical_relevance, evidence_limitations, created_by) values (%s, 1, 'h', 'w', 'y', 'c', 'l', 't')"
        " returning id",
        (EVENT_ID,),
    ).fetchone()
    assert rev is not None
    conn.execute("update app.news_events set current_revision_id = %s where id = %s", (rev[0], EVENT_ID))


# --- the admin list ---------------------------------------------------------------------------------------------------


def test_only_admins_see_what_the_checks_stopped_newest_first(
    client: TestClient, accounts: tuple[uuid.UUID, uuid.UUID]
) -> None:
    admin, reader = accounts
    with owner() as conn:
        add_candidate(conn, "held", "gate_hold")
        add_candidate(conn, "classified", "classification_hold", status="held")
        add_candidate(conn, "baseline", None)  # baseline and not-selected candidates are not listed
    path = f"{API_PREFIX}/admin/newsroom/gate-failures"
    assert client.get(path).status_code == 401
    assert client.get(path, headers=bearer(reader)).status_code == 403
    response = client.get(path, headers=bearer(admin))
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    body = response.json()
    Draft202012Validator(
        {"$ref": "#/components/schemas/NewsroomGateFailureList", "components": SPEC["components"]}
    ).validate(body)
    mine = [i for i in body["items"] if i["url"].startswith("https://example.test/")]
    assert [(i["title"], i["route"]) for i in mine] == [
        ("<b>classified</b>", "classification_hold"),  # returned as written; the site renders it as text
        ("<b>held</b>", "gate_hold"),
    ]
    assert mine[0]["reason"] == "reason classified" and mine[0]["sourceId"] is None


def test_guthub_api_reads_the_views_but_never_the_tables() -> None:
    with psycopg.connect(API_DB_URL) as conn:
        conn.execute("select * from app.admin_news_gate_queue").fetchall()
        conn.execute("select * from app.admin_news_run_summaries").fetchall()
        for table in ("news_runs", "news_candidates"):
            with conn.transaction(force_rollback=True), pytest.raises(errors.InsufficientPrivilege):
                conn.execute(f"select * from app.{table}")  # pyright: ignore[reportArgumentType]
        with conn.transaction(force_rollback=True), pytest.raises(errors.InsufficientPrivilege):
            conn.execute("delete from app.newsroom_alert_mail")


def test_the_pipeline_stage_check_accepts_summary_and_still_rejects_others() -> None:
    with owner() as conn:
        add_run(conn, datetime.now(UTC))
        with pytest.raises(errors.CheckViolation):
            conn.execute("insert into app.news_runs (stage, status) values ('mail', 'ok')")
        with pytest.raises(errors.CheckViolation):
            add_candidate(conn, "bad-route", "approved")


# --- the alert mail ---------------------------------------------------------------------------------------------------


def test_a_normal_day_mails_nothing(accounts: tuple[uuid.UUID, uuid.UUID], resend: Any) -> None:
    base, requests, _ = resend
    now = datetime.now(UTC)
    with owner() as conn:
        add_run(conn, now - timedelta(hours=20), issues_with_items=1, items=2, candidates_inserted=2)
        add_run(conn, now - timedelta(hours=2))
        publish_event(conn, now - timedelta(hours=3))
    result = send_newsroom_alerts(API_DB_URL, ORIGIN, "key", base, now=now)
    assert result == {"status": "nothing", "alerts": []}
    assert requests == []


def test_nothing_is_evaluated_where_the_newsroom_never_ran_or_collection_is_off(resend: Any) -> None:
    base, requests, _ = resend
    now = datetime.now(UTC)
    assert send_newsroom_alerts(API_DB_URL, ORIGIN, "key", base, now=now) == {"status": "not-running"}
    with owner() as conn:
        add_run(conn, now - timedelta(hours=1), status="disabled")
    assert send_newsroom_alerts(API_DB_URL, ORIGIN, "key", base, now=now) == {"status": "disabled"}
    assert requests == []


def test_each_alert_is_mailed_once_a_day_with_numbers_only(accounts: tuple[uuid.UUID, uuid.UUID], resend: Any) -> None:
    base, requests, statuses = resend
    admin, _ = accounts
    now = datetime.now(UTC)
    with owner() as conn:
        add_run(
            conn, now - timedelta(hours=8), draft_status="budget_stopped", budget_cap="monthly", sources_with_items=0
        )
        add_run(
            conn,
            now - timedelta(hours=2),
            draft_status="budget_stopped",
            budget_cap="monthly",
            sources_with_items=0,
            issues_with_items=1,
            items=3,
        )
        add_candidate(conn, "gate", "gate_reject")

    # The first send is refused: nothing is recorded, and the retry uses the same idempotency keys.
    statuses.append(500)
    first = send_newsroom_alerts(API_DB_URL, ORIGIN, "key", base, now=now)
    assert first["status"] == "failed" and len(first["failed"]) == 1
    expected = ["inbox_unprocessed", "no_source_items", "no_events_published", "budget_stopped_twice", "gate_failures"]
    assert first["alerts"] == expected

    second = send_newsroom_alerts(API_DB_URL, ORIGIN, "key", base, now=now)
    assert second["status"] == "sent" and second["sent"] == first["failed"]
    day = now.astimezone(TAIPEI).date()
    keys = [r["key"] for r in requests]
    assert sorted(set(keys)) == sorted(f"newsroom-alert/{a}/{day}" for a in expected)
    assert keys.count(f"newsroom-alert/{first['failed'][0]}/{day}") == 2

    # Same day again: nothing new is sent.
    assert send_newsroom_alerts(API_DB_URL, ORIGIN, "key", base, now=now)["status"] == "nothing"
    assert len(requests) == len(expected) + 1

    for request in requests:
        body = request["body"]
        assert any(addr.startswith(f"n-{admin}") for addr in body["to"])
        lines = body["text"].splitlines()
        assert lines[0].startswith("alert: ")
        for line in lines[1:]:
            assert line == "" or line == f"{ORIGIN}/admin/newsroom/" or line.split(": ")[1].isdigit()
        assert "example.test/" not in body["text"] and "<b>" not in body["text"]


def stored(alert_id: str) -> tuple[Any, ...]:
    with owner() as conn:
        row = conn.execute(
            "select payload, cutoff, sent_at from app.newsroom_alert_mail where alert_id = %s", (alert_id,)
        ).fetchone()
    assert row is not None
    return row


def test_a_mail_resend_took_but_never_recorded_is_retried_with_its_stored_payload(
    accounts: tuple[uuid.UUID, uuid.UUID], resend: Any
) -> None:
    base, requests, _ = resend
    now = datetime.now(UTC)
    with owner() as conn:
        add_run(conn, now - timedelta(hours=2))
        publish_event(conn, now - timedelta(hours=3))
        add_candidate(conn, "first", "gate_reject")
    assert send_newsroom_alerts(API_DB_URL, ORIGIN, "key", base, now=now)["sent"] == ["gate_failures"]
    payload, cutoff, _ = stored("gate_failures")
    assert payload["text"].splitlines()[1:3] == ["held: 0", "rejected: 1"]
    assert payload["text"].splitlines()[3:7] == [
        "editorial_reject: 0",
        "classification_hold: 0",
        "gate_hold: 0",
        "gate_reject: 1",
    ]

    # Resend took the mail, but the answer timed out and the row was never marked. Since then the gate stopped one
    # more candidate, so a fresh mail would read "rejected: 2"; and the same key with another body is a 409.
    with owner() as conn:
        conn.execute("update app.newsroom_alert_mail set sent_at = null")
        add_candidate(conn, "second", "gate_hold", status="held")
    retried = send_newsroom_alerts(API_DB_URL, ORIGIN, "key", base, now=now)
    assert retried["status"] == "sent" and retried["sent"] == ["gate_failures"]
    assert [r["key"] for r in requests] == [f"newsroom-alert/gate_failures/{now.astimezone(TAIPEI).date()}"] * 2
    assert requests[1]["body"] == requests[0]["body"] == payload
    again, same_cutoff, sent_at = stored("gate_failures")
    assert again == payload and same_cutoff == cutoff and sent_at is not None


def test_a_candidate_stopped_after_the_cutoff_is_counted_in_the_next_mail(
    accounts: tuple[uuid.UUID, uuid.UUID], resend: Any
) -> None:
    base, requests, _ = resend
    now = datetime.now(UTC)
    with owner() as conn:
        add_run(conn, now - timedelta(hours=2))
        publish_event(conn, now - timedelta(hours=3))
        add_candidate(conn, "early", "gate_reject")
    assert send_newsroom_alerts(API_DB_URL, ORIGIN, "key", base, now=now)["sent"] == ["gate_failures"]
    _, cutoff, sent_at = stored("gate_failures")
    assert cutoff is not None and sent_at is not None and cutoff <= sent_at

    # A candidate stopped after the count was taken but before the mail was marked sent: it was not in this mail.
    with owner() as conn:
        add_candidate(conn, "late", "classification_hold", status="held")
        conn.execute(
            "update app.news_candidates set gated_at = %s where dedup_key = 'alert-test:late'",
            (cutoff + (sent_at - cutoff) / 2,),
        )
    tomorrow = now + timedelta(days=1)
    with owner() as conn:
        add_run(conn, tomorrow - timedelta(hours=2))
        conn.execute("update app.news_events set first_published_at = %s where id = %s", (tomorrow, EVENT_ID))
    assert "gate_failures" in send_newsroom_alerts(API_DB_URL, ORIGIN, "key", base, now=tomorrow)["sent"]
    (mail,) = [r for r in requests if r["key"] == f"newsroom-alert/gate_failures/{tomorrow.astimezone(TAIPEI).date()}"]
    assert mail["body"]["text"].splitlines()[1:3] == ["held: 1", "rejected: 0"]
    assert mail["body"]["text"].splitlines()[3:7] == [
        "editorial_reject: 0",
        "classification_hold: 1",
        "gate_hold: 0",
        "gate_reject: 0",
    ]


def test_the_gate_failure_mail_counts_each_route_and_the_routes_add_up_to_held_and_rejected(
    accounts: tuple[uuid.UUID, uuid.UUID], resend: Any
) -> None:
    base, requests, _ = resend
    now = datetime.now(UTC)
    with owner() as conn:
        add_run(conn, now - timedelta(hours=2))
        publish_event(conn, now - timedelta(hours=3))
        add_candidate(conn, "editorial", "editorial_reject")
        add_candidate(conn, "classified", "classification_hold", status="held")
        add_candidate(conn, "hold-1", "gate_hold")
        add_candidate(conn, "hold-2", "gate_hold")
        add_candidate(conn, "hold-3", "gate_hold", status="held")
        add_candidate(conn, "reject-1", "gate_reject")
        add_candidate(conn, "reject-2", "gate_reject")
        add_candidate(conn, "baseline", None)  # closed without a gate route: in no count
    assert send_newsroom_alerts(API_DB_URL, ORIGIN, "key", base, now=now)["sent"] == ["gate_failures"]
    (request,) = requests
    text = request["body"]["text"]
    assert text.splitlines()[1:7] == [
        "held: 4",
        "rejected: 3",
        "editorial_reject: 1",
        "classification_hold: 1",
        "gate_hold: 3",
        "gate_reject: 2",
    ]
    numbers = {key: int(value) for key, value in (line.split(": ") for line in text.splitlines()[1:7])}
    routes = ("editorial_reject", "classification_hold", "gate_hold", "gate_reject")
    assert sum(numbers[r] for r in routes) == numbers["held"] + numbers["rejected"]
    for key in ("editorial", "classified", "hold-1", "hold-3", "reject-2", "baseline"):
        assert f"example.test/{key}" not in text and f"<b>{key}</b>" not in text and f"reason {key}" not in text
    assert stored("gate_failures")[0] == request["body"]


def test_quiet_days_with_auto_publish_off_or_the_daily_cap_used_up_mail_nothing(
    accounts: tuple[uuid.UUID, uuid.UUID], resend: Any
) -> None:
    base, requests, _ = resend
    now = datetime.now(UTC)
    with owner() as conn:
        # No event published, auto-publish off, and every run stopped on the daily draft cap.
        for hours in (11, 6, 1):
            add_run(
                conn,
                now - timedelta(hours=hours),
                auto_publish=0,
                draft_status="budget_stopped",
                budget_cap="daily_drafts",
                drafts_today=3,
            )
    assert send_newsroom_alerts(API_DB_URL, ORIGIN, "key", base, now=now) == {"status": "nothing", "alerts": []}
    assert requests == []
    with owner() as conn:
        row = conn.execute(
            "select auto_publish, budget_cap, drafts_today from app.admin_news_run_summaries"
            " order by started_at desc limit 1"
        ).fetchone()
    assert row == (False, "daily_drafts", 3)


def test_a_pipeline_stopped_over_48_hours_ago_reads_auto_publish_from_its_last_run(resend: Any) -> None:
    base, requests, _ = resend
    now = datetime.now(UTC)
    with owner() as conn:
        add_run(conn, now - timedelta(hours=60), auto_publish=0)
    # Off in the last known run: no published event is expected, only the stop is reported.
    stale_off = send_newsroom_alerts(API_DB_URL, ORIGIN, None, base, now=now)
    assert stale_off["alerts"] == ["no_source_items"]
    with owner() as conn:
        add_run(conn, now - timedelta(hours=50))
    # On in the last known run: the event alert returns.
    stale_on = send_newsroom_alerts(API_DB_URL, ORIGIN, None, base, now=now)
    assert stale_on["alerts"] == ["no_source_items", "no_events_published"]
    assert requests == []


def test_a_recent_run_with_auto_publish_off_still_silences_no_events_published(resend: Any) -> None:
    base, _, _ = resend
    now = datetime.now(UTC)
    with owner() as conn:
        add_run(conn, now - timedelta(hours=2), auto_publish=0)
    assert send_newsroom_alerts(API_DB_URL, ORIGIN, None, base, now=now) == {"status": "nothing", "alerts": []}
    with owner() as conn:
        add_run(conn, now - timedelta(hours=1))
    assert send_newsroom_alerts(API_DB_URL, ORIGIN, None, base, now=now)["alerts"] == ["no_events_published"]


def test_a_dry_run_sends_and_records_nothing(accounts: tuple[uuid.UUID, uuid.UUID], resend: Any) -> None:
    base, requests, _ = resend
    now = datetime.now(UTC)
    with owner() as conn:
        add_run(conn, now - timedelta(hours=1), sources_with_items=0)
    result = send_newsroom_alerts(API_DB_URL, ORIGIN, None, base, now=now)
    assert result["status"] == "dry-run" and "no_source_items" in result["pending"]
    assert requests == []
    with owner() as conn:
        assert conn.execute("select count(*) from app.newsroom_alert_mail").fetchone() == (0,)


def test_runs_read_the_short_title_count_and_no_alert_changes(resend: Any) -> None:
    """#451: a row without the key (written before #450) reads as 0, and the count raises or alters no alert."""
    base, requests, _ = resend
    now = datetime.now(UTC)

    def seed(**count: Any) -> None:
        with owner() as conn:
            clean(conn)
            add_run(conn, now - timedelta(hours=5), sources_with_items=0)
            add_run(conn, now - timedelta(hours=2), sources_with_items=0, **count)

    def read() -> tuple[list[int], Any, Any]:
        with psycopg.connect(API_DB_URL) as conn:
            runs = _runs(conn.cursor(row_factory=dict_row), now)
        alerts = evaluate(runs, events_published=0, held=0, rejected=0, now=now)
        result = send_newsroom_alerts(API_DB_URL, ORIGIN, None, base, now=now)
        return [r.no_valid_short_title for r in runs], alerts, result

    seed()
    before_counts, before_alerts, before_result = read()
    seed(no_valid_short_title=7)
    counts, alerts, result = read()
    assert before_counts == [0, 0] and counts == [0, 7]
    assert [a.id for a in alerts] == ["no_source_items", "no_events_published"]
    assert alerts == before_alerts and result == before_result
    assert result["status"] == "dry-run" and requests == []


def test_runs_read_the_inbox_skip_counts_and_no_alert_changes(resend: Any) -> None:
    """#464: a row without the keys (written before #462) reads as 0, and the counts raise or alter no alert."""
    base, requests, _ = resend
    now = datetime.now(UTC)

    def seed(**counts: Any) -> None:
        with owner() as conn:
            clean(conn)
            add_run(conn, now - timedelta(hours=5), sources_with_items=0)
            add_run(conn, now - timedelta(hours=2), sources_with_items=0, issues_with_items=1, items=9, **counts)

    def read() -> tuple[list[tuple[int, int, int]], Any, Any]:
        with psycopg.connect(API_DB_URL) as conn:
            runs = _runs(conn.cursor(row_factory=dict_row), now)
        alerts = evaluate(runs, events_published=0, held=0, rejected=0, now=now)
        result = send_newsroom_alerts(API_DB_URL, ORIGIN, None, base, now=now)
        return [(r.items_stale, r.items_undated, r.items_future) for r in runs], alerts, result

    seed()
    before_counts, before_alerts, before_result = read()
    seed(items_stale=4, items_undated=3, items_future=2)
    counts, alerts, result = read()
    assert before_counts == [(0, 0, 0), (0, 0, 0)] and counts == [(0, 0, 0), (4, 3, 2)]
    assert [a.id for a in alerts] == ["inbox_unprocessed", "no_source_items", "no_events_published"]
    assert alerts == before_alerts and result == before_result
    assert result["status"] == "dry-run" and requests == []


# --- the gate time (#552) ---------------------------------------------------------------------------------------------


def gate_lines(text: str) -> list[str]:
    return text.splitlines()[1:7]


def quiet_day(conn: psycopg.Connection[Any], now: datetime) -> None:
    """A run and a published event, so gate_failures is the only alert that can hold."""
    add_run(conn, now - timedelta(hours=2))
    publish_event(conn, now - timedelta(hours=3))


def test_rows_stopped_before_the_window_or_without_a_gate_time_mail_nothing_and_a_stop_today_still_does(
    accounts: tuple[uuid.UUID, uuid.UUID], resend: Any
) -> None:
    base, requests, _ = resend
    now = datetime.now(UTC)
    with owner() as conn:
        quiet_day(conn, now)
        # Each row's updated_at is now, inside the window; only gated_at says they were stopped long ago or never.
        add_candidate(conn, "old-held", "classification_hold", status="held", gated_at=None)
        add_candidate(conn, "old-rejected", "gate_reject", gated_at=None)
        add_candidate(conn, "days-ago", "gate_hold", status="held", gated_at=now - timedelta(days=3))
    assert send_newsroom_alerts(API_DB_URL, ORIGIN, "key", base, now=now) == {"status": "nothing", "alerts": []}
    assert requests == []

    with owner() as conn:
        add_candidate(conn, "today-editorial", "editorial_reject")
        add_candidate(conn, "today-gate", "gate_reject")
    assert send_newsroom_alerts(API_DB_URL, ORIGIN, "key", base, now=now)["sent"] == ["gate_failures"]
    (request,) = requests
    assert gate_lines(request["body"]["text"]) == [
        "held: 0",
        "rejected: 2",
        "editorial_reject: 1",
        "classification_hold: 0",
        "gate_hold: 0",
        "gate_reject: 1",
    ]


def test_a_held_candidate_that_only_gets_another_outlet_url_is_not_counted_again(
    accounts: tuple[uuid.UUID, uuid.UUID], resend: Any
) -> None:
    """Decision 1 of #552: _attach_urls moves updated_at of a still-held candidate, never its gated_at."""
    story, sources = newsroom("story"), newsroom("sources")
    base, requests, _ = resend
    now = datetime.now(UTC)
    with owner() as conn:
        quiet_day(conn, now)
        add_candidate(conn, "old-held", "classification_hold", status="held", gated_at=None)
        conn.execute(
            "update app.news_candidates set updated_at = %s where dedup_key = 'alert-test:old-held'",
            (now - timedelta(days=5),),
        )
    before, gated_before = gate_times("old-held")
    elsewhere = "https://example.test/old-held-elsewhere"
    with owner() as conn:
        (existing,) = [
            s for s in story.load_existing_stories(conn, now.date()) if s.candidate_dedup_key == "alert-test:old-held"
        ]
        assert existing.status == "held"
        event = sources.CandidateEvent(
            source_id="onclive",
            title="<b>old-held</b> elsewhere",
            canonical_url=elsewhere,
            event_type="trial",
            milestone_stage="announcement",
            dedup_key="alert-test:old-held-elsewhere",
        )
        story._attach_urls(conn, existing, event)
        meta = conn.execute(
            "select raw_metadata from app.news_candidates where dedup_key = 'alert-test:old-held'"
        ).fetchone()
    assert meta is not None and elsewhere in meta[0]["related_urls"]
    after, gated_after = gate_times("old-held")
    assert after > before and gated_before is None and gated_after is None
    assert send_newsroom_alerts(API_DB_URL, ORIGIN, "key", base, now=now) == {"status": "nothing", "alerts": []}
    assert requests == []


def test_a_held_candidate_rejected_later_by_another_route_is_counted_again_under_that_route(
    accounts: tuple[uuid.UUID, uuid.UUID], resend: Any
) -> None:
    """Condition A of #552: held by classification_hold, then rejected by gate_reject in a later round."""
    pipeline = newsroom("pipeline")
    base, requests, _ = resend
    now = datetime.now(UTC)
    key = "alert-test:flip"
    with owner() as conn:
        quiet_day(conn, now)
        add_candidate(conn, "flip", None, status="new", gated_at=None)
        pipeline.mark_candidate(conn, key, "held", "needs a person", "classification_hold")
    _, held_at = gate_times("flip")
    assert held_at is not None
    assert send_newsroom_alerts(API_DB_URL, ORIGIN, "key", base, now=now)["sent"] == ["gate_failures"]
    assert gate_lines(requests[0]["body"]["text"]) == [
        "held: 1",
        "rejected: 0",
        "editorial_reject: 0",
        "classification_hold: 1",
        "gate_hold: 0",
        "gate_reject: 0",
    ]
    _, cutoff, _ = stored("gate_failures")

    with owner() as conn:
        pipeline.mark_candidate(conn, key, "rejected", "an invented number", "gate_reject")
    _, rejected_at = gate_times("flip")
    assert rejected_at > held_at and rejected_at > cutoff

    tomorrow = now + timedelta(days=1)
    with owner() as conn:
        add_run(conn, tomorrow - timedelta(hours=2))
        conn.execute("update app.news_events set first_published_at = %s where id = %s", (tomorrow, EVENT_ID))
    assert send_newsroom_alerts(API_DB_URL, ORIGIN, "key", base, now=tomorrow)["sent"] == ["gate_failures"]
    assert gate_lines(requests[-1]["body"]["text"]) == [
        "held: 0",
        "rejected: 1",
        "editorial_reject: 0",
        "classification_hold: 0",
        "gate_hold: 0",
        "gate_reject: 1",
    ]


def fixed_cutoff(monkeypatch: pytest.MonkeyPatch, at: datetime) -> None:
    """Make the job's `select now()` cutoff return `at`, so a row can sit exactly on it."""

    class Cursor(psycopg.Cursor[Any]):
        def execute(
            self, query: Any, params: Params | None = None, *, prepare: bool | None = None, binary: bool | None = None
        ) -> Self:
            if query == "select now() as at":
                query, params = "select %s::timestamptz as at", (at,)
            return super().execute(query, params, prepare=prepare, binary=binary)

    real = psycopg.connect
    monkeypatch.setattr(psycopg, "connect", lambda *args, **kwargs: real(*args, cursor_factory=Cursor, **kwargs))


def test_the_gate_window_leaves_out_the_previous_cutoff_and_takes_in_its_own(
    accounts: tuple[uuid.UUID, uuid.UUID], resend: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    base, requests, _ = resend
    now = datetime.now(UTC)
    previous, cutoff = now - timedelta(hours=10), now - timedelta(hours=1)
    tick = timedelta(microseconds=1)
    with owner() as conn:
        quiet_day(conn, now)
        conn.execute(
            "insert into app.newsroom_alert_mail (alert_id, day, payload, cutoff, sent_at)"
            " values ('gate_failures', %s, '{}', %s, %s)",
            (now.astimezone(TAIPEI).date() - timedelta(days=1), previous, previous),
        )
        add_candidate(conn, "on-previous", "gate_hold", status="held", gated_at=previous)
        add_candidate(conn, "after-previous", "editorial_reject", gated_at=previous + tick)
        add_candidate(conn, "on-cutoff", "gate_reject", gated_at=cutoff)
        add_candidate(conn, "after-cutoff", "classification_hold", status="held", gated_at=cutoff + tick)
    fixed_cutoff(monkeypatch, cutoff)
    assert send_newsroom_alerts(API_DB_URL, ORIGIN, "key", base, now=now)["sent"] == ["gate_failures"]
    (request,) = requests
    assert gate_lines(request["body"]["text"]) == [
        "held: 0",
        "rejected: 2",
        "editorial_reject: 1",
        "classification_hold: 0",
        "gate_hold: 0",
        "gate_reject: 1",
    ]
    with owner() as conn:
        row = conn.execute(
            "select cutoff from app.newsroom_alert_mail where alert_id = 'gate_failures' and day = %s",
            (now.astimezone(TAIPEI).date(),),
        ).fetchone()
    assert row == (cutoff,)
