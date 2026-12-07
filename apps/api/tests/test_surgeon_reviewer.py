"""The reviewer token (ADR-0022): one read-only, de-identified route, and nothing else.

No database: the connection is a stand-in that records every statement, with rows carrying recognisable real-looking
details, so a leak into the answer, the headers or the logs shows. test_surgeons.py repeats the read against the real
database.
"""

import hmac
import logging
import re
import time
import uuid
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import jwt
import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from pydantic import SecretStr

from guthub_api import surgeon_reviewer
from guthub_api.auth import TokenVerifier
from guthub_api.db import get_conn
from guthub_api.main import API_PREFIX, create_app
from guthub_api.settings import REVIEWER_TOKEN_MIN_LENGTH, Settings
from guthub_api.surgeon_autoapprove import Reason, evaluate_rules
from guthub_api.surgeon_reviewer import QUEUE, ROUTE, ReviewerQueue
from guthub_api.surgeon_roster import RosterSource, check, parse_roster

SPEC = yaml.safe_load((Path(__file__).resolve().parents[3] / "contracts/openapi.yaml").read_text())
ROSTER_PAGE = (Path(__file__).parent / "fixtures" / "crs_roster.html").read_text(encoding="utf-8")
QUEUE_URL = f"{API_PREFIX}{ROUTE}"
TOKEN = "rvw-7Qm2xK9pL4sT8vB1nC6d-Hs3Jw5RaZe0U"
ISSUER = "http://auth.test/auth/v1"
KEY = ec.generate_private_key(ec.SECP256R1())

PENDING = uuid.UUID("11111111-1111-4111-8111-111111111111")
PROVISIONAL = uuid.UUID("22222222-2222-4222-8222-222222222222")
REPEAT = uuid.UUID("33333333-3333-4333-8333-333333333333")
MISMATCH = uuid.UUID("44444444-4444-4444-8444-444444444444")
BRANCH = uuid.UUID("55555555-5555-4555-8555-555555555555")
OFF_LIST = uuid.UUID("66666666-6666-4666-8666-666666666666")
REJECTED = uuid.UUID("77777777-7777-4777-8777-777777777777")


def row(account_id: uuid.UUID, real_name: str, hospital: str, digits: str, **flags: Any) -> dict[str, Any]:
    """A row as the database would give it, plus columns the query never selects, so a leak cannot hide."""
    return {
        "account_id": account_id,
        "provisional": False,
        "real_name": real_name,
        "hospital": hospital,
        "certificate_digits": digits,
        "hospital_email": False,
        "repeat_identity": False,
        "decided_against": False,
        "applied_at": datetime(2026, 12, 1, 8, 0, tzinfo=UTC),
        "submitted_at": datetime(2026, 12, 1, 8, 0, tzinfo=UTC),
        "display_name": f"{real_name}醫師的暱稱",
        "email": f"doctor-{digits}@hospital.example",
        **flags,
    }


ROWS = [
    row(PENDING, "林測試", "某醫學中心", "987"),
    row(PROVISIONAL, "陳小華", "雲林長庚紀念醫院", "654", provisional=True, hospital_email=True),
    row(REPEAT, "王大明", "臺北榮民總醫院", "321", hospital_email=True, repeat_identity=True),
    row(MISMATCH, "王大明", "台北榮總", "135"),
]
SECRETS = {
    value
    for r in ROWS
    for value in (r["real_name"], r["hospital"], r["certificate_digits"], r["display_name"], r["email"])
}
RULES = {"onRoster", "sameHospital", "hospitalMail", "newIdentity"}
ALLOWED_KEYS = {"accountId", "appliedAt", "kind", *RULES, "reason"}
WRITES = re.compile(r"\b(insert|update|delete|merge|truncate|alter|create|drop|grant|copy|call|lock)\b", re.IGNORECASE)


