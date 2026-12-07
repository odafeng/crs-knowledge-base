"""Colorectal surgeon membership (H5 #127): apply, decide, revoke, provisional membership and its spot-check, repeat
identities, and what is kept afterwards.

Runs as guthub_api against the real database like test_accounts.py; skips without GUTHUB_TEST_DATABASE_URL unless
GUTHUB_REQUIRE_DB=1.
"""

import logging
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated, Any, cast

import psycopg
import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import SecretStr

from guthub_api import surgeons
from guthub_api.auth import TokenVerifier, User
from guthub_api.main import API_PREFIX, create_app
from guthub_api.settings import Settings
from guthub_api.surgeon_roster import RosterSource
from guthub_api.surgeons import require_surgeon
from test_accounts import API_DB_URL, DB_URL, ISSUER, KEY, bearer, schema, users  # noqa: F401
from test_feedback import Resend, resend  # noqa: F401

ME = f"{API_PREFIX}/me/surgeon"
APPLICATIONS = f"{API_PREFIX}/admin/surgeon-applications"
PROVISIONAL = f"{API_PREFIX}/admin/surgeon-provisional"
MEMBERS = f"{API_PREFIX}/admin/surgeons"
FORM = {"realName": "王小明", "hospital": "某醫學中心", "certificateDigits": "042"}
# The fixture lists 陳小華 at two Chang Gung hospitals (fictional people, the map page's real markup).
LISTED = {**FORM, "realName": "陳小華", "hospital": "雲林長庚紀念醫院"}
# The fixture's other doctor, at 台北榮民總醫院 (vghtpe.gov.tw).
LISTED_VGH = {"realName": "王大明", "hospital": "臺北榮民總醫院", "certificateDigits": "123"}
ROSTER_PAGE = (Path(__file__).parent / "fixtures" / "crs_roster.html").read_text(encoding="utf-8")


def mailed(user: uuid.UUID, email: str, method: str = "otp") -> dict[str, str]:
    """A session opened from an emailed link (or, with method="password", one that proved no mailbox)."""
    return bearer(user, email=email, amr=[{"method": method, "timestamp": 1}])


@pytest.fixture
def client() -> Iterator[TestClient]:
    # A fresh key per test, so fingerprints other tests leave behind can never match.
    app = create_app(
        Settings(
            environment="test",
            database_url=API_DB_URL,  # pyright: ignore[reportArgumentType]
            surgeon_roster_url=None,
            surgeon_auto_approve=True,
            # Far above what one run grants; the cap has its own tests (test_surgeon_autoapprove_db.py).
            surgeon_auto_approve_daily_cap=1_000_000,
            identity_pepper=SecretStr(uuid.uuid4().hex),
        )
    )
    app.state.roster = RosterSource(lambda: ROSTER_PAGE)

    @app.get(f"{API_PREFIX}/_test/forum")
    def forum(user: Annotated[User, Depends(require_surgeon)]) -> dict[str, str]:
        return {"id": str(user.id)}

    with TestClient(app) as test_client:
        app.state.verifier = TokenVerifier(ISSUER, lambda _token: KEY.public_key())
        yield test_client


@pytest.fixture
def people(client: TestClient, users: list[uuid.UUID]) -> tuple[uuid.UUID, uuid.UUID]:  # noqa: F811
    """(admin, applicant), both with display names."""
    admin, applicant = users
    client.put(f"{API_PREFIX}/me", headers=bearer(admin), json={"displayName": "Maintainer"})
    client.put(f"{API_PREFIX}/me", headers=bearer(applicant), json={"displayName": "R2"})
    sql("update app.accounts set is_admin = true where id = %s", admin)
    return admin, applicant


@pytest.fixture
def other(client: TestClient) -> Iterator[uuid.UUID]:
    """A third account with a display name, for repeat identities."""
    uid = uuid.uuid4()
    sql("insert into auth.users (id, email) values (%s, %s)", uid, f"{uid}@example.test")
    client.put(f"{API_PREFIX}/me", headers=bearer(uid), json={"displayName": "R3"})
    yield uid
    sql("delete from auth.users where id = %s", uid)


@pytest.fixture(autouse=True)
def forget_fingerprints() -> Iterator[None]:
    """Retained fingerprints outlive the test accounts; set up first, so this runs after their removal."""
    yield
    sql("delete from app.surgeon_identity_fingerprints where account_id is null")


def sql(statement: str, *params: Any) -> list[tuple[Any, ...]]:
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        cursor = conn.execute(statement, params)  # pyright: ignore[reportArgumentType]
        return cursor.fetchall() if cursor.description else []


def status(client: TestClient, user: uuid.UUID) -> dict[str, Any]:
    response = client.get(ME, headers=bearer(user))
    assert response.status_code == 200 and response.headers["Cache-Control"] == "private, no-store"
    schema("SurgeonMembership").validate(response.json())
    return response.json()


