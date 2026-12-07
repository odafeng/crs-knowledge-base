"""The public corrections log (Q2 #397, ADR-0045) against the real database, connected as guthub_api like the
deployed API.

Needs GUTHUB_TEST_DATABASE_URL; skips without it unless GUTHUB_REQUIRE_DB=1.
"""

import json
import logging
import os
import threading
import time
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import quote

import jwt
import psycopg
import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from guthub_api.auth import TokenVerifier
from guthub_api.main import API_PREFIX, create_app
from guthub_api.phi_filter import MESSAGE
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
SECRET = "q2-test-revalidate-secret"

PAPER, WITHDRAWN_PAPER, NEWS, EVENT, DRAFT_EVENT = "Q2_Paper", "Q2_Withdrawn", "q2-news", "q2-event", "q2-draft-event"


def schema(name: str) -> Draft202012Validator:
    return Draft202012Validator({"$ref": f"#/components/schemas/{name}", "components": SPEC["components"]})


def bearer(user: uuid.UUID) -> dict[str, str]:
    now = int(time.time())
    claims = {"sub": str(user), "aud": "authenticated", "iss": ISSUER, "role": "authenticated", "iat": now}
    return {"Authorization": f"Bearer {jwt.encode({**claims, 'exp': now + 600}, KEY, algorithm='ES256')}"}


@pytest.fixture(autouse=True)
def content() -> Iterator[None]:
    """A public and a withdrawn paper, a news story, a published and a draft event; removed afterwards."""
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute(
            "insert into app.topics (key, slug, label, title) values ('mCRC-MSI-H', 'msi-h', 'MSI-H', 'MSI-H mCRC')"
            " on conflict do nothing"
        )
        for pid, withdrawn in ((PAPER, False), (WITHDRAWN_PAPER, True)):
            conn.execute(
                "insert into app.papers (id, slug, topic_key, year, journal, study_type, n, regimen, endpoint, result,"
                " bottom_line, source, reviewed_at, detail_html, withdrawn_at) values (%s, %s, 'mCRC-MSI-H', 2020,"
                " 'NEJM', 'Phase 3 RCT', '307', 'Pembrolizumab', 'PFS', 'HR 0.60', 'Use it', 'fulltext',"
                " '2026-11-01', '<p>x</p>', case when %s then now() end)",
                (pid, pid.lower().replace("_", "-"), withdrawn),
            )
        conn.execute(
            "insert into app.news (id, paper_id, published_at, headline, dek, key, body, review_status)"
            " values (%s, %s, '2026-12-01', '[\"Q2\"]', 'dek', '{\"label\": \"PFS HR\", \"value\": \"0.60\"}', '[]',"
            " 'auto')",
            (NEWS, PAPER),
        )
        for eid, status in ((EVENT, "published"), (DRAFT_EVENT, "draft")):
            conn.execute(
                "insert into app.news_events (id, dedup_key, category, geography, evidence_status, risk_tier, status,"
                " review_status, event_date, published_at) values (%s, %s, 'regulatory', 'taiwan', 'approved', 'low',"
                " %s, 'reviewed', '2026-12-01', '2026-12-01')",
                (eid, f"dedup-{eid}", status),
            )
        revision = conn.execute(
            "insert into app.news_revisions (event_id, revision_number, headline, what_happened, why_it_matters,"
            " clinical_relevance, evidence_limitations, created_by) values (%s, 1, 'TFDA 新適應症', '公告', '重要',"
            " '適用', '有限', 'test') returning id",
            (EVENT,),
        ).fetchone()
        assert revision is not None
        conn.execute("update app.news_events set current_revision_id = %s where id = %s", (revision[0], EVENT))
        try:
            yield
        finally:
            conn.execute(
                "delete from app.corrections where target_id = any(%s)",
                ([PAPER, WITHDRAWN_PAPER, NEWS, EVENT, DRAFT_EVENT],),
            )
            conn.execute("delete from app.news_events where id = any(%s)", ([EVENT, DRAFT_EVENT],))
            conn.execute("delete from app.news where id = %s", (NEWS,))
            conn.execute("delete from app.papers where id = any(%s)", ([PAPER, WITHDRAWN_PAPER],))


def account(is_admin: bool) -> Iterator[uuid.UUID]:
    uid = uuid.uuid4()
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute("insert into auth.users (id, email) values (%s, %s)", (uid, f"q2-{uid}@example.test"))
        conn.execute("insert into app.accounts (id, display_name, is_admin) values (%s, %s, %s)", (uid, "Q2", is_admin))
        yield uid
        conn.execute("delete from auth.users where id = %s", (uid,))


@pytest.fixture
def admin() -> Iterator[uuid.UUID]:
    yield from account(True)


@pytest.fixture
def member() -> Iterator[uuid.UUID]:
    yield from account(False)