class Cursor:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    def fetchall(self) -> list[dict[str, Any]]:
        return self._rows

    def fetchone(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


class Conn:
    """Records statements; answers the queue query with ROWS and anything else with nothing."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.statements: list[str] = []

    @contextmanager
    def transaction(self) -> Generator[None]:
        self.statements.append("begin")
        yield
        self.statements.append("commit")

    def execute(self, statement: str, params: Any = None) -> Cursor:
        self.statements.append(statement)
        return Cursor(self.rows if statement == QUEUE else [])


@pytest.fixture
def conn() -> Conn:
    return Conn(ROWS)


def make_client(conn: Conn, token: str | None = TOKEN, page: str = ROSTER_PAGE) -> TestClient:
    app = create_app(
        Settings(
            environment="test",
            surgeon_roster_url=None,
            reviewer_token=SecretStr(token) if token is not None else None,
        )
    )
    app.state.roster = RosterSource(lambda: page)
    # Sessions are checked for real, so the reviewer token meets other routes exactly as any other bearer would.
    app.state.verifier = TokenVerifier(ISSUER, lambda _token: KEY.public_key())
    app.dependency_overrides[get_conn] = lambda: conn
    return TestClient(app)


@pytest.fixture
def client(conn: Conn) -> TestClient:
    return make_client(conn)


def reviewer(token: str = TOKEN) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def schema(name: str) -> Draft202012Validator:
    return Draft202012Validator({"$ref": f"#/components/schemas/{name}", "components": SPEC["components"]})


# --- reading ----------------------------------------------------------------------------------------------------------


def test_the_reviewer_reads_every_queued_row_with_only_its_rule_results(client: TestClient) -> None:
    response = client.get(QUEUE_URL, headers=reviewer())
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "private, no-store"
    schema("SurgeonReviewerQueue").validate(response.json())
    rows = response.json()["rows"]
    assert all(set(r) == ALLOWED_KEYS for r in rows)
    assert rows == [
        {
            "accountId": str(PENDING),
            "appliedAt": "2026-12-01T08:00:00+00:00",
            "kind": "pending",
            "onRoster": False,
            "sameHospital": False,
            "hospitalMail": False,
            "newIdentity": True,
            "reason": "no_hospital_mail",
        },
        {
            "accountId": str(PROVISIONAL),
            "appliedAt": "2026-12-01T08:00:00+00:00",
            "kind": "provisional",
            "onRoster": True,
            "sameHospital": True,
            "hospitalMail": True,
            "newIdentity": True,
            "reason": "approved",
        },
        {
            "accountId": str(REPEAT),
            "appliedAt": "2026-12-01T08:00:00+00:00",
            "kind": "pending",
            "onRoster": True,
            "sameHospital": True,
            "hospitalMail": True,
            "newIdentity": False,
            "reason": "repeat_identity",
        },
        {
            "accountId": str(MISMATCH),
            "appliedAt": "2026-12-01T08:00:00+00:00",
            "kind": "pending",
            "onRoster": True,
            "sameHospital": True,
            "hospitalMail": False,
            "newIdentity": True,
            "reason": "no_hospital_mail",
        },
    ]


# A doctor posted only at a branch (分院), and one at a hospital missing from HOSPITALS: the admin page's loose `listed`
# matches both, the grant neither.
LOOSELY_LISTED = (
    '<div class="td-box"> <div class="td" data-mtit="姓名/性別"><img src="/data/member/example.jpg" alt="林志明">'
    " 林志明 男 </div> <ul> <li>長庚紀念醫院嘉義分院|主治醫師</li> </ul> </div>"
    '<div class="td-box"> <div class="td" data-mtit="姓名/性別"><img src="/data/member/example.jpg" alt="張美玲">'
    " 張美玲 女 </div> <ul> <li>某醫學中心|主治醫師</li> </ul> </div>"
)


def test_a_branch_or_off_list_posting_fails_the_hospital_rule_though_loosely_listed() -> None:
    page = ROSTER_PAGE + LOOSELY_LISTED
    rows = [
        # Signed in from the main hospital's mailbox (cgmh.org.tw), so only the hospital rule can stop it.
        row(BRANCH, "林志明", "長庚紀念醫院", "246", hospital_email=True),
        # No HOSPITALS entry, so no mailbox can match either: apply() recorded hospital_email false.
        row(OFF_LIST, "張美玲", "某醫學中心", "468"),
    ]
    for r in rows:  # the old `.listed` view showed these as on the map at that hospital
        assert check(parse_roster(page), r["real_name"], r["hospital"], None).listed is True
    response = make_client(Conn(rows), page=page).get(QUEUE_URL, headers=reviewer())
    answer = {r["accountId"]: r for r in response.json()["rows"]}
    branch, off_list = answer[str(BRANCH)], answer[str(OFF_LIST)]
    rules = ("onRoster", "sameHospital", "hospitalMail", "newIdentity")
    assert [branch[k] for k in rules] == [True, False, True, True]
    assert branch["reason"] == "hospital_mismatch"
    assert [off_list[k] for k in rules] == [True, False, False, True]
    for r in (branch, off_list):
        assert r["sameHospital"] is False and r["reason"] != "approved"


def test_every_row_is_what_the_automatic_rules_decide() -> None:
    rows = [*ROWS, row(REJECTED, "陳小華", "雲林長庚紀念醫院", "802", hospital_email=True, decided_against=True)]
    answer = make_client(Conn(rows)).get(QUEUE_URL, headers=reviewer()).json()["rows"]
    roster = parse_roster(ROSTER_PAGE)
    for r, shown in zip(rows, answer, strict=True):
        outcome = evaluate_rules(
            roster,
            r["real_name"],
            r["hospital"],
            hospital_mail=r["hospital_email"],
            repeat=r["repeat_identity"],
            decided_against=r["decided_against"],
        )
        rules = (outcome.on_roster, outcome.same_hospital, outcome.hospital_mail, outcome.new_identity)
        assert (shown["onRoster"], shown["sameHospital"], shown["hospitalMail"], shown["newIdentity"]) == rules
        assert shown["reason"] == outcome.reason.value
    # Someone the maintainer once rejected fails rule (d) even when everything else holds.
    assert answer[-1] | {"appliedAt": None} == {
        "accountId": str(REJECTED),
        "appliedAt": None,
        "kind": "pending",
        "onRoster": True,
        "sameHospital": True,
        "hospitalMail": True,
        "newIdentity": False,
        "reason": "repeat_identity",
    }


def test_an_unreadable_roster_fails_the_roster_rules_with_their_own_reason(conn: Conn) -> None:
    client = make_client(conn, page="<html>改版</html>")
    rows = client.get(QUEUE_URL, headers=reviewer()).json()["rows"]
    assert not any(r["onRoster"] or r["sameHospital"] for r in rows)
    # Without a hospital mailbox that, not the map, is the reason, as in evaluate().
    reasons = ["no_hospital_mail", "roster_unavailable", "roster_unavailable", "no_hospital_mail"]
    assert [r["reason"] for r in rows] == reasons


def test_the_reason_is_the_automatic_rules_fixed_list() -> None:
    contract = SPEC["components"]["schemas"]["SurgeonReviewerQueue"]["properties"]["rows"]["items"]
    assert contract["properties"]["reason"]["enum"] == [reason.value for reason in Reason]


def test_an_empty_queue_reads_as_no_rows() -> None:
    assert make_client(Conn([])).get(QUEUE_URL, headers=reviewer()).json() == {"rows": []}


def test_the_read_runs_in_a_read_only_transaction_and_selects_no_identifying_column(
    client: TestClient, conn: Conn
) -> None:
    assert client.get(QUEUE_URL, headers=reviewer()).status_code == 200
    assert conn.statements == ["begin", "set transaction read only", QUEUE, "commit"]
    assert not any(WRITES.search(s) for s in conn.statements)
    for column in ("certificate_digits", "display_name", "a.email", "fingerprint"):
        assert column not in QUEUE


# --- the token --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": ""},
        {"Authorization": "Bearer"},
        {"Authorization": "Bearer "},
        {"Authorization": f"Bearer {TOKEN}x"},
        {"Authorization": f"Bearer {TOKEN[:-1]}"},
        {"Authorization": f"Bearer {TOKEN.upper()}"},
        {"Authorization": f"Basic {TOKEN}"},
        {"Authorization": TOKEN},
    ],
)
def test_a_missing_or_wrong_token_is_refused(client: TestClient, conn: Conn, headers: dict[str, str]) -> None:
    response = client.get(QUEUE_URL, headers=headers)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthenticated"
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert conn.statements == []  # refused before the database is touched


@pytest.mark.parametrize("token", [None, "", "   ", "\n"])
@pytest.mark.parametrize("sent", [None, TOKEN, "", "   "])
def test_without_a_configured_token_the_route_does_not_exist(token: str | None, sent: str | None) -> None:
    conn = Conn(ROWS)
    client = make_client(conn, token=token)
    response = client.get(QUEUE_URL, headers=reviewer(sent) if sent is not None else {})
    unknown = client.get(f"{API_PREFIX}/admin/no-such-route")
    assert response.status_code == unknown.status_code == 404
    assert "WWW-Authenticate" not in response.headers
    assert response.json()["error"] | {"requestId": None} == unknown.json()["error"] | {"requestId": None}
    assert conn.statements == []


def test_a_configured_token_is_read_without_its_surrounding_whitespace(conn: Conn) -> None:
    # A Secret Manager value written with echo ends in a newline.
    client = make_client(conn, token=f"{TOKEN}\n")
    assert client.get(QUEUE_URL, headers=reviewer()).status_code == 200


def test_the_token_is_compared_in_constant_time_on_bytes(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    compared: list[tuple[Any, Any]] = []
    real = hmac.compare_digest

    def spy(a: Any, b: Any) -> bool:
        compared.append((a, b))
        return real(a, b)

    monkeypatch.setattr(surgeon_reviewer.hmac, "compare_digest", spy)
    assert client.get(QUEUE_URL, headers=reviewer()).status_code == 200
    assert client.get(QUEUE_URL, headers=reviewer("wrong")).status_code == 401
    assert len(compared) == 2 and all(isinstance(a, bytes) and isinstance(b, bytes) for a, b in compared)


def test_the_token_never_comes_back(client: TestClient) -> None:
    for headers in (reviewer(), reviewer("wrong"), {}):
        response = client.get(QUEUE_URL, headers=headers)
        assert TOKEN not in response.text
        assert all(TOKEN not in value for value in response.headers.values())


# --- nothing else ----------------------------------------------------------------------------------------------------


def served() -> dict[str, Any]:
    """Every path the app serves, with its methods (FastAPI builds this even though the app does not publish it)."""
    return create_app(Settings(environment="test")).openapi()["paths"]


def other_routes() -> list[tuple[str, str]]:
    """Every admin and account route the app serves, besides the reviewer's own."""
    routes = []
    for path, methods in served().items():
        if path != QUEUE_URL and path.startswith((f"{API_PREFIX}/admin/", f"{API_PREFIX}/me")):
            routes.extend((method.upper(), re.sub(r"\{[^}]+\}", str(PENDING), path)) for method in sorted(methods))
    return routes


OTHER_ROUTES = other_routes()


def test_the_admin_routes_are_all_covered() -> None:
    paths = {path for _, path in OTHER_ROUTES}
    for path in (
        "/admin/surgeon-applications",
        f"/admin/surgeon-applications/{PENDING}",
        "/admin/surgeon-provisional",
        f"/admin/surgeon-provisional/{PENDING}",
        "/admin/surgeons",
        f"/admin/surgeons/{PENDING}",
    ):
        assert f"{API_PREFIX}{path}" in paths


@pytest.mark.parametrize(("method", "path"), OTHER_ROUTES)
def test_the_reviewer_token_opens_no_other_route(client: TestClient, conn: Conn, method: str, path: str) -> None:
    response = client.request(method, path, headers=reviewer(), json={})
    assert response.status_code in (401, 403), response.text
    assert conn.statements == []


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", f"/admin/surgeon-applications/{PENDING}", {"decision": "approve"}),
        ("POST", f"/admin/surgeon-applications/{PENDING}", {"decision": "reject"}),
        ("POST", f"/admin/surgeon-provisional/{PROVISIONAL}", {"decision": "confirm"}),
        ("POST", f"/admin/surgeon-provisional/{PROVISIONAL}", {"decision": "revoke"}),
        ("DELETE", f"/admin/surgeons/{PROVISIONAL}", None),
        ("GET", "/admin/surgeon-applications", None),
        ("GET", "/admin/surgeon-provisional", None),
    ],
)
def test_the_reviewer_token_decides_nothing(
    client: TestClient, conn: Conn, method: str, path: str, body: dict[str, str] | None
) -> None:
    response = client.request(method, f"{API_PREFIX}{path}", headers=reviewer(), json=body)
    assert response.status_code == 401
    assert conn.statements == []


