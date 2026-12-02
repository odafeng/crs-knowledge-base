"""GitHub may start Paper Watch only with an allowlisted review."""

import json
import re
from pathlib import Path

import pytest

from review_dispatch import DispatchError, review_args, run_request

ROOT = Path(__file__).resolve().parent.parent
PMIDS = "33288613 41140137 41779341 42630475"


def test_pmids_and_the_ras_wt_label_become_review_args():
    args = review_args(pmids=PMIDS.replace(" ", ", "), topic="topic:ras-wt")
    assert args == ["--review", "33288613", "41140137", "41779341", "42630475", "--topic", "mCRC-RAS-wt"]
    assert review_args(pmids="33288613", topic="ras-wt")[-1] == "mCRC-RAS-wt"
    assert review_args(pmids="33288613", topic="mcrc-ras-wt")[-1] == "mCRC-RAS-wt"
    assert review_args(pmids="33288613", topic="mCRC-RAS-wt")[-1] == "mCRC-RAS-wt"


def test_dois_are_lowercased_and_kept_intact():
    args = review_args(dois="10.1016/j.annonc.2026.08.1044", topic="mCRC-RAS-wt")
    assert args == ["--review-doi", "10.1016/j.annonc.2026.08.1044", "--topic", "mCRC-RAS-wt"]


def test_the_run_body_overrides_args_and_nothing_else():
    body = run_request(pmids="33288613", topic="topic:ras-wt")
    assert set(body) == {"overrides"}
    assert set(body["overrides"]) == {"containerOverrides"}
    override = body["overrides"]["containerOverrides"][0]
    assert set(override) == {"args"}
    assert "--dry-run" not in override["args"]
    assert "command" not in json.dumps(body)


@pytest.mark.parametrize(
    ("pmids", "dois", "topic"),
    [
        ("", "", "mCRC-RAS-wt"),
        ("33288613", "10.1016/j.annonc.2026.08.1044", "mCRC-RAS-wt"),
        ("33288613; rm -rf /", "", "mCRC-RAS-wt"),
        ("0123", "", "mCRC-RAS-wt"),
        ("--dry-run", "", "mCRC-RAS-wt"),
        ("", "10.1016/../../etc/passwd", "mCRC-RAS-wt"),
        ("", "10.1016/j.annonc.2026.08.1044;touch", "mCRC-RAS-wt"),
        ("33288613", "", "mCRC-RAS-wt --dry-run"),
        ("33288613", "", "not-a-topic"),
        (" ".join(["1"] * 21), "", "mCRC-RAS-wt"),
    ],
)
def test_anything_outside_the_allowlist_is_refused(pmids, dois, topic):
    with pytest.raises(DispatchError):
        review_args(pmids=pmids, dois=dois, topic=topic)


def test_cli_reads_env_and_prints_only_the_json(monkeypatch, capsys):
    import review_dispatch

    monkeypatch.setenv("REVIEW_PMIDS", "33288613")
    monkeypatch.setenv("REVIEW_DOIS", "")
    monkeypatch.setenv("REVIEW_TOPIC", "topic:ras-wt")
    assert review_dispatch.main() == 0
    out = capsys.readouterr().out
    body = json.loads(out)
    assert body["overrides"]["containerOverrides"][0]["args"][0] == "--review"


def test_cli_refuses_on_stderr(monkeypatch, capsys):
    import review_dispatch

    monkeypatch.setenv("REVIEW_PMIDS", "not-a-pmid")
    monkeypatch.setenv("REVIEW_TOPIC", "mCRC-RAS-wt")
    assert review_dispatch.main() == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "PMID" in captured.err


def _run_blocks(text: str) -> list[str]:
    blocks = []
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        match = re.match(r"^(\s*)run:\s*(.*)$", lines[index])
        if not match:
            index += 1
            continue
        indent = len(match.group(1))
        chunk = [match.group(2)]
        index += 1
        while index < len(lines):
            line = lines[index]
            if line.strip() and (len(line) - len(line.lstrip(" "))) <= indent:
                break
            chunk.append(line)
            index += 1
        blocks.append("\n".join(chunk))
    return blocks


def test_review_workflow_starts_paper_watch_with_the_script_output():
    text = (ROOT / ".github/workflows/paper-review.yml").read_text(encoding="utf-8")
    assert "review_dispatch.py" in text
    assert "jobs/paper-watch:run" in text
    assert "content-requests:run" not in text
    assert "roles/run.jobsExecutorWithOverrides" not in text  # granted in deploy.yml, not by this workflow
    runs = _run_blocks(text)
    assert runs, "expected a run step"
    for block in runs:
        assert "${{" not in block
        assert "accepted" not in block
        assert "--review" not in block  # the script adds the flag; the shell must not
    assert any("--data-binary" in block and "paper-watch-run.json" in block for block in runs)


def test_deploy_grants_override_execution_only_on_paper_watch():
    text = (ROOT / ".github/workflows/deploy.yml").read_text(encoding="utf-8")
    assert "roles/run.jobsExecutorWithOverrides" in text
    # The binding sits with the paper-watch job, and content-requests keeps its no-override invoker.
    paper = text.split("Deploy the Paper Watch job", 1)[1].split("Deploy the search index job", 1)[0]
    requests = text.split("Deploy the content requests job", 1)[1]
    assert "roles/run.jobsExecutorWithOverrides" in paper
    assert "roles/run.jobsExecutorWithOverrides" not in requests
    assert "content-trigger@${PROJECT}.iam.gserviceaccount.com" in paper
    # deployer cannot describe service accounts. The same production-only flag as content-requests
    # decides the binding, and the describe call must stay gone.
    assert "CONTENT_REQUESTS: ${{ vars.CONTENT_REQUESTS_ENABLED }}" in paper
    assert paper.index('if [ "$CONTENT_REQUESTS" = true ]') < paper.index("roles/run.jobsExecutorWithOverrides")
    assert "iam service-accounts describe" not in paper
