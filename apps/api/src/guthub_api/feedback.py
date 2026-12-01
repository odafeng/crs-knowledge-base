"""Reader feedback from the home page (G15 #350).

Anyone may send a message, signed in or not; an email address is optional and only there so the maintainer can reply.
Nothing else is stored: no account, no IP address. Abuse is bounded three ways: a hidden field a person never fills
(a filled one is answered like a success and dropped), messages per client per minute on each instance (429), and
messages per Taiwan day across the site (429), counted in the database so it holds across instances.

Admins list, mark handled and delete messages. Each message is mailed to every admin account once: at once when it
arrives (notify_now, after the answer is sent, up to FEEDBACK_INSTANT_LIMIT a day), otherwise by the daily
comment-digest job (send_feedback_digest). A failed instant mail leaves the message for the digest.
"""

import hashlib
import html
import logging
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Path, Request, Response
from psycopg.rows import dict_row
from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints

from guthub_api.accounts import require_admin
from guthub_api.auth import User
from guthub_api.comments import PRIVATE
from guthub_api.daily import TAIPEI
from guthub_api.db import Conn, get_conn
from guthub_api.digest import RESEND_API, SENDER, _send
from guthub_api.semantic import client_key

router = APIRouter()
logger = logging.getLogger("guthub_api.feedback")

type Db = Annotated[Conn, Depends(get_conn)]
type Admin = Annotated[User, Depends(require_admin)]
type FeedbackId = Annotated[UUID, Path()]

# Letters, digits and ._+- only: "?", "&", "%" or "#" would let an address add mailto parameters (cc, body)
# when the maintainer clicks it.
EMAIL = r"^[A-Za-z0-9._+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$"


def _no_controls(value: str) -> str:
    # Line breaks and tabs are fine in a message; other control characters are not.
    if any(ch < " " and ch not in "\n\t" for ch in value):
        raise ValueError("must not contain control characters")
    return value


class Feedback(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000), AfterValidator(_no_controls)
    ]
    email: Annotated[str, StringConstraints(strip_whitespace=True, max_length=254, pattern=EMAIL)] | None = None
    page: Annotated[str, StringConstraints(max_length=200, pattern=r"^/[^\s]*$")] | None = None
    # The hidden field: people leave it empty, form-filling bots do not.
    website: Annotated[str, StringConstraints(max_length=200)] = ""


class Handled(BaseModel):
    model_config = ConfigDict(extra="forbid")

    handled: bool


def _item(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "message": row["message"],
        "email": row["email"],
        "page": row["page"],
        "createdAt": row["created_at"].isoformat(),
        "handledAt": row["handled_at"].isoformat() if row["handled_at"] else None,
    }


@router.post("/feedback", status_code=201)
def send_feedback(
    body: Feedback, db: Db, request: Request, response: Response, background: BackgroundTasks
) -> dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    if body.website:
        return {"status": "received"}
    if not request.app.state.feedback_limiter.allow(client_key(request)):
        raise HTTPException(status_code=429, detail="Too many messages; try again in a minute")
    settings = request.app.state.settings
    with db.transaction():
        # One lock for the site, so two instances cannot both pass the daily count at the limit.
        db.execute("select pg_advisory_xact_lock(hashtext('app.feedback'))")
        today = db.execute(
            "select count(*) as n from app.feedback where (created_at at time zone 'Asia/Taipei')::date"
            " = (now() at time zone 'Asia/Taipei')::date"
        ).fetchone()
        if today is not None and today["n"] >= settings.feedback_daily_limit:
            raise HTTPException(status_code=429, detail="Too many messages today; try again tomorrow")
        row = db.execute(
            "insert into app.feedback (message, email, page) values (%s, %s, %s) returning id",
            (body.message, body.email or None, body.page),
        ).fetchone()
    assert row is not None
    if settings.resend_api_key is not None and settings.feedback_instant_limit > 0:
        # After the answer, so a slow mail service never slows the reader down.
        background.add_task(notify_now, request.app, row["id"])
    return {"status": "received"}


def notify_now(app: Any, feedback_id: UUID) -> None:
    """Mail one new message to the admins, unless today's instant mails are used up. Never raises: the message is
    stored either way, and anything not mailed here goes out with the next daily email.

    No connection or lock is held while Resend answers (up to its 30-second timeout): a short transaction claims the
    message by marking it instant, the mail goes out, and a failed send gives the claim back for the digest."""
    settings = app.state.settings
    try:
        with app.state.pool.connection() as conn, conn.transaction():
            # One claim at a time across instances, so the daily count cannot be passed by two at once.
            conn.execute("select pg_advisory_xact_lock(hashtext('app.feedback.instant'))")
            sent = conn.execute(
                "select count(*) as n from app.feedback where notified_by = 'instant'"
                " and (notified_at at time zone 'Asia/Taipei')::date = (now() at time zone 'Asia/Taipei')::date"
            ).fetchone()
            if sent is not None and sent["n"] >= settings.feedback_instant_limit:
                return
            row = conn.execute(
                "update app.feedback set notified_at = now(), notified_by = 'instant'"
                " where id = %s and notified_at is null returning id, message, email, page, created_at",
                (feedback_id,),
            ).fetchone()
            recipients = [r["email"] for r in conn.execute("select email from app.feedback_recipients()").fetchall()]
            if row is None:
                return
            if not recipients:
                conn.execute(
                    "update app.feedback set notified_at = null, notified_by = null where id = %s", (row["id"],)
                )
                return
        status = _send(
            app.state.resend_base,
            settings.resend_api_key.get_secret_value(),
            f"feedback/{feedback_id}",
            render_feedback([row], recipients, settings.site_origin),
        )
    except Exception:
        logger.exception("feedback mail failed")
        status = None
    if status != 200:
        if status is not None:
            logger.warning("feedback mail not sent", extra={"status": status})
        _release(app, feedback_id)