def test_apply_approve_and_revoke(client: TestClient, people: tuple[uuid.UUID, uuid.UUID]) -> None:
    admin, applicant = people
    assert status(client, applicant) == {"status": "none", "since": None}
    assert client.get(f"{API_PREFIX}/_test/forum", headers=bearer(applicant)).status_code == 403

    applied = client.put(ME, headers=bearer(applicant), json=FORM)
    assert applied.status_code == 202, applied.text
    assert applied.json() == {"status": "pending", "since": None}

    assert client.get(APPLICATIONS, headers=bearer(applicant)).status_code == 403  # readers never see the queue
    queue = client.get(APPLICATIONS, headers=bearer(admin))
    schema("SurgeonApplicationList").validate(queue.json())
    [entry] = [a for a in queue.json()["applications"] if a["accountId"] == str(applicant)]
    assert entry | {"submittedAt": None} == {
        **FORM,
        "accountId": str(applicant),
        "displayName": "R2",
        "submittedAt": None,
        "hospitalEmail": False,
        "roster": "unlisted",
        "repeatIdentity": False,
    }

    decided = client.post(f"{APPLICATIONS}/{applicant}", headers=bearer(admin), json={"decision": "approve"})
    assert decided.status_code == 200 and decided.json() == {"status": "verified"}
    assert status(client, applicant)["status"] == "verified"
    assert client.get(f"{API_PREFIX}/_test/forum", headers=bearer(applicant)).status_code == 200
    # Deciding deletes the details; the audit names who decided and nothing else.
    assert sql("select 1 from app.surgeon_applications where account_id = %s", applicant) == []
    assert sql("select action, decided_by from app.surgeon_verification_events where account_id = %s", applicant) == [
        ("approve", admin)
    ]
    assert client.put(ME, headers=bearer(applicant), json=FORM).status_code == 409

    members = client.get(MEMBERS, headers=bearer(admin)).json()
    schema("SurgeonMemberList").validate(members)
    assert str(applicant) in {m["accountId"] for m in members["surgeons"]}

    assert client.delete(f"{MEMBERS}/{applicant}", headers=bearer(admin)).status_code == 204
    assert status(client, applicant)["status"] == "none"
    assert client.get(f"{API_PREFIX}/_test/forum", headers=bearer(applicant)).status_code == 403
    assert client.delete(f"{MEMBERS}/{applicant}", headers=bearer(admin)).status_code == 404
    actions = sql("select action from app.surgeon_verification_events where account_id = %s order by id", applicant)
    assert [a for (a,) in actions] == ["approve", "revoke"]


def test_rejecting_deletes_the_details(client: TestClient, people: tuple[uuid.UUID, uuid.UUID]) -> None:
    admin, applicant = people
    client.put(ME, headers=bearer(applicant), json=FORM)
    rejected = client.post(f"{APPLICATIONS}/{applicant}", headers=bearer(admin), json={"decision": "reject"})
    assert rejected.json() == {"status": "rejected"}
    assert status(client, applicant)["status"] == "none"
    assert sql("select 1 from app.surgeon_applications where account_id = %s", applicant) == []
    assert (
        client.post(f"{APPLICATIONS}/{applicant}", headers=bearer(admin), json={"decision": "approve"}).status_code
        == 404
    )


def test_withdrawing_deletes_the_details(client: TestClient, people: tuple[uuid.UUID, uuid.UUID]) -> None:
    _, applicant = people
    client.put(ME, headers=bearer(applicant), json=FORM)
    assert client.put(ME, headers=bearer(applicant), json={**FORM, "hospital": "另一家醫院"}).status_code == 202
    assert sql("select hospital from app.surgeon_applications where account_id = %s", applicant) == [("另一家醫院",)]
    assert client.delete(ME, headers=bearer(applicant)).status_code == 204
    assert status(client, applicant)["status"] == "none"
    assert sql("select 1 from app.surgeon_applications where account_id = %s", applicant) == []


def test_a_display_name_comes_first(client: TestClient, users: list[uuid.UUID]) -> None:  # noqa: F811
    assert client.put(ME, headers=bearer(users[1]), json=FORM).status_code == 403
    assert client.put(ME, json=FORM).status_code == 401


@pytest.mark.parametrize(
    "change",
    [
        {"certificateDigits": "12a"},
        {"certificateDigits": "1234"},
        {"certificateDigits": "１２３"},  # full-width digits are not the ASCII digits the form asks for
        {"realName": ""},
        {"realName": "王\x00小明"},
        {"hospital": "x" * 81},
        {"nationalId": "A123456789"},  # never accepted, even if a client sends it
    ],
)
def test_malformed_applications_are_refused(
    client: TestClient, people: tuple[uuid.UUID, uuid.UUID], change: dict[str, str]
) -> None:
    assert client.put(ME, headers=bearer(people[1]), json={**FORM, **change}).status_code == 422