class Site(BaseHTTPRequestHandler):
    """Stands in for the web's /api/revalidate/; answers `status` to every call."""

    calls: ClassVar[list[dict[str, Any]]] = []
    status: ClassVar[int] = 200

    def do_POST(self) -> None:  # noqa: N802
        Site.calls.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(Site.status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def site() -> Iterator[str]:
    Site.calls, Site.status = [], 200
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/api/revalidate/"
    server.shutdown()
    server.server_close()


@pytest.fixture
def client(site: str) -> Iterator[TestClient]:
    settings = Settings(environment="test", database_url=API_DB_URL, revalidate_url=site, revalidate_secret=SECRET)  # pyright: ignore[reportArgumentType]
    app = create_app(settings)
    with TestClient(app) as test_client:
        app.state.verifier = TokenVerifier(ISSUER, lambda _token: KEY.public_key())
        yield test_client


def stored() -> list[tuple[Any, ...]]:
    assert DB_URL
    with psycopg.connect(DB_URL) as conn:
        return conn.execute(
            "select target_kind, target_id, kind, summary, deleted_at is not null from app.corrections"
            " where target_id = any(%s) order by created_at",
            ([PAPER, WITHDRAWN_PAPER, NEWS, EVENT, DRAFT_EVENT],),
        ).fetchall()


def create(client: TestClient, user: uuid.UUID, **body: Any) -> Any:
    payload = {"targetKind": "paper", "targetId": PAPER, "kind": "corrected", "summary": "更正 PFS 的 HR。", **body}
    return client.post(f"{API_PREFIX}/admin/corrections", json=payload, headers=bearer(user))


def test_an_admin_records_a_correction_and_it_shows_on_the_page_and_in_the_log(
    client: TestClient, admin: uuid.UUID
) -> None:
    created = create(client, admin, summary="  更正 PFS 的 HR：0.60，不是 0.06。  ")
    assert created.status_code == 201, created.text
    assert created.headers["Cache-Control"] == "private, no-store"
    item = created.json()
    schema("CorrectionCreated").validate(item)
    assert item["path"] == "/papers/q2-paper/"  # looked up from the paper, not sent
    assert item["summary"] == "更正 PFS 的 HR：0.60，不是 0.06。"
    assert item["feedbackId"] is None

    listed = client.get(f"{API_PREFIX}/corrections")
    assert listed.status_code == 200
    assert listed.headers["Cache-Control"] == "public, max-age=300"
    schema("CorrectionPage").validate(listed.json())
    public = next(c for c in listed.json()["items"] if c["id"] == item["id"])
    assert set(public) == {"id", "targetKind", "targetId", "path", "kind", "summary", "correctedOn"}

    paper = client.get(f"{API_PREFIX}/papers/by-slug/q2-paper").json()
    schema("Paper").validate(paper)
    assert paper["corrections"] == [public]
    assert client.get(f"{API_PREFIX}/papers/{PAPER}").json()["corrections"] == [public]
    # Lists stay as they were: corrections come with the single item only.
    assert all(
        "corrections" not in p for p in client.get(f"{API_PREFIX}/papers", params={"limit": 100}).json()["items"]
    )

    assert Site.calls[-1] == {"tags": ["paper:q2-paper"], "paths": ["/papers/q2-paper/", "/corrections/"]}


def test_news_and_event_pages_carry_their_corrections(client: TestClient, admin: uuid.UUID) -> None:
    assert create(client, admin, targetKind="news", targetId=NEWS).status_code == 201
    assert create(client, admin, targetKind="event", targetId=EVENT, kind="corrected").status_code == 201
    news = client.get(f"{API_PREFIX}/news/{NEWS}").json()
    schema("News").validate(news)
    assert [c["targetId"] for c in news["corrections"]] == [NEWS]
    event = client.get(f"{API_PREFIX}/news-events/{EVENT}").json()
    schema("NewsEvent").validate(event)
    assert [(c["targetKind"], c["path"]) for c in event["corrections"]] == [("event", f"/news/events/{EVENT}/")]
    assert Site.calls[-2:] == [
        {"tags": [f"news:{NEWS}"], "paths": [f"/news/{NEWS}/", "/corrections/"]},
        {"tags": [], "paths": [f"/news/events/{EVENT}/", "/corrections/"]},
    ]
    # A paper with no corrections still says so.
    assert client.get(f"{API_PREFIX}/papers/{PAPER}").json()["corrections"] == []


def test_withdrawn_and_unpublished_targets_can_be_corrected(client: TestClient, admin: uuid.UUID) -> None:
    withdrawn = create(client, admin, targetId=WITHDRAWN_PAPER, kind="withdrawn", summary="數據有誤，已撤下。")
    assert withdrawn.status_code == 201, withdrawn.text
    assert withdrawn.json()["path"] == "/papers/q2-withdrawn/"
    draft = create(client, admin, targetKind="event", targetId=DRAFT_EVENT, kind="withdrawn", summary="撤下。")
    assert draft.status_code == 201, draft.text
    listed = {c["targetId"]: c["kind"] for c in client.get(f"{API_PREFIX}/corrections").json()["items"]}
    assert listed[WITHDRAWN_PAPER] == "withdrawn" and listed[DRAFT_EVENT] == "withdrawn"


@pytest.mark.parametrize(
    "body",
    [
        {"targetId": "no-such-paper"},
        {"targetKind": "news", "targetId": PAPER},  # the kind decides the table
        {"targetKind": "event", "targetId": "no-such-event"},
        {"feedbackId": str(uuid.uuid4())},
    ],
)
def test_a_missing_target_or_feedback_is_refused_and_nothing_stored(
    client: TestClient, admin: uuid.UUID, body: dict[str, Any]
) -> None:
    refused = create(client, admin, **body)
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "validation_error"
    assert stored() == []
    assert Site.calls == []


@pytest.mark.parametrize(
    "body",
    [
        {"summary": ""},
        {"summary": "   "},
        {"summary": "字" * 281},
        {"summary": "第一行\n第二行"},
        {"kind": "edited"},
        {"targetKind": "topic"},
        {"path": "/elsewhere/"},  # the path is never taken from the request
        {"createdBy": str(uuid.uuid4())},
    ],
)
def test_invalid_requests_are_refused_and_nothing_stored(
    client: TestClient, admin: uuid.UUID, body: dict[str, Any]
) -> None:
    assert create(client, admin, **body).status_code == 422
    assert stored() == []


def test_a_summary_with_patient_identifiers_is_refused_without_echo_or_log(
    client: TestClient, admin: uuid.UUID, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    phone = "0912-345-678"
    refused = create(client, admin, summary=f"病人王小明先生回報數字有誤，電話 {phone}")
    assert refused.status_code == 422
    assert refused.json()["error"]["message"] == MESSAGE
    for secret in (phone, "王小明"):
        assert secret not in refused.text
        assert secret not in " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
    assert stored() == []


def test_a_correction_can_point_at_the_report_it_answers(client: TestClient, admin: uuid.UUID) -> None:
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        report = conn.execute(
            "insert into app.feedback (message, page) values ('HR 錯了', '/papers/q2-paper/') returning id"
        ).fetchone()
        assert report is not None
        try:
            created = create(client, admin, feedbackId=str(report[0]))
            assert created.status_code == 201, created.text
            assert created.json()["feedbackId"] == str(report[0])
            public = client.get(f"{API_PREFIX}/corrections").json()["items"]
            assert all("feedbackId" not in c for c in public)
        finally:
            conn.execute("delete from app.feedback where id = %s", (report[0],))
    # The report is gone; the correction stays.
    assert [row[1] for row in stored()] == [PAPER]


def test_delete_is_soft_and_hides_the_correction_everywhere(client: TestClient, admin: uuid.UUID) -> None:
    item = create(client, admin).json()
    Site.calls.clear()
    removed = client.delete(f"{API_PREFIX}/admin/corrections/{item['id']}", headers=bearer(admin))
    assert removed.status_code == 204
    assert removed.headers["Cache-Control"] == "private, no-store"
    assert stored() == [("paper", PAPER, "corrected", "更正 PFS 的 HR。", True)]  # kept, marked deleted
    assert DB_URL
    with psycopg.connect(DB_URL) as conn:
        assert conn.execute("select deleted_by from app.corrections where id = %s", (item["id"],)).fetchone() == (
            admin,
        )
    assert all(c["id"] != item["id"] for c in client.get(f"{API_PREFIX}/corrections").json()["items"])
    assert client.get(f"{API_PREFIX}/papers/{PAPER}").json()["corrections"] == []
    assert Site.calls == [{"tags": ["paper:q2-paper"], "paths": ["/papers/q2-paper/", "/corrections/"]}]

    # Already deleted, or never there: 404.
    again = client.delete(f"{API_PREFIX}/admin/corrections/{item['id']}", headers=bearer(admin))
    assert again.status_code == 404
    missing = client.delete(f"{API_PREFIX}/admin/corrections/{uuid.uuid4()}", headers=bearer(admin))
    assert missing.status_code == 404


def test_only_admins_write(client: TestClient, admin: uuid.UUID, member: uuid.UUID) -> None:
    assert create(client, member).status_code == 403
    body = {"targetKind": "paper", "targetId": PAPER, "kind": "corrected", "summary": "更正"}
    assert client.post(f"{API_PREFIX}/admin/corrections", json=body).status_code == 401
    item = create(client, admin).json()
    assert client.delete(f"{API_PREFIX}/admin/corrections/{item['id']}", headers=bearer(member)).status_code == 403
    assert client.delete(f"{API_PREFIX}/admin/corrections/{item['id']}").status_code == 401
    assert stored() == [("paper", PAPER, "corrected", "更正 PFS 的 HR。", False)]


def test_a_failed_revalidation_does_not_fail_the_write(
    client: TestClient, admin: uuid.UUID, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    Site.status = 500
    created = create(client, admin)
    assert created.status_code == 201
    assert (
        client.delete(f"{API_PREFIX}/admin/corrections/{created.json()['id']}", headers=bearer(admin)).status_code
        == 204
    )
    assert stored() == [("paper", PAPER, "corrected", "更正 PFS 的 HR。", True)]
    assert len(Site.calls) == 2
    assert SECRET not in " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
