"""What the admins see of the Newsroom pipeline (ADR-0048): the items its checks stopped, and staleness alerts.

The pipeline job (newsroom/pipeline.py) cannot send mail: it has no Resend key. It ends every run with one
numbers-only 'summary' row in app.news_runs. The daily comment-digest job, which already mails new home-page feedback
to the admin accounts, reads those rows through app.admin_news_run_summaries and mails each alert that holds:

- inbox_unprocessed: a run saw inbox batches new to it (or issues it could not parse) and inserted no candidate, though
  not every item was already known.
- no_source_items: no run in the last 24 hours fetched a direct source that listed at least one item.
- no_events_published: no Newsroom event was first published in the last 24 hours, while the latest run had
  NEWSROOM_AUTO_PUBLISH_ENABLED on (off, nothing is meant to be published). The latest run is the newest summary row
  of any age, so a pipeline stopped for days with the flag off stays quiet here and is caught by no_source_items.
- budget_stopped_twice: the draft budget stopped a run for a reason other than the day's MAX_DAILY_DRAFTS being used
  up, in the last 24 hours: two runs in a row stopped on the monthly budget, or the day's first run stopped before
  the day had its drafts. A stop on the daily draft cap is the designed limit and never counts.
- gate_failures: candidates the editorial check or the event gate held or rejected since the last such mail. They are
  listed on /admin/newsroom/; nobody has to approve anything (ADR-0034), the list only shows what did not go out.

Nothing is evaluated where the Newsroom has never run or its latest run says collection is off. Each alert is mailed
at most once per Taiwan day (app.newsroom_alert_mail). The mail is stored before it is sent, and a retry sends the
stored payload with the same per-day Resend Idempotency-Key, so a send that Resend took but never answered is not sent
twice and never meets a 409. A mail carries the alert id and numbers only. A failed send is logged by HTTP status or
exception type only, and never raises into the caller.
"""

import html
import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any

import psycopg
from fastapi import APIRouter, Depends, Response
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from guthub_api.accounts import require_admin
from guthub_api.auth import User
from guthub_api.comments import PRIVATE
from guthub_api.daily import TAIPEI
from guthub_api.db import Conn, get_conn
from guthub_api.digest import RESEND_API, SENDER, _send

router = APIRouter()
logger = logging.getLogger("guthub_api.newsroom_admin")

type Db = Annotated[Conn, Depends(get_conn)]
type Admin = Annotated[User, Depends(require_admin)]

WINDOW = timedelta(hours=24)
HELD_ROUTES = frozenset({"classification_hold", "gate_hold"})
# Every gate_route app.news_candidates allows; the gate-failure mail counts each, after held and rejected (#483).
GATE_ROUTES = ("editorial_reject", "classification_hold", "gate_hold", "gate_reject")
ADMIN_PATH = "/admin/newsroom/"
# The table also stores the reviewer 401 mail (reviewer_alerts.py) and the source health mail (source_health.py),
# which this job neither evaluates nor retries.
ALERT_IDS = ("inbox_unprocessed", "no_source_items", "no_events_published", "budget_stopped_twice", "gate_failures")


# --- the list on /admin/newsroom/ -------------------------------------------------------------------------------------


@router.get("/admin/newsroom/gate-failures")
def list_gate_failures(admin: Admin, db: Db, response: Response) -> dict[str, Any]:
    """The latest 200 candidates the editorial check or the event gate stopped, newest first."""
    response.headers.update(PRIVATE)
    rows = db.execute(
        "select id, source_id, title, canonical_url, event_type, gate_route, rejection_reason, updated_at"
        " from app.admin_news_gate_queue order by updated_at desc, id limit 200"
    ).fetchall()
    return {
        "items": [
            {
                "id": str(row["id"]),
                "sourceId": row["source_id"],
                "title": row["title"],
                "url": row["canonical_url"],
                "eventType": row["event_type"],
                "route": row["gate_route"],
                "reason": row["rejection_reason"],
                "updatedAt": row["updated_at"].isoformat(),
            }
            for row in rows
        ]
    }


