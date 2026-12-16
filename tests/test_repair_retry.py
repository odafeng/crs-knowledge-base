"""A brief outage of the repair API no longer holds a paper for good (#578).

The repair call failing with a 5xx, a 429, a timeout or a dropped connection leaves the paper untracked, so the next
run fetches, classifies and repairs it again; after MAX_REPAIR_OUTAGES such runs it is held, as before. The count lives
under a reserved key in tracked-dois and is written with the tracked papers, after the run-lock check.

The unit tests need nothing outside the process. The pipeline tests run against the local database (as
test_paper_watch_lock.py does) and skip without GUTHUB_TEST_DATABASE_URL unless GUTHUB_REQUIRE_DB=1. The Anthropic
client is always a fake.
"""

import os
import re
import threading
from unittest.mock import MagicMock

import anthropic
import pytest

import agent_tools
import classify
import config
import main
from classify import MAX_REPAIR_OUTAGES, RepairUnavailableError, is_transient_api_error, repair_paper
from config import REPAIR_RETRIES_KEY, repair_retries, set_repair_retries, tracked_ids, tracked_papers
from test_publish import ABSTRACT, TODAY, _paper

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")


# --- Anthropic errors, built the way the SDK builds them -------------------------------------------------------------


def status_error(code: int, cls: type[anthropic.APIStatusError] = anthropic.APIStatusError) -> anthropic.APIStatusError:
    return cls(f"Error code: {code}", response=MagicMock(status_code=code, headers={}), body=None)


def timeout_error() -> anthropic.APITimeoutError:
    return anthropic.APITimeoutError(request=MagicMock())


def connection_error() -> anthropic.APIConnectionError:
    return anthropic.APIConnectionError(request=MagicMock())


def submit_response(submission: dict) -> MagicMock:
    block = MagicMock(type="tool_use", input=submission, id="submit_1")
    block.name = "submit_classification"
    return MagicMock(stop_reason="tool_use", content=[block], stop_details=None)


def refusal_response() -> MagicMock:
    return MagicMock(stop_reason="refusal", content=[], stop_details=MagicMock(category="cyber"))


def text_response() -> MagicMock:
    return MagicMock(stop_reason="end_turn", content=[MagicMock(type="text", text="no tool call")], stop_details=None)


def fixed_submission(paper_id: str, filename: str) -> dict:
    """What a successful repair submits: the gate-passing entry test_publish._paper describes."""
    good = _paper(id=paper_id, relations=[])
    return {
        "relevance_score": 4,
        "contextual_analysis": good["ai_analysis"],
        "bottom_line": good["ai_bottom_line"],
        "suggested_js": good["ai_suggested_js"],
        "suggested_filename": filename,
        "relations": [],
        "evidence": good["ai_evidence"],
    }


class RepairApi:
    """A fake Anthropic client for the repair call. Each call takes the next outcome: an exception to raise, or a
    response to return. A callable outcome is called with the request's parameters to build the response."""

    def __init__(self, outcomes: list):
        self.outcomes = list(outcomes)
        self.calls = 0
        self.beta = MagicMock()
        self.beta.messages.create.side_effect = self.create

    def create(self, **params):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome if isinstance(outcome, MagicMock) else outcome(params)