def test_a_session_does_not_open_the_reviewer_route(client: TestClient, conn: Conn) -> None:
    now = int(time.time())
    claims = {"sub": str(PENDING), "aud": "authenticated", "iss": ISSUER, "role": "authenticated", "iat": now}
    session = jwt.encode({**claims, "exp": now + 600}, KEY, algorithm="ES256")
    assert client.get(QUEUE_URL, headers=reviewer(session)).status_code == 401
    assert conn.statements == []


def test_the_route_has_no_write_method(client: TestClient) -> None:
    assert set(served()[QUEUE_URL]) == {"get"}
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        assert client.request(method, QUEUE_URL, headers=reviewer()).status_code == 405


# --- de-identification ------------------------------------------------------------------------------------------------

FORBIDDEN = ("realname", "certificate", "hospital", "email", "displayname", "name", "fingerprint", "digits")


def property_names(node: Any) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "properties" and isinstance(value, dict):
                yield from value
            yield from property_names(value)
    elif isinstance(node, list):
        for item in node:
            yield from property_names(item)


def identifying(name: str) -> bool:
    plain = name.replace("_", "").replace("-", "").lower()
    return any(word in plain for word in FORBIDDEN)


@pytest.mark.parametrize(
    "name", ["real_name", "realName", "certificate_digits", "certificateDigits", "hospital", "hospital_email",
             "hospitalEmail", "email", "display_name", "displayName"],
)  # fmt: skip
def test_the_identifying_check_knows_every_detail(name: str) -> None:
    assert identifying(name)


