"""A brief outage of the classification API no longer holds a paper for good (#581).

Any classification call (an agent turn or the structured-output rescue) failing with a 5xx, a 429, a timeout or a
dropped connection leaves the paper unclassified and untracked, so the next run fetches and classifies it again. It
shares #578's count (the reserved key in tracked-dois) and limit: after MAX_REPAIR_OUTAGES such runs the paper is held
and tracked as a parse failure. A 400, 404, 409, 413 or 422 on an agent turn makes only that paper a parse failure
(#584); a 401 or 403 still ends the run.

The unit tests need nothing outside the process. The pipeline tests run against the local database (as
test_repair_retry.py does) and skip without GUTHUB_TEST_DATABASE_URL unless GUTHUB_REQUIRE_DB=1. The Anthropic client
is always a fake.
"""

import os
import re
import shlex
import threading
from collections import Counter
from unittest.mock import MagicMock

import anthropic
import pytest

import classify
import config
import main
from classify import (
    MAX_AGENT_TURNS,
    MAX_REPAIR_OUTAGES,
    SUBMIT_CLASSIFICATION_TOOL,
    classify_all,
    classify_paper,
    is_transient_api_error,
)
from config import REPAIR_RETRIES_KEY, repair_retries, tracked_papers
from test_digest import SICI, parsed_commands
from test_publish import ABSTRACT, _paper
from test_repair_retry import (
    Store,
    connection_error,
    refusal_response,
    status_error,
    submit_response,
    text_response,
    timeout_error,
)

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")

# Every other 4xx, built with the class the SDK raises for it (anthropic._error_classes: 409 -> ConflictError,
# 422 -> UnprocessableEntityError).
PERMANENT_4XX = [
    (400, anthropic.BadRequestError),
    (401, anthropic.AuthenticationError),
    (403, anthropic.PermissionDeniedError),
    (404, anthropic.NotFoundError),
    (409, anthropic.ConflictError),
    (422, anthropic.UnprocessableEntityError),
]
PERMANENT_IDS = [str(code) for code, _ in PERMANENT_4XX]
# #584: a 4xx about one paper's request makes only that paper a parse failure; 401/403 (the key, the configuration)
# still end the run.
PAPER_4XX = [
    (400, anthropic.BadRequestError),
    (404, anthropic.NotFoundError),
    (409, anthropic.ConflictError),
    (413, anthropic.RequestTooLargeError),
    (422, anthropic.UnprocessableEntityError),
]
PAPER_IDS = [str(code) for code, _ in PAPER_4XX]
FATAL_4XX = [(401, anthropic.AuthenticationError), (403, anthropic.PermissionDeniedError)]
FATAL_IDS = [str(code) for code, _ in FATAL_4XX]

TRANSIENT = [
    lambda: status_error(500, anthropic.InternalServerError),
    lambda: status_error(503, anthropic.InternalServerError),
    lambda: status_error(529),
    lambda: status_error(429, anthropic.RateLimitError),
    timeout_error,
    connection_error,
]
TRANSIENT_IDS = ["500", "503", "529", "429", "timeout", "connection"]

HELD_REASON = f"AI 分類 API 連續 {MAX_REPAIR_OUTAGES} 次執行都暫時失敗"


def entry(num: int, **js) -> dict:
    """A submit_classification payload for test paper `num`; passes the gate unless js overrides break it (n=51)."""
    good = _paper(id=f"test-581-{num}", relations=[], **js)
    return {
        "relevance_score": 4,
        "contextual_analysis": good["ai_analysis"],
        "bottom_line": good["ai_bottom_line"],
        "suggested_js": good["ai_suggested_js"],
        "suggested_filename": f"Test_581_{num}.html",
        "relations": [],
        "evidence": good["ai_evidence"],
    }


def classified(n: int) -> MagicMock:
    return submit_response(entry(n))


def gate_failing(n: int) -> MagicMock:
    """Classified, but with an entry the gate refuses (51 is not in the abstract), so it goes to the repair call."""
    return submit_response(entry(n, n=51))


def rescue_then(outcome) -> list:
    """Every agent turn ends without a submission, then the structured-output rescue call gets `outcome`."""
    return [*[text_response() for _ in range(MAX_AGENT_TURNS)], outcome]


class Api:
    """A fake Anthropic client for classification and repair.

    A classification request (the full tool list) takes the next outcome queued for the paper whose DOI is in its first
    message, or a gate-passing classification once that queue is empty. A repair request (submit tool only) takes the
    next repair outcome. An outcome is an exception to raise or a response to return."""

    def __init__(self, classify_outcomes: dict[str, list] | None = None, repair: list | None = None):
        self.queued = {doi: list(v) for doi, v in (classify_outcomes or {}).items()}
        self.repair = list(repair or [])
        self.classify_calls: Counter[str] = Counter()
        self.repair_calls = 0
        self.beta = MagicMock()
        self.beta.messages.create.side_effect = self.create

    def create(self, **params):
        if params["tools"] == [SUBMIT_CLASSIFICATION_TOOL]:
            self.repair_calls += 1
            outcome = self.repair.pop(0)
        else:
            found = re.search(r"\*\*DOI:\*\* (\S+)", params["messages"][0]["content"])
            assert found
            doi = found[1]
            self.classify_calls[doi] += 1
            queue = self.queued.get(doi) or []
            outcome = queue.pop(0) if queue else classified(int(doi.rsplit("-", 1)[1]))
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def paper(n: int) -> dict:
    return {
        "topic": "mCRC-MSI-H",
        "title": f"Test trial {n}",
        "doi": f"10.9999/test-581-{n}",
        "pmid": f"5810000{n}",
        "journal": "Nat Med",
        "year": "2026",
        "abstract": ABSTRACT,
        "abstract_status": "full",
        "source": "pubmed",
        "publication_types": ["Clinical Trial, Phase II"],
    }


def doi(n: int) -> str:
    return f"10.9999/test-581-{n}"


@pytest.fixture
def no_prompt(monkeypatch):
    monkeypatch.setattr(classify, "build_system_prompt", lambda topic: "system")