def test_deleting_the_account_drops_membership_and_application(
    client: TestClient, people: tuple[uuid.UUID, uuid.UUID]
) -> None:
    admin, applicant = people
    client.put(ME, headers=bearer(applicant), json=FORM)
    client.post(f"{APPLICATIONS}/{applicant}", headers=bearer(admin), json={"decision": "approve"})
    client.put(ME, headers=bearer(admin), json=FORM)  # an admin can apply too; this one stays pending
    sql("update app.accounts set deleted_at = now() where id = any(%s)", [admin, applicant])
    assert sql("select surgeon_since from app.accounts where id = %s", applicant) == [(None,)]
    assert sql("select 1 from app.surgeon_applications where account_id = %s", admin) == []


def provisional_queue(client: TestClient, admin: uuid.UUID) -> list[dict[str, Any]]:
    response = client.get(PROVISIONAL, headers=bearer(admin))
    assert response.status_code == 200 and response.headers["Cache-Control"] == "private, no-store"
    schema("SurgeonProvisionalList").validate(response.json())
    return response.json()["members"]


def test_a_listed_surgeon_signed_in_from_the_hospital_mailbox_is_granted_a_provisional_membership(
    client: TestClient, people: tuple[uuid.UUID, uuid.UUID]
) -> None:
    admin, applicant = people
    applied = client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    assert applied.status_code == 202 and applied.json()["status"] == "provisional"
    assert applied.json()["since"] is not None
    assert status(client, applicant)["status"] == "provisional"
    # The forum opens exactly as for a full member.
    assert client.get(f"{API_PREFIX}/_test/forum", headers=bearer(applicant)).status_code == 200
    assert sql("select action, decided_by from app.surgeon_verification_events where account_id = %s", applicant) == [
        ("auto_provisional", None)
    ]
    # The details stay for the spot-check, outside the pending queue and the full member list.
    assert sql(
        "select real_name, hospital, certificate_digits, provisional from app.surgeon_applications"
        " where account_id = %s",
        applicant,
    ) == [("陳小華", "雲林長庚紀念醫院", "042", True)]
    assert client.get(APPLICATIONS, headers=bearer(admin)).json()["applications"] == []
    assert str(applicant) not in {m["accountId"] for m in client.get(MEMBERS, headers=bearer(admin)).json()["surgeons"]}
    [entry] = provisional_queue(client, admin)
    assert entry | {"grantedAt": None} == {
        "accountId": str(applicant),
        "displayName": "R2",
        "realName": "陳小華",
        "hospital": "雲林長庚紀念醫院",
        "certificateDigits": "042",
        "grantedAt": None,
        "overdue": False,
    }
    # Provisional details can be neither swapped nor withdrawn before the check.
    assert client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED).status_code == 409
    assert client.delete(ME, headers=bearer(applicant)).status_code == 409
    assert sql("select 1 from app.surgeon_applications where account_id = %s", applicant) == [(1,)]


def test_confirming_a_provisional_member_makes_it_full_and_deletes_the_details(
    client: TestClient, people: tuple[uuid.UUID, uuid.UUID]
) -> None:
    admin, applicant = people
    client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    since = status(client, applicant)["since"]
    confirmed = client.post(f"{PROVISIONAL}/{applicant}", headers=bearer(admin), json={"decision": "confirm"})
    assert confirmed.status_code == 200 and confirmed.json() == {"status": "verified"}
    schema("SurgeonSpotCheckResult").validate(confirmed.json())
    assert status(client, applicant) == {"status": "verified", "since": since}
    assert client.get(f"{API_PREFIX}/_test/forum", headers=bearer(applicant)).status_code == 200
    assert sql("select 1 from app.surgeon_applications where account_id = %s", applicant) == []
    actions = sql(
        "select action, decided_by from app.surgeon_verification_events where account_id = %s order by id", applicant
    )
    assert actions == [("auto_provisional", None), ("confirm", admin)]
    assert provisional_queue(client, admin) == []
    assert str(applicant) in {m["accountId"] for m in client.get(MEMBERS, headers=bearer(admin)).json()["surgeons"]}
    again = client.post(f"{PROVISIONAL}/{applicant}", headers=bearer(admin), json={"decision": "revoke"})
    assert again.status_code == 404


def test_revoking_a_provisional_member_ends_it_and_deletes_the_details(
    client: TestClient, people: tuple[uuid.UUID, uuid.UUID]
) -> None:
    admin, applicant = people
    client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    revoked = client.post(f"{PROVISIONAL}/{applicant}", headers=bearer(admin), json={"decision": "revoke"})
    assert revoked.status_code == 200 and revoked.json() == {"status": "revoked"}
    assert status(client, applicant) == {"status": "none", "since": None}
    assert client.get(f"{API_PREFIX}/_test/forum", headers=bearer(applicant)).status_code == 403
    assert sql("select 1 from app.surgeon_applications where account_id = %s", applicant) == []
    actions = sql(
        "select action, decided_by from app.surgeon_verification_events where account_id = %s order by id", applicant
    )
    assert actions == [("auto_provisional", None), ("revoke", admin)]
    # Only digests are kept, marked so they outlive the account.
    kept = sql("select fingerprint, retained from app.surgeon_identity_fingerprints where account_id = %s", applicant)
    assert len(kept) == 2 and all(len(f) == 32 and retained for f, retained in kept)
    # Back to the maintainer from now on.
    assert client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED).json()["status"] == "pending"


