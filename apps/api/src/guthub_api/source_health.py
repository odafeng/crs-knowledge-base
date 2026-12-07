"""Alert the admins when a Newsroom direct source goes quiet or keeps failing (ADR-0050).

Every pipeline run (07:30, 12:30 and 18:30 Taipei) ends with a numbers-only summary row (ADR-0048) that lists, per
direct source it polled, whether the fetch worked and how many new candidates it gave. The daily comment-digest job
reads those rows through app.admin_news_source_runs and flags a source for one of two reasons:

- freshness: the source gave no new candidate for longer than its expected interval (EXPECTED_DAYS, else
  DAYS_BY_TYPE). Days are Taipei dates: the evaluation's date minus the date of the latest run in which the source had
  new > 0. A source that never had one is measured from the first summary run that lists it, and its line says so.
  Only `new` counts: baseline items (a source's first poll) and items already known are not new data.
- liveness: the source's last FAILURE_STREAK or more listings, counting back from its latest, all had fetched = 0.
  Only runs that list the source count. A run without per-source entries (collection off, direct setup failed, a run
  that failed before collecting) and a run that never happened neither extend nor break a streak: they say nothing
  about this source, and no_source_items (ADR-0048) already mails a pipeline that fetched nothing for a day.

The sources evaluated are the ones the latest run that listed any source polled. That is the collector's own list
(newsroom.sources.INITIAL_SOURCES with enabled=True); the registry's enabled flag is not used, because the sync never
updates it. A source switched off in code (tw-nhi-tfda) stops being listed and is named nowhere. The inbox (ChatGPT
News Radar) is not a direct source; inbox_unprocessed covers it.

Nothing is evaluated where the Newsroom has never run or its latest run says collection is off. All flagged sources go
in one mail per Taiwan day, a line each, marked 新 when the same check did not hold at the same time the day before
(recomputed from the same history, so no state is kept) and 續 otherwise. No mail when nothing is flagged. The mail is
stored in app.newsroom_alert_mail (alert id source_health) before it is sent, and a retry sends the stored payload
with the same per-day Idempotency-Key. Only today's stored mail is retried: tomorrow's evaluation supersedes it. A mail
carries source ids, Taipei dates and numbers only; a failed send is logged by HTTP status or exception type only, and
nothing here raises into the caller.
"""

import html
import logging
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from guthub_api.daily import TAIPEI
from guthub_api.digest import RESEND_API, SENDER, _send

logger = logging.getLogger("guthub_api.source_health")

ALERT_ID = "source_health"
FAILURE_STREAK = 3  # three runs a day, so about a day of failed fetches
# Runs loaded one by one. Older history is reduced to two dates per source (Source), so the freshness of a source
# quiet for longer is still exact; only a failure streak longer than this is counted from the window's start.
LOOKBACK = timedelta(days=60)

# The longest stretch without a new candidate that is still normal, in Taipei days. A source is flagged once it is
# exceeded: a news source with new data on 12-03 is fine on 12-06 and flagged on 12-07.
DAYS_BY_TYPE = {
    "news": 3,
    "press_release": 3,
    "journal": 7,
    "regulatory": 7,
    "trial_registry": 7,
    "society": 14,
    "guideline": 30,
}
DEFAULT_DAYS = 14  # a source whose type the registry does not know
# Sources whose filter makes new items rare by design, so the type's interval would flag them most days.
EXPECTED_DAYS = {
    # Two FDA feeds, kept only when an item names colorectal or anal cancer: a handful of approvals a year.
    "fda-oncology": 30,
    # The ERAS Society guideline page gains a guideline a few times a year.
    "eras-esge": 60,
}


@dataclass(frozen=True)
class SourceRun:
    """One source's entry in one run's summary row."""

    run_id: str
    source_id: str
    started_at: datetime
    fetched: bool
    new_items: int = 0


@dataclass(frozen=True)
class Source:
    """What the history before the loaded runs says about a source."""

    id: str
    source_type: str | None
    first_seen_at: datetime  # the first summary run that lists it
    last_new_before: datetime | None = None  # the latest run before the loaded window in which it had new > 0