# --- T6: which failures are transient --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("make", "transient"),
    [
        (lambda: status_error(500, anthropic.InternalServerError), True),
        (lambda: status_error(502, anthropic.InternalServerError), True),
        (lambda: status_error(503, anthropic.InternalServerError), True),
        (lambda: status_error(503, anthropic.ServiceUnavailableError), True),
        (lambda: status_error(504, anthropic.APIStatusError), True),
        (lambda: status_error(529, anthropic.APIStatusError), True),  # overloaded
        (timeout_error, True),
        (connection_error, True),
        (lambda: status_error(400, anthropic.BadRequestError), False),
        (lambda: status_error(401, anthropic.AuthenticationError), False),
        (lambda: status_error(403, anthropic.PermissionDeniedError), False),
        (lambda: status_error(404, anthropic.NotFoundError), False),
        (lambda: status_error(408, anthropic.APIStatusError), False),
        (lambda: status_error(429, anthropic.RateLimitError), True),  # rate limited
        (lambda: status_error(429, anthropic.APIStatusError), True),
        (lambda: status_error(499, anthropic.APIStatusError), False),
        (lambda: RuntimeError("timeout"), False),
        (lambda: ValueError("bad json"), False),
        (lambda: TimeoutError("socket timeout outside the SDK"), False),
        (lambda: KeyError("submission"), False),
    ],
    ids=[
        "500",
        "502",
        "503",
        "503-service-unavailable",
        "504",
        "529-overloaded",
        "timeout",
        "connection",
        "400",
        "401",
        "403",
        "404",
        "408",
        "429-rate-limit",
        "429",
        "499",
        "runtime-error",
        "value-error",
        "builtin-timeout",
        "key-error",
    ],
)
def test_only_5xx_429_timeouts_and_dropped_connections_are_transient(make, transient):
    assert is_transient_api_error(make()) is transient


# --- repair_paper: transient raises, permanent returns False ---------------------------------------------------------


@pytest.fixture
def no_prompt(monkeypatch):
    monkeypatch.setattr(classify, "build_system_prompt", lambda topic: "system")


@pytest.mark.parametrize(
    "error",
    [
        status_error(503, anthropic.InternalServerError),
        status_error(529),
        status_error(429, anthropic.RateLimitError),
        timeout_error(),
        connection_error(),
    ],
    ids=["503", "529", "429", "timeout", "connection"],
)
def test_repair_paper_raises_on_a_transient_failure(error, no_prompt):
    api = RepairApi([error])
    with pytest.raises(RepairUnavailableError) as info:
        repair_paper(api, _paper(n=51), ["n"])  # type: ignore[arg-type]
    assert info.value.__cause__ is error
    assert api.calls == 1


@pytest.mark.parametrize(
    "outcomes",
    [
        [status_error(400, anthropic.BadRequestError)],
        [status_error(401, anthropic.AuthenticationError)],
        [RuntimeError("timeout")],
        [refusal_response()],
        [text_response(), text_response()],  # no submission, even after the nudge
    ],
    ids=["400", "401", "other-exception", "refusal", "no-submission"],
)
def test_repair_paper_returns_false_on_a_permanent_failure(outcomes, no_prompt):
    assert repair_paper(RepairApi(outcomes), _paper(n=51), ["n"]) is False  # type: ignore[arg-type]


def test_a_transient_failure_after_the_nudge_also_raises(no_prompt):
    with pytest.raises(RepairUnavailableError):
        repair_paper(RepairApi([text_response(), timeout_error()]), _paper(n=51), ["n"])  # type: ignore[arg-type]


# --- publish_or_hold and update_tracking without a database ----------------------------------------------------------


class Store:
    """tracked-dois and tracked-abstracts in memory, in place of the JSON files or the database."""

    def __init__(self, monkeypatch, dois: dict | None = None):
        self.dois: dict = dois or {}
        self.abstracts: dict = {}
        self.saves = 0
        monkeypatch.delenv("GUTHUB_CONTENT_DATABASE_URL", raising=False)
        monkeypatch.setattr(main, "load_tracked_dois", lambda: _copy(self.dois))
        monkeypatch.setattr(main, "load_tracked_abstracts", lambda: _copy(self.abstracts))
        monkeypatch.setattr(main, "save_tracked_dois", self.save_dois)
        monkeypatch.setattr(main, "save_tracked_abstracts", lambda data: setattr(self, "abstracts", _copy(data)))

    def save_dois(self, data: dict) -> None:
        self.saves += 1
        self.dois = _copy(data)

    def retries(self) -> dict:
        return repair_retries(self.dois)


def _copy(data: dict) -> dict:
    import json

    return json.loads(json.dumps(data))