def test_revoking_through_the_member_list_also_deletes_provisional_details(
    client: TestClient, people: tuple[uuid.UUID, uuid.UUID]
) -> None:
    admin, applicant = people
    client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    assert client.delete(f"{MEMBERS}/{applicant}", headers=bearer(admin)).status_code == 204
    assert sql("select 1 from app.surgeon_applications where account_id = %s", applicant) == []
    assert status(client, applicant)["status"] == "none"


def test_a_provisional_membership_is_never_confirmed_by_waiting(
    client: TestClient, people: tuple[uuid.UUID, uuid.UUID]
) -> None:
    admin, applicant = people
    client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    client.put(ME, headers=mailed(admin, "wang@vghtpe.gov.tw"), json=LISTED_VGH)
    # Granted 25 hours ago and never checked.
    sql("update app.accounts set surgeon_since = now() - interval '25 hours' where id = %s", applicant)
    assert status(client, applicant)["status"] == "provisional"
    assert sql("select provisional from app.surgeon_applications where account_id = %s", applicant) == [(True,)]
    queue = provisional_queue(client, admin)
    # Oldest first, the overdue one flagged; the recent one too, not yet overdue.
    assert [(m["accountId"], m["overdue"]) for m in queue] == [(str(applicant), True), (str(admin), False)]
    sql("update app.accounts set surgeon_since = now() - interval '30 days' where id = %s", applicant)
    assert status(client, applicant)["status"] == "provisional"
    assert [m["overdue"] for m in provisional_queue(client, admin)] == [True, False]


def test_only_the_maintainer_sees_or_decides_the_spot_check(
    client: TestClient, people: tuple[uuid.UUID, uuid.UUID]
) -> None:
    _, applicant = people
    client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    assert client.get(PROVISIONAL, headers=bearer(applicant)).status_code == 403
    assert client.get(PROVISIONAL).status_code == 401
    mine = client.post(f"{PROVISIONAL}/{applicant}", headers=bearer(applicant), json={"decision": "confirm"})
    assert mine.status_code == 403
    assert status(client, applicant)["status"] == "provisional"


def test_a_spot_check_decision_must_be_confirm_or_revoke(
    client: TestClient, people: tuple[uuid.UUID, uuid.UUID]
) -> None:
    admin, applicant = people
    client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    for body in ({"decision": "approve"}, {"decision": "confirm", "extra": 1}, {}):
        assert client.post(f"{PROVISIONAL}/{applicant}", headers=bearer(admin), json=body).status_code == 422
    # A pending application is not in the spot-check, and a provisional one is not in the pending queue.
    client.put(ME, headers=bearer(admin), json=FORM)
    assert client.post(f"{PROVISIONAL}/{admin}", headers=bearer(admin), json={"decision": "confirm"}).status_code == 404
    assert (
        client.post(f"{APPLICATIONS}/{applicant}", headers=bearer(admin), json={"decision": "approve"}).status_code
        == 404
    )


# --- repeat identities ------------------------------------------------------------------------------------------------


def first_comes(client: TestClient, admin: uuid.UUID, other: uuid.UUID, form: dict[str, str], state: str) -> None:
    """Another account applies with `form` and ends in `state`."""
    if state == "provisional":
        applied = client.put(ME, headers=mailed(other, "chen@cgmh.org.tw"), json=form)
        assert applied.json()["status"] == "provisional"
        return
    assert client.put(ME, headers=bearer(other), json=form).json()["status"] == "pending"
    if state in ("member", "rejected", "revoked", "purged"):
        decision = "reject" if state in ("rejected", "purged") else "approve"
        client.post(f"{APPLICATIONS}/{other}", headers=bearer(admin), json={"decision": decision})
    if state == "revoked":
        assert client.delete(f"{MEMBERS}/{other}", headers=bearer(admin)).status_code == 204
    if state == "purged":  # rejected, then the account deleted and purged: the fingerprints stay without it
        sql("delete from auth.users where id = %s", other)


