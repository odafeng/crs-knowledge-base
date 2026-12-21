"""Where Paper Watch writes published content: the JSON files in git, or PostgreSQL after cutover (E2 #73, ADR-0021).

Callers open a session for one request and run the unchanged publish.py functions on `session.kb`:

    with content_session("publish_paper", target=paper_id) as session:
        if session.done is None:
            session.record(summarize(publish_paper(paper, "auto", today, **session.kb_args)))

JSON mode (default): `session.kb` is the repository, and the workflow commits the files. It refuses once
data/WRITER says the database took over.

Database mode (GUTHUB_CONTENT_DATABASE_URL set): inside one transaction that holds the global content-writer lock,
the database's public content is exported to a temporary directory in the repository layout; publish.py edits and
validates it there; then the B4 importer writes the result back (an unpublished paper becomes withdrawn, never
deleted) and the request is recorded in app.publish_events. Any error rolls everything back. A request whose key
is already recorded (a retried workflow run) does nothing and reports what it did the first time.
"""

import os
import re
import sys
import tempfile
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from publish import KB, ROOT, WRITER_FILE, PublishError, json_writer_active

Action = Literal["publish_paper", "publish_commentary", "publish_news", "unpublish", "review", "summarize"]
DATABASE_ENV = "GUTHUB_CONTENT_DATABASE_URL"