@dataclass(frozen=True)
class Finding:
    source_id: str
    kind: str  # "stale" | "failing"
    since: datetime  # stale: the latest run with new data, or first_seen_at; failing: the streak's first failed run
    days: int = 0  # stale: Taipei days since `since`
    expected_days: int = 0
    never_new: bool = False
    failures: int = 0  # failing: runs in the streak
    new: bool = True  # the same check did not hold a day earlier


def expected_days(source_id: str, source_type: str | None) -> int:
    return EXPECTED_DAYS.get(source_id) or DAYS_BY_TYPE.get(source_type or "", DEFAULT_DAYS)


def _taipei_date(at: datetime) -> date:
    return at.astimezone(TAIPEI).date()


def _stale(source: Source, own: list[SourceRun], at: datetime) -> Finding | None:
    if source.first_seen_at > at:
        return None
    news = [r.started_at for r in own if r.started_at <= at and r.new_items > 0]
    last = max(news) if news else source.last_new_before
    since = last or source.first_seen_at
    days = (_taipei_date(at) - _taipei_date(since)).days
    expected = expected_days(source.id, source.source_type)
    if days <= expected:
        return None
    return Finding(source.id, "stale", since, days=days, expected_days=expected, never_new=last is None)


def _failing(source_id: str, own: list[SourceRun], at: datetime) -> Finding | None:
    streak: list[SourceRun] = []
    for run in reversed([r for r in own if r.started_at <= at]):
        if run.fetched:
            break
        streak.append(run)
    if len(streak) < FAILURE_STREAK:
        return None
    return Finding(source_id, "failing", streak[-1].started_at, failures=len(streak))


def polled(runs: list[SourceRun], now: datetime) -> set[str]:
    """The sources the latest run up to `now` that listed any source polled: the ones evaluated."""
    listed = [r for r in runs if r.started_at <= now]
    if not listed:
        return set()
    latest = max(listed, key=lambda r: (r.started_at, r.run_id)).run_id
    return {r.source_id for r in listed if r.run_id == latest}


def evaluate(sources: list[Source], runs: list[SourceRun], now: datetime) -> list[Finding]:
    """The checks that hold at `now`, by source id, freshness before liveness. `runs` are the loaded window's entries
    in any order; `sources` carry the history before it. Only the sources in polled() are evaluated."""
    evaluated = polled(runs, now)
    runs = sorted(runs, key=lambda r: (r.started_at, r.run_id))
    day_before = now - timedelta(days=1)
    findings: list[Finding] = []
    for source in sorted(sources, key=lambda s: s.id):
        if source.id not in evaluated:
            continue
        own = [r for r in runs if r.source_id == source.id]
        checks = (
            (_stale(source, own, now), _stale(source, own, day_before)),
            (_failing(source.id, own, now), _failing(source.id, own, day_before)),
        )
        for finding, before in checks:
            if finding is not None:
                findings.append(replace(finding, new=before is None))
    return findings


def _at(at: datetime) -> str:
    return at.astimezone(TAIPEI).strftime("%Y-%m-%d %H:%M")


def line(finding: Finding) -> str:
    mark = "【新】" if finding.new else "【續】"
    if finding.kind == "failing":
        return f"{mark}{finding.source_id}: 連續 {finding.failures} 次抓取失敗，自 {_at(finding.since)} 起"
    since = _taipei_date(finding.since).isoformat()
    span = f"（{finding.days} 天，預期 {finding.expected_days} 天內）"
    if finding.never_new:
        return f"{mark}{finding.source_id}: 自紀錄開始（{since}）起無新資料{span}"
    return f"{mark}{finding.source_id}: 仍無新資料，自 {since} 起{span}"


def render(findings: list[Finding], evaluated: int, now: datetime, to: list[str]) -> dict[str, Any]:
    """The alert id, the rule, the evaluation time and a line per flagged check. Source ids, Taipei dates and numbers
    only."""
    flagged = len({f.source_id for f in findings})
    lines = [
        f"alert: {ALERT_ID}",
        f"evaluated_at: {_at(now)} (Asia/Taipei)",
        f"sources_evaluated: {evaluated}",
        f"sources_flagged: {flagged}",
        f"rule: 超過預期天數沒有新資料，或連續 {FAILURE_STREAK} 次以上抓取失敗。【新】昨天同一時間還沒有這項警示",
        "",
        *(line(f) for f in findings),
    ]
    text = "\n".join(lines)
    return {
        "from": SENDER,
        "to": to,
        "subject": f"GutHub｜Newsroom 來源警示 {ALERT_ID}（{flagged} 個來源）",
        "text": text,
        "html": f"<pre>{html.escape(text)}</pre>",
    }


