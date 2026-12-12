"""Page views counted by GutHub itself (ADR-0053, hardened by ADR-0055), so the daily operations report can read them.

The production site sends one POST per page view, after the same trimming as Vercel Web Analytics (ADR-0040): path
only, and no sign-in, account, admin or unsubscribe pages. The API counts only the web app's public pages
(PUBLIC_PAGES) and rejects control characters (422). Each row holds the Taiwan day, the hour of the view, the path and
a visitor hash. The hash comes from the caller's address and browser string with a random salt for that Taiwan day;
earlier days' salts are deleted by the first view of a day and by the daily purge job, so a hash cannot be recomputed
later or linked across days. Neither the address nor the browser string is stored. Rows are kept for 13 months
(app.purge_page_views).

Abuse is bounded like feedback (ADR-0039): views per client per minute on each instance (429), views per visitor hash
per Taiwan day, and views per Taiwan day across the site. Past either daily limit a view is dropped without an error and
counted in app.page_view_daily_drops, so the daily report can say the limit was reached. Known crawlers are dropped.

The view a reader lands on can carry a source (ADR-0056): the ?src= label on links in GutHub's own LINE messages, which
the web app sends once and then takes out of the address bar. Only labels in SOURCES are kept; any other well-formed
label is stored as no source, so the view still counts.
"""

import hashlib
import re
import secrets
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import AfterValidator, BaseModel, ConfigDict, StringConstraints

from guthub_api.daily import TAIPEI
from guthub_api.db import Conn, get_conn
from guthub_api.semantic import client_key

router = APIRouter()

type Db = Annotated[Conn, Depends(get_conn)]

# The web app's list (apps/web/src/lib/analytics.ts), checked again here so an old or hand-made request cannot add them.
NOT_COUNTED = ("/auth/", "/unsubscribe/", "/account/", "/admin/")
# Every public page of the web app (apps/web/src/app/**/page.tsx outside NOT_COUNTED), [name] standing for one path
# segment. test_page_views checks this against the app directory, so a new page cannot be left out unnoticed.
PUBLIC_PAGES = (
    "/",
    "/about/",
    "/conferences/",
    "/corrections/",
    "/drugs/",
    "/drugs/[slug]/",
    "/forum/",
    "/forum/[id]/",
    "/forum/new/",
    "/login/",
    "/mcrc/",
    "/mcrc/[slug]/",
    "/news/",
    "/news/[id]/",
    "/news/events/[id]/",
    "/papers/[slug]/",
    "/privacy/",
    "/robotic/",
    "/robotic/[slug]/",
    "/specialties/[domain]/",
    "/subscribe/",
    "/topics/",
    "/tumor-board/",
    "/tumor-board/[slug]/",
    "/updates/",
)
# Slugs and ids in the site's URLs: lower-case letters, digits and hyphens (papers, news, topics, drugs), and UUIDs
# (forum threads).
SEGMENT = "[a-z0-9][a-z0-9-]*"
COUNTED = re.compile("|".join(re.sub(r"\[\w+\]", SEGMENT, page) for page in PUBLIC_PAGES))
PATH_MAX = 200  # app.page_views.path allows as many
CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")  # C0, DEL and C1; app.page_views has the same range
CRAWLER = re.compile(r"bot|crawl|spider|slurp|headless|lighthouse", re.IGNORECASE)
# Where a landing view came from (ADR-0056): line is a link in the morning LINE broadcast, line-reply a link in the
# answer to a reader's 今日 / 今天 / 摘要 (PUSH_SOURCE and REPLY_SOURCE in line.py). app.page_views.source checks the
# format only, so a new label needs no migration.
SOURCES = ("line", "line-reply")
SOURCE_PATTERN = r"^[a-z][a-z0-9-]{0,19}$"


def no_control_characters(path: str) -> str:
    # A check of its own, apart from the pattern: NUL in particular would otherwise reach the database and fail there.
    if CONTROL.search(path):
        raise ValueError("The path must not contain control characters")
    return path


class PageView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: Annotated[
        str,
        StringConstraints(min_length=1, max_length=PATH_MAX, pattern=r"^/[^\s?#]*$"),
        AfterValidator(no_control_characters),
    ]
    source: Annotated[str | None, StringConstraints(pattern=SOURCE_PATTERN)] = None


def kept_source(source: str | None) -> str | None:
    """The source to store: a known label, or None for no source or one this API does not know."""
    return source if source in SOURCES else None


def counted(path: str) -> str | None:
    """The path to store for a view, with the trailing slash the site's URLs have, or None when it is not counted.

    usePathname() drops the trailing slash on pages Vercel prerendered (apps/web/src/lib/auth.ts), so both forms come in.
    A path at the length limit without its slash would be one character too long to store, so it is not counted.
    """
    page = path if path.endswith("/") else f"{path}/"
    if len(page) > PATH_MAX or page.startswith(NOT_COUNTED) or not COUNTED.fullmatch(page):
        return None
    return page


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
    path = counted(body.path)
    if path is None or CRAWLER.search(user_agent):
        return _done()
    client = client_key(request)
    if not request.app.state.page_view_limiter.allow(client):
        raise HTTPException(status_code=429, detail="Too many page views; try again in a minute")
    settings = request.app.state.settings
    now = datetime.now(TAIPEI)
    day = now.date()
    # The hour only (ADR-0055); Taiwan is a whole number of hours from UTC, so this is a UTC hour too.
    hour = now.replace(minute=0, second=0, microsecond=0)
    with db.transaction():
        # One lock for the site, so instances cannot all pass a daily count at the limit (as feedback does). Views
        # are a few hundred a day, so waiting on it costs nothing a reader notices.
        db.execute("select pg_advisory_xact_lock(hashtext('app.page_views'))")
        today = db.execute("select count(*) as n from app.page_views where day = %s", (day,)).fetchone()
        if today is not None and today["n"] >= settings.page_view_daily_limit:
            db.execute(
                "insert into app.page_view_daily_drops (day, site_cap_dropped, first_site_cap_at) values (%s, 1, %s)"
                " on conflict (day) do update set site_cap_dropped = app.page_view_daily_drops.site_cap_dropped + 1,"
                " first_site_cap_at = coalesce(app.page_view_daily_drops.first_site_cap_at, excluded.first_site_cap_at)",
                (day, hour),
            )
            return _done()
        visitor = visitor_hash(day_salt(db, day), client, user_agent)
        mine = db.execute(
            "select count(*) as n from app.page_views where day = %s and visitor = %s", (day, visitor)
        ).fetchone()
        if mine is not None and mine["n"] >= settings.page_view_visitor_daily_limit:
            db.execute(
                "insert into app.page_view_daily_drops (day, visitor_cap_dropped) values (%s, 1) on conflict (day)"
                " do update set visitor_cap_dropped = app.page_view_daily_drops.visitor_cap_dropped + 1",
                (day,),
            )
            return _done()
        db.execute(
            "insert into app.page_views (viewed_at, day, path, visitor, source) values (%s, %s, %s, %s, %s)",
            (hour, day, path, visitor, kept_source(body.source)),
        )
    return _done()
