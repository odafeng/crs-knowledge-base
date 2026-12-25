"""Paper Watch on Cloud Run: one run at a time, and a re-run after a failure neither misses nor repeats a paper (#570).

Needs Supabase local with migrations (GUTHUB_TEST_DATABASE_URL); skips without it unless GUTHUB_REQUIRE_DB=1. The
pipeline runs for real against the database (content_session, publish.py, tracking state); fetching, classification
and every outside service are fakes. The runs commit, so the content is restored afterwards.
"""

import os
import threading
import time
from unittest.mock import MagicMock

import content_writer
import pytest
from import_content import apply, build_rows

import config
import content_store
import main
from content_store import PAPER_WATCH_LOCK, content_session, paper_watch_lock
from publish import publish_paper
from test_content_writer import ROOT, copy_repo
from test_publish import ABSTRACT, TODAY, _paper

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL and os.environ.get("GUTHUB_REQUIRE_DB") != "1":
    pytest.skip("no test database", allow_module_level=True)


def candidate(n: int, *, doi: bool = True) -> dict:
    return {
        "topic": "mCRC-MSI-H",
        "title": f"Test trial {n}",
        "doi": f"10.9999/test-570-{n}" if doi else "",
        "pmid": f"5700000{n}",
        "journal": "Nat Med",
        "year": "2026",
        "abstract": ABSTRACT,
        "source": "pubmed",
        "publication_types": ["Clinical Trial, Phase II"],
    }


class FakeRun:
    """Fakes for everything outside the database. fetch honours the tracked state, as fetch_pubmed does."""

    def __init__(self, monkeypatch, pools: dict[str | None, list[dict]]):
        self.pools = pools
        self.runs = 0
        self.fetched: list[str | None] = []
        self.classified: list[dict] = []
        self.block: dict[str, threading.Event] = {}  # topic -> released when the test lets that run go on
        self.blocked = threading.Event()
        self.lock = threading.Lock()
        self.notify = MagicMock()
        self.news = MagicMock()
        monkeypatch.setattr(main, "fetch_pubmed", self.fetch)
        monkeypatch.setattr(main, "fetch_rss", lambda **_: [])
        monkeypatch.setattr(main, "classify_all", self.classify)
        monkeypatch.setattr(main, "summarize_new", MagicMock())
        monkeypatch.setattr(main, "write_news_for_new", self.news)
        monkeypatch.setattr(main, "revalidate_site", MagicMock())
        monkeypatch.setattr(main, "notify_papers", self.notify)
        monkeypatch.setattr(main, "ANTHROPIC_API_KEY", "")

    def fetch(self, topic=None, dry_run=False, **_):
        dois, pmids = config.tracked_ids(config.load_tracked_dois())
        with self.lock:
            self.fetched.append(topic)
            self.runs += 1
            run = self.runs
        return [dict(c, _run=run, _topic=topic) for c in self.pools[topic] if not config.is_tracked(c, dois, pmids)]

    def classify(self, research, dry_run=False, **_):
        for c in research:
            n = c["pmid"][-1]
            # Each run's model picks a new id and file name, as a real re-classification may.
            paper = _paper(id=f"test-570-{n}-r{c['_run']}", relations=[])
            c.update({k: v for k, v in paper.items() if k.startswith("ai_")})
            c["ai_suggested_filename"] = f"Test_570_{n}_r{c['_run']}.html"
            with self.lock:
                self.classified.append(c)
        gate = self.block.get(research[0]["_topic"]) if research else None
        if gate is not None:
            self.blocked.set()
            assert gate.wait(30)
        return research

    def status(self, key: str) -> list[str]:
        return [c.get("publish_status", "") for c in self.classified if (c["doi"] or f"pmid:{c['pmid']}") == key]


