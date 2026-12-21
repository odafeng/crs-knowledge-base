"""3/5 papers listed in one digest issue for the maintainer to pick from (J6 #218)."""

import argparse
import json
import re
import shlex
from unittest.mock import patch

import digest
import main

PAPERS = [
    {"pmid": "1", "topic": "generic-CRS", "title": "OSERO", "journal": "Br J Cancer", "year": 2026,
     "ai_analysis": "前瞻觀察性研究，n=468。"},
    {"pmid": "2", "topic": "mCRC-RAS-wt", "title": "Rechallenge", "journal": "ESMO Open", "year": 2026},
    {"pmid": "3", "topic": "generic-CRS", "title": "Fruquintinib + TAS-102", "journal": "Oncologist", "year": 2026},
]  # fmt: skip


def tick(body: str, *indices: int) -> str:
    for i in indices:
        body = body.replace(f"- [ ] [c{i}]", f"- [x] [c{i}]")
    return body


def test_each_paper_gets_a_checkbox_a_link_and_the_ai_reason():
    body = digest.format_digest_body(PAPERS, "2026-11-20")
    assert "- [ ] [c0] [OSERO](https://pubmed.ncbi.nlm.nih.gov/1/)（Br J Cancer 2026，PMID 1）" in body
    assert "  - AI：前瞻觀察性研究，n=468。" in body
    assert body.index("### `generic-CRS`") < body.index("[c2]") < body.index("### `mCRC-RAS-wt`")
    assert digest.is_digest(body)


def test_ticked_papers_come_back_by_topic():
    body = tick(digest.format_digest_body(PAPERS, "2026-11-20"), 0, 1, 2)
    assert digest.picked(body) == {"generic-CRS": ["1", "3"], "mCRC-RAS-wt": ["2"]}
    assert digest.picked(digest.format_digest_body(PAPERS, "2026-11-20")) == {}


def test_other_issues_are_not_digests():
    assert not digest.is_digest("")
    assert not digest.is_digest(None)
    assert not digest.is_digest("<!-- paper-watch:paper\n{}\n-->")


def test_one_issue_per_run_and_papers_without_a_pmid_are_left_out():
    with patch("digest.run_gh", return_value=(True, "url")) as gh, patch("digest.ensure_labels"):
        digest.create_digest_issue([*PAPERS, {"title": "abstract only", "topic": "generic-CRS"}], "2026-11-20")
    (args,) = gh.call_args.args
    assert args[args.index("--title") + 1] == "[待挑選] 3 篇 3 分論文（2026-11-20）"
    assert args[args.index("--label") + 1] == "paper-digest"
    assert "abstract only" not in args[args.index("--body") + 1]


def test_nothing_to_list_opens_nothing():
    with patch("digest.run_gh") as gh:
        digest.create_digest_issue([{"title": "abstract only"}], "2026-11-20")
        digest.create_digest_issue(PAPERS, "2026-11-20", dry_run=True)
    gh.assert_not_called()


def test_only_digests_the_pipeline_opened_are_taken():
    listed = [
        {"number": 9, "body": "b", "author": {"login": "owner"}},
        {"number": 4, "body": "b", "author": {"login": "app/github-actions"}},
        {"number": 5, "body": "b", "author": {"login": "someone"}},
    ]
    with patch("digest.run_gh", return_value=(True, json.dumps(listed))), patch("digest.GITHUB_REPO", "owner/repo"):
        assert [i["number"] for i in digest.accepted_digests()] == [4, 9]
    with patch("digest.run_gh", return_value=(False, "")):
        assert digest.accepted_digests() is None