@pytest.fixture
def offline(monkeypatch, no_prompt):
    """publish_or_hold with an API key and a fake repair client; publishing itself is a fake."""
    import content_store

    monkeypatch.setattr(content_store, "json_writer_active", lambda: True)
    monkeypatch.setattr(main, "ANTHROPIC_API_KEY", "test-key")
    published = MagicMock(side_effect=lambda paper, *a, **k: {"id": paper["ai_suggested_js"]["id"], "file": "f"})
    monkeypatch.setattr(main, "publish_paper", published)
    monkeypatch.setattr(main, "_refuse_if_published", lambda paper, kb: None)
    return published


def run_once(monkeypatch, api: RepairApi, papers: list[dict]) -> tuple[list[dict], list[dict]]:
    """One run's publish step and tracking write, as run_pipeline does them."""
    monkeypatch.setattr(main, "Anthropic", lambda **_: api)
    published, held = main.publish_or_hold(papers, TODAY, dry_run=False)
    main.update_tracking(papers, [], TODAY)
    return published, held


def fresh(n: int = 51) -> dict:
    return _paper(n=n, relations=[])


DOI = "10.9999/test-auto"


def test_offline_a_transient_failure_retries_next_run_and_a_success_clears_the_count(monkeypatch, offline):
    store = Store(monkeypatch)
    paper = fresh()
    published, held = run_once(monkeypatch, RepairApi([status_error(503, anthropic.InternalServerError)]), [paper])
    assert (published, held) == ([], [])
    assert paper["publish_status"] == "repair_retry"
    assert DOI not in tracked_papers(store.dois)
    assert store.retries() == {DOI: 1}

    paper = fresh()
    api = RepairApi([submit_response(fixed_submission("test-auto-2026", "Test_NatMed_2026.html"))])
    published, held = run_once(monkeypatch, api, [paper])
    assert published == [paper] and held == []
    assert DOI in store.dois
    assert REPAIR_RETRIES_KEY not in store.dois  # emptied, so removed
    assert offline.call_count == 1


@pytest.mark.parametrize(
    "errors",
    [
        [status_error(503, anthropic.InternalServerError), status_error(529), timeout_error()],
        [connection_error(), status_error(500, anthropic.InternalServerError), status_error(504)],
        [status_error(429, anthropic.RateLimitError) for _ in range(3)],
    ],
    ids=["503-529-timeout", "connection-500-504", "429-429-429"],
)
def test_offline_the_third_outage_holds_and_tracks_the_paper(errors, monkeypatch, offline):
    store = Store(monkeypatch)
    statuses = []
    for run, error in enumerate(errors, start=1):
        paper = fresh()
        _, held = run_once(monkeypatch, RepairApi([error]), [paper])
        statuses.append(paper["publish_status"])
        if run < MAX_REPAIR_OUTAGES:
            assert store.retries() == {DOI: run}
            assert DOI not in tracked_papers(store.dois)
    assert statuses == ["repair_retry", "repair_retry", "held"]
    assert held == [paper]
    assert paper["gate_reasons"][-1] == f"自動修正 API 連續 {MAX_REPAIR_OUTAGES} 次執行都暫時失敗"
    assert len(paper["gate_reasons"]) > 1  # the gate's own reasons are kept
    assert store.dois[DOI]["score"] == 4
    assert REPAIR_RETRIES_KEY not in store.dois
    offline.assert_not_called()


@pytest.mark.parametrize(
    "outcomes",
    [
        [status_error(400, anthropic.BadRequestError)],
        [refusal_response()],
        [text_response(), text_response()],
        [RuntimeError("parse")],
    ],
    ids=["400", "refusal", "no-submission", "other-exception"],
)
def test_offline_a_permanent_failure_holds_at_once_without_a_count(outcomes, monkeypatch, offline):
    """T3: unchanged from before #578, and a count left by earlier outages is cleared."""
    store = Store(monkeypatch, {REPAIR_RETRIES_KEY: {DOI: 2, "10.9999/other": 1}})
    paper = fresh()
    published, held = run_once(monkeypatch, RepairApi(outcomes), [paper])
    assert published == [] and held == [paper]
    assert paper["publish_status"] == "held"
    assert not any("暫時失敗" in r for r in paper["gate_reasons"])
    assert "repair_outages" not in paper
    assert DOI in store.dois
    assert store.retries() == {"10.9999/other": 1}  # another paper's count is left alone


