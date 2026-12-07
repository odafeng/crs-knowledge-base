"""Colorectal surgeon membership (H5 #127, ADR-0022): the third tier, which alone may enter the forum.

A signed-in reader applies with their real name, hospital and the last three digits of their certificate number
(no department: only colorectal surgeons apply). The maintainer checks these against the public registers (the
society's specialist list, or the health ministry's practitioner lookup for trainees) and approves or rejects. Deciding
deletes the application: what remains is app.accounts.surgeon_since and an audit row naming who decided, never the
details. Membership is read from the database on every request; token claims cannot grant it.

Provisional membership (臨時會員): an application that passes the automatic check (surgeon_roster.py, H10 #168) is
granted at once, but only provisionally. surgeon_since is set, so the forum and members-only search open exactly as for
a full member; nothing else differs. The application row stays, marked provisional, so the maintainer can spot-check
the details against the public registers; confirming makes the membership full, revoking ends it, and either deletes
the details in the same transaction with an audit row. Nothing confirms a provisional member by itself, however long
it waits: the spot-check queue flags those older than SPOT_CHECK_HOURS instead. While provisional, the applicant can
neither edit nor withdraw the application. Deleting the account deletes the details too, but keeps the identity
fingerprints, so the check cannot be dodged by starting over.

The automatic check is four rules, all required (surgeon_autoapprove.py, ADR-0047): the name is on the map, at the same
HOSPITALS entry as the hospital applied for, the session was opened from a link or code mailed to that hospital's
domain (never a password), and the identity is new. The grant itself comes only from the roster's strict match, never
from the looser "listed" shown to the maintainer. At most GUTHUB_SURGEON_AUTO_APPROVE_DAILY_CAP grants are made per
Asia/Taipei day, counted in the database; past the cap, or whenever a rule fails, the application simply waits for the
maintainer. Nothing is ever rejected automatically. Turning GUTHUB_SURGEON_AUTO_APPROVE off stops new grants and leaves
existing provisional members as they are. The grant's audit row records only which rules held and the reason.

Repeat identities are never granted automatically: when the name with the hospital, or the name with the certificate
digits, matches another account's application, member, anyone rejected or revoked, or a provisional account deleted
before its check (surgeon_identity.py), the application waits for the maintainer, flagged. Without
GUTHUB_IDENTITY_PEPPER no repeat can be recognised, so every application waits.

An application left waiting is mailed to contact@ (H17 #392) so it does not sit unseen, and so is a provisional grant,
so its spot-check does not either; each mail names only the display name and the review page, never the details, so
nothing of an application outlives the decision in a mailbox.
"""

import html
import logging
from datetime import datetime
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from psycopg.types.json import Jsonb
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from guthub_api.accounts import PRIVATE, require_admin
from guthub_api.auth import User, current_user
from guthub_api.db import Conn, get_conn
from guthub_api.digest import SENDER, _send
from guthub_api.surgeon_autoapprove import Reason, admit, evaluate, repeat_identity, unreadable_fingerprints
from guthub_api.surgeon_identity import versioned_fingerprints
from guthub_api.surgeon_roster import RosterSource, check, hospital_of, mail_at

router = APIRouter()
logger = logging.getLogger("guthub_api.surgeons")

# The one guthub.tw address that reaches the maintainer (forwarded by the registrar).
MAINTAINER = "contact@guthub.tw"

type Db = Annotated[Conn, Depends(get_conn)]
type SignedIn = Annotated[User, Depends(current_user)]
type Admin = Annotated[User, Depends(require_admin)]

# A provisional membership older than this is flagged overdue in the spot-check queue. It is never confirmed by itself.
SPOT_CHECK_HOURS = 24
# Serialises the repeat-identity check, so two accounts submitting the same identity at once cannot both be granted.
IDENTITY_LOCK = 0x47555448_53555247


def _printable(value: str) -> str:
    if any(ch < " " or ch == "\x7f" for ch in value):
        raise ValueError("must not contain control characters")
    return value


type Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40), AfterValidator(_printable)
]
type Hospital = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80), AfterValidator(_printable)
]


class Application(BaseModel):
    model_config = ConfigDict(extra="forbid")

    real_name: Name = Field(alias="realName")
    hospital: Hospital
    # The last three digits of the specialist or physician certificate, ASCII digits only.
    certificate_digits: str = Field(alias="certificateDigits", pattern=r"^[0-9]{3}$")


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject"]


class SpotCheck(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["confirm", "revoke"]


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _status(db: Conn, user: User) -> dict[str, Any]:
    row = db.execute(
        "select a.surgeon_since, (s.account_id is not null) as pending, coalesce(s.provisional, false) as provisional"
        " from app.accounts a left join app.surgeon_applications s on s.account_id = a.id"
        " where a.id = %s and a.deleted_at is null",
        (user.id,),
    ).fetchone()
    if row is None:
        return {"status": "none", "since": None}
    if row["surgeon_since"] is not None:
        return {"status": "provisional" if row["provisional"] else "verified", "since": _iso(row["surgeon_since"])}
    return {"status": "pending" if row["pending"] else "none", "since": None}


@router.get("/me/surgeon")
def get_membership(user: SignedIn, db: Db, response: Response) -> dict[str, Any]:
    response.headers.update(PRIVATE)
    return _status(db, user)


@router.put("/me/surgeon", status_code=202)
def apply(
    application: Application,
    user: SignedIn,
    db: Db,
    request: Request,
    response: Response,
    background: BackgroundTasks,
) -> dict[str, Any]:
    """Submit, or replace a pending application. The account must exist (a display name was chosen)."""
    response.headers.update(PRIVATE)
    settings = request.app.state.settings
    peppers: dict[int, str] = settings.identity_peppers
    prints = (
        versioned_fingerprints(peppers, application.real_name, application.hospital, application.certificate_digits)
        if peppers
        else None
    )
    hospital_email = mail_at(user.mailed_email, hospital_of(application.hospital))
    source: RosterSource | None = request.app.state.roster
    cap = settings.surgeon_auto_approve_daily_cap
    blocked = None if settings.surgeon_auto_approve and cap > 0 else Reason.DISABLED
    if blocked is None and prints is None:
        # Fail safe: without the key a repeat identity cannot be recognised, so nobody is granted automatically.
        logger.warning("identity key not configured; the application waits for the maintainer")
        blocked = Reason.IDENTITY_KEY_MISSING
    # Read before the transaction, and only when approval is possible at all: the map is someone else's server.
    roster = source.get() if blocked is None and source and hospital_email else None
    with db.transaction():
        account = db.execute(
            "select surgeon_since, display_name from app.accounts where id = %s and deleted_at is null for update",
            (user.id,),
        ).fetchone()
        if account is None:
            raise HTTPException(status_code=403, detail="Choose a display name first")
        if account["surgeon_since"] is not None:
            raise HTTPException(status_code=409, detail="Already a verified member")
        # Someone the maintainer once rejected or revoked never gets back in without the maintainer.
        decided_against = db.execute(
            "select 1 from app.surgeon_verification_events where account_id = %s and action in ('reject', 'revoke')",
            (user.id,),
        ).fetchone()
        repeat = False
        if prints is not None:
            db.execute("select pg_advisory_xact_lock(%s)", (IDENTITY_LOCK,))
            repeat = repeat_identity(db, prints, user.id)
            if blocked is None and unreadable_fingerprints(db, list(prints)):
                logger.warning("fingerprints under an unset identity key; the application waits for the maintainer")
                blocked = Reason.IDENTITY_KEY_MISSING
        outcome = evaluate(
            roster,
            application.real_name,
            application.hospital,
            user.mailed_email,
            repeat=repeat,
            decided_against=decided_against is not None,
        )
        outcome = admit(db, outcome, blocked, cap)
        provisional = outcome.approve
        # Kept either way: a provisional membership keeps its details until the maintainer's spot-check.
        db.execute(
            "insert into app.surgeon_applications (account_id, real_name, hospital, certificate_digits,"
            " hospital_email, provisional, repeat_identity) values (%s, %s, %s, %s, %s, %s, %s)"
            " on conflict (account_id) do update set real_name = excluded.real_name, hospital = excluded.hospital,"
            " certificate_digits = excluded.certificate_digits, hospital_email = excluded.hospital_email,"
            " provisional = excluded.provisional, repeat_identity = excluded.repeat_identity, submitted_at = now()",
            (user.id, application.real_name, application.hospital, application.certificate_digits, hospital_email,
             provisional, repeat),
        )  # fmt: skip
        if prints is not None:
            # The edited application replaces the old fingerprints; retained ones stay.
            db.execute(
                "delete from app.surgeon_identity_fingerprints where account_id = %s and not retained",
                (user.id,),
            )
            # Stored under the newest pepper only; older versions are compared, never written.
            version = max(prints)
            for fingerprint in prints[version]:
                db.execute(
                    "insert into app.surgeon_identity_fingerprints (account_id, fingerprint, pepper_version)"
                    " values (%s, %s, %s) on conflict (account_id, fingerprint) do nothing",
                    (user.id, fingerprint, version),
                )
        if provisional:
            db.execute("update app.accounts set surgeon_since = now() where id = %s", (user.id,))
            db.execute(
                "insert into app.surgeon_verification_events (account_id, action, detail)"
                " values (%s, 'auto_provisional', %s)",
                (user.id, Jsonb(outcome.detail())),
            )
            if settings.resend_api_key is not None:
                background.add_task(notify_provisional, request.app, user.id, account["display_name"])
        elif settings.resend_api_key is not None:
            # After the answer, so a slow mail service never slows the applicant down.
            background.add_task(notify_maintainer, request.app, user.id, account["display_name"])
    return _status(db, user)


def render_application(display_name: str, origin: str) -> dict[str, Any]:
    """The mail about a waiting application: who by display name, and where to decide. No real name, hospital or
    certificate digits."""
    review = f"{origin.rstrip('/')}/admin/surgeons/"
    return {
        "from": SENDER,
        "to": [MAINTAINER],
        "subject": "GutHub｜有新的會員申請待審",
        "text": f"{display_name} 申請成為大腸直腸外科會員，正在等你審核。\n\n到後台審核：{review}",
        "html": f"<p>{html.escape(display_name)} 申請成為大腸直腸外科會員，正在等你審核。</p>"
        f'<p><a href="{html.escape(review)}">到後台審核</a></p>',
    }


def notify_maintainer(app: Any, account_id: UUID, display_name: str) -> None:
    """Mail contact@ about a waiting application. Never raises: the application is stored either way and stays on the
    review page. The idempotency key is the account, so Resend sends one mail per applicant a day however often the
    application is edited."""
    settings = app.state.settings
    try:
        status = _send(
            app.state.resend_base,
            settings.resend_api_key.get_secret_value(),
            f"surgeon-application/{account_id}",
            render_application(display_name, settings.site_origin),
        )
    except Exception:
        logger.exception("application mail failed")
        return
    if status != 200:
        logger.warning("application mail not sent", extra={"status": status})


def render_provisional(display_name: str, origin: str) -> dict[str, Any]:
    """The mail about a provisional member waiting for the spot-check: who by display name, and where to check. No real
    name, hospital, certificate digits or mailbox."""
    review = f"{origin.rstrip('/')}/admin/surgeons/"
    return {
        "from": SENDER,
        "to": [MAINTAINER],
        "subject": "GutHub｜有臨時會員待抽查",
        "text": f"{display_name} 已自動核可為臨時會員，正在等你抽查。\n\n到後台抽查：{review}",
        "html": f"<p>{html.escape(display_name)} 已自動核可為臨時會員，正在等你抽查。</p>"
        f'<p><a href="{html.escape(review)}">到後台抽查</a></p>',
    }


def notify_provisional(app: Any, account_id: UUID, display_name: str) -> None:
    """Mail contact@ about a provisional member. Never raises: the membership is granted either way and stays in the
    spot-check queue. A refused send (Resend's daily cap answers 429) is logged by status only, a failed one by the
    exception's type only, so no address, name or key reaches the log."""
    settings = app.state.settings
    try:
        status = _send(
            app.state.resend_base,
            settings.resend_api_key.get_secret_value(),
            f"surgeon-provisional/{account_id}",
            render_provisional(display_name, settings.site_origin),
        )
    except Exception as error:
        logger.warning("provisional mail failed", extra={"error": type(error).__name__})
        return
    if status != 200:
        logger.warning("provisional mail not sent", extra={"status": status})


@router.delete("/me/surgeon", status_code=204)
def withdraw(user: SignedIn, db: Db, response: Response) -> None:
    """Withdraw a pending application; its details and fingerprints are deleted. A verified membership is not affected,
    and a provisional one keeps its details for the maintainer's spot-check (409)."""
    response.headers.update(PRIVATE)
    with db.transaction():
        removed = db.execute(
            "delete from app.surgeon_applications where account_id = %s and not provisional returning account_id",
            (user.id,),
        ).fetchone()
        if removed is not None:
            db.execute(
                "delete from app.surgeon_identity_fingerprints where account_id = %s and not retained",
                (user.id,),
            )
        elif db.execute(
            "select 1 from app.surgeon_applications where account_id = %s and provisional", (user.id,)
        ).fetchone():
            raise HTTPException(status_code=409, detail="A provisional membership waits for the maintainer's check")


# --- the maintainer ----------------------------------------------------------------------------------------------------


@router.get("/admin/surgeon-applications")
def list_applications(admin: Admin, db: Db, request: Request, response: Response) -> dict[str, Any]:
    response.headers.update(PRIVATE)
    rows = db.execute(
        "select s.account_id, a.display_name, s.real_name, s.hospital, s.certificate_digits,"
        " s.submitted_at, s.hospital_email, s.repeat_identity"
        " from app.surgeon_applications s join app.accounts a on a.id = s.account_id"
        " where a.deleted_at is null and not s.provisional order by s.submitted_at"
    ).fetchall()
    source: RosterSource | None = request.app.state.roster
    roster = source.get() if source and rows else None

    def on_roster(r: Any) -> str:
        listed = check(roster, r["real_name"], r["hospital"], None).listed
        return "unavailable" if listed is None else "listed" if listed else "unlisted"

    return {
        "applications": [
            {
                "accountId": str(r["account_id"]),
                "displayName": r["display_name"],
                "realName": r["real_name"],
                "hospital": r["hospital"],
                "certificateDigits": r["certificate_digits"],
                "submittedAt": _iso(r["submitted_at"]),
                "hospitalEmail": r["hospital_email"],
                "roster": on_roster(r),
                "repeatIdentity": r["repeat_identity"],
            }
            for r in rows
        ]
    }


@router.post("/admin/surgeon-applications/{account_id}")
def decide(account_id: UUID, decision: Decision, admin: Admin, db: Db, response: Response) -> dict[str, str]:
    """Approve or reject; either way the application and its details are deleted in the same transaction."""
    response.headers.update(PRIVATE)
    with db.transaction():
        removed = db.execute(
            "delete from app.surgeon_applications where account_id = %s and not provisional returning account_id",
            (account_id,),
        ).fetchone()
        if removed is None:
            raise HTTPException(status_code=404, detail="No pending application")
        if decision.decision == "approve":
            db.execute("update app.accounts set surgeon_since = now() where id = %s", (account_id,))
        else:
            _retain(db, account_id)
        db.execute(
            "insert into app.surgeon_verification_events (account_id, action, decided_by) values (%s, %s, %s)",
            (account_id, decision.decision, admin.id),
        )
    return {"status": "verified" if decision.decision == "approve" else "rejected"}


@router.get("/admin/surgeons")
def list_members(admin: Admin, db: Db, response: Response) -> dict[str, Any]:
    response.headers.update(PRIVATE)
    rows = db.execute(
        "select id, display_name, surgeon_since from app.accounts a where surgeon_since is not null"
        " and deleted_at is null and not exists (select 1 from app.surgeon_applications s where s.account_id = a.id)"
        " order by surgeon_since"
    ).fetchall()
    return {
        "surgeons": [
            {"accountId": str(r["id"]), "displayName": r["display_name"], "since": _iso(r["surgeon_since"])}
            for r in rows
        ]
    }


@router.delete("/admin/surgeons/{account_id}", status_code=204)
def revoke(account_id: UUID, admin: Admin, db: Db, response: Response) -> None:
    """Full or provisional; a provisional member's details are deleted with it."""
    response.headers.update(PRIVATE)
    with db.transaction():
        row = db.execute(
            "update app.accounts set surgeon_since = null where id = %s and surgeon_since is not null returning id",
            (account_id,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Not a verified member")
        db.execute("delete from app.surgeon_applications where account_id = %s", (account_id,))
        _retain(db, account_id)
        db.execute(
            "insert into app.surgeon_verification_events (account_id, action, decided_by) values (%s, 'revoke', %s)",
            (account_id, admin.id),
        )


def _retain(db: Conn, account_id: UUID) -> None:
    """Rejected or revoked: keep this applicant's fingerprints past the account, so they never come back in
    automatically."""
    db.execute("update app.surgeon_identity_fingerprints set retained = true where account_id = %s", (account_id,))


@router.get("/admin/surgeon-provisional")
def list_provisional(admin: Admin, db: Db, response: Response) -> dict[str, Any]:
    """Provisional members for the spot-check, oldest first; those past SPOT_CHECK_HOURS are flagged, never confirmed."""
    response.headers.update(PRIVATE)
    rows = db.execute(
        "select s.account_id, a.display_name, s.real_name, s.hospital, s.certificate_digits, a.surgeon_since,"
        " a.surgeon_since < now() - make_interval(hours => %s) as overdue"
        " from app.surgeon_applications s join app.accounts a on a.id = s.account_id"
        " where s.provisional and a.surgeon_since is not null and a.deleted_at is null order by a.surgeon_since",
        (SPOT_CHECK_HOURS,),
    ).fetchall()
    return {
        "members": [
            {
                "accountId": str(r["account_id"]),
                "displayName": r["display_name"],
                "realName": r["real_name"],
                "hospital": r["hospital"],
                "certificateDigits": r["certificate_digits"],
                "grantedAt": _iso(r["surgeon_since"]),
                "overdue": r["overdue"],
            }
            for r in rows
        ]
    }


@router.post("/admin/surgeon-provisional/{account_id}")
def spot_check(account_id: UUID, spot: SpotCheck, admin: Admin, db: Db, response: Response) -> dict[str, str]:
    """Confirm (full membership) or revoke; either way the details are deleted in the same transaction."""
    response.headers.update(PRIVATE)
    with db.transaction():
        removed = db.execute(
            "delete from app.surgeon_applications s using app.accounts a where s.account_id = %s and s.provisional"
            " and a.id = s.account_id and a.surgeon_since is not null returning s.account_id",
            (account_id,),
        ).fetchone()
        if removed is None:
            raise HTTPException(status_code=404, detail="No provisional membership")
        if spot.decision == "revoke":
            db.execute("update app.accounts set surgeon_since = null where id = %s", (account_id,))
            _retain(db, account_id)
        db.execute(
            "insert into app.surgeon_verification_events (account_id, action, decided_by) values (%s, %s, %s)",
            (account_id, spot.decision, admin.id),
        )
    return {"status": "verified" if spot.decision == "confirm" else "revoked"}


def require_surgeon(user: SignedIn, db: Db) -> User:
    """For the forum (H6): membership, full or provisional, is read from the database on every request, never from the
    token."""
    row = db.execute(
        "select surgeon_since from app.accounts where id = %s and deleted_at is null", (user.id,)
    ).fetchone()
    if row is None or row["surgeon_since"] is None:
        raise HTTPException(status_code=403, detail="Colorectal surgeon membership required")
    return user