def fail_once(monkeypatch, name: str, exc: BaseException, when=lambda *a, **k: True):
    real = getattr(main, name)
    state = {"failed": False}

    def wrapper(*args, **kwargs):
        if not state["failed"] and when(*args, **kwargs):
            state["failed"] = True
            raise exc
        return real(*args, **kwargs)

    monkeypatch.setattr(main, name, wrapper)


class ServiceUnavailableError(Exception):
    """Stands for a 503 from the database pooler or an upstream API mid-run."""


def run_with_failing_tracking_writes(monkeypatch) -> None:
    """A run in which no tracking write gets through, neither the one after each paper (#574) nor the last one."""
    with monkeypatch.context() as m:
        m.setattr(main, "save_tracked_dois", MagicMock(side_effect=ServiceUnavailableError("503 Service Unavailable")))
        with pytest.raises(ServiceUnavailableError):
            main.run_pipeline()


def db():
    import psycopg

    return psycopg.connect(DB_URL, autocommit=True)


def papers_with(doi: str | None = None, pmid_paper: str | None = None) -> list[tuple]:
    with db() as conn:
        if doi is not None:
            return conn.execute("select id, source_file from app.papers where doi = %s", (doi,)).fetchall()
        return conn.execute(
            "select id, source_file from app.papers where id like %s and doi is null", (f"test-570-{pmid_paper}-%",)
        ).fetchall()