def test_neither_the_model_nor_the_contract_can_carry_a_detail() -> None:
    model_schema = ReviewerQueue.model_json_schema(by_alias=True)
    contract_schema = SPEC["components"]["schemas"]["SurgeonReviewerQueue"]
    model, contract = list(property_names(model_schema)), list(property_names(contract_schema))
    assert set(model) == set(contract) == ALLOWED_KEYS | {"rows"}
    # The rule names say "hospital" (sameHospital, hospitalMail), but a boolean cannot carry one.
    assert not [name for name in model + contract if identifying(name) and name not in RULES]
    model_row = model_schema["$defs"]["ReviewerRow"]["properties"]
    contract_row = contract_schema["properties"]["rows"]["items"]["properties"]
    for name in RULES:
        assert model_row[name]["type"] == contract_row[name]["type"] == "boolean"


def test_no_detail_reaches_the_answer(client: TestClient) -> None:
    response = client.get(QUEUE_URL, headers=reviewer())
    assert response.status_code == 200
    for value in SECRETS:
        assert value not in response.text
    for r in response.json()["rows"]:
        assert not [key for key in r if identifying(key) and key not in RULES]
        assert all(isinstance(r[key], bool) for key in RULES)


# --- logs -------------------------------------------------------------------------------------------------------------