def _load(cur: psycopg.Cursor[dict[str, Any]], now: datetime) -> tuple[list[Source], list[SourceRun]]:
    start = now - LOOKBACK
    sources = [
        Source(r["source_id"], r["source_type"], r["first_seen_at"], r["last_new_before"])
        for r in cur.execute(
            "select source_id, max(source_type) as source_type, min(started_at) as first_seen_at,"
            " max(started_at) filter (where new_items > 0 and started_at <= %s) as last_new_before"
            " from app.admin_news_source_runs where started_at <= %s group by source_id",
            (start, now),
        ).fetchall()
    ]
    runs = [
        SourceRun(str(r["run_id"]), r["source_id"], r["started_at"], r["fetched"], r["new_items"])
        for r in cur.execute(
            "select run_id, source_id, started_at, fetched, new_items from app.admin_news_source_runs"
            " where started_at > %s and started_at <= %s",
            (start, now),
        ).fetchall()
    ]
    return sources, runs


def send_source_health_alerts(
    url: str, api_key: str | None, base: str = RESEND_API, now: datetime | None = None
) -> dict[str, Any]:
    """Evaluate the sources and mail today's findings to the admin accounts, once per Taiwan day; retry today's stored
    mail if it was not accepted yet. Without a key it is a dry run that sends and stores nothing. Never raises: a
    failure is reported by the exception's type only."""
    now = now or datetime.now(UTC)
    day: date = _taipei_date(now)
    try:
        with psycopg.connect(url, autocommit=True) as conn:
            cur = conn.cursor(row_factory=dict_row)
            latest = cur.execute(
                "select status from app.admin_news_run_summaries order by started_at desc, id limit 1"
            ).fetchone()
            if latest is None:
                return {"status": "not-running"}
            if latest["status"] == "disabled":
                return {"status": "disabled"}
            sources, runs = _load(cur, now)
            findings = evaluate(sources, runs, now)
            flagged = len({f.source_id for f in findings})
            stored = cur.execute(
                "select sent_at from app.newsroom_alert_mail where alert_id = %s and day = %s", (ALERT_ID, day)
            ).fetchone()
            if stored is not None and stored["sent_at"] is not None:
                return {"status": "nothing", "flagged": flagged}
            # A mail stored today but not yet accepted is retried as stored, even if nothing is flagged any more:
            # Resend may already have sent it.
            if stored is None and not findings:
                return {"status": "nothing", "flagged": 0}
            if api_key is None:
                return {"status": "dry-run", "flagged": flagged, "retry": stored is not None}
            if stored is None:
                recipients = [r["email"] for r in cur.execute("select email from app.feedback_recipients()").fetchall()]
                if not recipients:
                    return {"status": "no-recipients", "flagged": flagged}
                cur.execute(
                    "insert into app.newsroom_alert_mail (alert_id, day, payload) values (%s, %s, %s)"
                    " on conflict do nothing",
                    (ALERT_ID, day, Jsonb(render(findings, len(polled(runs, now)), now, recipients))),
                )
            # Always send what the table holds, the first time too, so every attempt carries the same body.
            row = cur.execute(
                "select payload, sent_at from app.newsroom_alert_mail where alert_id = %s and day = %s",
                (ALERT_ID, day),
            ).fetchone()
            if row is None or row["sent_at"] is not None:
                return {"status": "nothing", "flagged": flagged}
            try:
                status = _send(base, api_key, f"source-health/{day}", row["payload"])
            except Exception as error:
                logger.warning("source health mail failed error=%s", type(error).__name__)
                return {"status": "failed", "flagged": flagged, "error": type(error).__name__}
            if status != 200:
                logger.warning("source health mail not sent status=%d", status)
                return {"status": "failed", "flagged": flagged, "http_status": status}
            cur.execute(
                "update app.newsroom_alert_mail set sent_at = now() where alert_id = %s and day = %s",
                (ALERT_ID, day),
            )
            return {"status": "sent", "flagged": flagged}
    except Exception as error:
        logger.warning("source health not evaluated error=%s", type(error).__name__)
        return {"status": "failed", "error": type(error).__name__}
