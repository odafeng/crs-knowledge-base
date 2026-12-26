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

A freshness finding becomes the info kind `filtered` (#551) when the source is one of FILTERED_INFO_SOURCES (onclive,
targetedonc, prnewswire-health) and its last FAILURE_STREAK listings up to the evaluation time were all filtered
(all_filtered): fetched, raw > 0, parsed 0, and every raw item dropped by a content rule (CONTENT_RULES), the dropped
counts adding up to raw exactly. That is a general-oncology feed that merely had no colorectal item, not a broken one.
Only those sources: for any other (cancernetwork, journals-online-first, ...) an all-filtered streak stays a stale
alert, so a broken query there is never silenced. An info finding is logged (source id and numbers only), never
mailed, never stored and never counted as flagged; send_source_health_alerts returns its source ids under "info".
Anything short of that (fewer listings, raw 0, no or old counts, counts that do not add up, an invalid item) keeps the
freshness rule as is.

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

A third check, date_blocked (#618), flags a direct source, or the inbox, whose whole batch the candidate date rules
(stale, undated, future; ADR-0052, ADR-0054) blocked in its last DATE_BLOCK_STREAK listings in a row, so a source whose
timestamps broke or a feed that silently stopped updating is not silent. The date thresholds themselves are not changed.

- Direct source, one listing (a summary run that lists the source): fetched, at least one item skipped by a date rule
  (stale_items + undated_items + future_items > 0), and no item got past the date rules (new_items + baseline_items +
  known_items = 0). future counts: a date too far ahead is a date rule like the other two, and it is the one a broken
  clock or a feed stamping "tomorrow" produces. Not blocked: a failed fetch (fetched = 0, the liveness check's
  business), an empty response, a response whose items the content filters all dropped (parsed 0, no date count), a
  batch where any item passed the date rules even if it was baseline or already known, and a row written before the
  skip counts existed (they read as 0).
- Inbox, one listing (every summary run): the run's intake kept no item past the date rules (items = 0, the count of
  items after the date rules and merging) and at least one inbox item was skipped by a date rule (items_stale +
  items_undated + items_future > 0). A run with no new inbox batch, an empty batch, or a batch whose items all passed
  (even if already known) has no skip count and is not blocked. A failed run whose intake never finished reads as 0
  everywhere and is not blocked.
- Consecutive: only listings count, as for liveness. A run that does not list the source (collection off, direct setup
  failed, a run that failed before collecting) neither extends nor breaks the streak. Any listing that is not blocked
  breaks it, a failed fetch included. The check holds when the trailing streak of blocked listings is at least
  DATE_BLOCK_STREAK. Direct sources are checked only if the latest run that listed any source polled them, like the
  other checks; the inbox is checked on every evaluation.
- The finding goes in the same once-a-day source_health mail, with the same stored payload and retry, as a line with
  the source id (or "inbox"), the streak length, its first run's Taipei time and the latest listing's skip counts.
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
    # General-oncology news and press releases, kept only when an item is about colorectal cancer: most days have
    # none, and three quiet weeks are still normal (#551).
    "onclive": 21,
    "targetedonc": 21,
    "prnewswire-health": 21,
}
# The only sources whose all-filtered streak is logged as info instead of mailed as stale (#551); others keep alerting.
FILTERED_INFO_SOURCES = frozenset({"onclive", "targetedonc", "prnewswire-health"})
# The drop reasons (newsroom.sources.DROP_REASONS) that are the parser's content filters. `invalid` (no title, no https
# link, no body) is not one: items arriving broken is a fault, so it never turns a finding into info.
CONTENT_RULES = frozenset({"not_crc", "not_research", "no_abstract"})
DATE_BLOCK_STREAK = 2  # #618: listings in a row whose whole batch the date rules blocked
INBOX = "inbox"  # the line label of the inbox (ChatGPT News Radar), which is not a direct source


@dataclass(frozen=True)
class SourceRun:
    """One source's entry in one run's summary row. raw and dropped are None where the row has no such count (rows from
    before #452 and #551, and sources whose parser does not count drops)."""

    run_id: str
    source_id: str
    started_at: datetime
    fetched: bool
    new_items: int = 0
    parsed: int = 0
    raw: int | None = None
    dropped: dict[str, int] | None = None
    # #464/#618: items the date rules skipped. 0 where the row has no such count (rows from before #463).
    stale_items: int = 0
    undated_items: int = 0
    future_items: int = 0
    baseline_items: int = 0
    known_items: int = 0


@dataclass(frozen=True)
class InboxRun:
    """The inbox's intake counts of one summary run (#618). items counts the items that got past the date rules."""

    run_id: str
    started_at: datetime
    items: int = 0
    items_stale: int = 0
    items_undated: int = 0
    items_future: int = 0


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
    # "stale" | "failing" | "filtered" (info: a stale finding whose last listings were all filtered)
    # | "date_blocked" (#618)
    kind: str
    since: datetime  # stale: the latest run with new data, or first_seen_at; failing: the streak's first failed run
    days: int = 0  # stale: Taipei days since `since`
    expected_days: int = 0
    never_new: bool = False
    failures: int = 0  # failing: runs in the streak
    new: bool = True  # the same check did not hold a day earlier
    blocked: int = 0  # date_blocked: listings in the trailing streak
    skipped: tuple[int, int, int] = (0, 0, 0)  # date_blocked: the latest listing's stale, undated and future counts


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


