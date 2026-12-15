"""The daily pick (G2 #113): one item from what was added on a given day, shared by LINE, push and the home page.

Order: coverage or approval changes, then news, then papers. Entries are not reviewed by hand (ADR-0033), so review
status plays no part in the order or the copy.
A day with nothing new has no pick, so nobody is sent an empty message. Plain-language copy is preferred when present
(news `dek` + clinical significance section, or a paper's `summary` title/takeaway/meaning), falling back to the
entry's bottom line so every number shown can still be traced directly to a published entry.
The pick also carries the entry's stored display title (ADR-0051), a short Chinese title the pipelines wrote and
checked, or null; it is read as stored, never generated here. The original title is always kept beside it.
"""

import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Any, Literal, LiteralString
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Response
from psycopg import Connection
from psycopg.rows import dict_row

from guthub_api.content import PUBLIC_CACHE, _news, _news_event, _papers, _source_health
from guthub_api.db import Conn, get_conn
from guthub_api.headline import plain_headline

router = APIRouter()

type Db = Annotated[Conn, Depends(get_conn)]
type Kind = Literal["regulatory", "news", "paper"]

TAIPEI = ZoneInfo("Asia/Taipei")
PRIORITY: dict[str, int] = {"regulatory": 0, "news": 1, "paper": 2}
MEANING_HEADINGS = ("為什麼重要", "對臨床的意義")
# The Taiwan day GutHub first published a Newsroom event. published_at is the source's own date, which can be days
# earlier, so a day filtered on it misses what actually went up that day. Events published before
# first_published_at was recorded fall back to the source date.
EVENT_DAY: LiteralString = "coalesce((first_published_at at time zone 'Asia/Taipei')::date, published_at)"


@dataclass(frozen=True)
class Candidate:
    kind: Kind
    ident: str
    title: str
    conclusion: str
    path: str
    date: date
    meaning: str = ""
    display_title: str | None = None
    journal: str | None = None


def _rank(c: Candidate) -> tuple[int, str]:
    return (PRIORITY[c.kind], c.ident)


def choose(candidates: list[Candidate]) -> Candidate | None:
    if not candidates:
        return None
    return min(candidates, key=_rank)


def ranked(candidates: list[Candidate]) -> list[Candidate]:
    """All of a day's candidates in the order the pick is chosen from (G9 #120 lists them during a conference)."""
    return sorted(candidates, key=_rank)


def site_link(origin: str, path: str, source: str | None = None) -> str:
    """A link to a page of the site. `source` adds ?src=, the coarse label the page-view count keeps for the view a
    reader lands on, so the daily report can tell views that came from a LINE message (ADR-0056)."""
    url = f"{origin.rstrip('/')}{path}"
    return f"{url}?{urllib.parse.urlencode({'src': source})}" if source else url


def pick_text(pick: Candidate, origin: str, *, source: str | None = None) -> str:
    """Plain-language single-item briefing for LINE and push: title, key takeaway, clinical meaning, and link."""
    return item_text(pick, origin, detailed=True, source=source)


def item_text(pick: Candidate, origin: str, *, detailed: bool = False, source: str | None = None) -> str:
    """Plain-language summary of one candidate with a direct link, tagged with `source` when given (site_link)."""
    url = site_link(origin, pick.path, source)
    if detailed:
        lines = [pick.title, "", f"重點：{pick.conclusion}"]
        if pick.meaning:
            lines.extend(["", f"臨床意義：{pick.meaning}"])
        lines.extend(["", f"閱讀完整整理：\n{url}"])
        return "\n".join(lines)
    lines = [f"▸ {pick.title}", f"重點：{pick.conclusion}", url]
    return "\n".join(lines)


def _news_meaning(body: Any) -> str:
    if not isinstance(body, list):
        return ""
    for heading in MEANING_HEADINGS:
        for section in body:
            if isinstance(section, dict) and section.get("heading") == heading:
                text = str(section.get("text") or "").strip()
                if text:
                    return text
    return ""


