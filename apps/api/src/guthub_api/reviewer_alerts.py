"""Alert the admins when one source keeps getting 401 on the reviewer token route (ADR-0022, reviewer token).

A source is the caller as Cloud Run saw it (semantic.client_key: the last X-Forwarded-For entry, IPv6 per /64), kept
only as an HMAC-SHA256 under a key derived from the configured reviewer token. The route answers 401 only while that
token is set, so the key exists whenever there is something to record, and no new secret is needed. The presented
token, any part of it and the request headers are never stored, logged or mailed. Rotating the token (every 90 days)
changes the key: a streak that spans the redeploy starts again under the new hash, and that source can be alerted once
more on the day of the rotation.

The rule: an alert is due when a source's last five 401s, with no accepted token from it in between, all fall within
15 minutes (the newest at most 15 minutes after the oldest of the five). An accepted token deletes the source's row,
so its count starts again. Each source is alerted at most once per Taiwan day (app.reviewer_auth_alerts).

Recording happens in the request, after the 401 is decided and without changing it: a database error is logged by
its exception type only, and the 401 goes out as before. It never waits for the shared connection pool (db.py, at
most 10): it records only while no other recording runs in the process (RECORDERS) and the pool has an idle connection
with no request waiting for one, and otherwise skips. The one wait left is RACE_TIMEOUT, when another thread takes that
idle connection between the check and the checkout. An accepted token's reset is skipped the same way. Skips are
logged as numbers only, at most once a minute (SKIP_LOG_EVERY).

Skips are also counted for the daily mail, so a busy pool or a full table cannot hide a source silently. A skip has no
connection to write with, so the process keeps it in memory and the next recording that gets a connection adds every
pending count to app.reviewer_auth_skips with the same checkout (FLUSH), and so does the app's shutdown. Each process
writes only its own row (WRITER), so instances never contend for a row and their counts add up in the job. Counts are
lost only if the process dies without a graceful shutdown before any later recording got a connection. The one row lock
a flush can meet is the daily job's reset of that row, so the flush runs in a transaction of its own, after the 401's
has committed, under SET LOCAL lock_timeout: FLUSH_LOCK_TIMEOUT in a request, SHUTDOWN_LOCK_TIMEOUT at shutdown. On a
lock timeout (or any error) that transaction alone rolls back and the counts stay pending; the 401 stays counted, and
the setting ends with the transaction, so the pooled connection goes back without it.

The counter table is bounded on write: a new source is tracked only while fewer than MAX_SOURCES are. At the cap, rows
untouched for a day (the oldest first, at most EVICT_BATCH, rows another recording holds skipped) are evicted to make
room; if there are none, the new source is not tracked and counted as at_cap, and sources already tracked keep
counting. Below the cap the daily job prunes stale rows. The API does not send the mail. The daily comment-digest job
(maintenance.py) mails every alert not mailed yet to the admin accounts, at most one mail per Taiwan day, with the
stored-payload pattern of the Newsroom alerts (app.newsroom_alert_mail, alert id reviewer_auth_failures): the mail is
stored before it is sent and every retry sends that payload. So the alert is not immediate; it comes with the 07:30
mail, and nothing is sent where that job is off (COMMENT_DIGEST_ENABLED). A mail carries the alert id, the threshold,
the skip counts since the previous mail, and per source its 12-character hash prefix, its count of consecutive 401s
and the window. Skipped 401s or sources at the cap are worth a mail of their own even with no source alerted. Logs
carry numbers and the hash prefix only.
"""

import hashlib
import hmac
import html
import logging
import threading
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from time import monotonic
from typing import TYPE_CHECKING, Any, LiteralString
from uuid import uuid4

import psycopg
from fastapi import Request
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import PoolTimeout

from guthub_api.daily import TAIPEI
from guthub_api.db import Conn
from guthub_api.digest import RESEND_API, SENDER, _send
from guthub_api.semantic import client_key

if TYPE_CHECKING:
    from psycopg_pool import ConnectionPool

logger = logging.getLogger("guthub_api.reviewer_alerts")

