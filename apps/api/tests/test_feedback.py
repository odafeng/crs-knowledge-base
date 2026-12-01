"""Home-page feedback (G15 #350) against the real database, connected as guthub_api like the deployed API.

Needs GUTHUB_TEST_DATABASE_URL; skips without it unless GUTHUB_REQUIRE_DB=1.
"""

import json
import os
import threading
import time
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, ClassVar, LiteralString
from urllib.parse import quote

import jwt
import psycopg
import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from guthub_api.auth import TokenVerifier
from guthub_api.feedback import send_feedback_digest
from guthub_api.main import API_PREFIX, create_app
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


def schema(name: str) -> Draft202012Validator:
    return Draft202012Validator({"$ref": f"#/components/schemas/{name}", "components": SPEC["components"]})


def bearer(user: uuid.UUID) -> dict[str, str]:
    now = int(time.time())
    claims = {"sub": str(user), "aud": "authenticated", "iss": ISSUER, "role": "authenticated", "iat": now}
    return {"Authorization": f"Bearer {jwt.encode({**claims, 'exp': now + 600}, KEY, algorithm='ES256')}"}


@pytest.fixture(autouse=True)
def empty_feedback() -> Iterator[None]:
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute("delete from app.feedback")
        yield
        conn.execute("delete from app.feedback")


@pytest.fixture
def admin() -> Iterator[uuid.UUID]:
    uid = uuid.uuid4()
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute("insert into auth.users (id, email) values (%s, %s)", (uid, f"admin-{uid}@example.test"))
        conn.execute("insert into app.accounts (id, display_name, is_admin) values (%s, %s, true)", (uid, "Maintainer"))
        yield uid
        conn.execute("delete from auth.users where id = %s", (uid,))


def make_client(resend_base: str | None = None, **settings: Any) -> Iterator[TestClient]:
    app = create_app(Settings(environment="test", database_url=API_DB_URL, **settings))  # pyright: ignore[reportArgumentType]
    if resend_base:
        app.state.resend_base = resend_base
    with TestClient(app) as test_client:
        app.state.verifier = TokenVerifier(ISSUER, lambda _token: KEY.public_key())
        yield test_client


@pytest.fixture
def client() -> Iterator[TestClient]:
    yield from make_client()


def rows() -> list[tuple[Any, ...]]:
    assert DB_URL
    with psycopg.connect(DB_URL) as conn:
        return conn.execute("select message, email, page from app.feedback order by created_at").fetchall()


def test_a_reader_sends_a_message_with_or_without_an_email(client: TestClient) -> None:
    sent = client.post(
        f"{API_PREFIX}/feedback", json={"message": "  表格在手機上被切掉\n第二行  ", "page": "/topics/x/"}
    )
    assert sent.status_code == 201, sent.text
    assert sent.headers["Cache-Control"] == "no-store"
    schema("FeedbackReceived").validate(sent.json())
    with_email = client.post(f"{API_PREFIX}/feedback", json={"message": "請加入 ESCP 指引", "email": " a@b.tw "})
    assert with_email.status_code == 201
    assert rows() == [("表格在手機上被切掉\n第二行", None, "/topics/x/"), ("請加入 ESCP 指引", "a@b.tw", None)]


@pytest.mark.parametrize(
    "body",
    [
        {"message": ""},
        {"message": "   "},
        {"message": "x" * 2001},
        {"message": "bell \x07"},
        {"message": "ok", "email": "not-an-email"},
        {"message": "ok", "email": "a@b.tw?cc=boss@x.tw&body=hi"},
        {"message": "ok", "email": "a%40b@c.tw"},
        {"message": "ok", "page": "https://elsewhere.example/"},
        {"message": "ok", "account": "admin"},
    ],
)
def test_invalid_feedback_is_rejected_and_nothing_stored(client: TestClient, body: dict[str, Any]) -> None:
    assert client.post(f"{API_PREFIX}/feedback", json=body).status_code == 422
    assert rows() == []