def _release(app: Any, feedback_id: UUID) -> None:
    """Give a claim back after a failed send, so the morning email carries the message."""
    try:
        with app.state.pool.connection() as conn:
            conn.execute(
                "update app.feedback set notified_at = null, notified_by = null"
                " where id = %s and notified_by = 'instant'",
                (feedback_id,),
            )
    except Exception:
        logger.exception("feedback claim not released")


@router.get("/admin/feedback")
def list_feedback(admin: Admin, db: Db, response: Response) -> dict[str, Any]:
    response.headers.update(PRIVATE)
    rows = db.execute(
        "select id, message, email, page, created_at, handled_at from app.feedback"
        " order by handled_at is not null, created_at desc limit 200"
    ).fetchall()
    return {"items": [_item(row) for row in rows]}


@router.patch("/admin/feedback/{feedback_id}")
def mark_feedback(feedback_id: FeedbackId, body: Handled, admin: Admin, db: Db, response: Response) -> dict[str, Any]:
    response.headers.update(PRIVATE)
    row = db.execute(
        "update app.feedback set handled_at = case when %s then coalesce(handled_at, now()) end where id = %s"
        " returning id, message, email, page, created_at, handled_at",
        (body.handled, feedback_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Feedback not found")
    return _item(row)


@router.delete("/admin/feedback/{feedback_id}", status_code=204)
def delete_feedback(feedback_id: FeedbackId, admin: Admin, db: Db, response: Response) -> None:
    response.headers.update(PRIVATE)
    if db.execute("delete from app.feedback where id = %s returning id", (feedback_id,)).fetchone() is None:
        raise HTTPException(status_code=404, detail="Feedback not found")


# --- daily email to the maintainers ---------------------------------------------------------------------------------


def render_feedback(rows: list[dict[str, Any]], to: list[str], origin: str) -> dict[str, Any]:
    """One email listing the new messages, oldest first. A reader's own words are escaped, never rendered as HTML."""
    subject = "GutHub｜新的意見反應" if len(rows) == 1 else f"GutHub｜{len(rows)} 則新的意見反應"
    text: list[str] = []
    items = []
    for row in rows:
        when = row["created_at"].astimezone(TAIPEI).strftime("%m/%d %H:%M")
        reply = row["email"] or "（沒有留信箱）"
        text += [f"{when}｜{reply}｜{row['page'] or '/'}", row["message"], ""]
        items.append(
            f"<li><p>{html.escape(when)}｜{html.escape(reply)}｜{html.escape(row['page'] or '/')}</p>"
            f'<p style="white-space:pre-wrap">{html.escape(row["message"])}</p></li>'
        )
    admin = f"{origin.rstrip('/')}/admin/feedback/"
    text.append(f"在後台處理：{admin}")
    return {
        "from": SENDER,
        "to": to,
        "subject": subject,
        "text": "\n".join(text),
        "html": f'<ul>{"".join(items)}</ul><p><a href="{html.escape(admin)}">在後台處理</a></p>',
    }


def send_feedback_digest(url: str, origin: str, api_key: str | None, base: str = RESEND_API) -> dict[str, Any]:
    """Mail every message not mailed yet to the admin accounts. Without a key it is a dry run that sends and records
    nothing. The rows are marked only after Resend took the mail; the idempotency key is derived from their ids, so a
    rerun after a lost answer does not send the same mail twice."""
    with psycopg.connect(url, autocommit=True) as conn:
        cur = conn.cursor(row_factory=dict_row)
        rows = cur.execute(
            "select id, message, email, page, created_at from app.feedback where notified_at is null"
            " order by created_at limit 100"
        ).fetchall()
        if not rows:
            return {"status": "nothing", "messages": 0}
        recipients = [r["email"] for r in cur.execute("select email from app.feedback_recipients()").fetchall()]
        if not recipients:
            return {"status": "no-recipients", "messages": len(rows)}
        if api_key is None:
            return {"status": "dry-run", "messages": len(rows), "recipients": len(recipients)}
        ids = [row["id"] for row in rows]
        key = hashlib.sha256(",".join(sorted(str(i) for i in ids)).encode()).hexdigest()[:32]
        status = _send(base, api_key, f"feedback-digest/{key}", render_feedback(rows, recipients, origin))
        if status != 200:
            return {"status": "failed", "messages": len(rows), "httpStatus": status}
        cur.execute(
            "update app.feedback set notified_at = %s, notified_by = 'digest' where id = any(%s)",
            (datetime.now(TAIPEI), ids),
        )
        return {"status": "sent", "messages": len(rows), "recipients": len(recipients)}