def test_offline_published_earlier_clears_the_count(monkeypatch, offline):
    store = Store(monkeypatch, {REPAIR_RETRIES_KEY: {DOI: 1}})

    def already(paper, kb):
        raise main.PublishedEarlierError("test-auto-2026 already has DOI")

    monkeypatch.setattr(main, "_refuse_if_published", already)
    paper = fresh(n=56)  # passes the gate: no repair
    api = RepairApi([])
    published, held = run_once(monkeypatch, api, [paper])
    assert (published, held, paper["publish_status"]) == ([], [], "published_earlier")
    assert api.calls == 0
    assert DOI in store.dois and REPAIR_RETRIES_KEY not in store.dois


def test_offline_the_outage_count_is_read_from_the_tracked_state(monkeypatch, offline):
    """A count saved by earlier runs is what this run adds one to (M4)."""
    store = Store(monkeypatch, {REPAIR_RETRIES_KEY: {DOI: MAX_REPAIR_OUTAGES - 1}})
    paper = fresh()
    _, held = run_once(monkeypatch, RepairApi([timeout_error()]), [paper])
    assert held == [paper] and paper["repair_outages"] == MAX_REPAIR_OUTAGES
    assert DOI in store.dois


def test_offline_one_outage_ends_the_paper_s_repairs_for_this_run(monkeypatch, offline):
    Store(monkeypatch)
    api = RepairApi([status_error(503, anthropic.InternalServerError)])
    run_once(monkeypatch, api, [fresh()])
    assert api.calls == 1


def test_offline_publish_or_hold_writes_no_tracking(monkeypatch, offline):
    """The count is written by update_tracking only, after publishing (M14)."""
    store = Store(monkeypatch)
    monkeypatch.setattr(main, "Anthropic", lambda **_: RepairApi([timeout_error()]))
    main.publish_or_hold([fresh()], TODAY, dry_run=False)
    assert store.saves == 0 and store.dois == {}


def test_offline_a_lost_run_lock_writes_no_count(monkeypatch, offline):
    """check_run_lock fails before the tracking write: neither the paper nor its count is saved (M14)."""
    store = Store(monkeypatch, {"10.9999/kept": {"topic": "t", "added": TODAY, "score": 4}})
    monkeypatch.setattr(main, "Anthropic", lambda **_: RepairApi([timeout_error()]))
    paper = fresh()
    main.publish_or_hold([paper], TODAY, dry_run=False)
    monkeypatch.setattr(main, "check_run_lock", MagicMock(side_effect=RuntimeError("run lock connection lost")))
    with pytest.raises(RuntimeError):
        main.update_tracking([paper], [], TODAY)
    assert store.saves == 0
    assert store.dois == {"10.9999/kept": {"topic": "t", "added": TODAY, "score": 4}}


def test_offline_a_paper_without_doi_is_counted_by_pmid(monkeypatch, offline):
    store = Store(monkeypatch)
    paper = fresh() | {"doi": ""}
    run_once(monkeypatch, RepairApi([connection_error()]), [paper])
    assert store.retries() == {"pmid:99999999": 1}
    assert tracked_ids(store.dois) == (set(), set())


# --- T4 without a database: the summary lines ------------------------------------------------------------------------