def _paper_copy(row: dict[str, Any]) -> tuple[str, str, str]:
    """Prefers a paper's plain-Chinese summary when present, falling back to regimen + bottom_line."""
    summary = row.get("summary")
    if isinstance(summary, dict):
        title = str(summary.get("title") or "").strip()
        takeaway = str(summary.get("takeaway") or "").strip()
        meaning = str(summary.get("meaning") or "").strip()
        if title and takeaway:
            return title, takeaway, meaning
    return (
        f"{row['regimen']}（{row['journal']} {row['year']}）",
        row["bottom_line"],
        "",
    )


def collect(conn: Connection[Any], day: date) -> list[Candidate]:
    """Published Newsroom events, legacy news, and papers for `day`. An event counts on the Taiwan day GutHub first
    published it, not on its source's date (EVENT_DAY)."""
    return _collect(
        conn,
        "coalesce((e.first_published_at at time zone 'Asia/Taipei')::date, e.published_at) = %(day)s",
        "n.published_at = %(day)s",
        "coalesce(p.review_published_at, p.added_at, p.reviewed_at) = %(day)s",
        {"day": day},
        lambda _row: day,
    )


def collect_window(conn: Connection[Any], since: datetime, until: datetime) -> list[Candidate]:
    """What went public in (since, until]: the LINE morning digest's past 24 hours.

    A Newsroom event counts from when GutHub first published it, not the source's own date, so a Fast Track story
    dated three days back that went up at 07:30 yesterday is still in this morning's window. Legacy news and papers
    only carry a date, so every Taiwan day the window touches is read; the pushed-items record keeps a story the
    previous morning already sent from coming back."""
    first = since.astimezone(TAIPEI).date()
    last = until.astimezone(TAIPEI).date()
    return _collect(
        conn,
        "e.first_published_at > %(since)s and e.first_published_at <= %(until)s",
        "n.published_at between %(first)s and %(last)s",
        "coalesce(p.review_published_at, p.added_at, p.reviewed_at) between %(first)s and %(last)s",
        {"since": since, "until": until, "first": first, "last": last},
        lambda row: row["day"],
    )


def _collect(
    conn: Connection[Any],
    event_where: LiteralString,
    news_where: LiteralString,
    paper_where: LiteralString,
    params: dict[str, Any],
    day_of: Callable[[dict[str, Any]], date],
) -> list[Candidate]:
    cur = conn.cursor(row_factory=dict_row)  # the API pool and the job may hand over connections with any row factory
    events = cur.execute(
        "select e.id, e.category, e.headline, e.what_happened, e.why_it_matters, e.display_title,"
        " e.sources->0->>'publisher' as journal,"
        " coalesce((e.first_published_at at time zone 'Asia/Taipei')::date, e.published_at) as day"
        f" from app.public_news_events e where {event_where} order by e.id",
        params,
    ).fetchall()
    news = cur.execute(
        "select n.id, n.headline, n.dek, n.body, p.bottom_line, n.display_title, p.journal, n.published_at as day"
        f" from app.public_news n join app.public_papers p on p.id = n.paper_id where {news_where}",
        params,
    ).fetchall()
    papers = cur.execute(
        "select p.id, p.slug, p.regimen, p.journal, p.year, p.bottom_line, p.summary, p.display_title,"
        " coalesce(p.review_published_at, p.added_at, p.reviewed_at) as day"
        " from app.public_papers p"
        # A backfilled paper (K19) is listed today but is not new: never the pick or the LINE broadcast.
        f" where {paper_where} and not p.backfill",
        params,
    ).fetchall()
    event_candidates: list[Candidate] = [
        Candidate(
            "regulatory" if r["category"] in ("regulatory", "safety") else "news",
            f"news-event:{r['id']}",
            r["headline"],
            r["what_happened"],
            f"/news/events/{r['id']}/",
            day_of(r),
            r["why_it_matters"],
            r["display_title"],
            r["journal"],
        )
        for r in events
    ]
    paper_candidates: list[Candidate] = []
    for r in papers:
        title, conclusion, meaning = _paper_copy(r)
        paper_candidates.append(
            Candidate(
                "paper",
                r["id"],
                title,
                conclusion,
                f"/papers/{r['slug']}/",
                day_of(r),
                meaning,
                r["display_title"],
                r["journal"],
            )
        )
    return [
        *event_candidates,
        *(
            Candidate(
                "news",
                r["id"],
                plain_headline(r["headline"]),
                str(r.get("dek") or "").strip() or r["bottom_line"],
                f"/news/{r['id']}/",
                day_of(r),
                _news_meaning(r.get("body")),
                r["display_title"],
                r["journal"],
            )
            for r in news
        ),
        *paper_candidates,
    ]