def test_a_filled_hidden_field_looks_received_but_is_dropped(client: TestClient) -> None:
    sent = client.post(f"{API_PREFIX}/feedback", json={"message": "buy now", "website": "https://spam.example"})
    assert sent.status_code == 201 and sent.json() == {"status": "received"}
    assert rows() == []


def test_one_client_is_limited_per_minute() -> None:
    for client in make_client(feedback_per_minute=2):
        codes = [client.post(f"{API_PREFIX}/feedback", json={"message": f"m{i}"}).status_code for i in range(3)]
        assert codes == [201, 201, 429]
        assert len(rows()) == 2


def test_the_site_is_limited_per_day_across_clients() -> None:
    for client in make_client(feedback_daily_limit=2):
        codes = [
            client.post(
                f"{API_PREFIX}/feedback", json={"message": f"m{i}"}, headers={"X-Forwarded-For": f"203.0.113.{i}"}
            ).status_code
            for i in range(3)
        ]
        assert codes == [201, 201, 429]


def test_only_admins_read_mark_and_delete(client: TestClient, admin: uuid.UUID) -> None:
    client.post(f"{API_PREFIX}/feedback", json={"message": "first", "email": "r@example.test"})
    client.post(f"{API_PREFIX}/feedback", json={"message": "second"})
    assert client.get(f"{API_PREFIX}/admin/feedback").status_code == 401
    reader = uuid.uuid4()
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute("insert into auth.users (id, email) values (%s, %s)", (reader, f"{reader}@example.test"))
    try:
        assert client.get(f"{API_PREFIX}/admin/feedback", headers=bearer(reader)).status_code == 403
    finally:
        with psycopg.connect(DB_URL, autocommit=True) as conn:
            conn.execute("delete from auth.users where id = %s", (reader,))

    listed = client.get(f"{API_PREFIX}/admin/feedback", headers=bearer(admin))
    assert listed.status_code == 200 and listed.headers["Cache-Control"] == "private, no-store"
    schema("FeedbackList").validate(listed.json())
    first, second = sorted(listed.json()["items"], key=lambda item: item["message"])
    assert first["email"] == "r@example.test" and first["handledAt"] is None

    marked = client.patch(f"{API_PREFIX}/admin/feedback/{first['id']}", headers=bearer(admin), json={"handled": True})
    assert marked.status_code == 200 and marked.json()["handledAt"] is not None
    schema("FeedbackItem").validate(marked.json())
    # Handled ones sink below the open ones.
    order = [
        item["message"] for item in client.get(f"{API_PREFIX}/admin/feedback", headers=bearer(admin)).json()["items"]
    ]
    assert order == ["second", "first"]

    assert client.delete(f"{API_PREFIX}/admin/feedback/{second['id']}", headers=bearer(admin)).status_code == 204
    assert client.delete(f"{API_PREFIX}/admin/feedback/{second['id']}", headers=bearer(admin)).status_code == 404
    assert [r[0] for r in rows()] == ["first"]


class Resend(BaseHTTPRequestHandler):
    sent: ClassVar[list[tuple[str, dict[str, Any]]]] = []
    status = 200
    # What the database looked like while a mail was being sent, when a test asks.
    seen: ClassVar[list[Any]] = []
    probe: ClassVar[LiteralString | None] = None

    def do_POST(self) -> None:  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if Resend.probe:
            assert DB_URL
            with psycopg.connect(DB_URL) as conn:
                Resend.seen.append(conn.execute(Resend.probe).fetchone())
        Resend.sent.append((self.headers["Idempotency-Key"], body))
        self.send_response(Resend.status)
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def resend() -> Iterator[str]:
    Resend.sent, Resend.status, Resend.seen, Resend.probe = [], 200, [], None
    server = HTTPServer(("127.0.0.1", 0), Resend)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