def test_offline_the_backfill_summary_counts_retries_and_papers_held_after_outages(monkeypatch, offline, capsys):
    store = Store(monkeypatch, {REPAIR_RETRIES_KEY: {"10.9999/a": MAX_REPAIR_OUTAGES - 1}})
    a, b = fresh() | {"doi": "10.9999/a", "pmid": "1"}, fresh() | {"doi": "10.9999/b", "pmid": "2"}
    monkeypatch.setattr(main, "Anthropic", lambda **_: RepairApi([timeout_error(), status_error(529)]))
    monkeypatch.setattr(main, "fetch_backfill", lambda *a_, **k: [a, b])
    monkeypatch.setattr(main, "split_commentary", lambda c: (c, []))
    monkeypatch.setattr(main, "classify_all", lambda batch, dry_run=False: batch)
    monkeypatch.setattr(main, "check_run_lock", lambda: None)
    assert main.run_backfill("mCRC-MSI-H", 5, 2020, 10) == 0
    out = capsys.readouterr().out
    assert (
        "[Backfill] mCRC-MSI-H: 0 published, 0 published earlier, 1 transient API failure, retry next run,"
        " 1 held after 3 transient API failures, from 2 classified"
    ) in out.splitlines()
    assert "10.9999/a" in store.dois and "10.9999/b" not in tracked_papers(store.dois)
    assert store.retries() == {"10.9999/b": 1}


# --- T5: the reserved key is not a paper -----------------------------------------------------------------------------

TRACKED = {
    "10.1/kept": {"topic": "mCRC-MSI-H", "added": TODAY, "score": 4, "pmid": "111"},
    "pmid:222": {"topic": "mCRC-MSI-H", "added": TODAY, "score": 5},
    REPAIR_RETRIES_KEY: {"10.1/waiting": 2, "pmid:333": 1},
}


def test_tracked_ids_leaves_out_the_reserved_key():
    assert tracked_ids(TRACKED) == ({"10.1/kept"}, {"111", "222"})
    assert config.is_tracked({"doi": "10.1/waiting", "pmid": "444"}, *tracked_ids(TRACKED)) is False
    assert config.is_tracked({"doi": "", "pmid": "333"}, *tracked_ids(TRACKED)) is False


def test_tracked_papers_and_the_retry_helpers():
    assert REPAIR_RETRIES_KEY not in tracked_papers(TRACKED)
    assert repair_retries(TRACKED) == {"10.1/waiting": 2, "pmid:333": 1}
    assert repair_retries({}) == {}
    data = dict(TRACKED)
    set_repair_retries(data, {})
    assert REPAIR_RETRIES_KEY not in data
    set_repair_retries(data, {"x": 1})
    assert data[REPAIR_RETRIES_KEY] == {"x": 1}


@pytest.mark.parametrize("topic", ["mCRC-MSI-H", None])
def test_lookup_existing_leaves_out_the_reserved_key(topic, monkeypatch):
    import json

    import topic_agents

    monkeypatch.setattr(agent_tools, "load_tracked_dois", lambda: TRACKED)
    monkeypatch.setattr(topic_agents, "_current_kb_context", lambda: ({}, {}))
    result = json.loads(agent_tools._tool_lookup_existing({"topic": topic}))
    assert REPAIR_RETRIES_KEY not in result["tracked_dois"]
    if topic:
        assert set(result["tracked_dois"]) == {"10.1/kept", "pmid:222"}


def test_the_reserved_key_round_trips_through_the_json_file(tmp_path, monkeypatch):
    monkeypatch.delenv("GUTHUB_CONTENT_DATABASE_URL", raising=False)
    monkeypatch.setattr(config, "TRACKED_DOIS_FILE", tmp_path / "tracked-dois.json")
    config.save_tracked_dois(TRACKED)
    loaded = config.load_tracked_dois()
    assert loaded == TRACKED
    assert tracked_ids(loaded) == ({"10.1/kept"}, {"111", "222"})


# --- the pipeline against the local database -------------------------------------------------------------------------


def candidate(n: int) -> dict:
    return {
        "topic": "mCRC-MSI-H",
        "title": f"Test trial {n}",
        "doi": f"10.9999/test-578-{n}",
        "pmid": f"5780000{n}",
        "journal": "Nat Med",
        "year": "2026",
        "abstract": ABSTRACT,
        "source": "pubmed",
        "publication_types": ["Clinical Trial, Phase II"],
    }


