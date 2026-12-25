"""An interrupted Paper Watch run is not classified all over again (#574).

Each paper is tracked as soon as the run is done with it (published, held, or scored under the threshold), never before
its publish. The pipeline tests run against the local database, with the real classify_all, publish and tracking code
and a fake Anthropic client (test_classify_retry.py's Api), so `api.classify_calls` counts the calls that would cost money.
"""

from collections import Counter
from unittest.mock import MagicMock

import pytest

import config
import create_issues
import main
from classify import classify_all
from config import REPAIR_RETRIES_KEY, repair_retries, tracked_papers
from test_classify_retry import (  # noqa: F401
    Api,
    FakeRun,
    doi,
    gate_failing,
    no_prompt,
    paper,
    papers_with,
    pipeline_db,
    stored,
    use,
)
from test_repair_retry import Store, status_error, submit_response


class KilledError(BaseException):
    """The job is stopped mid-run (task timeout, SIGTERM): nothing in the pipeline catches it."""


def low_score() -> MagicMock:
    return submit_response({"relevance_score": 2, "contextual_analysis": "範圍外", "evidence": []})


def tracked() -> set[str]:
    """The test papers that are tracked, without the repository's own that the cutover copies in."""
    return {key for key in tracked_papers(stored()) if key.startswith("10.9999/test-581-")}


def stop_once_when_publishing(monkeypatch, d: str, exc: BaseException) -> None:
    """publish_paper raises `exc` the first time it gets paper `d`, inside the publish transaction."""
    real = main.publish_paper
    state = {"raised": False}

    def publish(p, *args, **kwargs):
        if p["doi"] == d and not state["raised"]:
            state["raised"] = True
            raise exc
        return real(p, *args, **kwargs)

    monkeypatch.setattr(main, "publish_paper", publish)


# --- an interrupted run, then a re-run -------------------------------------------------------------------------------


def test_a_run_stopped_while_publishing_only_classifies_the_rest_again(pipeline_db, monkeypatch):  # noqa: F811
    """1 published, 2 held, 3 under the threshold, 4 stopped in its publish, 5 not reached."""
    # The refused repair call (400) is permanent, so paper 2 is held on this run.
    api = Api({doi(2): [gate_failing(2)], doi(3): [low_score()]}, repair=[status_error(400)])
    fake = FakeRun(monkeypatch, [paper(n) for n in (1, 2, 3, 4, 5)], api)
    stop_once_when_publishing(monkeypatch, doi(4), KilledError())
    with pytest.raises(KilledError):
        main.run_pipeline()
    assert tracked() == {doi(1), doi(2), doi(3)}
    assert len(papers_with(doi(1))) == 1 and papers_with(doi(4)) == []

    main.run_pipeline()

    assert api.classify_calls == Counter({doi(1): 1, doi(2): 1, doi(3): 1, doi(4): 2, doi(5): 2})
    assert api.repair_calls == 1  # the held paper is not repaired again either
    assert tracked() == {doi(n) for n in (1, 2, 3, 4, 5)}
    assert [len(papers_with(doi(n))) for n in (1, 2, 3, 4, 5)] == [1, 0, 0, 1, 1]
    assert {d: stored()[d]["score"] for d in (doi(1), doi(2), doi(3))} == {doi(1): 4, doi(2): 4, doi(3): 2}
    assert [p["doi"] for p in fake.notify.call_args.args[0]] == [doi(4), doi(5)]


def test_a_run_stopped_before_its_last_tracking_write_classifies_nothing_again(pipeline_db, monkeypatch):  # noqa: F811
    api = Api({doi(2): [low_score()]})
    FakeRun(monkeypatch, [paper(1), paper(2)], api)
    with monkeypatch.context() as m:
        m.setattr(main, "summarize_new", MagicMock(side_effect=KilledError()))
        with pytest.raises(KilledError):
            main.run_pipeline()
    main.run_pipeline()
    assert api.classify_calls == Counter({doi(1): 1, doi(2): 1})
    assert len(papers_with(doi(1))) == 1


def test_a_run_stopped_while_classifying_keeps_the_low_scores(pipeline_db, monkeypatch):  # noqa: F811
    """Paper 2 passed the threshold but was not published yet, so it stays untracked and is classified again."""
    api = Api({doi(1): [low_score()], doi(3): [KilledError()]})
    FakeRun(monkeypatch, [paper(1), paper(2), paper(3)], api)
    with pytest.raises(KilledError):
        main.run_pipeline()
    assert tracked() == {doi(1)}
    main.run_pipeline()
    assert api.classify_calls == Counter({doi(1): 1, doi(2): 2, doi(3): 2})
    assert tracked() == {doi(1), doi(2), doi(3)}


