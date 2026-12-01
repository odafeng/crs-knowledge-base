"""Who follows the LINE official account (G17), against the real database as guthub_api.

Needs GUTHUB_TEST_DATABASE_URL; skips without it unless GUTHUB_REQUIRE_DB=1.
"""

import base64
import hashlib
import hmac
import json
import os
import threading
import time
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, ClassVar
from urllib.parse import quote

import jwt
import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from guthub_api.auth import TokenVerifier
from guthub_api.main import API_PREFIX, create_app
from guthub_api.settings import Settings

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)
API_DB_URL = f"{DB_URL}{'&' if '?' in DB_URL else '?'}options={quote('-c role=guthub_api')}"
ISSUER = "http://auth.test/auth/v1"
KEY = ec.generate_private_key(ec.SECP256R1())
SECRET = "test-channel-secret"
WEBHOOK = f"{API_PREFIX}/line/webhook"


class Line(BaseHTTPRequestHandler):
    names: ClassVar[dict[str, int | str]] = {}
    asked: ClassVar[list[tuple[str, str | None]]] = []

    def do_GET(self) -> None:  # noqa: N802
        user = self.path.rsplit("/", 1)[-1]
        Line.asked.append((user, self.headers.get("Authorization")))
        answer = Line.names.get(user, 404)
        if isinstance(answer, int):
            self.send_response(answer)
            self.end_headers()
            return
        body = json.dumps({"userId": user, "displayName": answer}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def line() -> Iterator[str]:
    Line.names, Line.asked = {}, []
    server = HTTPServer(("127.0.0.1", 0), Line)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture(autouse=True)
def no_followers() -> Iterator[None]:
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute("delete from app.line_followers")
        yield
        conn.execute("delete from app.line_followers")


def make_client(line_base: str | None = None, **settings: Any) -> Iterator[TestClient]:
    app = create_app(Settings(environment="test", database_url=API_DB_URL, **settings))  # pyright: ignore[reportArgumentType]
    if line_base:
        app.state.line_base = line_base
    with TestClient(app) as test_client:
        app.state.verifier = TokenVerifier(ISSUER, lambda _token: KEY.public_key())
        yield test_client


def user() -> str:
    return "U" + uuid.uuid4().hex


def event(kind: str, user_id: str, ms: int = 1_796_000_000_000) -> dict[str, Any]:
    return {"type": kind, "timestamp": ms, "source": {"type": "user", "userId": user_id}, "mode": "active"}


def post(client: TestClient, events: list[dict[str, Any]], secret: str = SECRET) -> Any:
    body = json.dumps({"destination": "Uxxx", "events": events}).encode()
    signature = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
    return client.post(
        WEBHOOK, content=body, headers={"X-Line-Signature": signature, "Content-Type": "application/json"}
    )


def followers() -> list[tuple[Any, ...]]:
    assert DB_URL
    with psycopg.connect(DB_URL) as conn:
        return conn.execute("select user_id, display_name from app.line_followers order by followed_at").fetchall()


def test_a_new_friend_is_stored_with_their_line_name_and_forgotten_when_they_leave(line: str) -> None:
    friend, nameless = user(), user()
    Line.names = {friend: "黃醫師", nameless: 404}
    for client in make_client(line, line_channel_secret=SECRET, line_channel_access_token="token"):
        assert post(client, [event("follow", friend), event("follow", nameless, 1_796_000_001_000)]).json() == {
            "status": "ok"
        }
        assert followers() == [(friend, "黃醫師"), (nameless, None)]
        assert ("" if not Line.asked else Line.asked[0][1]) == "Bearer token"
        assert post(client, [event("unfollow", friend)]).status_code == 200
        assert followers() == [(nameless, None)]


def test_an_unsigned_or_forged_call_changes_nothing(line: str) -> None:
    for client in make_client(line, line_channel_secret=SECRET, line_channel_access_token="token"):
        assert post(client, [event("follow", user())], secret="wrong").status_code == 401
        assert client.post(WEBHOOK, json={"events": [event("follow", user())]}).status_code == 401
    assert followers() == [] and Line.asked == []


def test_without_a_channel_secret_the_webhook_is_off() -> None:
    for client in make_client():
        assert post(client, [event("follow", user())]).status_code == 503
    assert followers() == []


def test_lines_verify_call_and_odd_events_are_accepted_and_ignored(line: str) -> None:
    for client in make_client(line, line_channel_secret=SECRET, line_channel_access_token="token"):
        assert post(client, []).status_code == 200  # LINE's "Verify" button sends no events
        group = {"type": "follow", "timestamp": 1, "source": {"type": "group", "groupId": "C" + "0" * 32}}
        assert post(client, [group, event("follow", "not-a-line-id"), event("message", user())]).status_code == 200
    assert followers() == []


def test_only_admins_see_the_follower_list(line: str) -> None:
    admin = uuid.uuid4()
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute("insert into auth.users (id, email) values (%s, %s)", (admin, f"{admin}@example.test"))
        conn.execute(
            "insert into app.accounts (id, display_name, is_admin) values (%s, %s, true)", (admin, "Maintainer")
        )
    try:
        Line.names = {}
        friend = user()
        Line.names[friend] = "陳護理師"
        for client in make_client(line, line_channel_secret=SECRET, line_channel_access_token="token"):
            post(client, [event("follow", friend)])
            assert client.get(f"{API_PREFIX}/admin/line-followers").status_code == 401
            now = int(time.time())
            claims = {"sub": str(admin), "aud": "authenticated", "iss": ISSUER, "role": "authenticated", "iat": now}
            token = jwt.encode({**claims, "exp": now + 600}, KEY, algorithm="ES256")
            listed = client.get(f"{API_PREFIX}/admin/line-followers", headers={"Authorization": f"Bearer {token}"})
            assert listed.status_code == 200 and listed.headers["Cache-Control"] == "private, no-store"
            body = listed.json()
            assert body["total"] == 1 and body["items"][0]["displayName"] == "陳護理師"
            assert friend not in listed.text  # LINE ids stay in the database
    finally:
        with psycopg.connect(DB_URL, autocommit=True) as conn:
            conn.execute("delete from auth.users where id = %s", (admin,))