def repaired(params: dict) -> MagicMock:
    """A successful repair of whichever test paper the request is about."""
    n = re.search(r"10\.9999/test-578-(\d)", params["messages"][0]["content"])
    assert n
    return submit_response(fixed_submission(f"test-578-{n[1]}", f"Test_578_{n[1]}.html"))


class FakeRun:
    """Everything outside the database is a fake, the Anthropic client included. fetch honours the tracked state, as
    fetch_pubmed does; classification gives every paper an entry the gate refuses (n=51 is not in the abstract), so
    each one goes to the repair call."""

    def __init__(self, monkeypatch, pool: list[dict], outcomes: list):
        self.pool = pool
        self.runs = 0
        self.classified: list[dict] = []
        self.api = RepairApi(outcomes)
        self.notify = MagicMock()
        self.news = MagicMock()
        self.lock = threading.Lock()
        monkeypatch.setattr(main, "fetch_pubmed", self.fetch)
        monkeypatch.setattr(main, "fetch_rss", lambda **_: [])
        monkeypatch.setattr(main, "classify_all", self.classify)
        monkeypatch.setattr(main, "summarize_new", MagicMock())
        monkeypatch.setattr(main, "write_news_for_new", self.news)
        monkeypatch.setattr(main, "revalidate_site", MagicMock())
        monkeypatch.setattr(main, "notify_papers", self.notify)
        monkeypatch.setattr(main, "ANTHROPIC_API_KEY", "test-key")
        monkeypatch.setattr(main, "Anthropic", lambda **_: self.api)
        monkeypatch.setattr(classify, "build_system_prompt", lambda topic: "system")

    def fetch(self, topic=None, dry_run=False, **_):
        dois, pmids = config.tracked_ids(config.load_tracked_dois())
        self.runs += 1
        return [dict(c, _run=self.runs) for c in self.pool if not config.is_tracked(c, dois, pmids)]

    def classify(self, research, dry_run=False):
        for c in research:
            n = c["pmid"][-1]
            paper = _paper(id=f"test-578-{n}-r{c['_run']}", relations=[], n=51)
            c.update({k: v for k, v in paper.items() if k.startswith("ai_")})
            c["ai_suggested_filename"] = f"Test_578_{n}_r{c['_run']}.html"
            self.classified.append(c)
        return research

    def status(self, doi: str) -> list[str]:
        return [c.get("publish_status", "") for c in self.classified if c["doi"] == doi]


def db():
    import psycopg

    return psycopg.connect(DB_URL, autocommit=True)


def papers_with(doi: str) -> list[tuple]:
    with db() as conn:
        return conn.execute("select id from app.papers where doi = %s", (doi,)).fetchall()


def stored() -> dict:
    return config.load_tracked_dois()


