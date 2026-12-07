"""Automatic provisional approval against the real database (ADR-0047): the daily cap per Asia/Taipei day, what the
audit row keeps, turning the flag off, the loose roster match, and versioned identity peppers.

Runs as guthub_api like test_surgeons.py, whose fixtures it shares; skips without GUTHUB_TEST_DATABASE_URL unless
GUTHUB_REQUIRE_DB=1.
"""

import logging
import os
import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb
from pydantic import SecretStr

from guthub_api.main import API_PREFIX
from guthub_api.surgeon_autoapprove import grants_on_taipei_day
from guthub_api.surgeon_identity import fingerprints
from guthub_api.surgeon_roster import RosterSource
from test_accounts import DB_URL, bearer, users  # noqa: F401
from test_surgeons import (
    APPLICATIONS,
    LISTED,
    LISTED_VGH,
    ME,
    client,  # noqa: F401
    forget_fingerprints,  # noqa: F401
    mailed,
    other,  # noqa: F401
    people,  # noqa: F401
    provisional_queue,
    sql,
    status,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

FORUM = f"{API_PREFIX}/_test/forum"
GRANT_DETAIL = {
    "on_roster": True,
    "same_hospital": True,
    "hospital_mail": True,
    "new_identity": True,
    "reason": "approved",
}


def configure(client: TestClient, **update: Any) -> None:  # noqa: F811
    app = cast("FastAPI", client.app)
    app.state.settings = app.state.settings.model_copy(update=update)


def seed_grants(count: int, at: str = "now()", action: str = "auto_provisional") -> None:
    """Earlier audit rows of the day, from accounts long gone. `at` is a fixed SQL expression, never input."""
    sql(
        "insert into app.surgeon_verification_events (action, decided_at)"
        f" select %s::text, ({at})::timestamptz from generate_series(1, %s)",
        action,
        count,
    )


@pytest.fixture
def fresh_day() -> None:
    """Start the day's count from zero: other tests in the run grant provisional memberships too."""
    sql("delete from app.surgeon_verification_events where action = 'auto_provisional'")


def declined(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.__dict__["reason"] for r in caplog.records if r.name == "guthub_api.surgeons" and "reason" in r.__dict__]


# --- the daily cap ----------------------------------------------------------------------------------------------------


@pytest.mark.usefixtures("fresh_day")
def test_the_fifth_grant_of_the_day_is_made_and_the_sixth_waits(
    client: TestClient,  # noqa: F811
    people: tuple[uuid.UUID, uuid.UUID],  # noqa: F811
    other: uuid.UUID,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    admin, applicant = people
    configure(client, surgeon_auto_approve_daily_cap=5)
    seed_grants(4)

    fifth = client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    assert fifth.status_code == 202 and fifth.json()["status"] == "provisional"
    # The audit row keeps which rules held and why, nothing about the person.
    assert sql(
        "select action, decided_by, detail from app.surgeon_verification_events where account_id = %s", applicant
    ) == [("auto_provisional", None, GRANT_DETAIL)]

    with caplog.at_level(logging.INFO, logger="guthub_api.surgeons"):
        sixth = client.put(ME, headers=mailed(other, "wang@vghtpe.gov.tw"), json=LISTED_VGH)
    assert sixth.status_code == 202 and sixth.json()["status"] == "pending"
    assert client.get(FORUM, headers=bearer(other)).status_code == 403
    # Waiting for the maintainer, exactly like any application short of the rules; never rejected.
    [entry] = [a for a in client.get(APPLICATIONS, headers=bearer(admin)).json()["applications"]
               if a["accountId"] == str(other)]  # fmt: skip
    assert (entry["roster"], entry["hospitalEmail"], entry["repeatIdentity"]) == ("listed", True, False)
    assert sql("select 1 from app.surgeon_verification_events where account_id = %s", other) == []
    assert declined(caplog) == ["daily_cap_reached"]
    for value in (*LISTED_VGH.values(), "wang@vghtpe.gov.tw", str(other)):
        assert value not in caplog.text
    assert sql("select count(*) from app.surgeon_verification_events where action = 'auto_provisional'") == [(5,)]


@pytest.mark.usefixtures("fresh_day")
def test_the_maintainers_approvals_never_count(
    client: TestClient,  # noqa: F811
    people: tuple[uuid.UUID, uuid.UUID],  # noqa: F811
) -> None:
    _, applicant = people
    configure(client, surgeon_auto_approve_daily_cap=5)
    seed_grants(4)
    for action in ("approve", "confirm", "reject", "revoke", "auto_approve"):
        seed_grants(3, action=action)
    applied = client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    assert applied.json()["status"] == "provisional"


@pytest.mark.usefixtures("fresh_day")
def test_the_count_resets_on_the_next_taipei_day(
    client: TestClient,  # noqa: F811
    people: tuple[uuid.UUID, uuid.UUID],  # noqa: F811
) -> None:
    _, applicant = people
    configure(client, surgeon_auto_approve_daily_cap=5)
    # Five grants up to the last second of yesterday, Taipei time.
    seed_grants(5, "date_trunc('day', now() at time zone 'Asia/Taipei') at time zone 'Asia/Taipei' - interval '1 s'")
    applied = client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    assert applied.json()["status"] == "provisional"


def test_a_taipei_day_runs_from_16_00_utc_to_16_00_utc() -> None:
    assert DB_URL
    # A day far from the run's own, so the run's grants never mix in.
    seed_grants(5, "'2031-03-01T15:59:59Z'")
    seed_grants(1, "'2031-03-01T16:00:00Z'")
    try:
        with psycopg.Connection[DictRow].connect(DB_URL, row_factory=dict_row, autocommit=True) as conn:
            assert grants_on_taipei_day(conn, datetime(2031, 2, 28, 16, 0, tzinfo=UTC)) == 5  # 03-01 00:00 Taipei
            assert grants_on_taipei_day(conn, datetime(2031, 3, 1, 15, 59, 59, tzinfo=UTC)) == 5  # 03-01 23:59:59
            assert grants_on_taipei_day(conn, datetime(2031, 3, 1, 16, 0, tzinfo=UTC)) == 1  # 03-02 00:00 Taipei
            assert grants_on_taipei_day(conn, datetime(2031, 3, 2, 15, 59, 59, tzinfo=UTC)) == 1
            assert grants_on_taipei_day(conn, datetime(2031, 3, 2, 16, 0, tzinfo=UTC)) == 0
    finally:
        sql("delete from app.surgeon_verification_events where decided_at >= '2031-01-01'")


@pytest.mark.parametrize(
    ("action", "detail"),
    [
        ("auto_provisional", {**GRANT_DETAIL, "hospital": "雲林長庚紀念醫院"}),  # no other key
        ("auto_provisional", {**GRANT_DETAIL, "reason": "陳小華"}),  # reasons from the fixed list only
        ("auto_provisional", {**GRANT_DETAIL, "on_roster": "陳小華"}),  # the rules are booleans
        # Every key is required: a missing key or a JSON null is NULL to the check, which a CHECK would let through.
        ("auto_provisional", {k: v for k, v in GRANT_DETAIL.items() if k != "new_identity"}),
        ("auto_provisional", {k: v for k, v in GRANT_DETAIL.items() if k != "reason"}),
        ("auto_provisional", {**GRANT_DETAIL, "reason": None}),
        ("auto_provisional", {**GRANT_DETAIL, "same_hospital": None}),
        ("auto_provisional", {}),
        ("approve", GRANT_DETAIL),  # the maintainer's decisions carry none
    ],
)
def test_the_audit_detail_can_hold_nothing_personal(action: str, detail: dict[str, Any]) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        sql("insert into app.surgeon_verification_events (action, detail) values (%s, %s)", action, Jsonb(detail))


def test_a_cap_of_zero_turns_automatic_approval_off(
    client: TestClient,  # noqa: F811
    people: tuple[uuid.UUID, uuid.UUID],  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, applicant = people
    configure(client, surgeon_auto_approve_daily_cap=0)
    with caplog.at_level(logging.INFO, logger="guthub_api.surgeons"):
        applied = client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    assert applied.json()["status"] == "pending"
    assert sql("select 1 from app.surgeon_verification_events where account_id = %s", applicant) == []
    assert declined(caplog) == ["disabled"]


# --- the flag and the loose match -------------------------------------------------------------------------------------


def test_turning_the_flag_off_leaves_provisional_members_alone(
    client: TestClient,  # noqa: F811
    people: tuple[uuid.UUID, uuid.UUID],  # noqa: F811
    other: uuid.UUID,  # noqa: F811
) -> None:
    admin, applicant = people
    assert client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED).json()["status"] == "provisional"
    since = status(client, applicant)["since"]

    configure(client, surgeon_auto_approve=False)
    # Still a member, still in the spot-check queue, details kept for it.
    assert status(client, applicant) == {"status": "provisional", "since": since}
    assert client.get(FORUM, headers=bearer(applicant)).status_code == 200
    assert [m["accountId"] for m in provisional_queue(client, admin)] == [str(applicant)]
    assert sql("select provisional from app.surgeon_applications where account_id = %s", applicant) == [(True,)]
    # Only new applications wait for the maintainer.
    assert client.put(ME, headers=mailed(other, "wang@vghtpe.gov.tw"), json=LISTED_VGH).json()["status"] == "pending"
    # The maintainer's spot-check works as before.
    confirmed = client.post(f"{API_PREFIX}/admin/surgeon-provisional/{applicant}", headers=bearer(admin),
                            json={"decision": "confirm"})  # fmt: skip
    assert confirmed.json() == {"status": "verified"}


def test_listed_on_the_map_without_the_strict_match_waits(
    client: TestClient,  # noqa: F811
    people: tuple[uuid.UUID, uuid.UUID],  # noqa: F811
) -> None:
    admin, applicant = people
    # The map lists the name at a branch of the hospital applied for: the maintainer's page says "listed", and the
    # applicant signs in from the hospital's own mailbox, but a branch never maps to the HOSPITALS entry.
    page = (
        '<div class="td-box"><div class="td" data-mtit="姓名/性別"><img src="x.jpg" alt="林志明"> 林志明 男 </div>'
        "<ul><li>長庚紀念醫院嘉義分院|主治醫師</li></ul></div>"
    )
    cast("FastAPI", client.app).state.roster = RosterSource(lambda: page)
    form = {"realName": "林志明", "hospital": "長庚紀念醫院", "certificateDigits": "314"}
    applied = client.put(ME, headers=mailed(applicant, "lin@cgmh.org.tw"), json=form)
    assert applied.json()["status"] == "pending"
    [entry] = [a for a in client.get(APPLICATIONS, headers=bearer(admin)).json()["applications"]
               if a["accountId"] == str(applicant)]  # fmt: skip
    assert (entry["roster"], entry["hospitalEmail"]) == ("listed", True)


# --- versioned identity peppers ---------------------------------------------------------------------------------------


def pepper(client: TestClient) -> str:  # noqa: F811
    return cast("FastAPI", client.app).state.settings.identity_pepper.get_secret_value()


def test_after_a_rotation_identities_from_before_are_still_recognised(
    client: TestClient,  # noqa: F811
    people: tuple[uuid.UUID, uuid.UUID],  # noqa: F811
    other: uuid.UUID,  # noqa: F811
) -> None:
    admin, applicant = people
    assert client.put(ME, headers=mailed(other, "chen@cgmh.org.tw"), json=LISTED).json()["status"] == "provisional"
    configure(client, identity_pepper_v2=SecretStr(uuid.uuid4().hex))
    applied = client.put(ME, headers=mailed(applicant, "chen2@cgmh.org.tw"), json=LISTED)
    assert applied.json()["status"] == "pending"
    [entry] = [a for a in client.get(APPLICATIONS, headers=bearer(admin)).json()["applications"]
               if a["accountId"] == str(applicant)]  # fmt: skip
    assert entry["repeatIdentity"] is True
    # New fingerprints go under the newest version; the earlier ones stay as they were.
    versions = "select pepper_version from app.surgeon_identity_fingerprints where account_id = %s"
    assert sql(versions, applicant) == [(2,), (2,)]
    assert sql(versions, other) == [(1,), (1,)]


@pytest.mark.parametrize(
    ("filed_under", "expected"),
    [
        (1, "pending"),  # under its own version, the digest is the same person
        (2, "provisional"),  # filed under another version, it means nothing there
    ],
)
def test_fingerprints_are_compared_only_within_their_version(
    client: TestClient,  # noqa: F811
    people: tuple[uuid.UUID, uuid.UUID],  # noqa: F811
    filed_under: int,
    expected: str,
) -> None:
    _, applicant = people
    configure(client, identity_pepper_v2=SecretStr(uuid.uuid4().hex))
    [v1, _] = fingerprints(pepper(client), LISTED["realName"], LISTED["hospital"], LISTED["certificateDigits"])
    sql(
        "insert into app.surgeon_identity_fingerprints (fingerprint, pepper_version, retained) values (%s, %s, true)",
        v1,
        filed_under,
    )
    assert client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED).json()["status"] == expected


def test_fingerprints_under_an_unset_pepper_stop_automatic_grants(
    client: TestClient,  # noqa: F811
    people: tuple[uuid.UUID, uuid.UUID],  # noqa: F811
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, applicant = people
    sql(
        "insert into app.surgeon_identity_fingerprints (fingerprint, pepper_version, retained) values (%s, 1, true)",
        os.urandom(32),
    )
    # Version 1 dropped instead of kept beside version 2: its rows can no longer be compared.
    configure(client, identity_pepper=None, identity_pepper_v2=SecretStr(uuid.uuid4().hex))
    with caplog.at_level(logging.INFO, logger="guthub_api.surgeons"):
        applied = client.put(ME, headers=mailed(applicant, "chen@cgmh.org.tw"), json=LISTED)
    assert applied.json()["status"] == "pending"
    assert declined(caplog) == ["identity_key_missing"]
    assert any(r.levelno == logging.WARNING and "identity key" in r.getMessage() for r in caplog.records)
    for value in LISTED.values():
        assert value not in caplog.text