@pytest.fixture
def pipeline_db(tmp_path, monkeypatch):
    """Cutover committed for real; content, tracking and events are restored afterwards."""
    if not DB_URL:
        pytest.fail("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    import psycopg

    with psycopg.connect(DB_URL) as connection:
        connection.execute("update app.content_writer set writer = 'json', watermark = null")
        connection.execute("delete from app.publish_events")
        apply(connection, build_rows(ROOT))
        connection.commit()
        content_writer.cutover(connection, copy_repo(tmp_path))
    monkeypatch.setenv("GUTHUB_CONTENT_DATABASE_URL", DB_URL)
    yield
    with psycopg.connect(DB_URL, autocommit=True) as connection:
        connection.execute("update app.content_writer set writer = 'json', watermark = null")
        connection.execute("delete from app.publish_events")
        connection.execute("delete from app.paper_watch_state")
        connection.execute("delete from app.papers where id like 'test-570-%'")
        apply(connection, build_rows(ROOT))


# --- re-runs after a failure -----------------------------------------------------------------------------------------


def test_rerun_after_a_503_between_publish_and_tracking_neither_repeats_nor_holds(pipeline_db, monkeypatch):
    fake = FakeRun(monkeypatch, {None: [candidate(1)]})
    run_with_failing_tracking_writes(monkeypatch)
    assert len(papers_with("10.9999/test-570-1")) == 1
    assert "10.9999/test-570-1" not in config.load_tracked_dois()
    assert fake.notify.call_count == 1

    main.run_pipeline()

    rows = papers_with("10.9999/test-570-1")
    assert len(rows) == 1 and rows[0][0] == "test-570-1-r1"  # the first run's page, not a second one
    assert fake.status("10.9999/test-570-1") == ["auto", "published_earlier"]
    assert config.load_tracked_dois()["10.9999/test-570-1"]["score"] == 4
    assert fake.notify.call_count == 1  # not announced again
    assert fake.news.call_count == 1
    with db() as conn:
        keys = [r[0] for r in conn.execute("select key from app.publish_events where key like '%test-570-1%'")]
    assert keys == ["publish_paper:10.9999/test-570-1:paper-watch"]

    main.run_pipeline()  # tracked now: not fetched, not classified again
    assert len(fake.status("10.9999/test-570-1")) == 2


def test_rerun_after_a_503_before_the_publish_commits_publishes_it_once(pipeline_db, monkeypatch):
    fake = FakeRun(monkeypatch, {None: [candidate(1), candidate(2)]})
    fail_once(
        monkeypatch,
        "publish_paper",
        ServiceUnavailableError("503 Service Unavailable"),
        when=lambda paper, *a, **k: paper["doi"] == "10.9999/test-570-2",
    )
    with pytest.raises(ServiceUnavailableError):
        main.run_pipeline()
    assert len(papers_with("10.9999/test-570-1")) == 1
    assert papers_with("10.9999/test-570-2") == []
    tracked = config.load_tracked_dois()
    assert "10.9999/test-570-1" in tracked and "10.9999/test-570-2" not in tracked  # saved paper by paper (#574)

    main.run_pipeline()

    assert len(papers_with("10.9999/test-570-1")) == 1
    assert len(papers_with("10.9999/test-570-2")) == 1
    assert fake.status("10.9999/test-570-1") == ["auto"]  # not classified again
    assert fake.status("10.9999/test-570-2") == ["", "auto"]  # interrupted, then published
    tracked = config.load_tracked_dois()
    assert {"10.9999/test-570-1", "10.9999/test-570-2"} <= tracked.keys()
    assert [p["doi"] for p in fake.notify.call_args.args[0]] == ["10.9999/test-570-2"]


def test_a_paper_without_doi_is_not_published_twice_under_a_new_id(pipeline_db, monkeypatch):
    fake = FakeRun(monkeypatch, {None: [candidate(3, doi=False)]})
    run_with_failing_tracking_writes(monkeypatch)
    main.run_pipeline()
    assert [r[0] for r in papers_with(pmid_paper="3")] == ["test-570-3-r1"]
    assert fake.status("pmid:57000003") == ["auto", "published_earlier"]
    assert "pmid:57000003" in config.load_tracked_dois()


def test_a_paper_published_under_another_key_counts_as_published(pipeline_db, monkeypatch):
    """Published before #570 (a per-execution key) or through another path: found by its DOI in the KB."""
    paper = _paper(id="test-570-1-old", relations=[]) | {"doi": "10.9999/test-570-1"}
    paper["ai_suggested_filename"] = "Test_570_1_old.html"
    with content_session("publish_paper", paper["doi"], key="publish_paper:10.9999/test-570-1:local-x") as session:
        session.record(f"publish {publish_paper(paper, 'auto', TODAY, **session.kb_args)['id']}")
    fake = FakeRun(monkeypatch, {None: [candidate(1)]})

    main.run_pipeline()

    assert [r[0] for r in papers_with("10.9999/test-570-1")] == ["test-570-1-old"]
    assert fake.status("10.9999/test-570-1") == ["published_earlier"]
    assert "10.9999/test-570-1" in config.load_tracked_dois()
    fake.notify.assert_not_called()


# --- overlapping runs ------------------------------------------------------------------------------------------------


def waiting_on_the_lock(timeout: float = 10) -> bool:
    deadline = time.monotonic() + timeout
    with db() as conn:
        while time.monotonic() < deadline:
            row = conn.execute(
                "select count(*) from pg_locks where locktype = 'advisory' and not granted"
                " and objid = (hashtext(%s)::bigint & 4294967295)::oid",
                (PAPER_WATCH_LOCK,),
            ).fetchone()
            if row[0]:
                return True
            time.sleep(0.05)
    return False


def test_overlapping_runs_take_turns_and_lose_nothing(pipeline_db, monkeypatch):
    shared, only_a, only_b = candidate(1), candidate(2), candidate(3)
    fake = FakeRun(monkeypatch, {"a": [shared, only_a], "b": [shared, only_b]})
    real_tracking = main.update_tracking

    def slow_tracking(*args):
        time.sleep(0.3)  # widen the gap between publishing and tracking
        real_tracking(*args)

    monkeypatch.setattr(main, "update_tracking", slow_tracking)
    fake.block["a"] = threading.Event()
    errors: list[BaseException] = []

    def run(topic: str) -> None:
        try:
            main.run_pipeline(topic=topic)
        except BaseException as exc:
            errors.append(exc)

    first = threading.Thread(target=run, args=("a",))
    first.start()
    assert fake.blocked.wait(10)
    second = threading.Thread(target=run, args=("b",))
    second.start()
    try:
        assert waiting_on_the_lock(), "the second run did not wait for the first"
        assert fake.fetched == ["a"]  # the second has not even read the tracked state
    finally:
        fake.block["a"].set()
        first.join(30)
        second.join(30)
    assert errors == []
    assert fake.fetched == ["a", "b"]
    assert len(fake.status(shared["doi"])) == 1  # the second run saw it tracked and skipped it
    for c in (shared, only_a, only_b):
        assert len(papers_with(c["doi"])) == 1
    assert {shared["doi"], only_a["doi"], only_b["doi"]} <= config.load_tracked_dois().keys()


# --- the lock itself -------------------------------------------------------------------------------------------------


def held_advisory(pid: int) -> set[tuple[int, int]]:
    with db() as other:
        rows = other.execute(
            "select classid::bigint, objid::bigint from pg_locks where locktype = 'advisory' and granted and pid = %s",
            (pid,),
        ).fetchall()
    return {tuple(r) for r in rows}


@pytest.mark.parametrize(
    "env",
    [{}, {"GITHUB_RUN_ID": "111"}, {"GITHUB_RUN_ID": "222", "CLOUD_RUN_EXECUTION": "paper-watch-x7k2p"}],
)
def test_the_lock_key_is_a_constant(env, monkeypatch):
    if not DB_URL:
        pytest.fail("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    monkeypatch.setenv("GUTHUB_CONTENT_DATABASE_URL", DB_URL)
    for name in ("GITHUB_RUN_ID", "CLOUD_RUN_EXECUTION"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with db() as conn:
        expected = conn.execute(
            "select (k >> 32) & 4294967295, k & 4294967295 from (select hashtext(%s)::bigint k) s", (PAPER_WATCH_LOCK,)
        ).fetchone()
        with conn.transaction():
            conn.execute("select pg_advisory_xact_lock(hashtext('guthub-content-writer'))")
            writer = held_advisory(conn.info.backend_pid)
    with paper_watch_lock() as lock:
        pid = lock.info.backend_pid
        held = held_advisory(pid)
        wait = lock.execute("show lock_timeout").fetchone()[0]
    assert wait == "30min"  # how long a run queues behind an earlier one; the job's task timeout is an hour
    assert held == {tuple(expected)}
    assert held != writer and len(writer) == 1
    assert held_advisory(pid) == set()  # released on the way out


def test_a_run_that_cannot_get_the_lock_in_time_gives_up(monkeypatch):
    if not DB_URL:
        pytest.fail("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    monkeypatch.setenv("GUTHUB_CONTENT_DATABASE_URL", DB_URL)
    monkeypatch.setattr(content_store, "LOCK_WAIT", "200ms")
    with db() as holder:
        holder.execute("select pg_advisory_lock(hashtext(%s))", (PAPER_WATCH_LOCK,))
        with pytest.raises(RuntimeError, match="另一個 Paper Watch 執行"), paper_watch_lock():
            pass


def test_without_a_database_the_lock_does_nothing(monkeypatch):
    import psycopg

    monkeypatch.delenv("GUTHUB_CONTENT_DATABASE_URL", raising=False)
    monkeypatch.setattr(psycopg, "connect", MagicMock(side_effect=AssertionError("no database in JSON mode")))
    with paper_watch_lock() as lock:
        assert lock is None
    monkeypatch.setattr(main, "fetch_pubmed", lambda **_: [])
    monkeypatch.setattr(main, "fetch_rss", lambda **_: [])
    assert main.run_pipeline() is False


# --- port 6543, keepalives, a lock lost mid-run, the run summary (#570 follow-up) ------------------------------------

#: Synthetic connection strings only; none of these hosts or credentials exist.
FAKE_FRAGMENTS = ("postgresql://", "fakeuser", "fakepass", "fake-host.example", "fakedb")
POOLER_URLS = [
    "postgresql://fakeuser:fakepass@fake-host.example:6543/fakedb",
    "host=fake-host.example port=6543 user=fakeuser password=fakepass dbname=fakedb",
    "postgresql://fakeuser:fakepass@fake-host.example:5432,fake-host.example:6543/fakedb",
    "host=fake-host.example,fake-host.example port=5432,6543 user=fakeuser password=fakepass dbname=fakedb",
]
SESSION_URLS = [
    "postgresql://fakeuser:fakepass@fake-host.example:5432/fakedb",
    "host=fake-host.example port=5432 user=fakeuser password=fakepass dbname=fakedb",
    "postgresql://fakeuser:fakepass@fake-host.example/fakedb",  # no port: libpq's 5432, as before
]


def assert_no_secrets(text: str) -> None:
    for fragment in FAKE_FRAGMENTS:
        assert fragment not in text


class Redirect:
    """The job sees a fake connection string; every connection to it reaches the test database instead."""

    def __init__(self, monkeypatch, fake: str):
        import psycopg

        self.real = psycopg.connect
        self.fake = fake
        self.calls: list[dict] = []
        self.lock_pids: list[int] = []
        monkeypatch.setattr(psycopg, "connect", self.connect)
        monkeypatch.setenv("GUTHUB_CONTENT_DATABASE_URL", fake)

    def connect(self, conninfo: str = "", **kwargs):
        if conninfo != self.fake:  # the test's own connections
            return self.real(conninfo, **kwargs)
        assert DB_URL
        conn = self.real(DB_URL, **kwargs)
        self.calls.append(kwargs)
        if "keepalives" in kwargs:
            self.lock_pids.append(conn.info.backend_pid)
        return conn


def lock_holders() -> list[int]:
    with db() as conn:
        rows = conn.execute(
            "select pid from pg_locks where locktype = 'advisory' and granted"
            " and objid = (hashtext(%s)::bigint & 4294967295)::oid",
            (PAPER_WATCH_LOCK,),
        ).fetchall()
    return [r[0] for r in rows]


def holders_at_fetch(monkeypatch, fake: FakeRun) -> list[list[int]]:
    seen: list[list[int]] = []

    def fetch(**kwargs):
        seen.append(lock_holders())
        return fake.fetch(**kwargs)

    monkeypatch.setattr(main, "fetch_pubmed", fetch)
    return seen


@pytest.mark.parametrize("url", POOLER_URLS)
def test_on_the_transaction_pooler_the_run_goes_on_without_the_lock(url, pipeline_db, monkeypatch, capsys):
    redirect = Redirect(monkeypatch, url)
    fake = FakeRun(monkeypatch, {None: [candidate(1)]})
    holders = holders_at_fetch(monkeypatch, fake)

    main.run_pipeline()

    assert holders == [[]]  # nobody held the run lock while this run read the tracked state
    assert redirect.lock_pids == [] and redirect.calls  # no lock connection, the other connections as usual
    assert len(papers_with("10.9999/test-570-1")) == 1
    # No lock connection, so there is nothing to check before the tracking write: it goes ahead.
    assert "10.9999/test-570-1" in config.load_tracked_dois()
    out, err = capsys.readouterr()
    assert [line for line in out.splitlines() if "WARN" in line or "run lock" in line] == []
    warnings = [line for line in err.splitlines() if "WARN" in line or "run lock" in line]
    assert warnings == [
        "[WARN] paper-watch run lock skipped: transaction-pooler port 6543 is not session mode;"
        " stable dedup key still prevents duplicate publishes"
    ]
    assert "run lock on port" not in out
    assert_no_secrets(out + err)


@pytest.mark.parametrize("url", SESSION_URLS)
def test_on_any_other_port_the_run_holds_the_lock_on_a_keepalive_connection(url, pipeline_db, monkeypatch, capsys):
    redirect = Redirect(monkeypatch, url)
    fake = FakeRun(monkeypatch, {None: [candidate(1)]})
    holders = holders_at_fetch(monkeypatch, fake)

    main.run_pipeline()

    assert len(redirect.lock_pids) == 1
    assert holders == [redirect.lock_pids]  # the keepalive connection is the one holding the lock
    lock_calls = [kw for kw in redirect.calls if "keepalives" in kw]
    assert lock_calls == [
        {"autocommit": True, "keepalives": 1, "keepalives_idle": 30, "keepalives_interval": 10, "keepalives_count": 3}
    ]
    assert len(redirect.calls) > 1  # the other connections exist and keep libpq's defaults
    assert "10.9999/test-570-1" in config.load_tracked_dois()
    out, err = capsys.readouterr()
    assert "[Paper Watch] run lock on port 5432" in out.splitlines()
    assert "run lock skipped" not in err
    assert_no_secrets(out + err)


@pytest.mark.parametrize(
    ("url", "ports"),
    [
        ("postgresql://fakeuser:fakepass@fake-host.example:6543/fakedb", [6543]),
        ("postgres://fakeuser:fakepass@fake-host.example/fakedb", [5432]),
        ("host=fake-host.example port=6543 user=fakeuser password=fakepass", [6543]),
        ("host=fake-host.example user=fakeuser", [5432]),
        ("postgresql://fakeuser:fakepass@fake-host.example:5432,fake-host.example:6543/fakedb", [5432, 6543]),
        ("postgresql://fakeuser@fake-host.example,fake-host.example:6543/fakedb", [5432, 6543]),
        ("host=fake-host.example,fake-host.example port=5432,6543", [5432, 6543]),
    ],
)
def test_database_ports_reads_both_libpq_forms(url, ports, monkeypatch):
    monkeypatch.delenv("PGPORT", raising=False)
    assert content_store.database_ports(url) == ports


@pytest.mark.parametrize(
    "url",
    [
        "password=fakepass fakeuser@fake-host.example/fakedb",  # libpq quotes the stray word
        "postgresql://fakeuser:fakepass@fake-host.example:6543/fakedb?fakepass=1",  # and the bad parameter
        "postgresql://fakeuser:fakepass@fake-host.example:65x43/fakedb",
    ],
)
def test_a_connection_string_that_does_not_parse_fails_without_quoting_it(url, monkeypatch, capsys):
    import traceback

    import psycopg

    monkeypatch.setenv("GUTHUB_CONTENT_DATABASE_URL", url)
    monkeypatch.setattr(psycopg, "connect", MagicMock(side_effect=AssertionError("must not connect")))
    with pytest.raises(ValueError) as info, paper_watch_lock():
        pass
    out, err = capsys.readouterr()
    assert_no_secrets("".join(traceback.format_exception(info.value)) + out + err)


def test_a_lock_connection_that_cannot_connect_fails_naming_only_the_port(monkeypatch, capsys):
    import traceback

    import psycopg

    monkeypatch.setenv("GUTHUB_CONTENT_DATABASE_URL", SESSION_URLS[0])
    refused = psycopg.OperationalError(
        'connection to server at "fake-host.example", port 5432 failed:'
        ' FATAL: password authentication failed for user "fakeuser"'
    )
    monkeypatch.setattr(psycopg, "connect", MagicMock(side_effect=refused))
    with pytest.raises(RuntimeError, match="cannot connect on port 5432") as info, paper_watch_lock():
        pass
    out, err = capsys.readouterr()
    assert_no_secrets("".join(traceback.format_exception(info.value)) + out + err)


def test_without_a_database_nothing_is_logged_or_checked(monkeypatch, capsys):
    monkeypatch.delenv("GUTHUB_CONTENT_DATABASE_URL", raising=False)
    with paper_watch_lock() as lock:
        assert lock is None
        content_store.check_run_lock()  # nothing to check: returns
    assert capsys.readouterr() == ("", "")


def exception_messages(exc: BaseException | None) -> str:
    """The messages along the chain a traceback would print, without its file paths."""
    import traceback

    parts: list[str] = []
    while exc is not None:
        parts += traceback.format_exception_only(exc)
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    return "".join(parts)


def test_a_lock_connection_lost_mid_run_fails_the_job_before_the_tracking_write(pipeline_db, monkeypatch, capsys):
    from psycopg.conninfo import conninfo_to_dict

    Redirect(monkeypatch, SESSION_URLS[0])
    fake = FakeRun(monkeypatch, {None: [candidate(1)]})
    real_classify = fake.classify

    def classify_then_lose_the_lock(research, dry_run=False, **_):
        [pid] = lock_holders()
        with db() as conn:
            conn.execute("select pg_terminate_backend(%s)", (pid,))
            deadline = time.monotonic() + 10
            while conn.execute("select 1 from pg_stat_activity where pid = %s", (pid,)).fetchone():
                assert time.monotonic() < deadline
                time.sleep(0.05)
        return real_classify(research, dry_run)

    monkeypatch.setattr(main, "classify_all", classify_then_lose_the_lock)
    with pytest.raises(RuntimeError, match="run lock connection lost") as info:
        main.run_pipeline()
    out, err = capsys.readouterr()
    assert_no_secrets(out + err)
    assert DB_URL
    reached = conninfo_to_dict(DB_URL)  # where the lock connection really was: its details stay out of the error too
    messages = exception_messages(info.value)
    assert_no_secrets(messages)
    for part in ("host", "user", "password"):
        assert not reached.get(part) or str(reached[part]) not in messages
    assert len(papers_with("10.9999/test-570-1")) == 1  # published under the stable key before the check
    assert "10.9999/test-570-1" not in config.load_tracked_dois()

    monkeypatch.setattr(main, "classify_all", real_classify)
    main.run_pipeline()  # the re-run finds it published and records it
    assert fake.status("10.9999/test-570-1") == ["auto", "published_earlier"]
    assert "10.9999/test-570-1" in config.load_tracked_dois()
    assert fake.notify.call_count == 1


def publish_under_another_key(n: int) -> None:
    paper = _paper(id=f"test-570-{n}-old", relations=[]) | {"doi": f"10.9999/test-570-{n}"}
    paper["ai_suggested_filename"] = f"Test_570_{n}_old.html"
    with content_session("publish_paper", paper["doi"], key=f"publish_paper:{paper['doi']}:local-x") as session:
        session.record(f"publish {publish_paper(paper, 'auto', TODAY, **session.kb_args)['id']}")


def test_the_run_summary_counts_papers_published_earlier(pipeline_db, monkeypatch, capsys):
    publish_under_another_key(1)
    FakeRun(monkeypatch, {None: [candidate(1), candidate(2)]})
    main.run_pipeline()
    out = capsys.readouterr().out
    assert (
        "[Pipeline] 1 published, 0 skipped after auto-review, 1 published earlier,"
        " 0 transient API failure, retry next run, 0 held after 3 transient API failures"
    ) in out.splitlines()


def test_the_backfill_summary_counts_papers_published_earlier(pipeline_db, monkeypatch, capsys):
    publish_under_another_key(1)
    fake = FakeRun(monkeypatch, {None: [candidate(1), candidate(2)]})
    monkeypatch.setattr(main, "fetch_backfill", lambda *a, **k: fake.fetch())
    monkeypatch.setattr(main, "fill_domains", MagicMock())
    assert main.run_backfill("mCRC-MSI-H", 5, 2020, 10) == 1
    out = capsys.readouterr().out
    assert (
        "[Backfill] mCRC-MSI-H: 1 published, 1 published earlier, 0 transient API failure, retry next run,"
        " 0 held after 3 transient API failures, from 2 classified"
    ) in out.splitlines()
