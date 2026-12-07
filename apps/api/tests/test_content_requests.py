"""An admin's review and unpublish buttons (E6 #159): the API records the request and starts the job, nothing more.

Runs as guthub_api against the real database like test_accounts.py; skips without GUTHUB_TEST_DATABASE_URL unless
GUTHUB_REQUIRE_DB=1.
"""

import uuid
from collections.abc import Iterator
from typing import Any

import psycopg
import pytest
import requests
from fastapi.testclient import TestClient

from guthub_api import content_requests
from guthub_api.auth import TokenVerifier
from guthub_api.main import API_PREFIX, create_app
from guthub_api.settings import Settings
from test_accounts import API_DB_URL, DB_URL, ISSUER, KEY, bearer, schema, users  # noqa: F401

URL = f"{API_PREFIX}/admin/content-requests"
JOB = "projects/p/locations/r/jobs/content-requests"
BODY = {"action": "review", "kind": "news", "target": "breakwater-os"}


@pytest.fixture
def client() -> Iterator[TestClient]:
    app = create_app(Settings(environment="test", database_url=API_DB_URL, content_requests_job=JOB))  # pyright: ignore[reportArgumentType]
    with TestClient(app) as test_client:
        app.state.verifier = TokenVerifier(ISSUER, lambda _token: KEY.public_key())
        yield test_client


@pytest.fixture
def admin(client: TestClient, users: list[uuid.UUID]) -> uuid.UUID:  # noqa: F811
    client.put(f"{API_PREFIX}/me", headers=bearer(users[0]), json={"displayName": "Maintainer"})
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute("update app.accounts set is_admin = true where id = %s", (users[0],))
    return users[0]


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def fake(job: str | None) -> bool:
        calls.append(job or "")
        return True

    monkeypatch.setattr(content_requests, "start_job", fake)
    return calls


def rows(target: str) -> list[tuple[Any, ...]]:
    assert DB_URL
    with psycopg.connect(DB_URL) as conn:
        return conn.execute(
            "select action, kind, requested_by, done_at from app.content_requests where target = %s", (target,)
        ).fetchall()


@pytest.fixture(autouse=True)
def clean() -> Iterator[None]:
    yield
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute("delete from app.content_requests where target in ('breakwater-os', 'azur1')")


def test_an_admin_request_is_recorded_and_starts_the_job(
    client: TestClient, admin: uuid.UUID, started: list[str]
) -> None:
    response = client.post(URL, headers=bearer(admin), json=BODY)
    assert response.status_code == 202, response.text
    assert response.headers["Cache-Control"] == "private, no-store"
    schema("ContentRequestQueued").validate(response.json())
    assert response.json()["started"] is True
    assert started == [JOB]
    assert rows("breakwater-os") == [("review", "news", admin, None)]


def test_readers_cannot_request_changes(client: TestClient, users: list[uuid.UUID], started: list[str]) -> None:  # noqa: F811
    client.put(f"{API_PREFIX}/me", headers=bearer(users[1]), json={"displayName": "Reader"})
    assert client.post(URL, headers=bearer(users[1]), json=BODY).status_code == 403
    assert client.post(URL, json=BODY).status_code == 401
    assert started == [] and rows("breakwater-os") == []


@pytest.mark.parametrize(
    "body",
    [
        {**BODY, "action": "publish"},
        {**BODY, "kind": "commentary"},
        {**BODY, "target": ""},
        {**BODY, "target": " azur1"},
        {**BODY, "target": "x" * 201},
        {**BODY, "extra": 1},
    ],
)
def test_malformed_requests_are_refused(
    client: TestClient, admin: uuid.UUID, started: list[str], body: dict[str, Any]
) -> None:
    assert client.post(URL, headers=bearer(admin), json=body).status_code == 422
    assert started == []


