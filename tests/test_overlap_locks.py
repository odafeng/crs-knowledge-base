"""regulatory-watch and newsroom-pipeline: one execution at a time, the other skips without waiting (#571).

Needs the local test database (GUTHUB_TEST_DATABASE_URL); skips without it unless GUTHUB_REQUIRE_DB=1. The lock is
real (content_store.try_run_lock against the database). Every outside source, GitHub and the cards query of
regulatory-watch are fakes; newsroom-pipeline runs with every stage flag off, so it only reads the local taxonomy and
writes its app.news_runs rows, which are deleted afterwards.
"""

import json
import os
import threading
import time
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from unittest.mock import MagicMock

import newsroom.pipeline as pipeline
import psycopg
import pytest

import regulatory_watch as watch
from content_store import (
    LOCK_KEEPALIVES,
    NEWSROOM_PIPELINE_LOCK,
    PAPER_WATCH_LOCK,
    REGULATORY_WATCH_LOCK,
    paper_watch_lock,
    try_run_lock,
)
from test_regulatory_watch import NHI, TFDA, TFDA_CARD, TFDA_TITLE, FakeIssues

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL and os.environ.get("GUTHUB_REQUIRE_DB") != "1":
    pytest.skip("no test database", allow_module_level=True)

#: The test's own connections bypass the spies below.
REAL_CONNECT = psycopg.connect
CONTENT_WRITER_LOCK = "guthub-content-writer"
REGULATORY_SKIP = {"job": "regulatory-watch", "skipped": "another regulatory-watch execution is running"}
NEWSROOM_SKIP = {
    "job": "newsroom-pipeline",
    "event": "skipped",
    "reason": "another newsroom-pipeline execution is running",
}
FLAGS = ("NEWSROOM_COLLECT_ENABLED", "NEWSROOM_DRAFT_ENABLED", "NEWSROOM_AUTO_PUBLISH_ENABLED")
#: Synthetic connection strings only; none of these hosts or credentials exist.
FAKE_FRAGMENTS = ("postgresql://", "fakeuser", "fakepass", "fake-host.example", "fakedb")
SESSION_URL = "postgresql://fakeuser:fakepass@fake-host.example:5432/fakedb"
POOLER_URL = "postgresql://fakeuser:fakepass@fake-host.example:6543/fakedb"


