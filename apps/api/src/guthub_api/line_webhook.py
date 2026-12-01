"""Who follows the GutHub LINE official account (G17).

LINE calls POST /line/webhook for account events. Every request is checked against X-Line-Signature (HMAC-SHA256 of
the raw body with the channel secret) before anything is read from it. A follow event stores the user's LINE id and
the display name LINE's profile API gives; an unfollow (block or remove) deletes the row, so only current friends are
kept. The profile is fetched after the answer: LINE expects a quick 200 and retries a webhook it considers failed.

Admins list the current followers at /admin/line-followers. Without the channel secret the webhook answers 503, so a
deployment that has not been given one ignores LINE rather than trusting unsigned calls.
"""

import base64
import hashlib
import hmac
import json
import logging
import re
import urllib.error
import urllib.request
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response

from guthub_api.accounts import require_admin
from guthub_api.auth import User
from guthub_api.comments import PRIVATE
from guthub_api.db import Conn, get_conn

router = APIRouter()
logger = logging.getLogger("guthub_api.line_webhook")

type Db = Annotated[Conn, Depends(get_conn)]
type Admin = Annotated[User, Depends(require_admin)]

USER_ID = re.compile(r"^U[0-9a-f]{32}$")
MAX_BODY = 256 * 1024
TIMEOUT = 10


def signed(secret: str, body: bytes, signature: str) -> bool:
    expected = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
    return hmac.compare_digest(expected, signature)


def display_name(base: str, token: str, user_id: str) -> str | None:
    """The user's current LINE display name, or None if LINE will not say (blocked since, or an error)."""
    request = urllib.request.Request(
        f"{base.rstrip('/')}/v2/bot/profile/{user_id}", headers={"Authorization": f"Bearer {token}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            name = json.loads(response.read()).get("displayName")
    except (urllib.error.URLError, TimeoutError, ValueError) as error:
        logger.warning("LINE profile not read", extra={"error": type(error).__name__})
        return None
    if not isinstance(name, str):
        return None
    return name.strip()[:200] or None


def record_follow(app: Any, user_id: str, at: datetime) -> None:
    """Store a new friend with their display name. Never raises: a missing name is kept as unknown."""
    settings = app.state.settings
    token = settings.line_channel_access_token
    name = display_name(app.state.line_base, token.get_secret_value(), user_id) if token else None
    try:
        with app.state.pool.connection() as conn:
            conn.execute(
                "insert into app.line_followers (user_id, display_name, followed_at) values (%s, %s, %s)"
                " on conflict (user_id) do update set display_name = coalesce(excluded.display_name,"
                " app.line_followers.display_name), followed_at = excluded.followed_at, updated_at = now()",
                (user_id, name, at),
            )
    except Exception:
        logger.exception("LINE follower not stored")


def record_unfollow(app: Any, user_id: str) -> None:
    """Forget someone who blocked or removed the account."""
    try:
        with app.state.pool.connection() as conn:
            conn.execute("delete from app.line_followers where user_id = %s", (user_id,))
    except Exception:
        logger.exception("LINE unfollow not applied")


@router.post("/line/webhook")
async def line_webhook(request: Request, background: BackgroundTasks) -> dict[str, str]:
    secret = request.app.state.settings.line_channel_secret
    if secret is None:
        raise HTTPException(status_code=503, detail="LINE webhook is not configured")
    body = await request.body()
    if len(body) > MAX_BODY or not signed(secret.get_secret_value(), body, request.headers.get("x-line-signature", "")):
        raise HTTPException(status_code=401, detail="Bad signature")
    try:
        events = json.loads(body).get("events") or []
    except (ValueError, AttributeError) as error:
        raise HTTPException(status_code=422, detail="Bad body") from error
    for event in events if isinstance(events, list) else []:
        source = event.get("source") if isinstance(event, dict) else None
        user_id = source.get("userId") if isinstance(source, dict) else None
        if not isinstance(user_id, str) or not USER_ID.fullmatch(user_id):
            continue
        at = datetime.fromtimestamp(int(event.get("timestamp") or 0) / 1000, UTC)
        if event.get("type") == "follow":
            background.add_task(record_follow, request.app, user_id, at)
        elif event.get("type") == "unfollow":
            background.add_task(record_unfollow, request.app, user_id)
    return {"status": "ok"}


@router.get("/admin/line-followers")
def list_followers(admin: Admin, db: Db, response: Response) -> dict[str, Any]:
    response.headers.update(PRIVATE)
    rows = db.execute(
        "select display_name, followed_at from app.line_followers order by followed_at desc limit 1000"
    ).fetchall()
    total = db.execute("select count(*) as n from app.line_followers").fetchone()
    return {
        "total": total["n"] if total else 0,
        "items": [{"displayName": r["display_name"], "followedAt": r["followed_at"].isoformat()} for r in rows],
    }