def all_filtered(run: SourceRun) -> bool:
    """The run fetched the source, its response held items, and the parser's content rules dropped every one of them:
    the dropped counts add up to raw and none of them is a fault (#551)."""
    return (
        run.fetched
        and run.raw is not None
        and run.raw > 0
        and run.parsed == 0
        and run.dropped is not None
        and sum(run.dropped.values()) == run.raw
        and all(reason in CONTENT_RULES for reason, count in run.dropped.items() if count > 0)
    )


def _freshness(source: Source, own: list[SourceRun], at: datetime) -> Finding | None:
    """The stale finding, as info (`filtered`) when the source is in FILTERED_INFO_SOURCES and its last FAILURE_STREAK
    listings up to `at` were all filtered."""
    finding = _stale(source, own, at)
    last = [r for r in own if r.started_at <= at][-FAILURE_STREAK:]
    if (
        finding is not None
        and source.id in FILTERED_INFO_SOURCES
        and len(last) == FAILURE_STREAK
        and all(all_filtered(r) for r in last)
    ):
        return replace(finding, kind="filtered")
    return finding


def _failing(source_id: str, own: list[SourceRun], at: datetime) -> Finding | None:
    streak: list[SourceRun] = []
    for run in reversed([r for r in own if r.started_at <= at]):
        if run.fetched:
            break
        streak.append(run)
    if len(streak) < FAILURE_STREAK:
        return None
    return Finding(source_id, "failing", streak[-1].started_at, failures=len(streak))


def source_date_blocked(run: SourceRun) -> bool:
    """The listing fetched the source, a date rule skipped at least one of its items, and no item got past the date
    rules (none became new, baseline or known) (#618)."""
    skipped = run.stale_items + run.undated_items + run.future_items
    advanced = run.new_items + run.baseline_items + run.known_items
    return run.fetched and skipped > 0 and advanced == 0


def inbox_date_blocked(run: InboxRun) -> bool:
    """The run's inbox intake kept no item past the date rules and a date rule skipped at least one (#618)."""
    return run.items == 0 and run.items_stale + run.items_undated + run.items_future > 0


def _trailing(flags: list[bool]) -> int:
    n = 0
    for flag in reversed(flags):
        if not flag:
            break
        n += 1
    return n


def _date_blocked_source(source_id: str, own: list[SourceRun], at: datetime) -> Finding | None:
    listed = [r for r in own if r.started_at <= at]
    streak = _trailing([source_date_blocked(r) for r in listed])
    if streak < DATE_BLOCK_STREAK:
        return None
    last = listed[-1]
    return Finding(
        source_id,
        "date_blocked",
        listed[-streak].started_at,
        blocked=streak,
        skipped=(last.stale_items, last.undated_items, last.future_items),
    )


def _date_blocked_inbox(inbox: list[InboxRun], at: datetime) -> Finding | None:
    listed = sorted((r for r in inbox if r.started_at <= at), key=lambda r: (r.started_at, r.run_id))
    streak = _trailing([inbox_date_blocked(r) for r in listed])
    if streak < DATE_BLOCK_STREAK:
        return None
    last = listed[-1]
    return Finding(
        INBOX,
        "date_blocked",
        listed[-streak].started_at,
        blocked=streak,
        skipped=(last.items_stale, last.items_undated, last.items_future),
    )


def polled(runs: list[SourceRun], now: datetime) -> set[str]:
    """The sources the latest run up to `now` that listed any source polled: the ones evaluated."""
    listed = [r for r in runs if r.started_at <= now]
    if not listed:
        return set()
    latest = max(listed, key=lambda r: (r.started_at, r.run_id)).run_id
    return {r.source_id for r in listed if r.run_id == latest}


def evaluate(
    sources: list[Source], runs: list[SourceRun], now: datetime, inbox: list[InboxRun] | None = None
) -> list[Finding]:
    """The checks that hold at `now`, by source id, freshness before liveness, then date_blocked (#618). `runs` are the
    loaded window's entries in any order; `sources` carry the history before it. Only the sources in polled() are
    evaluated. `inbox` holds the summary runs' inbox counts; the inbox is checked after the sources."""
    evaluated = polled(runs, now)
    runs = sorted(runs, key=lambda r: (r.started_at, r.run_id))
    day_before = now - timedelta(days=1)
    findings: list[Finding] = []
    for source in sorted(sources, key=lambda s: s.id):
        if source.id not in evaluated:
            continue
        own = [r for r in runs if r.source_id == source.id]
        checks = (
            (_freshness(source, own, now), _freshness(source, own, day_before)),
            (_failing(source.id, own, now), _failing(source.id, own, day_before)),
            (_date_blocked_source(source.id, own, now), _date_blocked_source(source.id, own, day_before)),
        )
        for finding, before in checks:
            if finding is not None:
                # A stale alert that was only info a day earlier was not mailed then, so it is new.
                findings.append(replace(finding, new=before is None or before.kind != finding.kind))
    if inbox:
        finding = _date_blocked_inbox(inbox, now)
        if finding is not None:
            findings.append(replace(finding, new=_date_blocked_inbox(inbox, day_before) is None))
    return findings


