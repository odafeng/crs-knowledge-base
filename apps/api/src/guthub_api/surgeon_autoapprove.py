"""Automatic provisional approval of colorectal surgeons: the rules and the daily cap (ADR-0047, H10 #168).

Automatic approval only ever grants a provisional membership (surgeons.py) and never rejects anyone: whatever fails
leaves the application waiting for the maintainer, exactly as if automatic approval were off.

evaluate() decides the four rules as a pure function (no database, network or clock):
(a) on_roster: the society's doctor map lists exactly this name (surgeon_roster.normalize);
(b) same_hospital: one of that doctor's postings maps to the same HOSPITALS entry as the hospital applied for; a branch
    (分院) or a hospital missing from HOSPITALS never does;
(c) hospital_mail: this session was opened from a link or code mailed to an address at that hospital's domain. auth.py
    sets User.mailed_email only for amr otp or magiclink, so a password session never counts;
(d) new_identity: no other application, member, or rejected or revoked applicant shares an identity fingerprint
    (surgeon_identity.py), and this account was never rejected or revoked.
The grant needs (b) and (c) together, which is exactly surgeon_roster.check(...).approve, the strict match, plus (d);
the looser `listed` shown on the admin page never grants anyone. The four booleans explain a refusal. evaluate_rules()
is the same decision when (c) is already known: the reviewer's view (surgeon_reviewer.py) re-reads it from the
application row, since the address itself is never stored.

Then the daily cap: at most settings.surgeon_auto_approve_daily_cap grants per Asia/Taipei calendar day, counted from
the 'auto_provisional' audit rows only (the maintainer's approvals never count), under DAILY_CAP_LOCK, so every Cloud
Run instance shares one count and concurrent requests cannot exceed it. A cap of 0 turns automatic approval off.

The audit row of a grant stores only the four booleans and the reason. A refusal adds no row; it is logged by its
reason alone. Neither ever holds a name, hospital, address, certificate digits or fingerprint.
"""

import logging
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from guthub_api.db import Conn
from guthub_api.surgeon_roster import Roster, hospital_of, mail_at, normalize

logger = logging.getLogger("guthub_api.surgeons")

# Serialises the daily count from the count to the grant's audit row, like surgeons.IDENTITY_LOCK does the repeat
# check; always taken after it, so the two can never deadlock.
DAILY_CAP_LOCK = 0x47555448_43415053


class Reason(StrEnum):
    """Why an application was or was not granted at once: a fixed set, so nothing personal can slip into a log."""

    APPROVED = "approved"
    DISABLED = "disabled"  # GUTHUB_SURGEON_AUTO_APPROVE is off, or the daily cap is 0
    IDENTITY_KEY_MISSING = "identity_key_missing"  # no pepper, or stored fingerprints under a pepper no longer set
    NO_HOSPITAL_MAIL = "no_hospital_mail"  # (c)
    ROSTER_UNAVAILABLE = "roster_unavailable"  # the map could not be read
    NOT_ON_ROSTER = "not_on_roster"  # (a)
    HOSPITAL_MISMATCH = "hospital_mismatch"  # (b)
    REPEAT_IDENTITY = "repeat_identity"  # (d)
    DAILY_CAP_REACHED = "daily_cap_reached"


@dataclass(frozen=True)
class Outcome:
    on_roster: bool
    same_hospital: bool
    hospital_mail: bool
    new_identity: bool
    reason: Reason

    @property
    def approve(self) -> bool:
        return self.reason is Reason.APPROVED

    def detail(self) -> dict[str, bool | str]:
        """The audit row's detail: the four rules and the reason, nothing else."""
        return {
            "on_roster": self.on_roster,
            "same_hospital": self.same_hospital,
            "hospital_mail": self.hospital_mail,
            "new_identity": self.new_identity,
            "reason": self.reason.value,
        }


def evaluate(
    roster: Roster | None,
    real_name: str,
    hospital: str,
    mailed_email: str | None,
    *,
    repeat: bool,
    decided_against: bool,
) -> Outcome:
    """The four rules for one application. `mailed_email` is User.mailed_email: None unless the session was opened
    from a mailed link or code. `roster` is None when the map was not read."""
    hospital_mail = mail_at(mailed_email, hospital_of(hospital))
    return evaluate_rules(
        roster, real_name, hospital, hospital_mail=hospital_mail, repeat=repeat, decided_against=decided_against
    )