@pytest.fixture
def pipeline_db(tmp_path, monkeypatch):
    """Cutover committed for real; content, tracking and events are restored afterwards (as in #570's tests)."""
    if not DB_URL:
        if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
            pytest.fail("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
        pytest.skip("no test database")
    import content_writer
    import psycopg
    from import_content import apply, build_rows

    from test_content_writer import ROOT, copy_repo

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
        connection.execute("delete from app.papers where id like 'test-578-%'")
        apply(connection, build_rows(ROOT))


def summary(out: str) -> str:
    [line] = [line for line in out.splitlines() if line.startswith("[Pipeline] ") and " published, " in line]
    return line


def test_t1_a_503_then_a_success_publishes_once(pipeline_db, monkeypatch, capsys):
    doi = "10.9999/test-578-1"
    fake = FakeRun(monkeypatch, [candidate(1)], [status_error(503, anthropic.InternalServerError), repaired])

    main.run_pipeline()
    assert fake.status(doi) == ["repair_retry"]
    assert papers_with(doi) == []
    assert doi not in tracked_papers(stored())
    assert repair_retries(stored()) == {doi: 1}
    fake.notify.assert_not_called()
    assert summary(capsys.readouterr().out) == (
        "[Pipeline] 0 published, 0 skipped after auto-review, 0 published earlier,"
        " 1 transient API failure, retry next run, 0 held after 3 transient API failures"
    )

    main.run_pipeline()
    assert fake.status(doi) == ["repair_retry", "auto"]
    assert papers_with(doi) == [("test-578-1",)]
    assert doi in stored() and REPAIR_RETRIES_KEY not in stored()
    assert fake.notify.call_count == 1
    assert [p["doi"] for p in fake.notify.call_args.args[0]] == [doi]
    assert fake.news.call_count == 1
    assert summary(capsys.readouterr().out) == (
        "[Pipeline] 1 published, 0 skipped after auto-review, 0 published earlier,"
        " 0 transient API failure, retry next run, 0 held after 3 transient API failures"
    )

    main.run_pipeline()  # tracked now: not fetched, classified or repaired again
    assert len(fake.status(doi)) == 2 and fake.api.calls == 2


def test_t1_a_retried_paper_whose_tracking_write_fails_is_not_announced_twice(pipeline_db, monkeypatch):
    """#570 still holds for a paper that waited on the repair API: the re-run finds it published (M15)."""
    doi = "10.9999/test-578-1"
    # Each run's classification fails the gate, so the re-run repairs again before it finds the paper published.
    fake = FakeRun(monkeypatch, [candidate(1)], [timeout_error(), repaired, repaired])
    main.run_pipeline()

    real = main.update_tracking
    failed = {"done": False}

    def fail_once(*args):
        if not failed["done"]:
            failed["done"] = True
            raise RuntimeError("503 Service Unavailable")
        real(*args)

    monkeypatch.setattr(main, "update_tracking", fail_once)
    with pytest.raises(RuntimeError):
        main.run_pipeline()
    assert papers_with(doi) == [("test-578-1",)]
    assert repair_retries(stored()) == {doi: 1}  # the failed write changed nothing

    main.run_pipeline()
    assert fake.status(doi) == ["repair_retry", "auto", "published_earlier"]
    assert papers_with(doi) == [("test-578-1",)]
    assert fake.notify.call_count == 1
    assert fake.news.call_count == 1
    assert doi in stored() and REPAIR_RETRIES_KEY not in stored()


def test_t2_three_outages_hold_the_paper_and_the_fourth_run_leaves_it(pipeline_db, monkeypatch, capsys):
    doi = "10.9999/test-578-1"
    errors = [status_error(503, anthropic.InternalServerError), status_error(529), timeout_error()]
    fake = FakeRun(monkeypatch, [candidate(1), candidate(2)], [])
    fake.api.outcomes = [errors[0], repaired, errors[1], errors[2]]  # paper 2 is repaired on the first run

    main.run_pipeline()
    assert repair_retries(stored()) == {doi: 1}
    assert summary(capsys.readouterr().out) == (
        "[Pipeline] 1 published, 0 skipped after auto-review, 0 published earlier,"
        " 1 transient API failure, retry next run, 0 held after 3 transient API failures"
    )
    main.run_pipeline()
    assert repair_retries(stored()) == {doi: 2}
    assert doi not in tracked_papers(stored())
    capsys.readouterr()

    main.run_pipeline()
    assert fake.status(doi) == ["repair_retry", "repair_retry", "held"]
    held = fake.classified[-1]
    assert held["gate_reasons"][-1] == "自動修正 API 連續 3 次執行都暫時失敗"
    assert stored()[doi]["score"] == 4
    assert REPAIR_RETRIES_KEY not in stored()
    assert summary(capsys.readouterr().out) == (
        "[Pipeline] 0 published, 1 skipped after auto-review, 0 published earlier,"
        " 0 transient API failure, retry next run, 1 held after 3 transient API failures"
    )
    assert papers_with(doi) == []

    main.run_pipeline()
    assert fake.api.calls == 4  # no repair call on the fourth run
    assert len(fake.status(doi)) == 3  # nor a classification
    assert fake.notify.call_count == 1  # paper 2 only


def test_t1_a_429_then_a_success_publishes_once(pipeline_db, monkeypatch):
    """A rate limit is transient too: retried next run, like a 5xx."""
    doi = "10.9999/test-578-1"
    fake = FakeRun(monkeypatch, [candidate(1)], [status_error(429, anthropic.RateLimitError), repaired])

    main.run_pipeline()
    assert fake.status(doi) == ["repair_retry"]
    assert papers_with(doi) == []
    assert doi not in tracked_papers(stored())
    assert repair_retries(stored()) == {doi: 1}
    fake.notify.assert_not_called()

    main.run_pipeline()
    assert fake.status(doi) == ["repair_retry", "auto"]
    assert papers_with(doi) == [("test-578-1",)]
    assert doi in stored() and REPAIR_RETRIES_KEY not in stored()
    assert fake.notify.call_count == 1
    assert [p["doi"] for p in fake.notify.call_args.args[0]] == [doi]
    assert fake.news.call_count == 1
    assert fake.api.calls == 2


def test_t2_three_429s_hold_the_paper_and_the_fourth_run_leaves_it(pipeline_db, monkeypatch):
    doi = "10.9999/test-578-1"
    fake = FakeRun(monkeypatch, [candidate(1)], [status_error(429, anthropic.RateLimitError) for _ in range(3)])

    for run in range(1, MAX_REPAIR_OUTAGES):
        main.run_pipeline()
        assert repair_retries(stored()) == {doi: run}
        assert doi not in tracked_papers(stored())

    main.run_pipeline()
    assert fake.status(doi) == ["repair_retry", "repair_retry", "held"]
    assert fake.classified[-1]["gate_reasons"][-1] == "自動修正 API 連續 3 次執行都暫時失敗"
    assert stored()[doi]["score"] == 4
    assert REPAIR_RETRIES_KEY not in stored()
    assert papers_with(doi) == []

    main.run_pipeline()
    assert fake.api.calls == 3  # no repair call on the fourth run
    assert len(fake.status(doi)) == 3
    fake.notify.assert_not_called()


@pytest.mark.parametrize(
    "outcome",
    [status_error(400, anthropic.BadRequestError), refusal_response()],
    ids=["400", "refusal"],
)
def test_t3_a_permanent_failure_holds_on_the_first_run(outcome, pipeline_db, monkeypatch):
    doi = "10.9999/test-578-1"
    fake = FakeRun(monkeypatch, [candidate(1)], [outcome])
    main.run_pipeline()
    assert fake.status(doi) == ["held"]
    assert doi in stored() and REPAIR_RETRIES_KEY not in stored()
    main.run_pipeline()
    assert fake.api.calls == 1 and len(fake.status(doi)) == 1


def test_t4_the_backfill_summary_counts_both(pipeline_db, monkeypatch, capsys):
    one, two = "10.9999/test-578-1", "10.9999/test-578-2"
    config.save_tracked_dois({REPAIR_RETRIES_KEY: {one: 2}})
    fake = FakeRun(monkeypatch, [candidate(1), candidate(2)], [status_error(502), connection_error()])
    monkeypatch.setattr(main, "fetch_backfill", lambda *a, **k: fake.fetch())
    monkeypatch.setattr(main, "fill_domains", MagicMock())
    assert main.run_backfill("mCRC-MSI-H", 5, 2020, 10) == 0
    out = capsys.readouterr().out
    assert (
        "[Backfill] mCRC-MSI-H: 0 published, 0 published earlier, 1 transient API failure, retry next run,"
        " 1 held after 3 transient API failures, from 2 classified"
    ) in out.splitlines()
    assert one in stored() and two not in tracked_papers(stored())
    assert repair_retries(stored()) == {two: 1}