@pytest.mark.parametrize(
    ("earlier", "state"),
    [
        # (a) the same name and certificate digits, at another hospital
        ({**LISTED, "hospital": "某醫學中心"}, "pending"),
        # (b) the same name at the same hospital, written differently and with other digits
        ({**LISTED, "realName": "陳　小華 ", "hospital": "雲林長庚紀念醫院", "certificateDigits": "999"}, "pending"),
        ({**LISTED, "hospital": "林口長庚", "certificateDigits": "999"}, "pending"),
        # (c) whatever became of the earlier applicant
        (LISTED, "provisional"),
        ({**LISTED, "hospital": "某醫學中心"}, "member"),
        ({**LISTED, "hospital": "某醫學中心"}, "rejected"),
        ({**LISTED, "hospital": "某醫學中心"}, "revoked"),
        ({**LISTED, "hospital": "某醫學中心"}, "purged"),
    ],
)
def test_a_repeat_identity_waits_for_the_maintainer(
    client: TestClient,
    people: tuple[uuid.UUID, uuid.UUID],
    other: uuid.UUID,
    earlier: dict[str, str],
    state: str,
) -> None:
    admin, applicant = people
    first_comes(client, admin, other, earlier, state)
    applied = client.put(ME, headers=mailed(applicant, "chen2@cgmh.org.tw"), json=LISTED)
    assert applied.json()["status"] == "pending"
    assert client.get(f"{API_PREFIX}/_test/forum", headers=bearer(applicant)).status_code == 403
    [entry] = [a for a in client.get(APPLICATIONS, headers=bearer(admin)).json()["applications"]
               if a["accountId"] == str(applicant)]  # fmt: skip
    assert entry["repeatIdentity"] is True
    assert (entry["roster"], entry["hospitalEmail"]) == ("listed", True)


@pytest.mark.parametrize(
    "earlier",
    [
        # Only the certificate digits shared: one in a thousand, not an identity.
        {"realName": "林志明", "hospital": "雲林長庚紀念醫院", "certificateDigits": "042"},
        # The same name elsewhere with other digits: namesakes exist.
        {**LISTED, "hospital": "某醫學中心", "certificateDigits": "777"},
    ],
)
def test_a_partial_overlap_is_not_a_repeat(
    client: TestClient, people: tuple[uuid.UUID, uuid.UUID], other: uuid.UUID, earlier: dict[str, str]
) -> None:
    admin, applicant = people
    first_comes(client, admin, other, earlier, "rejected")
    applied = client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    assert applied.json()["status"] == "provisional"


def test_editing_or_withdrawing_replaces_the_applicants_own_fingerprints(
    client: TestClient, people: tuple[uuid.UUID, uuid.UUID], other: uuid.UUID
) -> None:
    _, applicant = people
    client.put(ME, headers=bearer(other), json=LISTED)  # pending, so not a repeat of itself when edited
    client.put(ME, headers=bearer(other), json={**LISTED, "certificateDigits": "321"})
    assert len(sql("select 1 from app.surgeon_identity_fingerprints where account_id = %s", other)) == 2
    assert client.delete(ME, headers=bearer(other)).status_code == 204
    assert sql("select 1 from app.surgeon_identity_fingerprints where account_id = %s", other) == []
    # Withdrawn, so no longer in the way.
    applied = client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    assert applied.json()["status"] == "provisional"


def test_deleting_a_provisional_account_before_the_check_keeps_its_fingerprints(
    client: TestClient, people: tuple[uuid.UUID, uuid.UUID], other: uuid.UUID
) -> None:
    admin, applicant = people
    client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)  # provisional
    client.put(ME, headers=bearer(other), json=LISTED_VGH)  # pending
    sql("update app.accounts set deleted_at = now() where id = any(%s)", [applicant, other])
    assert sql("select surgeon_since from app.accounts where id = %s", applicant) == [(None,)]
    assert sql("select 1 from app.surgeon_applications where account_id = any(%s)", [applicant, other]) == []
    # Never checked, so deleting the account cannot dodge the spot-check: only the digests stay.
    kept = sql("select retained from app.surgeon_identity_fingerprints where account_id = %s", applicant)
    assert kept == [(True,), (True,)]
    assert sql("select 1 from app.surgeon_identity_fingerprints where account_id = %s", other) == []
    # The same person through another account waits for the maintainer.
    assert client.put(ME, headers=mailed(admin, "chen@cgmh.org.tw"), json=LISTED).json()["status"] == "pending"


def test_removing_an_account_outright_keeps_only_retained_fingerprints(
    client: TestClient, people: tuple[uuid.UUID, uuid.UUID], other: uuid.UUID
) -> None:
    admin, applicant = people
    client.put(ME, headers=bearer(applicant), json=LISTED)  # pending
    first_comes(client, admin, other, LISTED_VGH, "rejected")
    before = {
        f for (f,) in sql("select fingerprint from app.surgeon_identity_fingerprints where account_id = %s", other)
    }
    sql("delete from auth.users where id = any(%s)", [applicant, other])
    orphans = {f for (f,) in sql("select fingerprint from app.surgeon_identity_fingerprints where account_id is null")}
    assert len(before) == 2 and before <= orphans
    # The pending applicant's own fingerprints went with the account, so the same person may apply afresh.
    applied = client.put(ME, headers=mailed(admin, "chen@cgmh.org.tw"), json=LISTED)
    assert applied.json()["status"] == "provisional"