# --- alerts -----------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Run:
    """The numbers of one pipeline run's summary row."""

    started_at: datetime
    issues_invalid: int = 0
    issues_with_items: int = 0
    items: int = 0
    items_known: int = 0
    candidates_inserted: int = 0
    sources_fetched: int = 0
    sources_with_items: int = 0
    draft_status: str = "ok"
    published: int = 0
    budget_cap: str = "none"  # monthly | daily_candidates | daily_drafts | none
    drafts_today: int = 0
    auto_publish: bool = True
    no_valid_short_title: int = 0  # stored events left without a short title (#451); no alert reads it
    # Inbox items the candidate age rules skipped (ADR-0054, #464); no alert reads them.
    items_stale: int = 0
    items_undated: int = 0
    items_future: int = 0


@dataclass(frozen=True)
class Alert:
    id: str
    numbers: dict[str, int]


def _inbox_unprocessed(run: Run) -> bool:
    if run.candidates_inserted > 0:
        return False
    return run.issues_invalid > 0 or (run.issues_with_items > 0 and run.items_known < run.items)


def _first_of_day(runs: list[Run]) -> list[bool]:
    """Whether each run is the first of its Taipei day. `runs` reach 48 hours back, so for a run inside the 24-hour
    window every earlier run of its day is in the list."""
    days = [r.started_at.astimezone(TAIPEI).date() for r in runs]
    return [i == 0 or days[i - 1] != day for i, day in enumerate(days)]


def evaluate(
    runs: list[Run],
    *,
    events_published: int,
    held: int,
    rejected: int,
    now: datetime,
    last_auto_publish: bool = True,
    routes: dict[str, int] | None = None,
) -> list[Alert]:
    """The alerts that hold at `now`. `runs` are the summary rows of the last 48 hours, oldest first, so the run just
    before the 24-hour window can still pair with the first one inside it for budget_stopped_twice.
    `last_auto_publish` is the flag of the newest summary row of any age; it decides when no run is that recent.
    `routes` counts the held and rejected candidates by gate_route; given, gate_failures lists each of GATE_ROUTES."""
    since = now - WINDOW
    recent = [r for r in runs if r.started_at > since]
    alerts: list[Alert] = []

    stuck = [r for r in recent if _inbox_unprocessed(r)]
    if stuck:
        last = stuck[-1]
        alerts.append(
            Alert(
                "inbox_unprocessed",
                {
                    "runs": len(stuck),
                    "issues_with_items": last.issues_with_items,
                    "issues_invalid": last.issues_invalid,
                    "items": last.items,
                    "items_known": last.items_known,
                    "candidates_inserted": last.candidates_inserted,
                },
            )
        )

    if not any(r.sources_with_items > 0 for r in recent):
        alerts.append(
            Alert(
                "no_source_items",
                {"runs": len(recent), "sources_fetched": max((r.sources_fetched for r in recent), default=0)},
            )
        )

    # With auto-publish off every passing event stays a draft, so a day without one is expected (ADR-0034). A pipeline
    # that stopped more than 48 hours ago keeps the flag of its last run; no_source_items still reports the stop.
    auto_publish = runs[-1].auto_publish if runs else last_auto_publish
    if events_published == 0 and auto_publish:
        alerts.append(
            Alert(
                "no_events_published",
                {"runs": len(recent), "events_published": 0, "published_by_runs": sum(r.published for r in recent)},
            )
        )

    # A stop on the daily draft cap is the designed limit: budget_for_today counts the drafts of earlier runs, so once
    # one run wrote MAX_DAILY_DRAFTS every later run that day stops at once. Only a budget that ran out counts: two
    # monthly-cap stops in a row, or a first run of the day that stopped before the day had its drafts. A first run
    # can happen only once a day, so it needs no partner.
    streak = monthly = 0
    first_short: list[Run] = []
    for run, first in zip(runs, _first_of_day(runs), strict=True):
        stopped = run.draft_status == "budget_stopped"
        streak = streak + 1 if stopped and run.budget_cap == "monthly" else 0
        if run.started_at > since:
            monthly = max(monthly, streak)
            if stopped and first and run.budget_cap != "daily_drafts":
                first_short.append(run)
    if monthly >= 2 or first_short:
        alerts.append(
            Alert(
                "budget_stopped_twice",
                {
                    "monthly_consecutive_runs": monthly,
                    "first_runs_short": len(first_short),
                    "drafts_today": first_short[-1].drafts_today if first_short else 0,
                    "runs": len(recent),
                },
            )
        )

    if held or rejected:
        numbers = {"held": held, "rejected": rejected}
        if routes is not None:
            numbers |= {route: routes.get(route, 0) for route in GATE_ROUTES}
        alerts.append(Alert("gate_failures", numbers))
    return alerts