# What every record has (time, process, thread, source line): numbers that may hold three given digits by chance.
STANDARD = {*logging.LogRecord("", 0, "", 0, "", None, None).__dict__, "message", "asctime"}


def logged(caplog: pytest.LogCaptureFixture) -> str:
    """Everything a record carries beyond the standard fields: its message, arguments and any extras."""
    return " ".join(
        f"{r.getMessage()} {r.args} {[v for k, v in r.__dict__.items() if k not in STANDARD]}" for r in caplog.records
    )


def test_a_read_logs_one_line_with_the_route_count_and_status(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    assert client.get(QUEUE_URL, headers=reviewer()).status_code == 200
    [record] = [r for r in caplog.records if r.name == "guthub_api.surgeon_reviewer"]
    assert record.getMessage() == f"reviewer queue read route={ROUTE} count={len(ROWS)} status=200"
    text = logged(caplog)
    for value in (*SECRETS, TOKEN):
        assert value not in text


def test_a_refused_read_logs_the_route_and_status_only(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    assert client.get(QUEUE_URL, headers=reviewer(f"{TOKEN}-guess")).status_code == 401
    [record] = [r for r in caplog.records if r.name == "guthub_api.surgeon_reviewer"]
    assert record.getMessage() == f"reviewer queue refused route={ROUTE} status=401"
    assert TOKEN not in logged(caplog)


def test_a_disabled_route_logs_nothing_of_its_own(conn: Conn, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    assert make_client(conn, token=None).get(QUEUE_URL, headers=reviewer()).status_code == 404
    assert [r for r in caplog.records if r.name == "guthub_api.surgeon_reviewer"] == []
    assert TOKEN not in logged(caplog)


# --- the configured token's length ------------------------------------------------------------------------------------

LONG_ENOUGH = "Zp4Qw8Er2Ty6Ui0Op3As7Df1Gh5Jk9Lx"  # exactly REVIEWER_TOKEN_MIN_LENGTH characters
SHORT = LONG_ENOUGH[1:]


def test_the_test_tokens_have_the_lengths_they_claim() -> None:
    assert len(LONG_ENOUGH) == REVIEWER_TOKEN_MIN_LENGTH == 32
    assert len(SHORT) == 31
    assert len(TOKEN) > REVIEWER_TOKEN_MIN_LENGTH


@pytest.mark.parametrize("configured", [SHORT, f"  {SHORT}\n"])
def test_a_short_token_is_unset_with_one_warning_that_holds_no_value(
    conn: Conn, caplog: pytest.LogCaptureFixture, configured: str
) -> None:
    caplog.set_level(logging.DEBUG)
    assert Settings(environment="test", reviewer_token=SecretStr(configured)).reviewer_token is None
    [record] = [r for r in caplog.records if r.name == "guthub_api.settings"]
    assert record.levelno == logging.WARNING
    assert SHORT not in logged(caplog)
    caplog.clear()
    client = make_client(conn, token=configured)
    assert client.get(QUEUE_URL, headers=reviewer(SHORT)).status_code == 404
    assert conn.statements == []
    assert SHORT not in logged(caplog)


def test_a_short_token_from_the_environment_is_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GUTHUB_REVIEWER_TOKEN", SHORT)
    assert Settings(environment="test").reviewer_token is None
    monkeypatch.setenv("GUTHUB_REVIEWER_TOKEN", LONG_ENOUGH)
    assert Settings(environment="test").reviewer_token == SecretStr(LONG_ENOUGH)


def test_a_token_of_the_minimum_length_opens_the_route(conn: Conn, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    client = make_client(conn, token=LONG_ENOUGH)
    assert client.get(QUEUE_URL, headers=reviewer(LONG_ENOUGH)).status_code == 200
    assert [r for r in caplog.records if r.name == "guthub_api.settings"] == []
    assert LONG_ENOUGH not in logged(caplog)


@pytest.mark.parametrize("configured", [None, "", "   ", "\n"])
def test_a_missing_or_blank_token_is_unset_without_a_warning(
    caplog: pytest.LogCaptureFixture, configured: str | None
) -> None:
    caplog.set_level(logging.DEBUG)
    token = SecretStr(configured) if configured is not None else None
    assert Settings(environment="test", reviewer_token=token).reviewer_token is None
    assert [r for r in caplog.records if r.name == "guthub_api.settings"] == []