def test_without_the_identity_key_nobody_is_granted_automatically(
    client: TestClient, people: tuple[uuid.UUID, uuid.UUID], caplog: pytest.LogCaptureFixture
) -> None:
    admin, applicant = people
    app = cast("FastAPI", client.app)
    app.state.settings = app.state.settings.model_copy(update={"identity_pepper": None})
    with caplog.at_level(logging.WARNING, logger="guthub_api.surgeons"):
        applied = client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    assert applied.json()["status"] == "pending"
    assert sql("select 1 from app.surgeon_identity_fingerprints where account_id = %s", applicant) == []
    [record] = [r for r in caplog.records if r.name == "guthub_api.surgeons"]
    assert record.levelno == logging.WARNING and "identity key" in record.getMessage()
    for value in LISTED.values():
        assert value not in caplog.text
    [entry] = client.get(APPLICATIONS, headers=bearer(admin)).json()["applications"]
    assert entry["repeatIdentity"] is False


@pytest.mark.parametrize(
    ("headers", "form", "hospital_email", "roster"),
    [
        # A password session never proved the mailbox, however right the address looks.
        (lambda u: mailed(u, "chen@cgmh.org.tw", method="password"), LISTED, False, "listed"),
        (lambda u: mailed(u, "chen@gmail.com"), LISTED, False, "listed"),
        (lambda u: mailed(u, "someone@cgmh.org.tw"), {**LISTED, "realName": "陳大華"}, True, "unlisted"),
    ],
)
def test_short_of_both_the_application_waits_with_hints_for_the_maintainer(
    client: TestClient,
    people: tuple[uuid.UUID, uuid.UUID],
    headers: Any,
    form: dict[str, str],
    hospital_email: bool,
    roster: str,
) -> None:
    admin, applicant = people
    applied = client.put(ME, headers=headers(applicant), json=form)
    assert applied.status_code == 202 and applied.json()["status"] == "pending"
    queue = client.get(APPLICATIONS, headers=bearer(admin)).json()
    schema("SurgeonApplicationList").validate(queue)
    [entry] = [a for a in queue["applications"] if a["accountId"] == str(applicant)]
    assert (entry["hospitalEmail"], entry["roster"]) == (hospital_email, roster)


def test_without_the_map_everyone_waits(client: TestClient, people: tuple[uuid.UUID, uuid.UUID]) -> None:
    admin, applicant = people
    cast("FastAPI", client.app).state.roster = RosterSource(lambda: "<html>改版</html>")
    applied = client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    assert applied.json()["status"] == "pending"
    [entry] = [a for a in client.get(APPLICATIONS, headers=bearer(admin)).json()["applications"]
               if a["accountId"] == str(applicant)]  # fmt: skip
    assert entry["roster"] == "unavailable" and entry["hospitalEmail"] is True


def test_someone_rejected_or_revoked_before_waits_for_the_maintainer(
    client: TestClient, people: tuple[uuid.UUID, uuid.UUID]
) -> None:
    admin, applicant = people
    client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    assert client.delete(f"{MEMBERS}/{applicant}", headers=bearer(admin)).status_code == 204
    again = client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    assert again.json()["status"] == "pending"


def test_automatic_approval_is_off_unless_enabled(client: TestClient, people: tuple[uuid.UUID, uuid.UUID]) -> None:
    _, applicant = people
    app = cast("FastAPI", client.app)
    app.state.settings = app.state.settings.model_copy(update={"surgeon_auto_approve": False})
    applied = client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    assert applied.json()["status"] == "pending"


def test_a_waiting_application_is_mailed_to_contact_without_its_details(
    client: TestClient,
    people: tuple[uuid.UUID, uuid.UUID],
    resend: str,  # noqa: F811
) -> None:
    admin, applicant = people
    app = cast("FastAPI", client.app)
    app.state.settings = app.state.settings.model_copy(
        update={"resend_api_key": SecretStr("key"), "site_origin": "https://staging.example"}
    )
    app.state.resend_base = resend

    assert client.put(ME, headers=bearer(applicant), json=FORM).json()["status"] == "pending"
    # A waiting application sends the waiting-application mail only.
    [(key, mail)] = Resend.sent
    assert key == f"surgeon-application/{applicant}"
    assert mail["to"] == ["contact@guthub.tw"] and mail["subject"] == "GutHub｜有新的會員申請待審"
    assert "R2" in mail["text"] and "https://staging.example/admin/surgeons/" in mail["text"]
    for detail in FORM.values():
        assert detail not in mail["text"] and detail not in mail["html"]

    # An edit mails again under the same key, so Resend sends it once a day per applicant.
    client.put(ME, headers=bearer(applicant), json={**FORM, "hospital": "另一家醫院"})
    assert [k for k, _ in Resend.sent] == [key, key]

    # One granted at once gets the spot-check mail instead, never the waiting-application one.
    approved = client.put(ME, headers=mailed(admin, "chen@cgmh.org.tw"), json=LISTED)
    assert approved.json()["status"] == "provisional"
    assert [k for k, _ in Resend.sent] == [key, key, f"surgeon-provisional/{admin}"]