def db_url() -> str:
    if not DB_URL:
        pytest.fail("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    return DB_URL


def db() -> psycopg.Connection:
    return REAL_CONNECT(db_url(), autocommit=True)


def holders(key: str) -> list[int]:
    """Backends holding the session advisory lock on hashtext(key)."""
    with db() as conn:
        rows = conn.execute(
            "select pid from pg_locks where locktype = 'advisory' and granted"
            " and classid = ((hashtext(%s)::bigint >> 32) & 4294967295)::oid"
            " and objid = (hashtext(%s)::bigint & 4294967295)::oid",
            (key, key),
        ).fetchall()
    return [r[0] for r in rows]


@contextmanager
def held_elsewhere(key: str) -> Iterator[psycopg.Connection]:
    """Another execution holding the job's lock."""
    with db() as conn:
        conn.execute("select pg_advisory_lock(hashtext(%s))", (key,))
        yield conn


def assert_no_secrets(text: str) -> None:
    for fragment in FAKE_FRAGMENTS:
        assert fragment not in text


def json_lines(out: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in out.splitlines() if line.startswith("{")]


class Connections:
    """Spy on psycopg.connect: each call's thread and keyword arguments. A call to `fake` reaches the test database."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, fake: str | None = None) -> None:
        self.fake = fake
        self.calls: list[tuple[int, dict[str, Any]]] = []
        monkeypatch.setattr(psycopg, "connect", self.connect)

    def connect(self, conninfo: str = "", **kwargs: Any) -> psycopg.Connection:
        self.calls.append((threading.get_ident(), kwargs))
        return REAL_CONNECT(db_url() if conninfo == self.fake else conninfo, **kwargs)

    def lock_calls(self, thread: int | None = None) -> list[dict[str, Any]]:
        return [kw for t, kw in self.calls if "keepalives" in kw and thread in (None, t)]

    def other_calls(self, thread: int | None = None) -> list[dict[str, Any]]:
        return [kw for t, kw in self.calls if "keepalives" not in kw and thread in (None, t)]


class Regulatory:
    """regulatory-watch with fake cards, sources and GitHub. `gate` holds the first run inside its work."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, gate: threading.Event | None = None) -> None:
        self.loaded: list[int] = []  # thread of each load_cards call
        self.fetched: list[str] = []
        self.issues: list[FakeIssues] = []
        self.dry_runs: list[bool] = []
        self.holders_at_load: list[list[int]] = []
        self.gate = gate
        self.blocked = threading.Event()
        monkeypatch.setenv("GITHUB_REPOSITORY", "example/repo")
        monkeypatch.setattr(watch, "load_cards", self.load_cards)
        monkeypatch.setattr(watch, "fetch", self.fetch)
        monkeypatch.setattr(watch, "GitHubIssues", self.github)
        monkeypatch.setattr(watch, "card_updater", lambda args: None)

    def load_cards(self, url: str) -> list:
        self.loaded.append(threading.get_ident())
        self.holders_at_load.append(holders(REGULATORY_WATCH_LOCK))
        if self.gate is not None and len(self.loaded) == 1:
            self.blocked.set()
            assert self.gate.wait(30)
        return [TFDA_CARD]

    def fetch(self, url: str) -> bytes:
        self.fetched.append(url)
        return {watch.NHI_LIST: NHI, watch.TFDA_LICENCES: TFDA}[url]  # any other URL fails the test

    def github(self, repo: str, dry_run: bool) -> FakeIssues:
        self.dry_runs.append(dry_run)
        self.issues.append(FakeIssues(existing=[]))
        return self.issues[-1]

    def did_nothing(self) -> bool:
        return self.loaded == [] and self.fetched == [] and self.issues == []


class Newsroom:
    """newsroom-pipeline with every stage flag off. `gate` holds the first run inside its work (load_registry)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, url: str, gate: threading.Event | None = None) -> None:
        self.started: list[int] = []
        self.holders_at_start: list[list[int]] = []
        self.gate = gate
        self.blocked = threading.Event()
        self.real_registry = pipeline.load_registry
        monkeypatch.setenv(pipeline.DATABASE_ENV, url)
        monkeypatch.setenv(pipeline.INBOX_REPO_ENV, "o/inbox")
        for flag in FLAGS:
            monkeypatch.delenv(flag, raising=False)
        monkeypatch.setattr(pipeline, "load_registry", self.load_registry)
        monkeypatch.setattr(pipeline, "poll_inbox_issues", MagicMock(side_effect=AssertionError("no inbox")))
        monkeypatch.setattr(pipeline, "collect_sources", MagicMock(side_effect=AssertionError("no sources")))

    def load_registry(self) -> Any:
        self.started.append(threading.get_ident())
        self.holders_at_start.append(holders(NEWSROOM_PIPELINE_LOCK))
        if self.gate is not None and len(self.started) == 1:
            self.blocked.set()
            assert self.gate.wait(30)
        return self.real_registry()


@pytest.fixture
def runs_since() -> Iterator[Any]:
    """Call it to get the (stage, status) of the app.news_runs rows written since the test began; they are deleted
    afterwards."""
    with db() as conn:
        before = {r[0] for r in conn.execute("select id from app.news_runs")}

    def since() -> list[tuple[str, str]]:
        with db() as conn:
            rows = conn.execute("select id, stage, status from app.news_runs order by started_at").fetchall()
        return [(stage, status) for run_id, stage, status in rows if run_id not in before]

    yield since
    with db() as conn:
        for (run_id,) in conn.execute("select id from app.news_runs").fetchall():
            if run_id not in before:
                conn.execute("delete from app.news_runs where id = %s", (run_id,))


ONE_RUN = [("intake", "disabled"), ("summary", "disabled")]


def run_in_thread(target: Any) -> tuple[threading.Thread, list[Any]]:
    results: list[Any] = []

    def go() -> None:
        try:
            results.append(target())
        except BaseException as exc:
            results.append(exc)

    thread = threading.Thread(target=go)
    thread.start()
    return thread, results


# --- 1, 2: overlapping executions ------------------------------------------------------------------------------------


def test_overlapping_regulatory_watch_runs_only_one(monkeypatch, capsys):
    gate = threading.Event()
    fake = Regulatory(monkeypatch, gate)
    first, results = run_in_thread(lambda: watch.main(["--database-url", db_url(), "--defer-source-failure"]))
    try:
        assert fake.blocked.wait(10)
        assert watch.main(["--database-url", db_url()]) == 0  # the 12:00 retry while 09:00 still runs
        # The first is still loading its cards; the second loaded, fetched and opened nothing.
        assert len(fake.loaded) == 1 and fake.fetched == [] and fake.issues == []
        assert json_lines(capsys.readouterr().out) == [REGULATORY_SKIP]
    finally:
        gate.set()
        first.join(30)
    assert results == [0]
    assert sorted(fake.fetched) == sorted([watch.NHI_LIST, watch.TFDA_LICENCES])
    assert [issues.created for issues in fake.issues] == [[TFDA_TITLE]]
    assert [line.get("job") for line in json_lines(capsys.readouterr().out)] == ["regulatory-watch"]
    assert holders(REGULATORY_WATCH_LOCK) == []


def test_a_regulatory_watch_run_while_another_holds_the_lock_does_nothing(monkeypatch, capsys):
    fake = Regulatory(monkeypatch)
    for flags in (["--defer-source-failure"], []):
        with held_elsewhere(REGULATORY_WATCH_LOCK):
            assert watch.main(["--database-url", db_url(), *flags]) == 0
    assert fake.did_nothing()
    out, err = capsys.readouterr()
    assert out.splitlines() == [json.dumps(REGULATORY_SKIP)] * 2
    assert err == ""


def test_overlapping_newsroom_runs_only_one(monkeypatch, capsys, runs_since):
    gate = threading.Event()
    fake = Newsroom(monkeypatch, db_url(), gate)
    connections = Connections(monkeypatch)
    first, results = run_in_thread(pipeline.main)
    try:
        assert fake.blocked.wait(10)
        before = runs_since()
        assert pipeline.main() == 0
        assert runs_since() == before  # nothing written by the second
        me = threading.get_ident()
        assert len(connections.lock_calls(me)) == 1 and connections.other_calls(me) == []  # no run connection
        assert capsys.readouterr().out.splitlines() == [json.dumps(NEWSROOM_SKIP)]
    finally:
        gate.set()
        first.join(30)
    assert results == [0]
    assert len(fake.started) == 1
    assert runs_since() == ONE_RUN
    assert [line["event"] for line in json_lines(capsys.readouterr().out)] == ["run_summary"]
    assert holders(NEWSROOM_PIPELINE_LOCK) == []


def test_a_newsroom_run_while_another_holds_the_lock_does_nothing(monkeypatch, capsys, runs_since):
    fake = Newsroom(monkeypatch, db_url())
    connections = Connections(monkeypatch)
    with held_elsewhere(NEWSROOM_PIPELINE_LOCK):
        assert pipeline.main() == 0
    assert fake.started == [] and runs_since() == []
    assert len(connections.lock_calls()) == 1 and connections.other_calls() == []
    out, err = capsys.readouterr()
    assert out.splitlines() == [json.dumps(NEWSROOM_SKIP)]
    assert err == ""


def test_a_newsroom_run_without_its_settings_fails_before_taking_the_lock(monkeypatch, capsys):
    monkeypatch.delenv(pipeline.INBOX_REPO_ENV, raising=False)
    monkeypatch.setenv(pipeline.DATABASE_ENV, db_url())
    monkeypatch.setattr(psycopg, "connect", MagicMock(side_effect=AssertionError("must not connect")))
    with held_elsewhere(NEWSROOM_PIPELINE_LOCK):
        assert pipeline.main() == 2
    assert "required" in capsys.readouterr().err


# --- 3: one after the other ------------------------------------------------------------------------------------------


def test_regulatory_watch_runs_one_after_the_other_both_work(monkeypatch, capsys):
    fake = Regulatory(monkeypatch)
    assert watch.main(["--database-url", db_url(), "--defer-source-failure"]) == 0  # 09:00
    assert watch.main(["--database-url", db_url()]) == 0  # 12:00
    assert len(fake.loaded) == 2 and len(fake.fetched) == 4
    assert all(len(seen) == 1 for seen in fake.holders_at_load)  # each run held the lock while working
    assert [line.get("skipped") for line in json_lines(capsys.readouterr().out)] == [None, None]
    assert holders(REGULATORY_WATCH_LOCK) == []


def test_newsroom_runs_one_after_the_other_both_work(monkeypatch, capsys, runs_since):
    fake = Newsroom(monkeypatch, db_url())
    assert pipeline.main() == 0
    assert pipeline.main() == 0
    assert len(fake.started) == 2 and all(len(seen) == 1 for seen in fake.holders_at_start)
    assert runs_since() == ONE_RUN * 2
    assert [line["event"] for line in json_lines(capsys.readouterr().out)] == ["run_summary", "run_summary"]
    assert holders(NEWSROOM_PIPELINE_LOCK) == []


# --- 4: a holder that crashed ----------------------------------------------------------------------------------------


def crash(holder: psycopg.Connection, how: str) -> None:
    pid = holder.info.backend_pid
    if how == "closed":
        holder.close()
    else:
        with db() as conn:
            conn.execute("select pg_terminate_backend(%s)", (pid,))
    deadline = time.monotonic() + 10
    with db() as conn:
        while conn.execute("select 1 from pg_stat_activity where pid = %s", (pid,)).fetchone():
            assert time.monotonic() < deadline
            time.sleep(0.05)


@pytest.mark.parametrize("how", ["closed", "terminated"])
def test_after_a_regulatory_watch_holder_crashes_the_next_run_works(how, monkeypatch, capsys):
    fake = Regulatory(monkeypatch)
    holder = db()
    holder.execute("select pg_advisory_lock(hashtext(%s))", (REGULATORY_WATCH_LOCK,))
    assert watch.main(["--database-url", db_url()]) == 0 and fake.did_nothing()
    crash(holder, how)
    assert watch.main(["--database-url", db_url()]) == 0
    assert len(fake.loaded) == 1 and len(fake.issues) == 1
    holder.close()


@pytest.mark.parametrize("how", ["closed", "terminated"])
def test_after_a_newsroom_holder_crashes_the_next_run_works(how, monkeypatch, capsys, runs_since):
    fake = Newsroom(monkeypatch, db_url())
    holder = db()
    holder.execute("select pg_advisory_lock(hashtext(%s))", (NEWSROOM_PIPELINE_LOCK,))
    assert pipeline.main() == 0 and runs_since() == []
    crash(holder, how)
    assert pipeline.main() == 0
    assert len(fake.started) == 1 and runs_since() == ONE_RUN
    holder.close()


# --- 5: the keys -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "env",
    [{}, {"GITHUB_RUN_ID": "111"}, {"GITHUB_RUN_ID": "222", "CLOUD_RUN_EXECUTION": "regulatory-watch-x7k2p"}],
)
@pytest.mark.parametrize(
    ("key", "literal"),
    [(REGULATORY_WATCH_LOCK, "guthub-regulatory-watch"), (NEWSROOM_PIPELINE_LOCK, "guthub-newsroom-pipeline")],
)
def test_the_lock_key_is_a_constant(key, literal, env, monkeypatch):
    for name in ("GITHUB_RUN_ID", "CLOUD_RUN_EXECUTION"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    assert key == literal
    with try_run_lock(db_url(), key) as acquired:
        assert acquired is True
        assert len(holders(literal)) == 1  # the lock is on the literal key, whatever the run or execution id
        with db() as other:
            assert other.execute("select pg_try_advisory_lock(hashtext(%s))", (literal,)).fetchone() == (False,)
    assert holders(literal) == []


def test_the_keys_differ_from_each_other_and_from_the_other_jobs():
    keys = [REGULATORY_WATCH_LOCK, NEWSROOM_PIPELINE_LOCK, PAPER_WATCH_LOCK, CONTENT_WRITER_LOCK]
    assert len(set(keys)) == 4
    with db() as conn:
        hashes = [conn.execute("select hashtext(%s)", (k,)).fetchone()[0] for k in keys]
    assert len(set(hashes)) == 4


@pytest.mark.parametrize("held", [REGULATORY_WATCH_LOCK, NEWSROOM_PIPELINE_LOCK, PAPER_WATCH_LOCK])
def test_one_jobs_lock_does_not_block_another(held, monkeypatch):
    import content_store

    monkeypatch.setenv("GUTHUB_CONTENT_DATABASE_URL", db_url())
    monkeypatch.setattr(content_store, "LOCK_WAIT", "200ms")  # a wrong key fails fast instead of queueing 30 min
    with held_elsewhere(held):
        for key in {REGULATORY_WATCH_LOCK, NEWSROOM_PIPELINE_LOCK} - {held}:
            with try_run_lock(db_url(), key) as acquired:
                assert acquired is True
        if held != PAPER_WATCH_LOCK:
            with paper_watch_lock() as lock:
                assert lock is not None
        with try_run_lock(db_url(), held) as acquired:
            assert acquired is False  # the held one itself is still refused


@pytest.mark.parametrize("key", [REGULATORY_WATCH_LOCK, NEWSROOM_PIPELINE_LOCK])
def test_the_content_writer_lock_and_a_job_lock_do_not_block_each_other(key):
    with db() as writer, writer.transaction():
        writer.execute("select pg_advisory_xact_lock(hashtext(%s))", (CONTENT_WRITER_LOCK,))
        with try_run_lock(db_url(), key) as acquired:
            assert acquired is True
    with try_run_lock(db_url(), key) as acquired, db() as writer, writer.transaction():
        assert acquired is True
        taken = writer.execute("select pg_try_advisory_xact_lock(hashtext(%s))", (CONTENT_WRITER_LOCK,)).fetchone()
        assert taken == (True,)


# --- 6: the transaction pooler ---------------------------------------------------------------------------------------


def test_on_port_6543_regulatory_watch_runs_without_the_lock(monkeypatch, capsys):
    fake = Regulatory(monkeypatch)
    monkeypatch.setattr(psycopg, "connect", MagicMock(side_effect=AssertionError("no lock connection")))
    with held_elsewhere(REGULATORY_WATCH_LOCK):  # would make a locked run skip
        assert watch.main(["--database-url", POOLER_URL]) == 0
    assert len(fake.loaded) == 1 and [issues.created for issues in fake.issues] == [[TFDA_TITLE]]
    out, err = capsys.readouterr()
    assert err.splitlines() == [
        "[WARN] regulatory-watch run lock skipped: transaction-pooler port 6543 is not session mode;"
        " the run goes on without it"
    ]
    assert "skipped" not in out
    assert_no_secrets(out + err)


def test_on_port_6543_newsroom_runs_without_the_lock(monkeypatch, capsys, runs_since):
    fake = Newsroom(monkeypatch, POOLER_URL)
    connections = Connections(monkeypatch, POOLER_URL)
    with held_elsewhere(NEWSROOM_PIPELINE_LOCK):
        assert pipeline.main() == 0
    assert len(fake.started) == 1 and runs_since() == ONE_RUN
    assert connections.lock_calls() == [] and connections.other_calls() == [{"autocommit": True}]
    out, err = capsys.readouterr()
    assert err.splitlines() == [
        "[WARN] newsroom-pipeline run lock skipped: transaction-pooler port 6543 is not session mode;"
        " the run goes on without it"
    ]
    assert [line["event"] for line in json_lines(out)] == ["run_summary"] and len(out.splitlines()) == 1
    assert_no_secrets(out + err)


# --- 7: --dry-run ----------------------------------------------------------------------------------------------------


def test_a_dry_run_takes_the_lock_and_skips_when_it_is_held(monkeypatch, capsys):
    fake = Regulatory(monkeypatch)
    assert watch.main(["--database-url", db_url(), "--dry-run"]) == 0
    assert fake.dry_runs == [True] and len(fake.holders_at_load[0]) == 1
    with held_elsewhere(REGULATORY_WATCH_LOCK):
        assert watch.main(["--database-url", db_url(), "--dry-run"]) == 0
    assert len(fake.loaded) == 1 and fake.dry_runs == [True]
    assert json_lines(capsys.readouterr().out)[-1] == REGULATORY_SKIP


# --- 8: keepalives, and connection errors that name the port only ----------------------------------------------------


def test_regulatory_watch_takes_its_lock_on_a_keepalive_connection(monkeypatch, capsys):
    fake = Regulatory(monkeypatch)
    connections = Connections(monkeypatch, SESSION_URL)
    assert watch.main(["--database-url", SESSION_URL]) == 0
    assert connections.lock_calls() == [{"autocommit": True, **LOCK_KEEPALIVES}] and connections.other_calls() == []
    assert len(fake.holders_at_load[0]) == 1
    out, err = capsys.readouterr()
    assert_no_secrets(out + err)


def test_newsroom_takes_its_lock_on_a_keepalive_connection_and_runs_on_another(monkeypatch, capsys, runs_since):
    fake = Newsroom(monkeypatch, SESSION_URL)
    connections = Connections(monkeypatch, SESSION_URL)
    assert pipeline.main() == 0
    assert connections.lock_calls() == [{"autocommit": True, **LOCK_KEEPALIVES}]
    assert connections.other_calls() == [{"autocommit": True}]  # the run's own, with libpq's defaults
    assert len(fake.holders_at_start[0]) == 1 and runs_since() == ONE_RUN
    out, err = capsys.readouterr()
    assert_no_secrets(out + err)


def exception_messages(exc: BaseException | None) -> str:
    parts: list[str] = []
    while exc is not None:
        parts += traceback.format_exception_only(exc)
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    return "".join(parts)


REFUSED = psycopg.OperationalError(
    'connection to server at "fake-host.example", port 5432 failed:'
    ' FATAL: password authentication failed for user "fakeuser"'
)


def test_regulatory_watch_that_cannot_connect_for_the_lock_names_only_the_port(monkeypatch, capsys):
    fake = Regulatory(monkeypatch)
    monkeypatch.setattr(psycopg, "connect", MagicMock(side_effect=REFUSED))
    message = r"^regulatory-watch run lock: cannot connect on port 5432 \(OperationalError\)$"
    with pytest.raises(RuntimeError, match=message) as info:
        watch.main(["--database-url", SESSION_URL])
    assert fake.did_nothing()
    out, err = capsys.readouterr()
    assert_no_secrets("".join(traceback.format_exception(info.value)) + exception_messages(info.value) + out + err)


def test_newsroom_that_cannot_connect_for_the_lock_names_only_the_port(monkeypatch, capsys):
    fake = Newsroom(monkeypatch, SESSION_URL)
    monkeypatch.setattr(psycopg, "connect", MagicMock(side_effect=REFUSED))
    message = r"^newsroom-pipeline run lock: cannot connect on port 5432 \(OperationalError\)$"
    with pytest.raises(RuntimeError, match=message) as info:
        pipeline.main()
    assert fake.started == []
    out, err = capsys.readouterr()
    assert_no_secrets("".join(traceback.format_exception(info.value)) + exception_messages(info.value) + out + err)


# --- 9: released at the end ------------------------------------------------------------------------------------------


def test_the_lock_is_released_after_a_run_and_after_a_run_that_raised(monkeypatch, capsys, runs_since):
    reg = Regulatory(monkeypatch)
    assert watch.main(["--database-url", db_url()]) == 0
    assert len(reg.holders_at_load[0]) == 1 and holders(REGULATORY_WATCH_LOCK) == []
    monkeypatch.setattr(watch, "load_cards", MagicMock(side_effect=RuntimeError("boom")))
    with pytest.raises(RuntimeError, match="boom"):
        watch.main(["--database-url", db_url()])
    assert holders(REGULATORY_WATCH_LOCK) == []

    news = Newsroom(monkeypatch, db_url())
    assert pipeline.main() == 0
    assert len(news.holders_at_start[0]) == 1 and holders(NEWSROOM_PIPELINE_LOCK) == []
    monkeypatch.setattr(pipeline, "load_registry", MagicMock(side_effect=RuntimeError("boom")))
    with pytest.raises(RuntimeError, match="boom"):
        pipeline.main()
    assert holders(NEWSROOM_PIPELINE_LOCK) == []
    assert runs_since() == [*ONE_RUN, ("summary", "failed")]


def test_try_run_lock_releases_when_its_body_raises():
    with pytest.raises(ValueError), try_run_lock(db_url(), REGULATORY_WATCH_LOCK) as acquired:
        assert acquired is True and len(holders(REGULATORY_WATCH_LOCK)) == 1
        raise ValueError("body failed")
    assert holders(REGULATORY_WATCH_LOCK) == []
    with try_run_lock(db_url(), REGULATORY_WATCH_LOCK) as acquired:
        assert acquired is True


@pytest.mark.parametrize(
    "env",
    [{"GITHUB_RUN_ID": "333"}, {"CLOUD_RUN_EXECUTION": "regulatory-watch-abc12"},
     {"GITHUB_RUN_ID": "444", "CLOUD_RUN_EXECUTION": "newsroom-pipeline-zz9"}],
)  # fmt: skip
def test_main_uses_the_same_lock_key_whatever_the_run_or_execution_id(env, monkeypatch, capsys, runs_since):
    """The key each main() locks is the literal one, also when GITHUB_RUN_ID / CLOUD_RUN_EXECUTION are set (#571)."""
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    reg = Regulatory(monkeypatch)
    with held_elsewhere(REGULATORY_WATCH_LOCK):
        assert watch.main(["--database-url", db_url()]) == 0
    assert reg.did_nothing()
    assert json_lines(capsys.readouterr().out) == [REGULATORY_SKIP]
    assert watch.main(["--database-url", db_url()]) == 0
    assert len(reg.holders_at_load[0]) == 1 and holders(REGULATORY_WATCH_LOCK) == []

    news = Newsroom(monkeypatch, db_url())
    with held_elsewhere(NEWSROOM_PIPELINE_LOCK):
        assert pipeline.main() == 0
    assert news.started == [] and runs_since() == []
    assert json_lines(capsys.readouterr().out)[-1] == NEWSROOM_SKIP
    assert pipeline.main() == 0
    assert len(news.started) == 1 and runs_since() == ONE_RUN