def test_the_maintainers_get_each_new_message_once(client: TestClient, admin: uuid.UUID, resend: str) -> None:
    assert DB_URL
    client.post(f"{API_PREFIX}/feedback", json={"message": "<b>粗體</b> & 換行\n第二行", "email": "r@example.test"})
    assert send_feedback_digest(DB_URL, "https://guthub.tw", None, resend)["status"] == "dry-run"
    assert Resend.sent == []

    Resend.status = 500
    assert send_feedback_digest(DB_URL, "https://guthub.tw", "key", resend)["status"] == "failed"
    Resend.status = 200
    result = send_feedback_digest(DB_URL, "https://guthub.tw", "key", resend)
    assert result["status"] == "sent" and result["messages"] == 1
    # The retry after a failure carries the same idempotency key, so Resend never sends one batch twice.
    (failed_key, _), (key, mail) = Resend.sent
    assert key == failed_key and key.startswith("feedback-digest/")
    assert f"admin-{admin}@example.test" in mail["to"]
    assert "&lt;b&gt;粗體&lt;/b&gt; &amp; 換行" in mail["html"] and "<b>" not in mail["html"]
    assert "r@example.test" in mail["text"] and "https://guthub.tw/admin/feedback/" in mail["text"]

    assert send_feedback_digest(DB_URL, "https://guthub.tw", "key", resend)["status"] == "nothing"
    assert len(Resend.sent) == 2


def test_a_message_is_mailed_at_once_until_the_days_instant_mails_are_used_up(admin: uuid.UUID, resend: str) -> None:
    assert DB_URL
    for client in make_client(
        resend, resend_api_key="key", feedback_instant_limit=2, site_origin="https://staging.example"
    ):
        for i in range(3):
            sent = client.post(
                f"{API_PREFIX}/feedback",
                json={"message": f"即時 {i}"},
                headers={"X-Forwarded-For": f"198.51.100.{i}"},
            )
            assert sent.status_code == 201
    # Two went out at once, one mail each; the third waits for the morning email.
    assert [mail["subject"] for _, mail in Resend.sent] == ["GutHub｜新的意見反應"] * 2
    assert [key.split("/")[0] for key, _ in Resend.sent] == ["feedback", "feedback"]
    assert all(f"admin-{admin}@example.test" in mail["to"] for _, mail in Resend.sent)
    assert "https://staging.example/admin/feedback/" in Resend.sent[0][1]["text"]
    with psycopg.connect(DB_URL) as conn:
        states = conn.execute("select message, notified_by from app.feedback order by message").fetchall()
    assert states == [("即時 0", "instant"), ("即時 1", "instant"), ("即時 2", None)]

    result = send_feedback_digest(DB_URL, "https://guthub.tw", "key", resend)
    assert result["status"] == "sent" and result["messages"] == 1
    assert "即時 2" in Resend.sent[-1][1]["text"] and "即時 0" not in Resend.sent[-1][1]["text"]


def test_a_failed_instant_mail_leaves_the_message_for_the_morning(admin: uuid.UUID, resend: str) -> None:
    assert DB_URL
    Resend.status = 500
    for client in make_client(resend, resend_api_key="key"):
        assert client.post(f"{API_PREFIX}/feedback", json={"message": "沒寄出"}).status_code == 201
    assert len(Resend.sent) == 1
    with psycopg.connect(DB_URL) as conn:
        assert conn.execute("select notified_at from app.feedback").fetchall() == [(None,)]


def test_without_a_mail_key_nothing_is_mailed_at_once(client: TestClient, admin: uuid.UUID, resend: str) -> None:
    assert client.post(f"{API_PREFIX}/feedback", json={"message": "沒有金鑰"}).status_code == 201
    assert Resend.sent == []


def test_no_lock_is_held_while_the_mail_is_sent(admin: uuid.UUID, resend: str) -> None:
    # The claim commits before Resend is called, so a slow mail service cannot pin a connection or the lock.
    Resend.probe = (
        "select (select string_agg(notified_by, ',') from app.feedback),"
        " (select count(*) from pg_locks where locktype = 'advisory' and granted)"
    )
    for client in make_client(resend, resend_api_key="key"):
        assert client.post(f"{API_PREFIX}/feedback", json={"message": "慢慢寄"}).status_code == 201
    assert Resend.seen == [("instant", 0)]
