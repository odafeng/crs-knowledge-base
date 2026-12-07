"""A read-only, de-identified view of the surgeon queue for an outside reviewer (ADR-0022, reviewer token).

The reviewer audits how the automatic check treats applications without ever seeing who applied. The one route lists
the rows the maintainer's queues read (pending applications and provisional members) and, per row, only the account
id, when it applied, its kind, whether each of the three automatic rules passed and a fixed reason category. Names,
hospitals, certificate digits, mail addresses and display names stay on the server: the real name and hospital are read
only to repeat the roster check, and never leave this module.

Access is a static bearer token (GUTHUB_REVIEWER_TOKEN, settings.py), separate from sessions and the admin role: it
opens this route and nothing else, and it can never write. Unset, the route answers 404 as if it did not exist. Every
read logs one line: the route, the number of rows and the status, never the token or any detail.
"""

import hmac
import logging
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from guthub_api.accounts import PRIVATE
from guthub_api.db import Conn, get_conn
from guthub_api.surgeon_roster import RosterSource, check

router = APIRouter()
logger = logging.getLogger("guthub_api.surgeon_reviewer")

ROUTE = "/admin/surgeon-reviewer/queue"

type Reason = Literal["passed", "repeat_identity", "roster_unavailable", "roster_unlisted", "email_mismatch"]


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
        raise HTTPException(status_code=401, detail="Reviewer token required")


class ReviewerRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    account_id: UUID = Field(alias="accountId")
    applied_at: str = Field(alias="appliedAt")
    kind: Literal["pending", "provisional"]
    roster_listed: bool = Field(alias="rosterListed")
    mail_domain_match: bool = Field(alias="mailDomainMatch")
    repeat_identity: bool = Field(alias="repeatIdentity")
    reason: Reason


class ReviewerQueue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    rows: list[ReviewerRow]


def reason_for(listed: bool | None, mail: bool, repeat: bool) -> Reason:
    """The first rule that failed, in the order the maintainer weighs them; "passed" when none did."""
    if repeat:
        return "repeat_identity"
    if listed is None:
        return "roster_unavailable"
    if not listed:
        return "roster_unlisted"
    if not mail:
        return "email_mismatch"
    return "passed"


# The admin queues' rows: pending applications, and provisional members still awaiting the spot-check.
QUEUE = (
    "select s.account_id, s.provisional, s.real_name, s.hospital, s.hospital_email, s.repeat_identity,"
    " case when s.provisional then a.surgeon_since else s.submitted_at end as applied_at"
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
        listed = check(roster, r["real_name"], r["hospital"], None).listed
        queue.append(
            ReviewerRow(
                accountId=r["account_id"],
                appliedAt=r["applied_at"].isoformat(),
                kind="provisional" if r["provisional"] else "pending",
                rosterListed=listed is True,
                mailDomainMatch=r["hospital_email"],
                repeatIdentity=r["repeat_identity"],
                reason=reason_for(listed, r["hospital_email"], r["repeat_identity"]),
            )
        )
    logger.warning("reviewer queue read route=%s count=%d status=%d", ROUTE, len(queue), 200)
    return ReviewerQueue(rows=queue)