def test_a_provisional_grant_is_mailed_to_contact_without_its_details(
    client: TestClient,
    people: tuple[uuid.UUID, uuid.UUID],
    resend: str,  # noqa: F811
) -> None:
    _, applicant = people
    app = cast("FastAPI", client.app)
    app.state.settings = app.state.settings.model_copy(
        update={"resend_api_key": SecretStr("key"), "site_origin": "https://staging.example"}
    )
    app.state.resend_base = resend

    applied = client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    assert applied.json()["status"] == "provisional"
    [(key, mail)] = Resend.sent
    assert key == f"surgeon-provisional/{applicant}"
    assert mail["to"] == ["contact@guthub.tw"] and mail["subject"] == "GutHub｜有臨時會員待抽查"
    assert (
        mail["text"] == "R2 已自動核可為臨時會員，正在等你抽查。\n\n到後台抽查：https://staging.example/admin/surgeons/"
    )
    for detail in [*LISTED.values(), "chen@cgmh.org.tw", "cgmh.org.tw", str(applicant)]:
        assert detail not in mail["text"] and detail not in mail["html"]


def test_without_a_mail_key_a_provisional_grant_sends_nothing(
    client: TestClient,
    people: tuple[uuid.UUID, uuid.UUID],
    resend: str,  # noqa: F811
) -> None:
    _, applicant = people
    cast("FastAPI", client.app).state.resend_base = resend
    applied = client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    assert applied.json()["status"] == "provisional"
    assert Resend.sent == []


@pytest.mark.parametrize("failure", [429, 500, "exception"])
def test_a_failed_mail_keeps_the_provisional_membership(
    client: TestClient,
    people: tuple[uuid.UUID, uuid.UUID],
    resend: str,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    failure: int | str,
) -> None:
    admin, applicant = people
    app = cast("FastAPI", client.app)
    app.state.settings = app.state.settings.model_copy(update={"resend_api_key": SecretStr("re_secret_key")})
    app.state.resend_base = resend
    if failure == "exception":

        def boom(*_: Any) -> int:
            raise OSError("unreachable")

        monkeypatch.setattr(surgeons, "_send", boom)
    else:
        Resend.status = cast("int", failure)

    with caplog.at_level(logging.WARNING, logger="guthub_api.surgeons"):
        applied = client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    assert applied.status_code == 202 and applied.json()["status"] == "provisional"
    assert status(client, applicant)["status"] == "provisional"
    assert client.get(f"{API_PREFIX}/_test/forum", headers=bearer(applicant)).status_code == 200
    assert sql("select provisional from app.surgeon_applications where account_id = %s", applicant) == [(True,)]
    assert [m["accountId"] for m in provisional_queue(client, admin)] == [str(applicant)]
    logged = caplog.text + "".join(repr(vars(r)) for r in caplog.records)
    for secret in ["re_secret_key", "R2", "陳小華", "chen@cgmh.org.tw", "contact@guthub.tw"]:
        assert secret not in logged


def test_a_failed_mail_leaves_the_application_waiting(
    client: TestClient,
    people: tuple[uuid.UUID, uuid.UUID],
    resend: str,  # noqa: F811
) -> None:
    admin, applicant = people
    app = cast("FastAPI", client.app)
    app.state.settings = app.state.settings.model_copy(update={"resend_api_key": SecretStr("key")})
    app.state.resend_base = resend
    Resend.status = 500
    assert client.put(ME, headers=bearer(applicant), json=FORM).status_code == 202
    queue = client.get(APPLICATIONS, headers=bearer(admin)).json()["applications"]
    assert [a["accountId"] for a in queue] == [str(applicant)]


# --- the reviewer token (ADR-0022) ------------------------------------------------------------------------------------

REVIEWER = f"{API_PREFIX}/admin/surgeon-reviewer/queue"
REVIEWER_KEYS = {
    "accountId", "appliedAt", "kind", "onRoster", "sameHospital", "hospitalMail", "newIdentity", "reason"
}  # fmt: skip


@pytest.fixture
def reviewer(client: TestClient) -> dict[str, str]:
    token = uuid.uuid4().hex
    app = cast("FastAPI", client.app)
    app.state.settings = app.state.settings.model_copy(update={"reviewer_token": SecretStr(token)})
    return {"Authorization": f"Bearer {token}"}


