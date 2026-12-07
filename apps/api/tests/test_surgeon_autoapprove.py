"""The four automatic-approval rules as a pure function, and the settings behind the cap and the versioned pepper.
No database: the daily cap itself is exercised against the real database in test_surgeon_autoapprove_db.py."""

from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from guthub_api.settings import Settings
from guthub_api.surgeon_autoapprove import Outcome, Reason, admit, evaluate, evaluate_rules
from guthub_api.surgeon_roster import Roster, check, hospital_of, mail_at

# Normalised names, as parse_roster leaves them; fictional people.
ROSTER: Roster = [
    ("陳小華", ("嘉義長庚紀念醫院", "雲林長庚紀念醫院")),
    ("王大明", ("台北榮民總醫院",)),
    # A posting at a branch: hospital_of() maps no branch to a HOSPITALS entry.
    ("林志明", ("長庚紀念醫院嘉義分院",)),
    # A posting at a hospital missing from HOSPITALS.
    ("張美玲", ("某醫學中心",)),
]
NAME, HOSPITAL, MAIL = "陳小華", "雲林長庚紀念醫院", "chen@cgmh.org.tw"


def run(
    roster: Roster | None = ROSTER,
    name: str = NAME,
    hospital: str = HOSPITAL,
    mail: str | None = MAIL,
    *,
    repeat: bool = False,
    decided_against: bool = False,
) -> Outcome:
    return evaluate(roster, name, hospital, mail, repeat=repeat, decided_against=decided_against)


def rules(outcome: Outcome) -> tuple[bool, bool, bool, bool]:
    return outcome.on_roster, outcome.same_hospital, outcome.hospital_mail, outcome.new_identity


def test_all_four_rules_hold_and_the_application_is_approved() -> None:
    outcome = run()
    assert outcome.approve and outcome.reason is Reason.APPROVED
    assert rules(outcome) == (True, True, True, True)
    # Written differently, still the same name and hospital entry; a subdomain of the hospital's domain counts.
    assert run(name=" 陳　小華 ", hospital="林口長庚").approve
    assert run(name="王大明", hospital="臺北榮民總醫院", mail="wang@MAIL.vghtpe.gov.tw").approve


def test_a_alone_the_name_is_not_on_the_map() -> None:
    outcome = run(name="陳大華")
    assert not outcome.approve and outcome.reason is Reason.NOT_ON_ROSTER
    # (b) is judged on the listed name's own postings, so it cannot hold without (a); (c) and (d) still do.
    assert rules(outcome) == (False, False, True, True)


def test_b_alone_listed_at_another_hospital() -> None:
    outcome = run(hospital="臺北榮民總醫院", mail="chen@vghtpe.gov.tw")
    assert not outcome.approve and outcome.reason is Reason.HOSPITAL_MISMATCH
    assert rules(outcome) == (True, False, True, True)


def test_b_alone_a_branch_posting_never_counts() -> None:
    # The map has 林志明 at a branch; the applicant names the main hospital and signs in from its mailbox.
    outcome = run(name="林志明", hospital="長庚紀念醫院")
    assert not outcome.approve and outcome.reason is Reason.HOSPITAL_MISMATCH
    assert rules(outcome) == (True, False, True, True)


@pytest.mark.parametrize(
    "mail",
    [
        None,  # a password session: auth.py leaves User.mailed_email unset
        "chen@gmail.com",
        "chen@vghtpe.gov.tw",  # another hospital's mailbox
        "chen@cgmh.org.tw.example.com",
    ],
)
def test_c_alone_no_mailed_sign_in_at_that_hospitals_domain(mail: str | None) -> None:
    outcome = run(mail=mail)
    assert not outcome.approve and outcome.reason is Reason.NO_HOSPITAL_MAIL
    assert rules(outcome) == (True, True, False, True)


@pytest.mark.parametrize(("repeat", "decided_against"), [(True, False), (False, True)])
def test_d_alone_a_repeat_or_a_rejected_or_revoked_identity(repeat: bool, decided_against: bool) -> None:
    outcome = run(repeat=repeat, decided_against=decided_against)
    assert not outcome.approve and outcome.reason is Reason.REPEAT_IDENTITY
    assert rules(outcome) == (True, True, True, False)


def test_without_the_map_nobody_is_approved() -> None:
    outcome = run(roster=None)
    assert not outcome.approve and outcome.reason is Reason.ROSTER_UNAVAILABLE
    # Without a hospital mailbox the map is never read: that, not the map, is the reason.
    assert run(roster=None, mail=None).reason is Reason.NO_HOSPITAL_MAIL