def _at(at: datetime) -> str:
    return at.astimezone(TAIPEI).strftime("%Y-%m-%d %H:%M")


def line(finding: Finding) -> str:
    mark = "【新】" if finding.new else "【續】"
    if finding.kind == "failing":
        return f"{mark}{finding.source_id}: 連續 {finding.failures} 次抓取失敗，自 {_at(finding.since)} 起"
    if finding.kind == "date_blocked":
        stale, undated, future = finding.skipped
        return (
            f"{mark}{finding.source_id}: 連續 {finding.blocked} 次整批被日期規則擋下，自 {_at(finding.since)} 起"
            f"（最近一次 stale {stale}、undated {undated}、future {future}）"
        )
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
        f"rule: 超過預期天數沒有新資料，或連續 {FAILURE_STREAK} 次以上抓取失敗、或連續 {DATE_BLOCK_STREAK} 次整批被日期規則擋下。【新】昨天同一時間還沒有這項警示",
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


def _load(cur: psycopg.Cursor[dict[str, Any]], now: datetime) -> tuple[list[Source], list[SourceRun], list[InboxRun]]:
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
        SourceRun(
            str(r["run_id"]),
            r["source_id"],
            r["started_at"],
            r["fetched"],
            r["new_items"],
            r["parsed_items"],
            r["raw_items"],
            r["dropped"],
            r["stale_items"],
            r["undated_items"],
            r["future_items"],
            r["baseline_items"],
            r["known_items"],
        )
        for r in cur.execute(
            "select run_id, source_id, started_at, fetched, new_items, parsed_items, raw_items, dropped,"
            " baseline_items, known_items, stale_items, undated_items, future_items"
            " from app.admin_news_source_runs where started_at > %s and started_at <= %s",
            (start, now),
        ).fetchall()
    ]
    inbox = [
        InboxRun(str(r["id"]), r["started_at"], r["items"], r["items_stale"], r["items_undated"], r["items_future"])
        for r in cur.execute(
            "select id, started_at, items, items_stale, items_undated, items_future"
            " from app.admin_news_run_summaries where started_at > %s and started_at <= %s",
            (start, now),
        ).fetchall()
    ]
    return sources, runs, inbox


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
            sources, runs, inbox = _load(cur, now)
            evaluated = evaluate(sources, runs, now, inbox)
            # Info findings are only logged: never mailed, stored or counted as flagged (#551).
            for f in evaluated:
                if f.kind == "filtered":
                    logger.info(
                        "source health filtered source=%s days=%d expected_days=%d runs=%d",
                        f.source_id,
                        f.days,
                        f.expected_days,
                        FAILURE_STREAK,
                    )
            info = sorted({f.source_id for f in evaluated if f.kind == "filtered"})
            findings = [f for f in evaluated if f.kind != "filtered"]
            flagged = len({f.source_id for f in findings})
            stored = cur.execute(
                "select sent_at from app.newsroom_alert_mail where alert_id = %s and day = %s", (ALERT_ID, day)
            ).fetchone()
            if stored is not None and stored["sent_at"] is not None:
                return {"status": "nothing", "flagged": flagged, "info": info}
            # A mail stored today but not yet accepted is retried as stored, even if nothing is flagged any more:
            # Resend may already have sent it.
            if stored is None and not findings:
                return {"status": "nothing", "flagged": 0, "info": info}
            if api_key is None:
                return {"status": "dry-run", "flagged": flagged, "retry": stored is not None, "info": info}
            if stored is None:
                recipients = [r["email"] for r in cur.execute("select email from app.feedback_recipients()").fetchall()]
                if not recipients:
                    return {"status": "no-recipients", "flagged": flagged, "info": info}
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
                return {"status": "nothing", "flagged": flagged, "info": info}
            try:
                status = _send(base, api_key, f"source-health/{day}", row["payload"])
            except Exception as error:
                logger.warning("source health mail failed error=%s", type(error).__name__)
                return {"status": "failed", "flagged": flagged, "error": type(error).__name__, "info": info}
            if status != 200:
                logger.warning("source health mail not sent status=%d", status)
                return {"status": "failed", "flagged": flagged, "http_status": status, "info": info}
            cur.execute(
                "update app.newsroom_alert_mail set sent_at = now() where alert_id = %s and day = %s",
                (ALERT_ID, day),
            )
            return {"status": "sent", "flagged": flagged, "info": info}
    except Exception as error:
        logger.warning("source health not evaluated error=%s", type(error).__name__)
        return {"status": "failed", "error": type(error).__name__}