def kept(applicant: uuid.UUID, other: uuid.UUID) -> list[tuple[Any, ...]]:
    """What a write would change: both applications, both memberships and the audit trail."""
    return [
        *sql("select account_id, provisional from app.surgeon_applications where account_id = any(%s)"
             " order by account_id", [applicant, other]),
        *sql("select id, surgeon_since from app.accounts where id = any(%s) order by id", [applicant, other]),
        *sql("select count(*) from app.surgeon_verification_events where account_id = any(%s)", [applicant, other]),
    ]  # fmt: skip


def test_the_reviewer_reads_the_queue_without_any_detail(
    client: TestClient, people: tuple[uuid.UUID, uuid.UUID], other: uuid.UUID, reviewer: dict[str, str]
) -> None:
    _, applicant = people
    client.put(ME, headers=bearer(applicant), json=FORM)  # pending: not on the map, no hospital mailbox
    assert client.put(ME, headers=mailed(other, "chen@cgmh.org.tw"), json=LISTED).json()["status"] == "provisional"
    before = kept(applicant, other)

    response = client.get(REVIEWER, headers=reviewer)
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "private, no-store"
    schema("SurgeonReviewerQueue").validate(response.json())
    rows = {r["accountId"]: r for r in response.json()["rows"]}
    assert all(set(r) == REVIEWER_KEYS for r in rows.values())
    assert rows[str(applicant)] | {"appliedAt": None} == {
        "accountId": str(applicant),
        "appliedAt": None,
        "kind": "pending",
        "onRoster": False,
        "sameHospital": False,
        "hospitalMail": False,
        "newIdentity": True,
        "reason": "no_hospital_mail",
    }
    assert rows[str(other)] | {"appliedAt": None} == {
        "accountId": str(other),
        "appliedAt": None,
        "kind": "provisional",
        "onRoster": True,
        "sameHospital": True,
        "hospitalMail": True,
        "newIdentity": True,
        "reason": "approved",
    }
    # Names, hospitals, display names, mail addresses and the token itself are recognisable, so any leak shows. (The
    # certificate digits are three digits that an id or a time may contain by chance; the exact keys above cover them.)
    for value in ("王小明", "某醫學中心", "陳小華", "雲林長庚紀念醫院", "R2", "R3", "chen@cgmh.org.tw",
                  reviewer["Authorization"].split()[1]):  # fmt: skip
        assert value not in response.text
    assert kept(applicant, other) == before


def test_the_reviewer_token_decides_nothing_against_the_database(
    client: TestClient, people: tuple[uuid.UUID, uuid.UUID], other: uuid.UUID, reviewer: dict[str, str]
) -> None:
    _, applicant = people
    client.put(ME, headers=bearer(applicant), json=FORM)
    client.put(ME, headers=mailed(other, "chen@cgmh.org.tw"), json=LISTED)
    before = kept(applicant, other)
    for method, path, body in (
        ("POST", f"{APPLICATIONS}/{applicant}", {"decision": "approve"}),
        ("POST", f"{APPLICATIONS}/{applicant}", {"decision": "reject"}),
        ("POST", f"{PROVISIONAL}/{other}", {"decision": "confirm"}),
        ("POST", f"{PROVISIONAL}/{other}", {"decision": "revoke"}),
        ("DELETE", f"{MEMBERS}/{other}", None),
        ("GET", APPLICATIONS, None),
        ("GET", PROVISIONAL, None),
        ("GET", MEMBERS, None),
    ):
        assert client.request(method, path, headers=reviewer, json=body).status_code == 401, (method, path)
    assert kept(applicant, other) == before


def test_the_reviewer_sees_a_revoked_member_who_applies_again_fail_the_identity_rule(
    client: TestClient, people: tuple[uuid.UUID, uuid.UUID], reviewer: dict[str, str]
) -> None:
    admin, applicant = people
    client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    assert client.delete(f"{MEMBERS}/{applicant}", headers=bearer(admin)).status_code == 204
    assert client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED).json()["status"] == "pending"
    [row] = [r for r in client.get(REVIEWER, headers=reviewer).json()["rows"] if r["accountId"] == str(applicant)]
    assert row | {"appliedAt": None} == {
        "accountId": str(applicant),
        "appliedAt": None,
        "kind": "pending",
        "onRoster": True,
        "sameHospital": True,
        "hospitalMail": True,
        "newIdentity": False,
        "reason": "repeat_identity",
    }


def test_a_wrong_reviewer_token_is_refused_as_a_bearer_challenge(client: TestClient, reviewer: dict[str, str]) -> None:
    response = client.get(REVIEWER, headers={"Authorization": f"{reviewer['Authorization']}x"})
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_without_a_reviewer_token_the_route_does_not_exist(
    client: TestClient, people: tuple[uuid.UUID, uuid.UUID]
) -> None:
    admin, _ = people
    assert client.get(REVIEWER, headers=bearer(admin)).status_code == 404
    assert client.get(REVIEWER, headers={"Authorization": "Bearer anything"}).status_code == 404