ALERT_ID = "reviewer_auth_failures"
ROUTE = "GET /api/v1/admin/surgeon-reviewer/queue"
THRESHOLD = 5
WINDOW = timedelta(minutes=15)
PREFIX = 12  # hex characters of the source hash shown in a mail or a log line
KEEP_SOURCES = timedelta(days=1)  # a source untouched this long has no streak left to finish
KEEP_ALERTS = timedelta(days=30)
RETRY_DAYS = 7  # an unsent mail is retried as stored for this many days
LISTED = 20  # sources listed in one mail; the rest are counted
RECORDERS = 1  # recordings at once per process, so they never hold more than this many of the pool's connections
RACE_TIMEOUT = 0.01  # seconds, only if another thread takes the idle connection between the check and the checkout
SKIP_LOG_EVERY = 60.0  # seconds between two log lines counting skipped recordings
MAX_SOURCES = 1000  # sources tracked at once; beyond this a new source needs a stale row to evict
EVICT_BATCH = 100  # stale rows evicted at most, when a new source finds the table full
SHUTDOWN_TIMEOUT = 1.0  # seconds the shutdown waits for a connection to save the pending skip counts
# How long a flush waits for a row lock (the daily job resetting this row) before it leaves the counts pending.
FLUSH_LOCK_TIMEOUT = "set local lock_timeout = '10ms'"  # in a request, which is never held up for longer
SHUTDOWN_LOCK_TIMEOUT = "set local lock_timeout = '1s'"  # at shutdown, no request waiting, its last chance
REASONS = ("busy_401", "busy_200", "at_cap")
WRITER = uuid4()  # this process's row in app.reviewer_auth_skips: random, so it says nothing about the host
CONTEXT = b"guthub/reviewer-401-source/v1"


def source_key(configured_token: str) -> bytes:
    """The HMAC key for sources: derived from the configured token under its own label, so the token itself is never
    the key of anything stored."""
    return hmac.new(configured_token.encode(), CONTEXT, hashlib.sha256).digest()


def source_hash(key: bytes, request: Request) -> bytes:
    return hmac.new(key, client_key(request).encode(), hashlib.sha256).digest()


def prefix(source: bytes) -> str:
    return source.hex()[:PREFIX]


def due(recent: list[datetime]) -> bool:
    """Whether the last THRESHOLD 401s of a streak fall within WINDOW. Order does not matter: two instances' clocks
    may disagree by a little."""
    last = recent[-THRESHOLD:]
    return len(last) == THRESHOLD and max(last) - min(last) <= WINDOW


# A source already tracked: one statement, so 401s from it on different instances cannot lose each other. The row
# keeps the times of the last five.
BUMP = (
    "update app.reviewer_auth_failures as f set"
    " recent = (array_append(f.recent, %(now)s::timestamptz))[greatest(1, cardinality(f.recent) - 3):],"
    " failures = f.failures + 1, updated_at = %(now)s"
    " where f.source_hash = %(source)s"
    " returning recent, failures"
)
# At the cap: a bounded batch of rows untouched for a day, oldest first, through the updated_at index. Rows another
# recording has locked are skipped, never waited for. The victims are picked once, in a materialized CTE: as an
# `in (subquery)`, the planner may run the subquery again for every row of a nested-loop semi join, and each run skips
# the rows this delete already removed and locks the next batch, so far more than the limit would go.
EVICT = (
    "with stale as materialized ("
    " select source_hash from app.reviewer_auth_failures where updated_at < %(cutoff)s"
    " order by updated_at limit %(limit)s for update skip locked)"
    " delete from app.reviewer_auth_failures as f using stale where f.source_hash = stale.source_hash"
)
# Whether MAX_SOURCES are tracked: reads at most that many rows, never the whole table.
TRACKED = "select count(*) as n from (select 1 from app.reviewer_auth_failures limit %(cap)s) as t"
# A new source, or one another instance added since BUMP: the upsert keeps both 401s.
FAIL = (
    "insert into app.reviewer_auth_failures as f (source_hash, recent, failures, updated_at)"
    " values (%(source)s, array[%(now)s::timestamptz], 1, %(now)s)"
    " on conflict (source_hash) do update set"
    " recent = (array_append(f.recent, %(now)s::timestamptz))[greatest(1, cardinality(f.recent) - 3):],"
    " failures = f.failures + 1, updated_at = %(now)s"
    " returning recent, failures"
)
ALERT = (
    "insert into app.reviewer_auth_alerts as a (source_hash, day, failures, first_at, last_at)"
    " values (%(source)s, %(day)s, %(failures)s, %(first)s, %(last)s)"
    " on conflict (source_hash, day) do update set"
    " failures = greatest(a.failures, excluded.failures), last_at = greatest(a.last_at, excluded.last_at)"
    " returning (xmax = 0) as inserted"
)
# This process's pending skip counts, added to its own row.
FLUSH = (
    "insert into app.reviewer_auth_skips as s (writer, busy_401, busy_200, at_cap)"
    " values (%(writer)s, %(busy_401)s, %(busy_200)s, %(at_cap)s)"
    " on conflict (writer) do update set busy_401 = s.busy_401 + excluded.busy_401,"
    " busy_200 = s.busy_200 + excluded.busy_200, at_cap = s.at_cap + excluded.at_cap"
)
SKIPPED = (
    "select coalesce(sum(busy_401), 0)::bigint as busy_401, coalesce(sum(busy_200), 0)::bigint as busy_200,"
    " coalesce(sum(at_cap), 0)::bigint as at_cap from app.reviewer_auth_skips"
)
# Every instance's counts, read and reset at once: run only in the transaction that stores the mail carrying them.
TAKE_SKIPPED = (
    "with taken as (delete from app.reviewer_auth_skips returning busy_401, busy_200, at_cap)"
    " select coalesce(sum(busy_401), 0)::bigint as busy_401, coalesce(sum(busy_200), 0)::bigint as busy_200,"
    " coalesce(sum(at_cap), 0)::bigint as at_cap from taken"
)