def test_a_stopped_backfill_only_classifies_the_rest_again(pipeline_db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(main, "BACKFILL_BATCH", 2)
    api = Api({doi(1): [low_score()], doi(3): [KilledError()]})
    FakeRun(monkeypatch, [paper(1), paper(2), paper(3)], api)
    with pytest.raises(KilledError):
        main.run_backfill("mCRC-MSI-H", 5, 2020, 10)
    assert tracked() == {doi(1), doi(2)}
    assert main.run_backfill("mCRC-MSI-H", 5, 2020, 10) == 1
    assert api.classify_calls == Counter({doi(1): 1, doi(2): 1, doi(3): 2})


def test_commentary_already_triaged_is_tracked_before_classification(pipeline_db, monkeypatch):  # noqa: F811
    """Not the one the model declined: that one is triaged again next run, as before."""
    FakeRun(monkeypatch, [paper(1)], Api({doi(1): [KilledError()]}))
    triaged = [(paper(8), MagicMock(target_id=None)), (paper(9), None)]
    monkeypatch.setattr(main, "triage_all_commentary", lambda *_: triaged)
    with pytest.raises(KilledError):
        main.run_pipeline()
    assert tracked() == {doi(8)}
    assert stored()[doi(8)]["kind"] == "commentary"


# --- tracked only after the publish ----------------------------------------------------------------------------------


def test_a_paper_is_tracked_right_after_its_publish_and_never_before(pipeline_db, monkeypatch):  # noqa: F811
    FakeRun(monkeypatch, [paper(1), paper(2)], Api())
    real = main.publish_paper
    seen: dict[str, set[str]] = {}

    def publish(p, *args, **kwargs):
        seen[p["doi"]] = tracked()
        return real(p, *args, **kwargs)

    monkeypatch.setattr(main, "publish_paper", publish)
    main.run_pipeline()
    assert seen == {doi(1): set(), doi(2): {doi(1)}}
    assert tracked() == {doi(1), doi(2)}


def test_a_failed_publish_leaves_the_paper_untracked_and_the_rerun_tries_it_again(pipeline_db, monkeypatch):  # noqa: F811
    api = Api()
    fake = FakeRun(monkeypatch, [paper(1), paper(2)], api)
    stop_once_when_publishing(monkeypatch, doi(2), RuntimeError("503 Service Unavailable"))
    with pytest.raises(RuntimeError, match="503"):
        main.run_pipeline()
    assert tracked() == {doi(1)} and papers_with(doi(2)) == []
    main.run_pipeline()
    assert tracked() == {doi(1), doi(2)} and len(papers_with(doi(2))) == 1
    assert fake.status(doi(2)) == ["", "auto"]
    assert api.classify_calls == Counter({doi(1): 1, doi(2): 2})


def test_an_outage_is_neither_tracked_nor_counted_by_the_per_paper_writes(pipeline_db, monkeypatch):  # noqa: F811
    """Unchanged from #578 and #581: only a run that gets to its last tracking write counts an outage."""
    config.save_tracked_dois({REPAIR_RETRIES_KEY: {doi(1): 1}})
    FakeRun(monkeypatch, [paper(1), paper(2)], Api({doi(1): [status_error(503), status_error(503)]}))
    with monkeypatch.context() as m:
        m.setattr(main, "summarize_new", MagicMock(side_effect=KilledError()))
        with pytest.raises(KilledError):
            main.run_pipeline()
    assert tracked() == {doi(2)}
    assert repair_retries(stored()) == {doi(1): 1}
    main.run_pipeline()
    assert tracked() == {doi(2)}
    assert repair_retries(stored()) == {doi(1): 2}


@pytest.mark.parametrize("path", ["review_requested", "review_dois"])
def test_a_review_paper_whose_issue_did_not_open_is_not_tracked(path, monkeypatch, no_prompt):  # noqa: F811
    store = Store(monkeypatch)
    use(monkeypatch, Api())
    monkeypatch.setattr(main, "check_run_lock", lambda: None)
    monkeypatch.setattr(main, "efetch", lambda pmids: [paper(1), paper(2)])
    monkeypatch.setattr(main, "load_congress_paper", lambda d: paper(int(d.rsplit("-", 1)[1])))
    monkeypatch.setattr(create_issues, "_ensure_labels", lambda labels: None)
    gh = MagicMock(side_effect=[(False, ""), (True, "https://example.test/issues/2")])
    monkeypatch.setattr(create_issues, "_run_gh", gh)
    ids = ["58100001", "58100002"] if path == "review_requested" else [doi(1), doi(2)]
    assert getattr(main, path)(ids, "mCRC-MSI-H") == 1
    assert set(store.dois) == {doi(2)}


# --- dry run ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("run", ["pipeline", "backfill"])
def test_a_dry_run_writes_no_tracking(run, pipeline_db, monkeypatch):  # noqa: F811
    api = Api()
    fake = FakeRun(monkeypatch, [paper(1), paper(2)], api)

    def classify(research, dry_run=False, on_result=None):
        """As if a dry run did score papers: nothing may be there to save them."""
        assert dry_run is True and on_result is None
        result = classify_all(research, dry_run=True)
        research[0]["ai_score"] = 2
        return result

    monkeypatch.setattr(main, "classify_all", classify)
    before = stored(), config.load_tracked_abstracts()
    saves = MagicMock(side_effect=AssertionError("a dry run must not write tracking"))
    monkeypatch.setattr(main, "save_tracked_dois", saves)
    monkeypatch.setattr(main, "save_tracked_abstracts", saves)
    if run == "pipeline":
        main.run_pipeline(dry_run=True)
    else:
        main.run_backfill("mCRC-MSI-H", 5, 2020, 10, dry_run=True)
    saves.assert_not_called()
    assert (stored(), config.load_tracked_abstracts()) == before
    assert api.classify_calls == Counter() and papers_with(doi(1)) == []
    fake.news.assert_not_called()


# --- the run lock (#570) ---------------------------------------------------------------------------------------------


def test_every_tracking_write_happens_under_the_run_lock(pipeline_db, monkeypatch):  # noqa: F811
    from test_paper_watch_lock import lock_holders

    FakeRun(monkeypatch, [paper(1), paper(2)], Api({doi(2): [low_score()]}))
    real_save, real_check = main.save_tracked_dois, main.check_run_lock
    events: list[str] = []

    def save(data):
        assert len(lock_holders()) == 1
        events.append("save")
        real_save(data)

    def check():
        events.append("check")
        real_check()

    monkeypatch.setattr(main, "save_tracked_dois", save)
    monkeypatch.setattr(main, "check_run_lock", check)
    main.run_pipeline()
    assert events == ["check", "save"] * 3  # paper 2's score, paper 1's publish, the end of the run
    assert lock_holders() == []


def test_a_lost_lock_stops_the_per_paper_writes_too(pipeline_db, monkeypatch, capsys):  # noqa: F811
    """The published paper is still announced once, then the last write fails the job, as before (#570)."""
    from test_paper_watch_lock import db, lock_holders

    fake = FakeRun(monkeypatch, [paper(1), paper(2)], Api({doi(2): [low_score()]}))
    real_fetch = fake.fetch

    def fetch_then_lose_the_lock(**kwargs):
        found = real_fetch(**kwargs)
        [pid] = lock_holders()
        with db() as conn:
            conn.execute("select pg_terminate_backend(%s, 10000)", (pid,))
        return found

    monkeypatch.setattr(main, "fetch_pubmed", fetch_then_lose_the_lock)
    with pytest.raises(RuntimeError, match="run lock connection lost"):
        main.run_pipeline()
    assert tracked().isdisjoint({doi(1), doi(2)})
    assert len(papers_with(doi(1))) == 1 and fake.notify.call_count == 1
    assert capsys.readouterr().err.count("[WARN] Progress not saved") == 2


# --- JSON files ------------------------------------------------------------------------------------------------------


def test_progress_is_saved_to_the_json_files_without_a_database(tmp_path, monkeypatch):
    monkeypatch.delenv("GUTHUB_CONTENT_DATABASE_URL", raising=False)
    monkeypatch.setattr(config, "TRACKED_DOIS_FILE", tmp_path / "tracked-dois.json")
    monkeypatch.setattr(config, "TRACKED_ABSTRACTS_FILE", tmp_path / "tracked-abstracts.json")
    api = Api({doi(1): [low_score()], doi(2): [KilledError(), low_score()]})
    FakeRun(monkeypatch, [paper(1), paper(2)], api)
    with pytest.raises(KilledError):
        main.run_pipeline()
    assert tracked() == {doi(1)}
    main.run_pipeline()
    assert tracked() == {doi(1), doi(2)}
    assert api.classify_calls == Counter({doi(1): 1, doi(2): 2})