def render_alert(alert: Alert, to: list[str], origin: str) -> dict[str, Any]:
    """The alert id and its numbers; the gate-failure mail also names the admin page. Nothing else."""
    lines = [f"alert: {alert.id}", *(f"{key}: {value}" for key, value in alert.numbers.items())]
    if alert.id == "gate_failures":
        lines += ["", f"{origin.rstrip('/')}{ADMIN_PATH}"]
    text = "\n".join(lines)
    return {
        "from": SENDER,
        "to": to,
        "subject": f"GutHub｜Newsroom 警示 {alert.id}",
        "text": text,
        "html": f"<pre>{html.escape(text)}</pre>",
    }


def _runs(cur: psycopg.Cursor[dict[str, Any]], now: datetime) -> list[Run]:
    rows = cur.execute(
        "select started_at, issues_invalid, issues_with_items, items, items_known, candidates_inserted,"
        " sources_fetched, sources_with_items, draft_status, published, budget_cap, drafts_today, auto_publish,"
        " no_valid_short_title, items_stale, items_undated, items_future"
        " from app.admin_news_run_summaries where started_at > %s order by started_at, id",
        (now - 2 * WINDOW,),
    ).fetchall()
    return [Run(**row) for row in rows]


def _count(cur: psycopg.Cursor[dict[str, Any]], query: Any, params: tuple[Any, ...]) -> int:
    row = cur.execute(query, params).fetchone()
    return int(row["n"]) if row else 0