def record_failure(conn: Conn, source: bytes, now: datetime) -> tuple[int, bool] | None:
    """Count one 401 from `source` at `now`. Returns its consecutive 401s and whether this one made the day's alert, or
    None when `source` is new, MAX_SOURCES are tracked already and none of them is a day stale, so it is not tracked."""
    with conn.transaction():
        row = conn.execute(BUMP, {"source": source, "now": now}).fetchone()
        if row is None:
            tracked = conn.execute(TRACKED, {"cap": MAX_SOURCES}).fetchone()
            if tracked is not None and tracked["n"] >= MAX_SOURCES:
                evicted = conn.execute(EVICT, {"cutoff": now - KEEP_SOURCES, "limit": EVICT_BATCH}).rowcount
                if evicted < 1:
                    return None
            row = conn.execute(FAIL, {"source": source, "now": now}).fetchone()
            assert row is not None
        recent: list[datetime] = row["recent"]
        if not due(recent):
            return row["failures"], False
        window = recent[-THRESHOLD:]
        alert = conn.execute(
            ALERT,
            {
                "source": source,
                "day": now.astimezone(TAIPEI).date(),
                "failures": row["failures"],
                "first": min(window),
                "last": max(window),
            },
        ).fetchone()
        return row["failures"], bool(alert and alert["inserted"])


def record_success(conn: Conn, source: bytes) -> None:
    """An accepted token ends the source's streak."""
    conn.execute("delete from app.reviewer_auth_failures where source_hash = %s", (source,))


