"""Page views counted by GutHub itself (ADR-0053), so the daily operations report can read them from the database.

The production site sends one POST per page view, after the same trimming as Vercel Web Analytics (ADR-0040): path
only, and no sign-in, account, admin or unsubscribe pages. Each row holds the Taiwan day, the path and a visitor hash.
The hash comes from the caller's address and browser string with a random salt for that Taiwan day; earlier days'
salts are deleted, so a hash cannot be recomputed later or linked across days. Neither the address nor the browser
string is stored.

Abuse is bounded like feedback (ADR-0039): views per client per minute on each instance (429), and views per Taiwan day
across the site, beyond which they are dropped without an error. Known crawlers are dropped too.
"""

import hashlib
import re
import secrets
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, StringConstraints

from guthub_api.daily import TAIPEI
from guthub_api.db import Conn, get_conn
from guthub_api.semantic import client_key

router = APIRouter()

type Db = Annotated[Conn, Depends(get_conn)]

# The web app's list (apps/web/src/lib/analytics.ts), checked again here so an old or hand-made request cannot add them.
NOT_COUNTED = ("/auth/", "/unsubscribe/", "/account/", "/admin/")
CRAWLER = re.compile(r"bot|crawl|spider|slurp|headless|lighthouse", re.IGNORECASE)


class PageView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: Annotated[str, StringConstraints(min_length=1, max_length=200, pattern=r"^/[^\s?#]*$")]


def counted(path: str) -> bool:
    folder = path if path.endswith("/") else f"{path}/"
    return not any(folder.startswith(prefix) for prefix in NOT_COUNTED)


def visitor_hash(salt: bytes, client: str, user_agent: str) -> str:
    return hashlib.sha256(salt + client.encode() + b"\n" + user_agent.encode()).hexdigest()[:32]


def day_salt(db: Conn, day: date) -> bytes:
    """Today's salt, made by whichever instance asks first. Earlier days' salts are deleted on the way."""
    row = db.execute("select salt from app.page_view_salts where day = %s", (day,)).fetchone()
    if row is None:
        db.execute("delete from app.page_view_salts where day < %s", (day,))
        db.execute(
            "insert into app.page_view_salts (day, salt) values (%s, %s) on conflict (day) do nothing",
            (day, secrets.token_bytes(32)),
        )
        row = db.execute("select salt from app.page_view_salts where day = %s", (day,)).fetchone()
    assert row is not None
    return bytes(row["salt"])


def _done() -> Response:
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.post("/page-views", status_code=204)
def record_page_view(body: PageView, db: Db, request: Request) -> Response:
    user_agent = request.headers.get("user-agent", "")
    if not counted(body.path) or CRAWLER.search(user_agent):
        return _done()
    client = client_key(request)
    if not request.app.state.page_view_limiter.allow(client):
        raise HTTPException(status_code=429, detail="Too many page views; try again in a minute")
    day = datetime.now(TAIPEI).date()
    with db.transaction():
        # One lock for the site, so instances cannot all pass the daily count at the limit (as feedback does). Views
        # are a few hundred a day, so waiting on it costs nothing a reader notices.
        db.execute("select pg_advisory_xact_lock(hashtext('app.page_views'))")
        today = db.execute("select count(*) as n from app.page_views where day = %s", (day,)).fetchone()
        if today is not None and today["n"] >= request.app.state.settings.page_view_daily_limit:
            return _done()
        visitor = visitor_hash(day_salt(db, day), client, user_agent)
        db.execute(
            "insert into app.page_views (day, path, visitor) values (%s, %s, %s)",
            (day, body.path, visitor),
        )
    return _done()
