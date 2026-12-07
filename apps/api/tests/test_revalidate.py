"""Site revalidation after a correction (Q2 #397), without a database.

The helper is exercised against a local stand-in for the web route; the admin endpoints run against a stand-in
connection, to show that a revalidation that fails, hangs or is not configured never fails the write and never puts
the secret in a log line.
"""

import json
import logging
import threading
import time
from collections.abc import Iterator
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, ClassVar
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from guthub_api import revalidate
from guthub_api.accounts import require_admin
from guthub_api.auth import User
from guthub_api.db import get_conn
from guthub_api.main import API_PREFIX, create_app
from guthub_api.revalidate import revalidate_site
from guthub_api.settings import Settings

SECRET = "test-revalidate-secret-4f9a"


class Site(BaseHTTPRequestHandler):
    """Stands in for /api/revalidate/: records each call and answers with `status` after `delay` seconds."""

    calls: ClassVar[list[dict[str, Any]]] = []
    status: ClassVar[int] = 200
    delay: ClassVar[float] = 0

    def do_POST(self) -> None:  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"]))
        Site.calls.append({"path": self.path, "auth": self.headers["Authorization"], "body": json.loads(body)})
        time.sleep(Site.delay)
        self.send_response(Site.status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def site() -> Iterator[str]:
    Site.calls, Site.status, Site.delay = [], 200, 0
    server = ThreadingHTTPServer(("127.0.0.1", 0), Site)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/api/revalidate"
    server.shutdown()
    server.server_close()


def logged(caplog: pytest.LogCaptureFixture) -> str:
    return " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)


# --- the helper -------------------------------------------------------------------------------------------------------


def test_sends_the_secret_as_a_bearer_token_with_tags_and_paths(site: str) -> None:
    assert revalidate_site(site, SecretStr(SECRET), tags=["paper:keynote-177"], paths=["/papers/keynote-177/"])
    [call] = Site.calls
    assert call["path"] == "/api/revalidate/"  # trailing slash added: the site answers 308 without one
    assert call["auth"] == f"Bearer {SECRET}"
    assert call["body"] == {"tags": ["paper:keynote-177"], "paths": ["/papers/keynote-177/"]}


@pytest.mark.parametrize(("url", "secret"), [(None, SecretStr(SECRET)), ("http://x.test/", None), ("", SecretStr(""))])
def test_unconfigured_makes_no_call_and_says_so(
    caplog: pytest.LogCaptureFixture, url: str | None, secret: SecretStr | None
) -> None:
    caplog.set_level(logging.INFO, logger="guthub_api")
    assert not revalidate_site(url, secret, tags=[], paths=["/corrections/"])
    assert "revalidation skipped: not configured" in logged(caplog)


@pytest.mark.parametrize("status", [401, 400, 500, 503])
def test_a_non_2xx_answer_is_logged_without_the_secret(
    site: str, caplog: pytest.LogCaptureFixture, status: int
) -> None:
    caplog.set_level(logging.DEBUG)
    Site.status = status
    assert not revalidate_site(site, SecretStr(SECRET), tags=[], paths=["/corrections/"])
    [record] = [r for r in caplog.records if r.getMessage() == "revalidation failed"]
    assert record.__dict__["status"] == status
    assert SECRET not in logged(caplog)


def test_a_timeout_is_logged_without_the_secret(
    site: str, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr(revalidate, "TIMEOUT", 0.2)
    Site.delay = 0.6
    assert not revalidate_site(site, SecretStr(SECRET), tags=[], paths=["/corrections/"])
    [record] = [r for r in caplog.records if r.getMessage() == "revalidation failed"]
    assert record.__dict__["error"] in ("TimeoutError", "URLError")
    assert SECRET not in logged(caplog)


def test_an_unreachable_site_is_logged_without_the_secret(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    assert not revalidate_site("http://127.0.0.1:9/", SecretStr(SECRET), tags=[], paths=["/corrections/"])
    assert "revalidation failed" in logged(caplog)
    assert SECRET not in logged(caplog)


# --- the admin endpoints, with a stand-in connection ------------------------------------------------------------------

CORRECTION_ID = "00000000-0000-0000-0000-00000000000c"


class _Result:
    def __init__(self, row: dict[str, Any] | None) -> None:
        self.row = row

    def fetchone(self) -> dict[str, Any] | None:
        return self.row


class _Db:
    """Answers the three statements the admin endpoints run, and records that the insert or update happened."""

    def __init__(self) -> None:
        self.writes: list[str] = []

    def execute(self, query: str, params: tuple[Any, ...]) -> _Result:
        if "correction_target_path" in query:
            return _Result({"path": "/papers/keynote-177/"})
        if query.startswith("insert into app.corrections"):
            self.writes.append("insert")
            return _Result(
                {
                    "id": UUID(CORRECTION_ID),
                    "target_kind": params[0],
                    "target_id": params[1],
                    "path": params[2],
                    "kind": params[3],
                    "summary": params[4],
                    "corrected_on": date(2026, 12, 8),
                    "feedback_id": params[5],
                    "created_at": datetime(2026, 12, 8, 1, 0),
                }
            )
        if query.startswith("update app.corrections"):
            self.writes.append("update")
            return _Result({"target_kind": "paper", "target_id": "KEYNOTE-177"})
        raise AssertionError(f"unexpected statement: {query}")


@pytest.fixture
def db() -> _Db:
    return _Db()


def admin_client(db: _Db, **settings: Any) -> TestClient:
    app = create_app(Settings(environment="test", **settings))
    app.dependency_overrides[get_conn] = lambda: db
    app.dependency_overrides[require_admin] = lambda: User(id=UUID(int=7))
    return TestClient(app)


BODY = {"targetKind": "paper", "targetId": "KEYNOTE-177", "kind": "corrected", "summary": "更正 PFS 的 HR 數字。"}


@pytest.mark.parametrize("status", [200, 500])
def test_writes_answer_201_and_204_and_then_revalidate_the_page_and_the_log(
    site: str, db: _Db, caplog: pytest.LogCaptureFixture, status: int
) -> None:
    caplog.set_level(logging.DEBUG)
    Site.status = status
    client = admin_client(db, revalidate_url=site, revalidate_secret=SECRET)
    created = client.post(f"{API_PREFIX}/admin/corrections", json=BODY)
    assert created.status_code == 201, created.text
    assert created.headers["Cache-Control"] == "private, no-store"
    removed = client.delete(f"{API_PREFIX}/admin/corrections/{CORRECTION_ID}")
    assert removed.status_code == 204
    assert db.writes == ["insert", "update"]
    expected = {"tags": ["paper:keynote-177"], "paths": ["/papers/keynote-177/", "/corrections/"]}
    assert [call["body"] for call in Site.calls] == [expected, expected]
    assert SECRET not in logged(caplog)


def test_writes_still_succeed_when_the_site_hangs_or_revalidation_is_unset(
    site: str, db: _Db, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(revalidate, "TIMEOUT", 0.2)
    Site.delay = 0.6
    hanging = admin_client(db, revalidate_url=site, revalidate_secret=SECRET)
    assert hanging.post(f"{API_PREFIX}/admin/corrections", json=BODY).status_code == 201
    unset = admin_client(db)
    assert unset.post(f"{API_PREFIX}/admin/corrections", json=BODY).status_code == 201
    assert unset.delete(f"{API_PREFIX}/admin/corrections/{CORRECTION_ID}").status_code == 204
    assert db.writes == ["insert", "insert", "update"]