def evaluate_rules(
    roster: Roster | None,
    real_name: str,
    hospital: str,
    *,
    hospital_mail: bool,
    repeat: bool,
    decided_against: bool,
) -> Outcome:
    """The four rules with (c) already decided: `hospital_mail` is mail_at() of the mailed address at this hospital,
    as surgeon_applications.hospital_email records it."""
    entry, name = hospital_of(hospital), normalize(real_name)
    postings = [post for doctor, posts in roster or () if doctor == name for post in posts]
    on_roster = roster is not None and any(doctor == name for doctor, _ in roster)
    # The strict match of surgeon_roster.check(): a posting at the very HOSPITALS entry applied for.
    same_hospital = entry is not None and any(hospital_of(post) is entry for post in postings)
    new_identity = not repeat and not decided_against
    if same_hospital and hospital_mail and new_identity:
        reason = Reason.APPROVED
    else:
        failed = (
            (hospital_mail, Reason.NO_HOSPITAL_MAIL),
            (roster is not None, Reason.ROSTER_UNAVAILABLE),
            (on_roster, Reason.NOT_ON_ROSTER),
            (same_hospital, Reason.HOSPITAL_MISMATCH),
            (new_identity, Reason.REPEAT_IDENTITY),
        )
        reason = next(r for ok, r in failed if not ok)
    return Outcome(on_roster, same_hospital, hospital_mail, new_identity, reason)


def grants_on_taipei_day(db: Conn, at: datetime | None = None) -> int:
    """Automatic grants on the Asia/Taipei calendar day of `at` (default: now). Only 'auto_provisional' rows count."""
    row = db.execute(
        "select count(*) as grants from app.surgeon_verification_events where action = 'auto_provisional'"
        " and (decided_at at time zone 'Asia/Taipei')::date"
        " = (coalesce(%s::timestamptz, now()) at time zone 'Asia/Taipei')::date",
        (at,),
    ).fetchone()
    assert row is not None
    return row["grants"]


def admit(db: Conn, outcome: Outcome, blocked: Reason | None, daily_cap: int) -> Outcome:
    """The final word inside the application's transaction. A passing outcome takes DAILY_CAP_LOCK, held until the
    transaction ends, so the caller must write the grant's audit row in the same transaction. Logs any refusal by
    its reason alone."""
    if blocked is not None:
        outcome = replace(outcome, reason=blocked)
    elif outcome.approve:
        db.execute("select pg_advisory_xact_lock(%s)", (DAILY_CAP_LOCK,))
        if grants_on_taipei_day(db) >= daily_cap:
            outcome = replace(outcome, reason=Reason.DAILY_CAP_REACHED)
    if not outcome.approve:
        logger.info("automatic approval declined", extra={"reason": outcome.reason.value})
    return outcome


def repeat_identity(db: Conn, prints: dict[int, list[bytes]], account_id: UUID) -> bool:
    """Another account's fingerprint matches one of these, compared only within the same pepper version."""
    pairs = [(version, f) for version, digests in prints.items() for f in digests]
    return (
        db.execute(
            "select 1 from app.surgeon_identity_fingerprints"
            " where (pepper_version, fingerprint) in (select * from unnest(%s::smallint[], %s::bytea[]))"
            " and account_id is distinct from %s limit 1",
            ([v for v, _ in pairs], [f for _, f in pairs], account_id),
        ).fetchone()
        is not None
    )


def unreadable_fingerprints(db: Conn, versions: list[int]) -> bool:
    """Stored fingerprints made under a pepper version that is no longer configured: repeats among them cannot be
    recognised, so nobody may be granted automatically until that pepper is back."""
    return (
        db.execute(
            "select 1 from app.surgeon_identity_fingerprints where pepper_version <> all(%s::smallint[]) limit 1",
            (versions,),
        ).fetchone()
        is not None
    )