@pytest.mark.parametrize(
    ("name", "hospital", "mail"),
    [
        # A posting at a branch of the hospital applied for: the loose match says listed.
        ("林志明", "長庚紀念醫院", "lin@cgmh.org.tw"),
        # The same off-list hospital on both sides: listed, but no HOSPITALS entry and so no mailbox to prove it.
        ("張美玲", "某醫學中心", "chang@cgmh.org.tw"),
    ],
)
def test_listed_is_never_enough(name: str, hospital: str, mail: str) -> None:
    verdict = check(ROSTER, name, hospital, mail)
    assert verdict.listed is True and verdict.approve is False
    assert not run(name=name, hospital=hospital, mail=mail).approve


CASES = [
    (name, hospital, mail)
    for name in ("陳小華", "王大明", "林志明", "張美玲", "陳大華")
    for hospital in ("雲林長庚紀念醫院", "長庚紀念醫院", "臺北榮民總醫院", "長庚紀念醫院嘉義分院", "某醫學中心")
    for mail in ("x@cgmh.org.tw", "x@vghtpe.gov.tw", "x@gmail.com", None)
]


@pytest.mark.parametrize(("name", "hospital", "mail"), CASES)
@pytest.mark.parametrize("roster", [ROSTER, None])
def test_the_grant_is_the_strict_match_and_a_new_identity(
    roster: Roster | None, name: str, hospital: str, mail: str | None
) -> None:
    for repeat in (False, True):
        outcome = run(roster, name, hospital, mail, repeat=repeat)
        assert outcome.approve == (check(roster, name, hospital, mail).approve and not repeat)


@pytest.mark.parametrize(("name", "hospital", "mail"), CASES)
def test_the_rules_with_the_mail_already_decided_match_the_mailed_address(
    name: str, hospital: str, mail: str | None
) -> None:
    # The reviewer's view has only the stored boolean (surgeon_applications.hospital_email), never the address.
    for repeat, decided_against in ((False, False), (True, False), (False, True)):
        known = mail_at(mail, hospital_of(hospital))
        flags = {"repeat": repeat, "decided_against": decided_against}
        assert evaluate_rules(ROSTER, name, hospital, hospital_mail=known, **flags) == run(
            ROSTER, name, hospital, mail, **flags
        )


def test_the_detail_holds_the_four_rules_and_the_reason_only() -> None:
    assert run().detail() == {
        "on_roster": True,
        "same_hospital": True,
        "hospital_mail": True,
        "new_identity": True,
        "reason": "approved",
    }
    detail = run(name="陳大華", mail="chen@gmail.com").detail()
    assert {k: v for k, v in detail.items() if isinstance(v, str)} == {"reason": "no_hospital_mail"}
    for value in (NAME, HOSPITAL, MAIL, "cgmh"):
        assert value not in str(detail)


def test_a_blocked_outcome_is_refused_without_touching_the_database() -> None:
    # admit() reaches the database only to count a passing outcome; a blocked one never gets that far.
    for blocked in (Reason.DISABLED, Reason.IDENTITY_KEY_MISSING):
        outcome = admit(None, run(), blocked, daily_cap=5)  # pyright: ignore[reportArgumentType]
        assert not outcome.approve and outcome.reason is blocked
        assert rules(outcome) == (True, True, True, True)


def test_the_reasons_are_the_migrations_list() -> None:
    sql = (Path(__file__).parents[3] / "supabase/migrations/20261208020000_surgeon_autoapprove_cap.sql").read_text()
    for reason in Reason:
        assert f"'{reason.value}'" in sql


# --- settings ---------------------------------------------------------------------------------------------------------


def test_the_daily_cap_defaults_to_five_and_reads_its_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GUTHUB_SURGEON_AUTO_APPROVE_DAILY_CAP", raising=False)
    assert Settings().surgeon_auto_approve_daily_cap == 5
    monkeypatch.setenv("GUTHUB_SURGEON_AUTO_APPROVE_DAILY_CAP", "0")
    assert Settings().surgeon_auto_approve_daily_cap == 0
    monkeypatch.setenv("GUTHUB_SURGEON_AUTO_APPROVE_DAILY_CAP", "-1")
    with pytest.raises(ValidationError):
        Settings()


def test_identity_peppers_by_version(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("GUTHUB_IDENTITY_PEPPER", "GUTHUB_IDENTITY_PEPPER_V2"):
        monkeypatch.delenv(name, raising=False)
    assert Settings().identity_peppers == {}
    # The existing secret keeps working unchanged, as version 1.
    monkeypatch.setenv("GUTHUB_IDENTITY_PEPPER", "pepper-v1-test")
    assert Settings().identity_peppers == {1: "pepper-v1-test"}
    monkeypatch.setenv("GUTHUB_IDENTITY_PEPPER_V2", "pepper-v2-test")
    assert Settings().identity_peppers == {1: "pepper-v1-test", 2: "pepper-v2-test"}
    assert Settings(identity_pepper=None, identity_pepper_v2=SecretStr("pepper-v2-test")).identity_peppers == {
        2: "pepper-v2-test"
    }
    assert "pepper-v" not in repr(Settings())