def test_finish_closes_the_digest_or_asks_again():
    with patch("digest.run_gh") as gh:
        digest.finish(7, 2, 2)
    calls = [c.args[0] for c in gh.call_args_list]
    assert calls[-1] == ["issue", "close", "7", "--reason", "completed"]
    assert "開出 2 張審核 issue" in calls[0][-1]

    with patch("digest.run_gh") as gh:
        digest.finish(7, 0, 0)
    calls = [c.args[0] for c in gh.call_args_list]
    assert calls[-1] == ["issue", "edit", "7", "--remove-label", "accepted"]
    assert not any(c[:2] == ["issue", "close"] for c in calls)


RESUBMIT = "篇因 API 暫時失敗未開 issue，請重跑 --review"
# A SICI DOI has the parentheses, angle brackets, `;` and `#` a shell would read; the command must quote them.
SICI = "10.1002/(SICI)1097-0142(19990101)85:1<1::AID-CNCR1>3.0.CO;2-#"
SKIPS = [
    {"flag": "--review", "id": "58100001", "topic": "mCRC-MSI-H"},
    {"flag": "--review", "id": "58100002", "topic": "mCRC-RAS-wt"},
]


def parsed_commands(text: str) -> list[argparse.Namespace]:
    """Every `python main.py ...` command in `text`, split as a shell would and parsed by main.py's own parser."""
    commands = [shlex.split(c) for c in re.findall(r"python main\.py [^`\n]*", text)]
    assert all(c[:2] == ["python", "main.py"] for c in commands)
    return [main.build_parser().parse_args(c[2:]) for c in commands]


def test_finish_asks_for_the_outage_skips_to_be_sent_again_and_still_closes():
    """#581: picks the classification API could not reach get no issue, and the closed digest is not read again."""
    with patch("digest.run_gh") as gh:
        digest.finish(7, 5, 2, SKIPS)
    calls = [c.args[0] for c in gh.call_args_list]
    assert calls[-1] == ["issue", "close", "7", "--reason", "completed"]
    body = calls[0][calls[0].index("--body") + 1]
    assert "開出 2 張審核 issue" in body
    assert "其中 3 篇的 issue 沒開成，請看 paper-watch job 的 log。" in body
    assert f"2 {RESUBMIT}。\n\n" in body  # the sentence is kept as it was; the list comes after it
    assert body.count(RESUBMIT) == 1


def test_finish_lists_one_command_per_skipped_paper_that_main_py_parses():
    """Each skip gets its own line: the PMID or DOI, its topic, and a command main.py's parser reads back to the same
    paper and topic. No title or abstract."""
    skips = [*SKIPS, {"flag": "--review-doi", "id": SICI, "topic": "mCRC-MSI-H"}]
    with patch("digest.run_gh") as gh:
        digest.finish(7, 3, 0, skips)
    body = gh.call_args_list[0].args[0][-1]
    assert body.splitlines()[-3:] == [
        "- PMID 58100001，topic `mCRC-MSI-H`：`python main.py --review 58100001 --topic mCRC-MSI-H`",
        "- PMID 58100002，topic `mCRC-RAS-wt`：`python main.py --review 58100002 --topic mCRC-RAS-wt`",
        f"- DOI {SICI}，topic `mCRC-MSI-H`：`python main.py --review-doi {shlex.quote(SICI)} --topic mCRC-MSI-H`",
    ]
    assert [(a.review, a.review_doi, a.topic) for a in parsed_commands(body)] == [
        (["58100001"], None, "mCRC-MSI-H"),
        (["58100002"], None, "mCRC-RAS-wt"),
        (None, [SICI], "mCRC-MSI-H"),
    ]


def test_finish_without_an_outage_says_nothing_about_resubmitting():
    for args in ((7, 2, 2), (7, 2, 2, []), (7, 3, 2, [])):
        with patch("digest.run_gh") as gh:
            digest.finish(*args)
        calls = [c.args[0] for c in gh.call_args_list]
        assert calls[-1] == ["issue", "close", "7", "--reason", "completed"]
        body = calls[0][calls[0].index("--body") + 1]
        assert RESUBMIT not in body
        assert parsed_commands(body) == []