def use(monkeypatch, api: Api) -> Api:
    """classify_all and publish_or_hold both talk to `api`."""
    monkeypatch.setattr(classify, "ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(classify, "Anthropic", lambda **_: api)
    monkeypatch.setattr(main, "ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(main, "Anthropic", lambda **_: api)
    return api


# --- which failures are transient ------------------------------------------------------------------------------------


@pytest.mark.parametrize(("code", "cls"), PERMANENT_4XX, ids=PERMANENT_IDS)
def test_t4_every_other_4xx_is_permanent(code, cls):
    error = status_error(code, cls)
    assert isinstance(error, anthropic.APIStatusError) and error.status_code == code
    assert is_transient_api_error(error) is False
    assert is_transient_api_error(status_error(code)) is False  # by status code too, whatever the class


@pytest.mark.parametrize(("code", "cls"), PERMANENT_4XX, ids=PERMANENT_IDS)
def test_t4_each_class_is_the_sdk_s_status_error_for_its_code(code, cls):
    """The SDK raises these classes for these codes (its status-to-class table), all APIStatusError subclasses."""
    assert issubclass(cls, anthropic.APIStatusError)
    assert cls.status_code == code


# --- classify_paper --------------------------------------------------------------------------------------------------


def assert_outage(result: dict) -> None:
    assert result["classify_outage"] is True
    assert result["ai_parse_failed"] is False
    assert result["ai_score"] is None


@pytest.mark.parametrize("make", TRANSIENT, ids=TRANSIENT_IDS)
def test_a_transient_failure_on_the_first_turn_marks_an_outage(make, no_prompt):
    api = Api({doi(1): [make()]})
    assert_outage(classify_paper(api, paper(1)))  # type: ignore[arg-type]
    assert api.classify_calls[doi(1)] == 1


@pytest.mark.parametrize("make", TRANSIENT, ids=TRANSIENT_IDS)
def test_a_transient_failure_on_a_later_turn_marks_an_outage(make, no_prompt):
    api = Api({doi(1): [text_response(), text_response(), make()]})
    assert_outage(classify_paper(api, paper(1)))  # type: ignore[arg-type]
    assert api.classify_calls[doi(1)] == 3


@pytest.mark.parametrize("make", TRANSIENT, ids=TRANSIENT_IDS)
def test_t5_a_transient_failure_of_the_rescue_call_marks_an_outage(make, no_prompt):
    """The call issue #581 points at: the structured-output rescue after the last turn."""
    api = Api({doi(1): rescue_then(make())})
    assert_outage(classify_paper(api, paper(1)))  # type: ignore[arg-type]
    assert api.classify_calls[doi(1)] == MAX_AGENT_TURNS + 1


@pytest.mark.parametrize(("code", "cls"), PERMANENT_4XX, ids=PERMANENT_IDS)
def test_t4_another_4xx_on_the_rescue_call_is_still_a_parse_failure(code, cls, no_prompt):
    result = classify_paper(Api({doi(1): rescue_then(status_error(code, cls))}), paper(1))  # type: ignore[arg-type]
    assert result["ai_parse_failed"] is True and "classify_outage" not in result


@pytest.mark.parametrize(("code", "cls"), FATAL_4XX, ids=FATAL_IDS)
def test_t4_a_401_or_403_on_an_agent_turn_still_raises(code, cls, no_prompt):
    """A bad key or a missing permission fails every paper, so it still ends the run (#584 keeps this)."""
    error = status_error(code, cls)
    with pytest.raises(cls) as info:
        classify_paper(Api({doi(1): [error]}), paper(1))  # type: ignore[arg-type]
    assert info.value is error


@pytest.mark.parametrize(("code", "cls"), PAPER_4XX, ids=PAPER_IDS)
@pytest.mark.parametrize("turn", [0, 2], ids=["first-turn", "later-turn"])
def test_584_a_paper_specific_4xx_on_an_agent_turn_is_a_parse_failure(code, cls, turn, no_prompt):
    api = Api({doi(1): [text_response()] * turn + [status_error(code, cls)]})
    result = classify_paper(api, paper(1))  # type: ignore[arg-type]
    assert result["ai_parse_failed"] is True and "classify_outage" not in result
    assert result["ai_score"] is None
    assert f"HTTP {code}" in result["ai_analysis"]
    assert api.classify_calls[doi(1)] == turn + 1  # no further turn and no rescue call after the refusal


@pytest.mark.parametrize(("code", "cls"), PAPER_4XX, ids=PAPER_IDS)
def test_584_classify_all_goes_on_after_a_paper_specific_4xx(code, cls, monkeypatch, no_prompt):
    api = use(monkeypatch, Api({doi(1): [status_error(code, cls)]}))
    result = classify_all([paper(1), paper(2), paper(3)])
    by_doi = {p["doi"]: p for p in result}
    assert by_doi[doi(1)]["ai_parse_failed"] is True
    assert by_doi[doi(2)]["ai_score"] == 4 and by_doi[doi(3)]["ai_score"] == 4
    assert api.classify_calls == Counter({doi(1): 1, doi(2): 1, doi(3): 1})


def test_584_the_paper_specific_codes_are_exactly_these():
    assert {400, 404, 409, 413, 422} == classify.PAPER_SPECIFIC_STATUS
    for code in (401, 403, 429, 500, 529):
        assert classify.is_paper_specific_api_error(status_error(code)) is False
    assert classify.is_paper_specific_api_error(RuntimeError("400")) is False


@pytest.mark.parametrize(
    "outcome",
    [refusal_response(), text_response(), RuntimeError("API down"), MagicMock(stop_reason="end_turn", content=[])],
    ids=["refusal", "no-json", "other-exception", "empty"],
)
def test_a_permanent_rescue_failure_is_still_a_parse_failure(outcome, no_prompt):
    result = classify_paper(Api({doi(1): rescue_then(outcome)}), paper(1))  # type: ignore[arg-type]
    assert result["ai_parse_failed"] is True and "classify_outage" not in result


def test_a_success_is_not_an_outage(no_prompt):
    result = classify_paper(Api(), paper(1))  # type: ignore[arg-type]
    assert result["ai_score"] == 4 and result["ai_parse_failed"] is False and "classify_outage" not in result


# --- classify_all ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "outcomes",
    [[status_error(503, anthropic.InternalServerError)], [text_response(), timeout_error()]],
    ids=["first-turn", "later-turn"],
)
def test_classify_all_goes_on_after_an_outage_and_returns_the_paper(outcomes, monkeypatch, no_prompt):
    api = use(monkeypatch, Api({doi(1): outcomes}))
    papers = [paper(1), paper(2), paper(3)]
    result = classify_all(papers)
    assert [p["doi"] for p in result] == [doi(2), doi(3), doi(1)]
    assert result[2]["classify_outage"] is True and result[2]["ai_parse_failed"] is False
    assert [p["ai_score"] for p in result[:2]] == [4, 4]
    assert api.classify_calls == Counter({doi(1): len(outcomes), doi(2): 1, doi(3): 1})


# --- review_requested and review_dois --------------------------------------------------------------------------------


@pytest.fixture
def review(monkeypatch, no_prompt):
    """The two maintainer review paths, with the issues and the tracked state faked."""
    store = Store(monkeypatch, {REPAIR_RETRIES_KEY: {doi(1): 1}})
    issues = MagicMock(side_effect=lambda papers, dry_run=False: len(papers))
    monkeypatch.setattr(main, "create_issues", issues)
    monkeypatch.setattr(main, "check_run_lock", lambda: None)
    monkeypatch.setattr(main, "efetch", lambda pmids: [paper(1), paper(2)])
    monkeypatch.setattr(main, "load_congress_paper", lambda d: paper(int(d.rsplit("-", 1)[1])))
    return store, issues


@pytest.mark.parametrize("path", ["review_requested", "review_dois"])
@pytest.mark.parametrize(
    "outcomes",
    [[status_error(503, anthropic.InternalServerError)], rescue_then(status_error(429, anthropic.RateLimitError))],
    ids=["turn-503", "rescue-429"],
)
def test_a_review_request_opens_no_issue_for_an_outage_and_leaves_its_tracking(outcomes, path, monkeypatch, review):
    store, issues = review
    api = use(monkeypatch, Api({doi(1): outcomes}))
    if path == "review_requested":
        opened = main.review_requested(["58100001", "58100002"], "mCRC-MSI-H")
    else:
        opened = main.review_dois([doi(1), doi(2)], "mCRC-MSI-H")
    assert opened == 1
    [sent] = issues.call_args.args
    assert [p["doi"] for p in sent] == [doi(2)]  # no parse-failure issue for paper 1
    assert doi(1) not in tracked_papers(store.dois)  # so asking again classifies it again
    assert store.retries() == {doi(1): 1}  # its count from the scan is left as it was
    assert store.dois[doi(2)]["score"] == 4
    assert api.classify_calls[doi(1)] == len(outcomes)


def test_a_review_request_still_opens_a_parse_failure_issue(monkeypatch, review):
    """A permanent rescue failure keeps its old path: a [Review] issue, and the paper is tracked."""
    store, issues = review
    use(monkeypatch, Api({doi(1): rescue_then(status_error(400, anthropic.BadRequestError))}))
    assert main.review_requested(["58100001", "58100002"], "mCRC-MSI-H") == 2
    [sent] = issues.call_args.args
    assert {p["doi"]: p["ai_parse_failed"] for p in sent} == {doi(1): True, doi(2): False}
    assert doi(1) in store.dois and store.retries() == {}


def skipped_lines(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith("[Review] skipped (transient API failure)")]


@pytest.mark.parametrize(("path", "flag"), [("review_requested", "--review"), ("review_dois", "--review-doi")])
def test_a_review_request_prints_how_many_it_skipped_for_an_outage(path, flag, monkeypatch, review, capsys):
    """Two outages and a parse failure: the two are counted (the parse failure gets its issue), with the flag that
    sends them again."""
    _, issues = review
    papers = [paper(1), paper(2), paper(3), paper(4)]
    monkeypatch.setattr(main, "efetch", lambda pmids: papers)
    monkeypatch.setattr(main, "load_congress_paper", lambda d: papers[int(d.rsplit("-", 1)[1]) - 1])
    use(
        monkeypatch,
        Api(
            {
                doi(1): [status_error(503, anthropic.InternalServerError)],
                doi(2): rescue_then(status_error(400, anthropic.BadRequestError)),
                doi(3): rescue_then(timeout_error()),
            }
        ),
    )
    if path == "review_requested":
        opened = main.review_requested(["58100001", "58100002", "58100003", "58100004"], "mCRC-MSI-H")
    else:
        opened = main.review_dois([doi(1), doi(2), doi(3), doi(4)], "mCRC-MSI-H")
    assert opened == 2
    assert [p["doi"] for p in issues.call_args.args[0]] == [doi(2), doi(4)]
    assert skipped_lines(capsys.readouterr().out) == [
        f"[Review] skipped (transient API failure), resubmit with {flag}: 2"
    ]
    key = "pmid" if flag == "--review" else "doi"  # what the flag takes
    assert [{"flag": flag, "id": papers[n][key], "topic": "mCRC-MSI-H"} for n in (0, 2)] == main._REVIEW_OUTAGES


@pytest.mark.parametrize("path", ["review_requested", "review_dois"])
def test_a_review_request_with_no_outage_prints_no_skipped_count(path, monkeypatch, review, capsys):
    use(monkeypatch, Api({doi(1): rescue_then(status_error(400, anthropic.BadRequestError))}))
    if path == "review_requested":
        main.review_requested(["58100001", "58100002"], "mCRC-MSI-H")
    else:
        main.review_dois([doi(1), doi(2)], "mCRC-MSI-H")
    assert skipped_lines(capsys.readouterr().out) == []


def skip(n: int, topic: str = "mCRC-MSI-H") -> dict:
    """What _classified_for_review records for test paper `n` sent with --review under `topic`."""
    return {"flag": "--review", "id": f"5810000{n}", "topic": topic}


def test_a_digest_pick_skipped_for_an_outage_is_counted_under_its_digest(monkeypatch, review, capsys):
    """review_picks sends each digest's picks through review_requested, and prints the digest's count once it is
    done, over all its topics; the digest is still closed, so this line is how the maintainer learns to resubmit."""
    _, issues = review
    by_pmid = {f"5810000{n}": paper(n) for n in (1, 2, 3)}
    monkeypatch.setattr(main, "efetch", lambda pmids: [by_pmid[p] for p in pmids])
    monkeypatch.setattr(main, "accepted_digests", lambda: [{"number": 7, "body": "picks"}])
    monkeypatch.setattr(
        main, "picked", lambda body: {"mCRC-MSI-H": ["58100001", "58100002"], "mCRC-RAS-wt": ["58100003"]}
    )
    finish = MagicMock()
    monkeypatch.setattr(main, "finish", finish)
    use(
        monkeypatch,
        Api(
            {
                doi(1): [status_error(529)],
                doi(2): [connection_error()],
                doi(3): [status_error(429, anthropic.RateLimitError)],
            }
        ),
    )
    outages: list[dict] = []
    assert main.review_picks(outages=outages) is True
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "[Digest] #7: 3 paper(s) ticked"
    assert skipped_lines("\n".join(lines)) == ["[Review] skipped (transient API failure), resubmit with --review: 3"]
    both = [skip(1), skip(2), skip(3, "mCRC-RAS-wt")]
    finish.assert_called_once_with(7, 3, 0, both)  # both topics' skips reach the closing comment
    assert outages == both
    issues.assert_called_with([], dry_run=False)


def digests(monkeypatch, picks: dict[int, dict[str, list[str]]]) -> MagicMock:
    """Accepted digests numbered as `picks` keys, each ticking its value; returns the faked finish."""
    by_pmid = {f"5810000{n}": paper(n) for n in range(1, 10)}
    monkeypatch.setattr(main, "efetch", lambda pmids: [by_pmid[p] for p in pmids if p in by_pmid])
    monkeypatch.setattr(main, "accepted_digests", lambda: [{"number": n, "body": str(n)} for n in picks])
    monkeypatch.setattr(main, "picked", lambda body: picks[int(body)])
    finish = MagicMock()
    monkeypatch.setattr(main, "finish", finish)
    return finish


def test_each_digest_counts_only_its_own_skips_and_the_run_adds_them_up(monkeypatch, review, capsys):
    """Digest #8 comes after #7 in the same run: its comment counts its one skip, not #7's three, and the total for
    the run summary is all four. #9 has no skip, only a PMID PubMed does not know: that is an issue not opened but
    not an outage, so it passes no skip, its comment has no resubmit sentence and the log has no skipped line."""
    finish = digests(
        monkeypatch,
        {
            7: {"mCRC-MSI-H": ["58100001", "58100002"], "mCRC-RAS-wt": ["58100003"]},
            8: {"mCRC-MSI-H": ["58100004", "58100005"]},
            9: {"mCRC-MSI-H": ["58100006", "58199999"]},
        },
    )
    use(monkeypatch, Api({doi(n): [status_error(529)] for n in (1, 2, 3, 5)}))
    outages: list[dict] = []
    assert main.review_picks(outages=outages) is True
    seven = [skip(1), skip(2), skip(3, "mCRC-RAS-wt")]
    assert [c.args for c in finish.call_args_list] == [(7, 3, 0, seven), (8, 2, 1, [skip(5)]), (9, 2, 1, [])]
    assert outages == [*seven, skip(5)]
    assert skipped_lines(capsys.readouterr().out) == [  # one line a digest, none for #9
        "[Review] skipped (transient API failure), resubmit with --review: 3",
        "[Review] skipped (transient API failure), resubmit with --review: 1",
    ]


def test_a_failed_digest_is_not_counted_since_the_next_run_sends_it_again(monkeypatch, review, capsys):
    """#7's first topic hits an outage, then its second topic fails outright: #7 keeps its label and is read again
    next run, so its skip is neither in a comment nor in the run total, and its log line says no one needs to act.
    #8 after it is counted as usual, and asks for a resubmit since it is closed."""
    finish = digests(
        monkeypatch, {7: {"mCRC-MSI-H": ["58100001"], "mCRC-RAS-wt": ["58100009"]}, 8: {"mCRC-MSI-H": ["58100002"]}}
    )
    by_pmid = {"58100001": paper(1), "58100002": paper(2)}

    def efetch(pmids):
        if "58100009" in pmids:
            raise RuntimeError("PubMed down")
        return [by_pmid[p] for p in pmids]

    monkeypatch.setattr(main, "efetch", efetch)
    use(monkeypatch, Api({doi(1): [status_error(529)], doi(2): [status_error(529)]}))
    outages: list[dict] = []
    assert main.review_picks(outages=outages) is False
    assert [c.args for c in finish.call_args_list] == [(8, 1, 0, [skip(2)])]
    assert outages == [skip(2)]
    assert skipped_lines(capsys.readouterr().out) == [
        "[Review] skipped (transient API failure) in failed digest: 1;"
        " digest will be resent automatically next round, no manual action needed",
        "[Review] skipped (transient API failure), resubmit with --review: 1",
    ]


def test_a_failed_digest_with_no_outage_prints_no_skipped_line(monkeypatch, review, capsys):
    finish = digests(monkeypatch, {7: {"mCRC-MSI-H": ["58100001"]}})
    monkeypatch.setattr(main, "efetch", MagicMock(side_effect=RuntimeError("PubMed down")))
    assert main.review_picks() is False
    finish.assert_not_called()
    assert skipped_lines(capsys.readouterr().out) == []


@pytest.mark.parametrize("entry", ["review_picks", "review_requested", "review_dois"])
def test_a_run_starts_with_none_of_the_skips_of_an_earlier_run_in_the_same_process(entry, monkeypatch, review):
    """The scheduled run's review_picks fills _REVIEW_OUTAGES with an outage; a later run in the same process, with
    no outage of its own, starts from nothing instead of carrying the earlier run's skips."""
    picks = {7: {"mCRC-MSI-H": ["58100001", "58100002"]}}
    digests(monkeypatch, picks)
    monkeypatch.setattr(main, "load_congress_paper", lambda d: paper(int(d.rsplit("-", 1)[1])))
    use(monkeypatch, Api({doi(1): [status_error(529)]}))
    assert main.review_picks() is True
    assert [skip(1)] == main._REVIEW_OUTAGES

    finish = digests(monkeypatch, picks)  # fresh papers, as PubMed would return: the first run marked paper 1
    use(monkeypatch, Api({}))
    if entry == "review_picks":
        assert main.review_picks() is True
        assert finish.call_args.args == (7, 2, 2, [])
    elif entry == "review_requested":
        assert main.review_requested(["58100001"], "mCRC-MSI-H") == 1
    else:
        assert main.review_dois([doi(1)], "mCRC-MSI-H") == 1
    assert main._REVIEW_OUTAGES == []


def test_a_failed_digest_counts_only_its_own_skips(monkeypatch, review, capsys):
    """#7 is closed with two skips; #8 after it hits an outage and then fails outright. #8's line counts its own
    one skip, not the two #7 already added to the run."""
    finish = digests(
        monkeypatch,
        {7: {"mCRC-MSI-H": ["58100001", "58100002"]}, 8: {"mCRC-MSI-H": ["58100003"], "mCRC-RAS-wt": ["58100009"]}},
    )
    by_pmid = {f"5810000{n}": paper(n) for n in (1, 2, 3)}

    def efetch(pmids):
        if "58100009" in pmids:
            raise RuntimeError("PubMed down")
        return [by_pmid[p] for p in pmids]

    monkeypatch.setattr(main, "efetch", efetch)
    use(monkeypatch, Api({doi(n): [status_error(529)] for n in (1, 2, 3)}))
    assert main.review_picks() is False
    assert [c.args for c in finish.call_args_list] == [(7, 2, 0, [skip(1), skip(2)])]
    assert skipped_lines(capsys.readouterr().out) == [
        "[Review] skipped (transient API failure), resubmit with --review: 2",
        "[Review] skipped (transient API failure) in failed digest: 1;"
        " digest will be resent automatically next round, no manual action needed",
    ]


# --- the run summary -------------------------------------------------------------------------------------------------

RERUN = "skipped (transient API failure), no issue opened, rerun --review"


@pytest.fixture
def scan(monkeypatch):
    """run_pipeline with everything outside it faked; tests set the candidates and what classify_all returns."""
    monkeypatch.setattr(main, "fetch_rss", lambda **_: [])
    monkeypatch.setattr(main, "update_tracking", MagicMock())
    monkeypatch.setattr(main, "USAGE", MagicMock())
    monkeypatch.setattr(main, "notify_papers", MagicMock())
    monkeypatch.setattr(main, "publish_or_hold", lambda classified, today, dry_run, **_: ([], list(classified)))
    monkeypatch.setattr(main, "check_run_lock", lambda: None)


# A congress abstract too, though digest picks are PMIDs: the list prints whichever flag a skip was asked with.
SKIPPED = [skip(1), skip(3, "mCRC-RAS-wt"), {"flag": "--review-doi", "id": SICI, "topic": "mCRC-MSI-H"}]
RESUBMIT_LINES = [
    "  [Resubmit] PMID 58100001 (mCRC-MSI-H): python main.py --review 58100001 --topic mCRC-MSI-H",
    "  [Resubmit] PMID 58100003 (mCRC-RAS-wt): python main.py --review 58100003 --topic mCRC-RAS-wt",
    f"  [Resubmit] DOI {SICI} (mCRC-MSI-H): python main.py --review-doi {shlex.quote(SICI)} --topic mCRC-MSI-H",
]
PARSED = [(["58100001"], None, "mCRC-MSI-H"), (["58100003"], None, "mCRC-RAS-wt"), (None, [SICI], "mCRC-MSI-H")]


def reparsed(out: str) -> list[tuple]:
    """(--review, --review-doi, --topic) of every command in `out`, as main.py's parser reads it."""
    return [(a.review, a.review_doi, a.topic) for a in parsed_commands(out)]


@pytest.mark.parametrize("skipped", [SKIPPED, []], ids=["skips", "none"])
def test_the_run_summary_lists_the_digest_skips_right_after_its_counts(skipped, monkeypatch, scan, capsys):
    monkeypatch.setattr(main, "fetch_pubmed", lambda **_: [paper(1)])
    monkeypatch.setattr(main, "classify_all", lambda research, dry_run=False, **_: list(research))
    main.run_pipeline(dry_run=True, review_outages=skipped)
    out = capsys.readouterr().out
    lines = out.splitlines()
    summary = next(i for i, line in enumerate(lines) if "skipped after auto-review" in line)
    if skipped:
        assert lines[summary + 1 : summary + 5] == [f"[Pipeline] 3 {RERUN}", *RESUBMIT_LINES]
    assert sum(RERUN in line for line in lines) == (1 if skipped else 0)
    assert reparsed(out) == (PARSED if skipped else [])


@pytest.mark.parametrize(
    "ending",
    ["no candidates", "no high-relevance paper", "out of conference season"],
)
@pytest.mark.parametrize("skipped", [SKIPPED[:2], []], ids=["skips", "none"])
def test_a_run_without_the_summary_still_lists_the_digest_skips(ending, skipped, monkeypatch, scan, capsys):
    monkeypatch.setattr(main, "fetch_pubmed", lambda **_: [] if ending == "no candidates" else [paper(1)])
    monkeypatch.setattr(main, "classify_all", lambda research, dry_run=False, **_: [])
    monkeypatch.setattr(main, "is_conference_season", lambda: (ending != "out of conference season", "ASCO"))
    main.run_pipeline(dry_run=True, daily_mode=True, review_outages=skipped)
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert not any("skipped after auto-review" in line for line in lines)
    rerun = [i for i, line in enumerate(lines) if RERUN in line]
    if skipped:
        assert len(rerun) == 1
        assert lines[rerun[0] : rerun[0] + 3] == [f"[Pipeline] 2 {RERUN}", *RESUBMIT_LINES[:2]]
    else:
        assert rerun == [] and "[Resubmit]" not in out
    assert reparsed(out) == (PARSED[:2] if skipped else [])


def test_main_hands_the_digest_skips_to_the_run_summary(monkeypatch, review, scan, capsys):
    """The scheduled run end to end: review_picks closes the digest with its skips, then the scan lists them."""
    finish = digests(monkeypatch, {7: {"mCRC-MSI-H": ["58100001", "58100002"], "mCRC-RAS-wt": ["58100003"]}})
    use(monkeypatch, Api({doi(1): [status_error(529)], doi(3): [connection_error()]}))
    monkeypatch.setattr(main, "fetch_pubmed", lambda **_: [])
    monkeypatch.setattr("sys.argv", ["main.py"])
    main.main()
    finish.assert_called_once_with(7, 3, 1, SKIPPED[:2])
    out = capsys.readouterr().out
    lines = out.splitlines()
    rerun = lines.index(f"[Pipeline] 2 {RERUN}")
    assert lines[rerun + 1 : rerun + 3] == RESUBMIT_LINES[:2]
    assert reparsed(out) == PARSED[:2]


# --- the pipeline against the local database -------------------------------------------------------------------------


class FakeRun:
    """Everything outside the database is a fake, the Anthropic client included; classification is the real
    classify_all talking to an Api. fetch honours the tracked state, as fetch_pubmed does."""

    def __init__(self, monkeypatch, pool: list[dict], api: Api):
        self.pool = pool
        self.runs: list[list[dict]] = []  # what each run's classify_all returned
        self.api = use(monkeypatch, api)
        self.notify = MagicMock()
        self.news = MagicMock()
        self.lock = threading.Lock()
        monkeypatch.setattr(main, "fetch_pubmed", self.fetch)
        monkeypatch.setattr(main, "fetch_rss", lambda **_: [])
        monkeypatch.setattr(main, "fetch_backfill", lambda *a, **k: self.fetch())
        monkeypatch.setattr(main, "classify_all", self.classify)
        monkeypatch.setattr(main, "summarize_new", MagicMock())
        monkeypatch.setattr(main, "write_news_for_new", self.news)
        monkeypatch.setattr(main, "revalidate_site", MagicMock())
        monkeypatch.setattr(main, "fill_domains", MagicMock())
        monkeypatch.setattr(main, "notify_papers", self.notify)
        monkeypatch.setattr(classify, "build_system_prompt", lambda topic: "system")

    def fetch(self, topic=None, dry_run=False, **_):
        dois, pmids = config.tracked_ids(config.load_tracked_dois())
        return [dict(c) for c in self.pool if not config.is_tracked(c, dois, pmids)]

    def classify(self, research, dry_run=False, on_result=None):
        result = classify_all(research, dry_run=dry_run, on_result=on_result)
        self.runs.append(result)
        return result

    def status(self, d: str) -> list[str]:
        return [p.get("publish_status", "") for run in self.runs for p in run if p["doi"] == d]

    def last(self, d: str) -> dict:
        return [p for run in self.runs for p in run if p["doi"] == d][-1]


def db():
    import psycopg

    return psycopg.connect(DB_URL, autocommit=True)


def papers_with(d: str) -> list[tuple]:
    with db() as conn:
        return conn.execute("select id from app.papers where doi = %s", (d,)).fetchall()


def stored() -> dict:
    return config.load_tracked_dois()


@pytest.fixture
def pipeline_db(tmp_path, monkeypatch):
    """Cutover committed for real; content, tracking and events are restored afterwards (as in #578's tests)."""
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
        connection.execute("delete from app.papers where id like 'test-581-%'")
        apply(connection, build_rows(ROOT))


def summary(out: str) -> str:
    [line] = [line for line in out.splitlines() if line.startswith("[Pipeline] ") and " published, " in line]
    return line


def backfill_summary(out: str) -> str:
    [line] = [
        line for line in out.splitlines() if line.startswith("[Backfill] mCRC-MSI-H: ") and " published, " in line
    ]
    return line


@pytest.mark.parametrize(
    "outcomes",
    [[status_error(503, anthropic.InternalServerError)], rescue_then(status_error(503, anthropic.InternalServerError))],
    ids=["turn", "rescue"],
)
def test_t1_a_503_then_a_success_publishes_once(outcomes, pipeline_db, monkeypatch, capsys):
    d = doi(1)
    fake = FakeRun(monkeypatch, [paper(1)], Api({d: outcomes}))

    main.run_pipeline()
    assert fake.status(d) == ["repair_retry"]
    assert fake.last(d)["ai_parse_failed"] is False
    assert papers_with(d) == []
    assert d not in tracked_papers(stored())
    assert repair_retries(stored()) == {d: 1}
    fake.notify.assert_not_called()
    assert summary(capsys.readouterr().out) == (
        "[Pipeline] 0 published, 0 skipped after auto-review, 0 published earlier,"
        " 1 transient API failure, retry next run, 0 held after 3 transient API failures"
    )

    main.run_pipeline()
    assert fake.status(d) == ["repair_retry", "auto"]
    assert papers_with(d) == [("test-581-1",)]
    assert d in stored() and REPAIR_RETRIES_KEY not in stored()
    assert fake.notify.call_count == 1
    assert [p["doi"] for p in fake.notify.call_args.args[0]] == [d]
    assert fake.news.call_count == 1
    assert fake.api.classify_calls[d] == len(outcomes) + 1  # the failed calls, then one classification
    assert fake.api.repair_calls == 0
    assert summary(capsys.readouterr().out) == (
        "[Pipeline] 1 published, 0 skipped after auto-review, 0 published earlier,"
        " 0 transient API failure, retry next run, 0 held after 3 transient API failures"
    )

    main.run_pipeline()  # tracked now: not fetched or classified again
    assert len(fake.status(d)) == 2 and fake.api.classify_calls[d] == len(outcomes) + 1
    assert fake.notify.call_count == 1


@pytest.mark.parametrize(
    "errors",
    [
        [status_error(503, anthropic.InternalServerError), status_error(529), timeout_error()],
        [connection_error(), status_error(500, anthropic.InternalServerError), status_error(504)],
    ],
    ids=["503-529-timeout", "connection-500-504"],
)
def test_t2_three_outages_hold_and_track_the_paper_and_the_fourth_run_leaves_it(errors, pipeline_db, monkeypatch):
    d = doi(1)
    fake = FakeRun(monkeypatch, [paper(1)], Api({d: list(errors)}))

    for run in range(1, MAX_REPAIR_OUTAGES):
        main.run_pipeline()
        assert repair_retries(stored()) == {d: run}
        assert d not in tracked_papers(stored())

    main.run_pipeline()
    assert fake.status(d) == ["repair_retry", "repair_retry", "held"]
    held = fake.last(d)
    assert held["ai_parse_failed"] is True  # held and tracked as a parse failure is
    assert held["gate_reasons"][-1] == HELD_REASON
    assert "AI 分類失敗" in held["gate_reasons"]
    assert stored()[d]["score"] is None
    assert REPAIR_RETRIES_KEY not in stored()
    assert papers_with(d) == []

    main.run_pipeline()
    assert fake.api.classify_calls[d] == MAX_REPAIR_OUTAGES  # no classification call on the fourth run
    assert len(fake.status(d)) == MAX_REPAIR_OUTAGES
    assert fake.api.repair_calls == 0
    fake.notify.assert_not_called()


def test_t3_a_429_then_a_success_publishes_once(pipeline_db, monkeypatch):
    d = doi(1)
    fake = FakeRun(monkeypatch, [paper(1)], Api({d: [status_error(429, anthropic.RateLimitError)]}))

    main.run_pipeline()
    assert fake.status(d) == ["repair_retry"]
    assert d not in tracked_papers(stored()) and repair_retries(stored()) == {d: 1}
    fake.notify.assert_not_called()

    main.run_pipeline()
    assert fake.status(d) == ["repair_retry", "auto"]
    assert papers_with(d) == [("test-581-1",)]
    assert d in stored() and REPAIR_RETRIES_KEY not in stored()
    assert fake.notify.call_count == 1 and fake.news.call_count == 1
    assert fake.api.classify_calls[d] == 2


def test_t3_three_429s_hold_the_paper(pipeline_db, monkeypatch):
    d = doi(1)
    fake = FakeRun(monkeypatch, [paper(1)], Api({d: [status_error(429, anthropic.RateLimitError) for _ in range(3)]}))
    for _ in range(MAX_REPAIR_OUTAGES + 1):
        main.run_pipeline()
    assert fake.status(d) == ["repair_retry", "repair_retry", "held"]
    assert fake.last(d)["gate_reasons"][-1] == HELD_REASON
    assert stored()[d]["score"] is None and REPAIR_RETRIES_KEY not in stored()
    assert fake.api.classify_calls[d] == MAX_REPAIR_OUTAGES


def test_a_count_left_by_repair_outages_is_shared(pipeline_db, monkeypatch):
    """One count per paper: two runs whose repair call failed, then one whose classification call did, hold it."""
    d = doi(1)
    config.save_tracked_dois({REPAIR_RETRIES_KEY: {d: MAX_REPAIR_OUTAGES - 1}})
    fake = FakeRun(monkeypatch, [paper(1)], Api({d: [timeout_error()]}))
    main.run_pipeline()
    assert fake.status(d) == ["held"]
    assert fake.last(d)["repair_outages"] == MAX_REPAIR_OUTAGES
    assert d in stored() and REPAIR_RETRIES_KEY not in stored()


@pytest.mark.parametrize(
    "outcomes",
    [[status_error(503, anthropic.InternalServerError)], [text_response(), status_error(529)]],
    ids=["first-turn", "later-turn"],
)
def test_an_outage_on_one_paper_leaves_the_others_processed(outcomes, pipeline_db, monkeypatch):
    fake = FakeRun(monkeypatch, [paper(1), paper(2), paper(3)], Api({doi(1): outcomes}))
    main.run_pipeline()
    assert fake.status(doi(1)) == ["repair_retry"]
    assert fake.status(doi(2)) == ["auto"] and fake.status(doi(3)) == ["auto"]
    assert papers_with(doi(2)) == [("test-581-2",)] and papers_with(doi(3)) == [("test-581-3",)]
    assert {doi(2), doi(3)} <= set(stored()) and repair_retries(stored()) == {doi(1): 1}
    assert [p["doi"] for p in fake.notify.call_args.args[0]] == [doi(2), doi(3)]


# --- T4: every other 4xx holds at once, on both paths ----------------------------------------------------------------


@pytest.mark.parametrize(("code", "cls"), PERMANENT_4XX, ids=PERMANENT_IDS)
def test_t4_another_4xx_on_the_repair_call_holds_and_tracks_at_once(code, cls, pipeline_db, monkeypatch):
    """#578's repair path: the gate refuses the classification, the repair call gets the 4xx."""
    d = doi(1)
    fake = FakeRun(monkeypatch, [paper(1)], Api({d: [gate_failing(1)]}, repair=[status_error(code, cls)]))
    main.run_pipeline()
    assert fake.status(d) == ["held"]
    assert "repair_outages" not in fake.last(d)
    assert not any("暫時失敗" in r for r in fake.last(d)["gate_reasons"])
    assert d in stored() and REPAIR_RETRIES_KEY not in stored()
    main.run_pipeline()
    assert fake.api.repair_calls == 1 and fake.api.classify_calls[d] == 1


@pytest.mark.parametrize(("code", "cls"), PERMANENT_4XX, ids=PERMANENT_IDS)
def test_t4_another_4xx_on_the_rescue_call_holds_and_tracks_at_once(code, cls, pipeline_db, monkeypatch):
    """The classification path, unchanged: a parse failure, held and tracked on the first run, no count."""
    d = doi(1)
    fake = FakeRun(monkeypatch, [paper(1)], Api({d: rescue_then(status_error(code, cls))}))
    main.run_pipeline()
    assert fake.status(d) == ["held"]
    assert fake.last(d)["ai_parse_failed"] is True and "classify_outage" not in fake.last(d)
    assert not any("暫時失敗" in r for r in fake.last(d)["gate_reasons"])
    assert d in stored() and REPAIR_RETRIES_KEY not in stored()
    main.run_pipeline()
    assert fake.api.classify_calls[d] == MAX_AGENT_TURNS + 1 and fake.api.repair_calls == 0


@pytest.mark.parametrize(("code", "cls"), PAPER_4XX, ids=PAPER_IDS)
def test_584_a_paper_specific_4xx_holds_that_paper_and_publishes_the_others(code, cls, pipeline_db, monkeypatch):
    """#584: the refused paper is a parse failure, held and tracked at once with no outage count; the run goes on."""
    fake = FakeRun(monkeypatch, [paper(1), paper(2), paper(3)], Api({doi(1): [status_error(code, cls)]}))
    main.run_pipeline()
    assert fake.status(doi(1)) == ["held"]
    assert fake.last(doi(1))["ai_parse_failed"] is True and "classify_outage" not in fake.last(doi(1))
    assert fake.status(doi(2)) == ["auto"] and fake.status(doi(3)) == ["auto"]
    assert {doi(1), doi(2), doi(3)} <= set(stored()) and REPAIR_RETRIES_KEY not in stored()
    main.run_pipeline()
    assert fake.api.classify_calls[doi(1)] == 1  # tracked, so not classified again


@pytest.mark.parametrize(("code", "cls"), FATAL_4XX, ids=FATAL_IDS)
def test_t4_a_401_or_403_on_an_agent_turn_still_ends_the_run_without_a_count(code, cls, pipeline_db, monkeypatch):
    """Unchanged from before #581 for 401/403: the run ends before the tracking write, so nothing is tracked."""
    d = doi(1)
    config.save_tracked_dois({REPAIR_RETRIES_KEY: {doi(2): 1}})
    fake = FakeRun(monkeypatch, [paper(1)], Api({d: [status_error(code, cls)]}))
    with pytest.raises(cls):
        main.run_pipeline()
    assert stored() == {REPAIR_RETRIES_KEY: {doi(2): 1}}
    assert fake.api.classify_calls[d] == 1 and fake.api.repair_calls == 0


# --- T6: the summary lines -------------------------------------------------------------------------------------------


def mixed_outages() -> tuple[list[dict], Api]:
    """Paper 1: classification outage, first time. 2: classification outage, third time. 3: repair outage, first time.
    4: repair outage, third time."""
    config.save_tracked_dois({REPAIR_RETRIES_KEY: {doi(2): MAX_REPAIR_OUTAGES - 1, doi(4): MAX_REPAIR_OUTAGES - 1}})
    api = Api(
        {
            doi(1): [status_error(503, anthropic.InternalServerError)],
            doi(2): rescue_then(timeout_error()),
            doi(3): [gate_failing(3)],
            doi(4): [gate_failing(4)],
        },
        repair=[status_error(529), connection_error()],
    )
    return [paper(n) for n in (1, 2, 3, 4)], api


def test_t6_the_run_summary_counts_classification_and_repair_outages(pipeline_db, monkeypatch, capsys):
    pool, api = mixed_outages()
    fake = FakeRun(monkeypatch, pool, api)
    main.run_pipeline()
    assert summary(capsys.readouterr().out) == (
        "[Pipeline] 0 published, 2 skipped after auto-review, 0 published earlier,"
        " 2 transient API failure, retry next run, 2 held after 3 transient API failures"
    )
    assert repair_retries(stored()) == {doi(1): 1, doi(3): 1}
    assert {doi(2), doi(4)} <= set(stored()) and not {doi(1), doi(3)} & set(tracked_papers(stored()))
    assert fake.last(doi(2))["gate_reasons"][-1] == HELD_REASON


def test_t6_the_backfill_summary_counts_classification_and_repair_outages(pipeline_db, monkeypatch, capsys):
    pool, api = mixed_outages()
    FakeRun(monkeypatch, pool, api)
    assert main.run_backfill("mCRC-MSI-H", 5, 2020, 10) == 0
    assert backfill_summary(capsys.readouterr().out) == (
        "[Backfill] mCRC-MSI-H: 0 published, 0 published earlier, 2 transient API failure, retry next run,"
        " 2 held after 3 transient API failures, from 4 classified"
    )
    assert repair_retries(stored()) == {doi(1): 1, doi(3): 1}
    assert {doi(2), doi(4)} <= set(stored()) and not {doi(1), doi(3)} & set(tracked_papers(stored()))


def test_t6_a_backfill_outage_takes_no_room_and_is_still_counted(pipeline_db, monkeypatch, capsys):
    """With room for one paper, the classified one publishes and the unclassified one is counted for next run."""
    fake = FakeRun(monkeypatch, [paper(1), paper(2)], Api({doi(1): [status_error(503, anthropic.InternalServerError)]}))
    assert main.run_backfill("mCRC-MSI-H", 1, 2020, 10) == 1
    assert backfill_summary(capsys.readouterr().out) == (
        "[Backfill] mCRC-MSI-H: 1 published, 0 published earlier, 1 transient API failure, retry next run,"
        " 0 held after 3 transient API failures, from 2 classified"
    )
    assert fake.status(doi(1)) == ["repair_retry"]
    assert repair_retries(stored()) == {doi(1): 1}
    assert doi(2) in stored() and doi(1) not in tracked_papers(stored())
    fake.notify.assert_not_called()  # backfill is never announced