def _importer() -> Any:
    """import_content lives at the repository root, next to sitegen; scripts run from scripts/."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import import_content

    return import_content


def event_key(action: Action, target: str) -> str:
    """Names one request. A re-run of the same GitHub Actions run reuses GITHUB_RUN_ID, so retries share the key."""
    run = os.environ.get("GITHUB_RUN_ID") or f"local-{uuid.uuid4()}"
    return f"{action}:{target}:{run}"


def paper_watch_key(target: str) -> str:
    """Names Paper Watch's publish of one paper, the same in every run (#570). A Cloud Run job has no GITHUB_RUN_ID,
    so event_key differs per execution; this one lets a re-run after a failure find the paper it already published."""
    return f"publish_paper:{target}:paper-watch"


#: Held by a whole Paper Watch run (scan, backfill, review requests), from reading the tracked state to writing it
#: (#570). A constant, so overlapping executions queue whatever their run or execution id. Not the content-writer key,
#: which each publish inside the run takes on its own connection, so the two never wait on each other in a cycle.
PAPER_WATCH_LOCK = "guthub-paper-watch"
#: How long a run waits for an earlier one before failing; the job's task timeout is an hour.
LOCK_WAIT = "30min"
#: Supabase's transaction pooler. A session-level lock taken through it is held by whichever server connection ran
#: that statement, not by this client, so a run there goes without the lock (paper_watch_key still dedups publishes).
TRANSACTION_POOLER_PORT = 6543
#: libpq's port when neither the connection string nor PGPORT gives one.
DEFAULT_PORT = 5432
#: TCP keepalive for the lock connection only, which sits idle for the whole run (up to the job's hour). A probe after
#: 30 s idle keeps NAT and pooler idle timeouts from silently dropping it, and 3 unanswered probes 10 s apart mark a
#: dead peer within about a minute, so the check before the tracking write (and a run waiting on the lock) fails
#: instead of trusting a lock the server has already released. Other connections are short and keep libpq's defaults.
LOCK_KEEPALIVES: dict[str, Any] = {
    "keepalives": 1,
    "keepalives_idle": 30,
    "keepalives_interval": 10,
    "keepalives_count": 3,
}
#: Held by a whole regulatory-watch run, the 09:00 job and the 12:00 retry alike, and by a whole newsroom-pipeline
#: run (#571). Constants for the same reason as PAPER_WATCH_LOCK, and distinct from it and from the content-writer key.
REGULATORY_WATCH_LOCK = "guthub-regulatory-watch"
NEWSROOM_PIPELINE_LOCK = "guthub-newsroom-pipeline"
#: The lock connection of the run in progress in this thread, or None (JSON mode, port 6543, no run).
_run_lock: ContextVar[Any] = ContextVar("paper_watch_run_lock", default=None)


def database_ports(url: str) -> list[int]:
    """Every port in a libpq connection string (URI or keyword=value, one per host), as numbers, so "06543" is 6543.

    As in libpq (#577): when the string gives no port at all, PGPORT gives them, one value or a comma-separated list,
    one per host; otherwise PGPORT is not read, and an empty entry in the string's own list is 5432. An empty PGPORT
    item, or no PGPORT, is 5432 too. Raises ValueError without the string, PGPORT's value or libpq's message, which
    can quote them (user, host, password)."""
    from psycopg.conninfo import conninfo_to_dict

    try:
        port = str(conninfo_to_dict(url).get("port") or "").strip()
    except Exception:
        raise ValueError(f"{DATABASE_ENV} is not a valid connection string") from None
    if port:
        entries = [p.strip() for p in port.split(",")]
        if not all(re.fullmatch(r"[0-9]*", p) for p in entries):
            raise ValueError(f"{DATABASE_ENV} has a port that is not a number")
        return [int(p) if p else DEFAULT_PORT for p in entries]
    env_port = os.environ.get("PGPORT", "").strip()
    defaults = [d.strip() for d in env_port.split(",")] if env_port else [""]
    if not all(re.fullmatch(r"[0-9]*", d) for d in defaults):
        raise ValueError("PGPORT is not a number")
    return [int(d) if d else DEFAULT_PORT for d in defaults]


def _ports_text(ports: list[int]) -> str:
    return ",".join(str(p) for p in ports)


@contextmanager
def paper_watch_lock() -> Generator[Any]:
    """Session-level advisory lock on its own autocommit connection; a no-op without the database (JSON mode) or on
    the transaction pooler (port 6543), where it would not hold. Logs the port only, never the URL."""
    url = os.environ.get(DATABASE_ENV)
    if not url:
        yield None
        return
    ports = database_ports(url)
    if TRANSACTION_POOLER_PORT in ports:
        print(
            "[WARN] paper-watch run lock skipped: transaction-pooler port 6543 is not session mode;"
            " stable dedup key still prevents duplicate publishes",
            file=sys.stderr,
        )
        yield None
        return
    import psycopg

    print(f"[Paper Watch] run lock on port {_ports_text(ports)}")
    try:
        conn = psycopg.connect(url, autocommit=True, **LOCK_KEEPALIVES)
    except psycopg.OperationalError as exc:  # libpq's message names the host and user
        raise RuntimeError(
            f"Paper Watch run lock: cannot connect on port {_ports_text(ports)} ({type(exc).__name__})"
        ) from None
    with conn:
        conn.execute("select set_config('lock_timeout', %s, false)", (LOCK_WAIT,))
        try:
            conn.execute("select pg_advisory_lock(hashtext(%s))", (PAPER_WATCH_LOCK,))
        except psycopg.errors.LockNotAvailable as exc:
            raise RuntimeError(f"另一個 Paper Watch 執行仍在進行，等候 {LOCK_WAIT} 後放棄") from exc
        token = _run_lock.set(conn)
        try:
            yield conn
        finally:
            _run_lock.reset(token)
            if not conn.broken:  # a dropped connection has already released it
                conn.execute("select pg_advisory_unlock(hashtext(%s))", (PAPER_WATCH_LOCK,))


@contextmanager
def try_run_lock(url: str, key: str) -> Generator[bool | None]:
    """One run of a job at a time, without waiting (#571): True when this run holds the session-level advisory lock on
    `key`, False when another run holds it (the caller skips its work), None on the transaction pooler (port 6543),
    where the lock would not hold and the run goes on without it. Own autocommit connection with LOCK_KEEPALIVES,
    released on the way out, an exception included. Logs and errors name the port only, never the URL."""
    job = key.removeprefix("guthub-")
    ports = database_ports(url)
    if TRANSACTION_POOLER_PORT in ports:
        print(
            f"[WARN] {job} run lock skipped: transaction-pooler port 6543 is not session mode;"
            " the run goes on without it",
            file=sys.stderr,
        )
        yield None
        return
    import psycopg

    try:
        conn = psycopg.connect(url, autocommit=True, **LOCK_KEEPALIVES)
    except psycopg.OperationalError as exc:  # libpq's message names the host and user
        raise RuntimeError(
            f"{job} run lock: cannot connect on port {_ports_text(ports)} ({type(exc).__name__})"
        ) from None
    with conn:
        row = conn.execute("select pg_try_advisory_lock(hashtext(%s))", (key,)).fetchone()
        acquired = bool(row and row[0])
        try:
            yield acquired
        finally:
            if acquired and not conn.broken:  # a dropped connection has already released it
                conn.execute("select pg_advisory_unlock(hashtext(%s))", (key,))


def check_run_lock() -> None:
    """Fail unless the run's lock connection still answers; called right before the tracking write.

    Without a lock connection (JSON mode, port 6543) there is nothing to check and the write goes ahead."""
    conn = _run_lock.get()
    if conn is None:
        return
    try:
        conn.execute("select 1")
    except Exception as exc:
        raise RuntimeError(
            f"Paper Watch run lock connection lost ({type(exc).__name__}); tracking not written, re-run the job"
        ) from None


@dataclass
class Session:
    #: The KB to pass to publish.py, or None in JSON mode (publish.py then uses the repository, its default).
    kb: KB | None
    #: Summary recorded by an earlier attempt of this request, or None if this attempt must do the work.
    done: str | None = None
    summary: str | None = field(default=None, init=False)

    @property
    def kb_args(self) -> dict[str, KB]:
        """Keyword arguments for publish.py: none in JSON mode, so its default (or a test's patch) applies."""
        return {} if self.kb is None else {"kb": self.kb}

    def record(self, summary: str) -> str:
        self.summary = summary
        return summary


@contextmanager
def content_session(action: Action, target: str, *, key: str | None = None, conn: Any = None) -> Generator[Session]:
    url = os.environ.get(DATABASE_ENV)
    if conn is None and not url:
        if not json_writer_active():
            raise PublishError(["內容已改由資料庫寫入（data/WRITER），JSON writer 已凍結；請設定 " + DATABASE_ENV])
        yield Session(None)
        return
    yield from _database_session(conn, url, action, key or event_key(action, target))


def _connect(url: str | None) -> Any:
    """The content writer's own connection. On failure, names only the port and the exception type (#576): libpq's
    message can quote the host and user, and it would reach the job log. Not a PublishError, which would hold the
    paper being published; the run still ends, as it did before."""
    import psycopg

    try:
        return psycopg.connect(url)  # type: ignore[arg-type]
    except psycopg.Error as exc:
        try:
            where = f"port {_ports_text(database_ports(url or ''))}"
        except ValueError:
            where = "an unreadable connection string"
        raise RuntimeError(f"content database: cannot connect on {where} ({type(exc).__name__})") from None


class WriterNotReadyError(RuntimeError):
    """Publishes cannot go through in this run: the writer is not postgres (#579). A setting, not the paper's fault."""


def require_writer_ready() -> None:
    """Fail the whole run before its first publish when no publish could go through (#579).

    Each publish checks the writer again inside its own transaction; this check is only there so that a writer left
    in the wrong mode (during a cutover, say) fails the run once, before anything is published, held or tracked,
    instead of failing every paper with a PublishError that holds it for good."""
    url = os.environ.get(DATABASE_ENV)
    if not url:
        if not json_writer_active():
            raise WriterNotReadyError(f"內容已改由資料庫寫入（data/WRITER），JSON writer 已凍結；請設定 {DATABASE_ENV}")
        return
    connection = _connect(url)
    try:
        row = connection.execute("select writer from app.content_writer").fetchone()
    finally:
        connection.close()
    writer = row[0] if row else None
    if writer != "postgres":
        raise WriterNotReadyError(f"content writer is {writer!r}, not 'postgres': run stopped before publishing")


def _database_session(conn: Any, url: str | None, action: Action, key: str) -> Generator[Session]:

    importer = _importer()
    own = conn is None
    connection = _connect(url) if own else conn  # type: ignore[arg-type]
    try:
        with connection.transaction():
            # One content writer at a time on every machine; the export below then sees all earlier writes.
            connection.execute("select pg_advisory_xact_lock(hashtext('guthub-content-writer'))")
            try:
                importer.check_writer(connection, "postgres")
            except importer.WriterError as exc:
                raise PublishError([str(exc)]) from exc
            row = connection.execute("select summary from app.publish_events where key = %s", (key,)).fetchone()
            with tempfile.TemporaryDirectory(prefix="guthub-content-") as tmp:
                root = Path(tmp)
                (root / "data").mkdir()
                (root / WRITER_FILE).write_text("json\n", encoding="utf-8")  # the checkout is a private JSON copy
                if row is not None:
                    yield Session(KB(root=root), done=row[0])
                    return
                importer.export_kb(connection, root)
                session = Session(KB(root=root))
                yield session
                if session.summary is None:
                    raise PublishError(["發布流程沒有回報結果，已全部回復"])
                rows = importer.build_rows(root)
                if rows.errors:
                    raise PublishError(rows.errors)
                importer.apply(connection, rows, writer="postgres")
                connection.execute(
                    "insert into app.publish_events (key, action, summary) values (%s, %s, %s)",
                    (key, action, session.summary),
                )
    finally:
        if own:
            connection.close()
