"""A read-only, de-identified view of the surgeon queue for an outside reviewer (ADR-0022, reviewer token).

The reviewer audits how the automatic check treats applications without ever seeing who applied. The one route lists
the rows the maintainer's queues read (pending applications and provisional members) and, per row, only the account
id, when it applied, its kind, the four automatic-approval rules and the reason, exactly as
surgeon_autoapprove.evaluate_rules() decides them now (ADR-0047): the strict same-hospital match that grants, never the
looser `listed` of the admin page, and its fixed Reason list. Rule (c) is the boolean the application recorded
(hospital_email), since the address itself is never stored. The daily cap and the on/off switch are not re-applied:
they belong to the moment of applying, so a row never reads daily_cap_reached or disabled. Names, hospitals,
certificate digits, mail addresses and display names stay on the server: the real name and hospital are read only to
repeat the roster check, and never leave this module.

Access is a static bearer token (GUTHUB_REVIEWER_TOKEN, settings.py), separate from sessions and the admin role: it
opens this route and nothing else, and it can never write. Unset, the route answers 404 as if it did not exist. Every
read logs one line: the route, the number of rows and the status, never the token or any detail. A 401 is counted per
source, and an accepted token resets that count, so the daily mail can tell the admins about a source that keeps
guessing (reviewer_alerts.py); that count is the only row the route's use ever writes, outside the read-only query.
"""

import hmac
import logging
from typing import TYPE_CHECKING, Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from guthub_api import reviewer_alerts
from guthub_api.accounts import PRIVATE
from guthub_api.db import Conn, get_conn
from guthub_api.surgeon_autoapprove import Reason, evaluate_rules

if TYPE_CHECKING:
    from guthub_api.surgeon_roster import RosterSource

router = APIRouter()
logger = logging.getLogger("guthub_api.surgeon_reviewer")

ROUTE = "/admin/surgeon-reviewer/queue"


def require_reviewer(request: Request) -> None:
    """The reviewer token, compared in constant time. Unset or blank: 404, so the route does not exist."""
    configured = request.app.state.settings.reviewer_token
    expected = configured.get_secret_value().strip().encode() if configured else b""
    if not expected:
        raise HTTPException(status_code=404, detail="Not Found")
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    presented = token.strip().encode() if scheme.lower() == "bearer" else b""
    if not hmac.compare_digest(presented, expected):
        logger.warning("reviewer queue refused route=%s status=%d", ROUTE, 401)
        reviewer_alerts.refused(request)  # never raises, so the answer stays this 401
        raise HTTPException(status_code=401, detail="Reviewer token required", headers={"WWW-Authenticate": "Bearer"})
    reviewer_alerts.accepted(request)


class ReviewerRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    account_id: UUID = Field(alias="accountId")
    applied_at: str = Field(alias="appliedAt")
    kind: Literal["pending", "provisional"]
    on_roster: bool = Field(alias="onRoster")
    same_hospital: bool = Field(alias="sameHospital")
    hospital_mail: bool = Field(alias="hospitalMail")
    new_identity: bool = Field(alias="newIdentity")
    reason: Reason


class ReviewerQueue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rows: list[ReviewerRow]


# The admin queues' rows: pending applications, and provisional members still awaiting the spot-check.
QUEUE = (
    "select s.account_id, s.provisional, s.real_name, s.hospital, s.hospital_email, s.repeat_identity,"
    " case when s.provisional then a.surgeon_since else s.submitted_at end as applied_at,"
    # Rule (d) as apply() reads it: the maintainer once rejected or revoked this account.
    " exists (select 1 from app.surgeon_verification_events e where e.account_id = s.account_id"
    " and e.action in ('reject', 'revoke')) as decided_against"
    " from app.surgeon_applications s join app.accounts a on a.id = s.account_id"
    " where a.deleted_at is null and (not s.provisional or a.surgeon_since is not null)"
    " order by applied_at"
)


@router.get(ROUTE, dependencies=[Depends(require_reviewer)], response_model=ReviewerQueue)
def reviewer_queue(db: Annotated[Conn, Depends(get_conn)], request: Request, response: Response) -> ReviewerQueue:
    response.headers.update(PRIVATE)
    with db.transaction():
        # Postgres refuses any write in this transaction, whatever a later edit adds above.
        db.execute("set transaction read only")
        rows = db.execute(QUEUE).fetchall()
    source: RosterSource | None = request.app.state.roster
    roster = source.get() if source and rows else None
    queue = []
    for r in rows:
        outcome = evaluate_rules(
            roster,
            r["real_name"],
            r["hospital"],
            hospital_mail=r["hospital_email"],
            repeat=r["repeat_identity"],
            decided_against=r["decided_against"],
        )
        queue.append(
            ReviewerRow(
                accountId=r["account_id"],
                appliedAt=r["applied_at"].isoformat(),
                kind="provisional" if r["provisional"] else "pending",
                onRoster=outcome.on_roster,
                sameHospital=outcome.same_hospital,
                hospitalMail=outcome.hospital_mail,
                newIdentity=outcome.new_identity,
                reason=outcome.reason,
            )
        )
    logger.warning("reviewer queue read route=%s count=%d status=%d", ROUTE, len(queue), 200)
    return ReviewerQueue(rows=queue)