def latest_day(conn: Connection[Any], before: date) -> date | None:
    """The most recent day before `before` on which something was added."""
    row = (
        conn.cursor(row_factory=dict_row)
        .execute(
            "select max(day) as day from ("
            f" select {EVENT_DAY} as day from app.public_news_events where {EVENT_DAY} < %(before)s"
            " union all select published_at as day from app.public_news where published_at < %(before)s"
            " union all select coalesce(review_published_at, added_at, reviewed_at) from app.public_papers"
            "  where coalesce(review_published_at, added_at, reviewed_at) < %(before)s and not backfill) as days",
            {"before": before},
        )
        .fetchone()
    )
    return row["day"] if row else None


@router.get("/daily-brief")
def daily_brief(
    db: Db,
    response: Response,
    day: Annotated[date | None, Query(alias="date")] = None,
) -> dict[str, Any]:
    """Published Newsroom events, legacy news, and papers for `date` (default: today in Taiwan). Empty on quiet days.
    Events are those GutHub first published that day; each keeps its source date as publishedAt."""
    day = day or datetime.now(TAIPEI).date()
    response.headers["Cache-Control"] = PUBLIC_CACHE
    event_rows = db.execute(
        f"select * from app.public_news_events where {EVENT_DAY} = %s order by id",
        (day,),
    ).fetchall()
    news_rows = db.execute(
        "select * from app.public_news where published_at = %s order by id",
        (day,),
    ).fetchall()
    paper_rows = db.execute(
        "select p.id, p.slug, p.topic_key, p.year, p.journal, p.study_type, p.n, p.regimen, p.endpoint, p.result,"
        " p.bottom_line, p.doi, p.source, p.reviewed_at, p.added_at, p.review_status, p.review_published_at, p.summary"
        " from app.public_papers p"
        " where coalesce(p.review_published_at, p.added_at, p.reviewed_at) = %s and not p.backfill"
        " order by p.year desc, p.id",
        (day,),
    ).fetchall()
    degraded_rows = db.execute(
        "select id, name, source_type, degraded, last_success_at, last_error_at"
        " from app.public_news_source_health where degraded = true order by id"
    ).fetchall()
    return {
        "date": day.isoformat(),
        "events": [_news_event(row) for row in event_rows],
        "news": [_news(row) for row in news_rows],
        "papers": _papers(db, paper_rows, include_detail=False) if paper_rows else [],
        "degradedSources": [_source_health(row) for row in degraded_rows],
    }


@router.get("/daily-pick")
def daily_pick(
    db: Db,
    response: Response,
    day: Annotated[date | None, Query(alias="date")] = None,
    recent: bool = False,
) -> dict[str, Any]:
    """The pick for `date` (default: today in Taiwan). With `recent`, a day with nothing new falls back to the latest
    earlier day that had something (the home page always shows one); the pick's own date says which day that was."""
    day = day or datetime.now(TAIPEI).date()
    response.headers["Cache-Control"] = PUBLIC_CACHE
    pick = choose(collect(db, day))
    if pick is None and recent and (earlier := latest_day(db, day)) is not None:
        pick = choose(collect(db, earlier))
    if pick is None:
        return {"date": day.isoformat(), "pick": None}
    return {
        "date": day.isoformat(),
        "pick": {
            "kind": pick.kind,
            "title": pick.title,
            "conclusion": pick.conclusion,
            "url": pick.path,
            "date": pick.date.isoformat(),
            "display_title": pick.display_title,
            "journal": pick.journal,
        },
    }