class _Skips:
    """Skipped recordings, counted twice: since the last log line, logged at most once every SKIP_LOG_EVERY seconds
    (counts only, so a flood cannot flood the log), and since the last flush to app.reviewer_auth_skips (pending)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.counts: Counter[str] = Counter()
        self.pending: Counter[str] = Counter()
        self.logged_at: float | None = None

    def add(self, reason: str) -> None:
        with self.lock:
            self.counts[reason] += 1
            self.pending[reason] += 1
            now = monotonic()
            if self.logged_at is not None and now - self.logged_at < SKIP_LOG_EVERY:
                return
            counts, self.counts, self.logged_at = self.counts, Counter(), now
        logger.warning(
            "reviewer 401 recording skipped busy_401=%d busy_200=%d at_cap=%d",
            counts["busy_401"],
            counts["busy_200"],
            counts["at_cap"],
        )

    def take(self) -> Counter[str]:
        with self.lock:
            pending, self.pending = self.pending, Counter()
        return pending

    def restore(self, pending: Counter[str]) -> None:
        with self.lock:
            self.pending.update(pending)


_skips = _Skips()
_recorders = threading.BoundedSemaphore(RECORDERS)


def _flush(conn: Conn, lock_timeout: LiteralString = FLUSH_LOCK_TIMEOUT) -> None:
    """Add the pending skip counts to this process's row, on a connection a recording already holds, in a transaction
    of its own that waits at most `lock_timeout` for the row. Nothing when nothing is pending. On failure, a lock
    timeout included, that transaction rolls back and the counts stay pending for the next connection."""
    pending = _skips.take()
    if not pending:
        return
    try:
        # The pool's connections are autocommit, so this is BEGIN ... COMMIT: SET LOCAL ends with it.
        with conn.transaction():
            conn.execute(lock_timeout)
            conn.execute(FLUSH, {"writer": WRITER, **{reason: pending[reason] for reason in REASONS}})
    except Exception as error:
        _skips.restore(pending)
        logger.warning("reviewer 401 skip counts not saved error=%s", type(error).__name__)


def flush_at_shutdown(pool: "ConnectionPool[Conn] | None") -> None:
    """Save the pending skip counts before the pool closes, so a graceful shutdown loses none. No request is waiting
    any more; it still waits at most SHUTDOWN_TIMEOUT. Never raises."""
    if pool is None or not _skips.pending:
        return
    try:
        with pool.connection(timeout=SHUTDOWN_TIMEOUT) as conn:
            _flush(conn, SHUTDOWN_LOCK_TIMEOUT)
    except Exception as error:
        logger.warning("reviewer 401 skip counts not saved at shutdown error=%s", type(error).__name__)


def _idle(pool: "ConnectionPool[Conn]") -> bool:
    """Whether the pool can lend a connection right now without anyone waiting for it."""
    stats = pool.get_stats()
    return stats.get("pool_available", 0) > 0 and stats.get("requests_waiting", 0) == 0


def _record(request: Request, status: int) -> None:
    pool: ConnectionPool[Conn] | None = request.app.state.pool
    token = request.app.state.settings.reviewer_token
    if pool is None or token is None:
        return
    busy = f"busy_{status}"
    if not _recorders.acquire(blocking=False):
        _skips.add(busy)
        return
    try:
        if not _idle(pool):
            _skips.add(busy)
            return
        source = source_hash(source_key(token.get_secret_value().strip()), request)
        try:
            with pool.connection(timeout=RACE_TIMEOUT) as conn:
                if status != 401:
                    record_success(conn, source)
                    _flush(conn)
                    return
                counted = record_failure(conn, source, datetime.now(UTC))
                if counted is None:
                    _skips.add("at_cap")
                _flush(conn)  # this at_cap and every skip still pending, with the same checkout
        except PoolTimeout:  # the idle connection went to another thread first
            _skips.add(busy)
            return
        if counted is None:
            return
        failures, alerted = counted
        if alerted:
            logger.warning("reviewer 401 alert due source=%s failures=%d", prefix(source), failures)
    except Exception as error:
        # Never the request or the token: the exception's type only. The response is decided already.
        logger.warning("reviewer 401 count not recorded status=%d error=%s", status, type(error).__name__)
    finally:
        _recorders.release()


def refused(request: Request) -> None:
    """Count a 401 on the reviewer route. Never raises."""
    _record(request, 401)


def accepted(request: Request) -> None:
    """Reset the source's count after an accepted token. Never raises."""
    _record(request, 200)


# --- the daily mail ---------------------------------------------------------------------------------------------------


def _taipei(at: datetime) -> str:
    return at.astimezone(TAIPEI).strftime("%Y-%m-%d %H:%M")


def worth_a_mail(skipped: dict[str, int]) -> bool:
    """Skipped 401s or sources turned away at the cap could hide a source, so they are mailed even with no alert. A
    skipped reset alone is not: it waits in the table for the next mail."""
    return skipped["busy_401"] > 0 or skipped["at_cap"] > 0


def render(alerts: list[dict[str, Any]], skipped: dict[str, int], to: list[str]) -> dict[str, Any]:
    """The alert id, the rule, the skip counts, and per source its hash prefix, consecutive 401s and window. Nothing
    else."""
    lines = [
        f"alert: {ALERT_ID}",
        f"route: {ROUTE}",
        f"threshold: {THRESHOLD} consecutive 401s within {int(WINDOW.total_seconds()) // 60} minutes",
        f"sources: {len(alerts)}",
        "skipped since the previous mail: " + " ".join(f"{reason}={skipped[reason]}" for reason in REASONS),
        "",
    ]
    for a in alerts[:LISTED]:
        lines.append(
            f"source {prefix(bytes(a['source_hash']))}: 401s={a['failures']}"
            f" window={_taipei(a['first_at'])}..{_taipei(a['last_at'])} (Asia/Taipei)"
        )
    if len(alerts) > LISTED:
        lines.append(f"and {len(alerts) - LISTED} more sources")
    text = "\n".join(lines)
    return {
        "from": SENDER,
        "to": to,
        "subject": f"GutHub｜審核 token 連續 401 警示 {ALERT_ID}",
        "text": text,
        "html": f"<pre>{html.escape(text)}</pre>",
    }


def _counts(row: dict[str, Any] | None) -> dict[str, int]:
    return {reason: int(row[reason]) if row else 0 for reason in REASONS}