def send_newsroom_alerts(
    url: str, origin: str, api_key: str | None, base: str = RESEND_API, now: datetime | None = None
) -> dict[str, Any]:
    """Evaluate the alerts and mail the ones not mailed yet today to the admin accounts. Without a key it is a dry run
    that sends and records nothing. Never raises: any failure is reported by the exception's type only."""
    now = now or datetime.now(UTC)
    day: date = now.astimezone(TAIPEI).date()
    try:
        with psycopg.connect(url, autocommit=True) as conn:
            cur = conn.cursor(row_factory=dict_row)
            latest = cur.execute(
                "select status, auto_publish from app.admin_news_run_summaries order by started_at desc, id limit 1"
            ).fetchone()
            if latest is None:
                return {"status": "not-running"}
            if latest["status"] == "disabled":
                return {"status": "disabled"}
            # The gate window ends at a cutoff taken before the query. Its mail stores the cutoff, and once that mail
            # is sent the next window starts there, so a candidate stopped while this job runs is counted next time.
            # The window reads gated_at, the time the candidate was stopped (#552), not updated_at: a held candidate
            # that only gets another outlet URL moves updated_at but was not stopped again. A NULL gated_at (a row
            # from before #552) is never counted.
            cutoff = cur.execute("select now() as at").fetchone()
            assert cutoff is not None
            last_gate = cur.execute(
                "select max(cutoff) as at from app.newsroom_alert_mail"
                " where alert_id = 'gate_failures' and sent_at is not null"
            ).fetchone()
            gate_since = (last_gate or {}).get("at") or now - WINDOW
            gate = cur.execute(
                "select count(*) filter (where gate_route = any(%s)) as held,"
                " count(*) filter (where not gate_route = any(%s)) as rejected,"
                " count(*) filter (where gate_route = 'editorial_reject') as editorial_reject,"
                " count(*) filter (where gate_route = 'classification_hold') as classification_hold,"
                " count(*) filter (where gate_route = 'gate_hold') as gate_hold,"
                " count(*) filter (where gate_route = 'gate_reject') as gate_reject"
                " from app.admin_news_gate_queue where gated_at > %s and gated_at <= %s",
                (list(HELD_ROUTES), list(HELD_ROUTES), gate_since, cutoff["at"]),
            ).fetchone()
            alerts = evaluate(
                _runs(cur, now),
                events_published=_count(
                    cur,
                    "select count(*) as n from app.public_news_events where first_published_at > %s",
                    (now - WINDOW,),
                ),
                held=int(gate["held"]) if gate else 0,
                rejected=int(gate["rejected"]) if gate else 0,
                now=now,
                last_auto_publish=latest["auto_publish"],
                routes={route: int(gate[route]) for route in GATE_ROUTES} if gate else None,
            )
            ids = [a.id for a in alerts]
            today = {
                r["alert_id"]: r["sent_at"]
                for r in cur.execute(
                    "select alert_id, sent_at from app.newsroom_alert_mail where day = %s and alert_id = any(%s)",
                    (day, list(ALERT_IDS)),
                ).fetchall()
            }
            # A mail stored today but not yet accepted is retried as stored, even if its alert no longer holds: Resend
            # may already have sent it.
            retry = [alert_id for alert_id, sent_at in today.items() if sent_at is None]
            new = [a for a in alerts if a.id not in today]
            if not retry and not new:
                return {"status": "nothing", "alerts": ids}
            if api_key is None:
                return {"status": "dry-run", "alerts": ids, "pending": [*retry, *(a.id for a in new)]}
            if new:
                recipients = [r["email"] for r in cur.execute("select email from app.feedback_recipients()").fetchall()]
                if not recipients:
                    if not retry:
                        return {"status": "no-recipients", "alerts": ids}
                    new = []
                for alert in new:
                    cur.execute(
                        "insert into app.newsroom_alert_mail (alert_id, day, payload, cutoff) values (%s, %s, %s, %s)"
                        " on conflict do nothing",
                        (
                            alert.id,
                            day,
                            Jsonb(render_alert(alert, recipients, origin)),
                            cutoff["at"] if alert.id == "gate_failures" else None,
                        ),
                    )
            sent: list[str] = []
            failed: list[str] = []
            for alert_id in [*retry, *(a.id for a in new)]:
                # Always send what the table holds, the first time too, so every attempt carries the same body.
                stored = cur.execute(
                    "select payload, sent_at from app.newsroom_alert_mail where alert_id = %s and day = %s",
                    (alert_id, day),
                ).fetchone()
                if stored is None or stored["sent_at"] is not None:
                    continue
                try:
                    status = _send(base, api_key, f"newsroom-alert/{alert_id}/{day}", stored["payload"])
                except Exception as error:
                    logger.warning("newsroom alert mail failed", extra={"error": type(error).__name__})
                    failed.append(alert_id)
                    continue
                if status != 200:
                    logger.warning("newsroom alert mail not sent", extra={"status": status})
                    failed.append(alert_id)
                    continue
                cur.execute(
                    "update app.newsroom_alert_mail set sent_at = now() where alert_id = %s and day = %s",
                    (alert_id, day),
                )
                sent.append(alert_id)
            return {"status": "failed" if failed else "sent", "alerts": ids, "sent": sent, "failed": failed}
    except Exception as error:
        logger.warning("newsroom alerts not evaluated", extra={"error": type(error).__name__})
        return {"status": "failed", "error": type(error).__name__}
