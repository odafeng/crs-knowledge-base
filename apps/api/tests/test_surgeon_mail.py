"""The mail to contact@ about a provisional surgeon member, against a mock Resend; no database, no real email.

The database-backed side (that a provisional grant sends it, and a failed send keeps the membership) is in
test_surgeons.py.
"""

import json
import logging
import threading
import uuid
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import SecretStr

from guthub_api import surgeons
from guthub_api.surgeons import MAINTAINER, notify_provisional, render_provisional

ORIGIN = "https://staging.example"
REVIEW = f"{ORIGIN}/admin/surgeons/"
API_KEY = "re_provisional_secret"
NAME = "R2"


@pytest.fixture
def resend() -> Iterator[tuple[str, list[dict[str, Any]], list[int]]]:
    requests: list[dict[str, Any]] = []
    statuses: list[int] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler protocol
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            requests.append({"path": self.path, "key": self.headers.get("Idempotency-Key"), "body": body})
            self.send_response(statuses.pop(0) if statuses else 200)
            self.send_header("content-length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", requests, statuses
    server.shutdown()


def app_for(base: str) -> Any:
    settings = SimpleNamespace(resend_api_key=SecretStr(API_KEY), site_origin=ORIGIN)
    return SimpleNamespace(state=SimpleNamespace(settings=settings, resend_base=base))


def assert_clean(caplog: pytest.LogCaptureFixture, *secrets: str) -> None:
    """Neither the message nor any extra field of any record carries these."""
    logged = caplog.text + "".join(repr(vars(r)) for r in caplog.records)
    for secret in secrets:
        assert secret not in logged


def test_the_mail_names_only_the_display_name_and_the_review_page() -> None:
    mail = render_provisional(NAME, ORIGIN + "/")
    assert mail["to"] == [MAINTAINER] == ["contact@guthub.tw"]
    assert mail["subject"] == "GutHub｜有臨時會員待抽查"
    # The whole text, so nothing else (real name, hospital, digits, mailbox) can slip in.
    assert mail["text"] == f"{NAME} 已自動核可為臨時會員，正在等你抽查。\n\n到後台抽查：{REVIEW}"
    assert mail["html"] == (
        f'<p>{NAME} 已自動核可為臨時會員，正在等你抽查。</p><p><a href="{REVIEW}">到後台抽查</a></p>'
    )
    assert set(mail) == {"from", "to", "subject", "text", "html"}


def test_the_display_name_is_escaped_in_the_html() -> None:
    mail = render_provisional('<img src=x onerror="a()">&', ORIGIN)
    assert "<img" not in mail["html"]
    assert "&lt;img src=x onerror=&quot;a()&quot;&gt;&amp;" in mail["html"]
    # Plain text is not HTML, so it carries the name as typed.
    assert mail["text"].startswith('<img src=x onerror="a()">&')


def test_it_is_sent_to_contact_under_its_own_key(resend: Any) -> None:
    base, requests, _ = resend
    account = uuid.uuid4()
    notify_provisional(app_for(base), account, NAME)
    [request] = requests
    assert request["path"] == "/emails" and request["key"] == f"surgeon-provisional/{account}"
    assert request["body"] == render_provisional(NAME, ORIGIN)


@pytest.mark.parametrize("status", [429, 500])
def test_a_refused_send_is_logged_by_status_only(resend: Any, caplog: pytest.LogCaptureFixture, status: int) -> None:
    base, requests, statuses = resend
    statuses.append(status)
    account = uuid.uuid4()
    with caplog.at_level(logging.WARNING, logger="guthub_api.surgeons"):
        notify_provisional(app_for(base), account, NAME)  # does not raise
    assert len(requests) == 1
    [record] = caplog.records
    assert record.getMessage() == "provisional mail not sent" and vars(record)["status"] == status
    body = render_provisional(NAME, ORIGIN)
    assert_clean(caplog, API_KEY, NAME, MAINTAINER, body["text"], body["html"], REVIEW)


def test_a_failed_send_never_raises_and_logs_the_error_type_only(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(base: str, api_key: str, key: str, payload: dict[str, Any]) -> int:
        raise RuntimeError(f"{api_key} {payload['text']}")

    monkeypatch.setattr(surgeons, "_send", boom)
    with caplog.at_level(logging.DEBUG, logger="guthub_api.surgeons"):
        notify_provisional(app_for("http://unused.invalid"), uuid.uuid4(), NAME)  # does not raise
    [record] = caplog.records
    assert record.getMessage() == "provisional mail failed" and vars(record)["error"] == "RuntimeError"
    assert record.exc_info is None
    assert_clean(caplog, API_KEY, NAME, MAINTAINER, REVIEW)


def test_an_unreachable_resend_never_raises(caplog: pytest.LogCaptureFixture) -> None:
    # Port 9 on localhost refuses the connection.
    with caplog.at_level(logging.WARNING, logger="guthub_api.surgeons"):
        notify_provisional(app_for("http://127.0.0.1:9"), uuid.uuid4(), NAME)
    [record] = caplog.records
    assert record.getMessage() == "provisional mail failed"
    assert_clean(caplog, API_KEY, NAME)