def test_a_job_that_cannot_start_leaves_the_request_waiting(
    client: TestClient, admin: uuid.UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(*_args: Any, **_kwargs: Any) -> Any:
        raise requests.ConnectionError("metadata server unreachable")

    monkeypatch.setattr(content_requests.requests, "get", down)
    response = client.post(URL, headers=bearer(admin), json={**BODY, "action": "unpublish", "target": "azur1"})
    assert response.status_code == 202 and response.json()["started"] is False
    assert rows("azur1") == [("unpublish", "news", admin, None)]


def test_no_job_configured_means_nothing_is_started() -> None:
    assert content_requests.start_job(None) is False


def test_news_events_can_only_be_withdrawn_or_revised(
    client: TestClient,
    admin: uuid.UUID,
    started: list[str],
) -> None:
    # The event gate approves Newsroom events (ADR-0034): approve and reject are gone and stay gone. The admin
    # queue is back as a read-only list (ADR-0049, test_pending_news_events_* below), with no action of its own.
    for action in ("approve", "reject"):
        refused = client.post(
            URL, headers=bearer(admin), json={"action": action, "kind": "news_event", "target": "azur1"}
        )
        assert refused.status_code == 422
    bad = client.post(
        URL, headers=bearer(admin), json={"action": "withdraw", "kind": "paper", "target": "breakwater-os"}
    )
    assert bad.status_code == 422

    ok = client.post(
        URL,
        headers=bearer(admin),
        json={"action": "withdraw", "kind": "news_event", "target": "azur1", "reason": "wrong numbers"},
    )
    assert ok.status_code == 202
    assert started == [JOB]
    assert rows("azur1") == [("withdraw", "news_event", admin, None)]


# --- the read-only queue of held Newsroom events (ADR-0049) ---------------------------------------------------------

QUEUE = f"{API_PREFIX}/admin/news-events"
HELD_ID = "n48-held-event"
PUBLISHED_ID = "n48-published-event"


@pytest.fixture
def held_events() -> Iterator[None]:
    """One duplicate held for review and one published event, as a pipeline run would leave them."""
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        try:
            for eid, status, reason in (
                (HELD_ID, "pending_review", "duplicate_story_key"),
                (PUBLISHED_ID, "published", None),
            ):
                conn.execute(
                    "insert into app.news_events (id, dedup_key, category, geography, evidence_status, risk_tier,"
                    " status, review_status, published_at, hold_reason)"
                    " values (%s, %s, 'regulatory', 'taiwan', 'approved', 'low', %s, 'auto', '2033-06-01', %s)",
                    (eid, f"dedup-{eid}", status, reason),
                )
                rev = conn.execute(
                    "insert into app.news_revisions (event_id, revision_number, headline, what_happened,"
                    " why_it_matters, clinical_relevance, evidence_limitations, created_by)"
                    " values (%s, 1, %s, '重複事件測試', '測試', '測試', '測試', 'test') returning id",
                    (eid, f"待看事件 {eid}"),
                ).fetchone()
                assert rev is not None
                conn.execute("update app.news_events set current_revision_id = %s where id = %s", (rev[0], eid))
            yield
        finally:
            conn.execute("delete from app.news_events where id = any(%s)", ([HELD_ID, PUBLISHED_ID],))


def test_pending_news_events_are_listed_with_their_reason_code(
    client: TestClient, admin: uuid.UUID, held_events: None
) -> None:
    response = client.get(QUEUE, headers=bearer(admin))
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "private, no-store"
    items = response.json()["items"]
    for item in items:
        schema("PendingNewsEvent").validate(item)
    held = [item for item in items if item["id"] == HELD_ID]
    assert len(held) == 1
    assert held[0]["holdReason"] == "duplicate_story_key" and held[0]["status"] == "pending_review"
    assert held[0]["headline"] == f"待看事件 {HELD_ID}"
    # Only what a human still has to look at: the published event is not in the queue.
    assert PUBLISHED_ID not in {item["id"] for item in items}


def test_only_an_admin_can_read_the_queue(client: TestClient, users: list[uuid.UUID]) -> None:  # noqa: F811
    client.put(f"{API_PREFIX}/me", headers=bearer(users[1]), json={"displayName": "Reader"})
    assert client.get(QUEUE).status_code == 401
    assert client.get(QUEUE, headers=bearer(users[1])).status_code == 403