def send_reviewer_alerts(
    url: str, api_key: str | None, base: str = RESEND_API, now: datetime | None = None
) -> dict[str, Any]:
    """Mail the alerts not mailed yet and the skip counts, as one mail per Taiwan day, to the admin accounts, and retry
    a stored mail not yet accepted. The counts are reset only in the transaction that stores the mail carrying them, so
    a failed send loses none: the retry sends them as stored. Without a key it is a dry run that sends, records, resets
    and prunes nothing. Never raises: a failure is reported by the exception's type only."""
    now = now or datetime.now(UTC)
    day: date = now.astimezone(TAIPEI).date()
    try:
        with psycopg.connect(url, autocommit=True) as conn:
            cur = conn.cursor(row_factory=dict_row)
            if api_key is not None:
                cur.execute("delete from app.reviewer_auth_failures where updated_at < %s", (now - KEEP_SOURCES,))
                cur.execute("delete from app.reviewer_auth_alerts where day < %s", (day - KEEP_ALERTS,))
            stored = cur.execute(
                "select day, sent_at from app.newsroom_alert_mail where alert_id = %s and day >= %s order by day",
                (ALERT_ID, day - timedelta(days=RETRY_DAYS)),
            ).fetchall()
            retry: list[date] = [r["day"] for r in stored if r["sent_at"] is None]
            # One mail a day: once today's is stored, alerts due and skips counted later wait for tomorrow's.
            stored_today = any(r["day"] == day for r in stored)
            pending = (
                []
                if stored_today
                else cur.execute(
                    "select source_hash, day, failures, first_at, last_at from app.reviewer_auth_alerts"
                    " where mail_day is null order by first_at, source_hash"
                ).fetchall()
            )
            skipped: dict[str, int] = (
                dict.fromkeys(REASONS, 0) if stored_today else _counts(cur.execute(SKIPPED).fetchone())
            )
            if not retry and not pending and not worth_a_mail(skipped):
                return {"status": "nothing"}
            if api_key is None:
                return {"status": "dry-run", "sources": len(pending), "retry": len(retry), "skipped": skipped}
            if pending or worth_a_mail(skipped):
                recipients = [r["email"] for r in cur.execute("select email from app.feedback_recipients()").fetchall()]
                if not recipients and not retry:
                    return {"status": "no-recipients", "sources": len(pending), "skipped": skipped}
                if recipients:
                    with conn.transaction():
                        skipped = _counts(cur.execute(TAKE_SKIPPED).fetchone())
                        inserted = cur.execute(
                            "insert into app.newsroom_alert_mail (alert_id, day, payload) values (%s, %s, %s)"
                            " on conflict do nothing returning day",
                            (ALERT_ID, day, Jsonb(render(pending, skipped, recipients))),
                        ).fetchone()
                        if inserted is None:
                            # Another run stored today's mail first: undo the reset, the counts wait for tomorrow's.
                            raise psycopg.Rollback
                        cur.execute(
                            "update app.reviewer_auth_alerts a set mail_day = %s"
                            " from unnest(%s::bytea[], %s::date[]) as p(source_hash, day)"
                            " where a.source_hash = p.source_hash and a.day = p.day and a.mail_day is null",
                            (day, [r["source_hash"] for r in pending], [r["day"] for r in pending]),
                        )
                        retry.append(day)
            sent: list[str] = []
            failed: list[str] = []
            for mail_day in retry:
                # Always send what the table holds, the first time too, so every attempt carries the same body.
                row = cur.execute(
                    "select payload, sent_at from app.newsroom_alert_mail where alert_id = %s and day = %s",
                    (ALERT_ID, mail_day),
                ).fetchone()
                if row is None or row["sent_at"] is not None:
                    continue
                try:
                    status = _send(base, api_key, f"reviewer-alert/{mail_day}", row["payload"])
                except Exception as error:
                    logger.warning("reviewer alert mail failed error=%s", type(error).__name__)
                    failed.append(mail_day.isoformat())
                    continue
                if status != 200:
                    logger.warning("reviewer alert mail not sent status=%d", status)
                    failed.append(mail_day.isoformat())
                    continue
                cur.execute(
                    "update app.newsroom_alert_mail set sent_at = now() where alert_id = %s and day = %s",
                    (ALERT_ID, mail_day),
                )
                sent.append(mail_day.isoformat())
            return {
                "status": "failed" if failed else "sent",
                "sources": len(pending),
                "skipped": skipped,
                "sent": sent,
                "failed": failed,
            }
    except Exception as error:
        logger.warning("reviewer alerts not evaluated error=%s", type(error).__name__)
        return {"status": "failed", "error": type(error).__name__}
