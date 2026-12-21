"""Cloud Scheduler retry on the deploy workflow's scheduler jobs (#566).

A Cloud Scheduler HTTP call that fails (a 503 from the Cloud Run Admin API, for example) is not retried unless the
scheduler job says so, and then that day's run is lost. The decision on #566 adds one retry policy, R1, only to the
scheduler jobs whose Cloud Run job has a code-cited idempotency basis:

    purge-deleted-authors-daily, search-index-daily, regulatory-watch-daily, regulatory-watch-retry-noon

#567 gives Paper Watch (paper-watch-daily) the same R1 policy.

The jobs that send things out (announce-news, LINE daily and weekly, the comment digest) and the Newsroom pipeline
get no Scheduler retry for now. Scheduler retry and Cloud Run ``--max-retries`` are separate layers: #566 and #567
touch only the first, and the second is locked here so it cannot move by accident (Paper Watch stays at 0).

Every scheduler job builds one ``ARGS`` array that both its ``create`` and its ``update`` call expand, so R1 lives in
that array and the two calls cannot drift apart. The two regulatory jobs share the array in ``deploy_watch()``.

The last test locks the whole file. ``BASELINE_SHA256`` is the sha256 of deploy.yml at 96c35d0, computed with

    git show 96c35d0:.github/workflows/deploy.yml | shasum -a 256

The test removes the four R1 lines from the current file and compares the rest with that hash. Any later
legitimate edit to deploy.yml must update ``BASELINE_SHA256`` in the same PR, so the change is a deliberate
review point rather than a silent one.
"""

from __future__ import annotations

import hashlib
import re
import shlex
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
DEPLOY = ROOT / ".github/workflows/deploy.yml"

BASELINE_SHA256 = "10e247f75aea1cc5106aab618035866f546677e91b362c266ef559b6a2548fbe"

R1_LINE = "--max-retry-attempts=3 --min-backoff=30s --max-backoff=300s --max-retry-duration=900s --attempt-deadline=60s"
R1_FLAGS = sorted(R1_LINE.split())

# Scheduler job -> its schedule. These get R1.
R1_JOBS = {
    "purge-deleted-authors-daily": "30 3 * * *",
    "search-index-daily": "30 1 * * *",
    "regulatory-watch-daily": "0 9 * * *",
    "regulatory-watch-retry-noon": "0 12 * * *",
    "paper-watch-daily": "0 16 * * *",  # #567
}
# These get no Scheduler retry (#566).
NO_RETRY_JOBS = {
    "announce-news-every-30-minutes",
    "line-daily-0700",
    "line-weekly-0800",
    "comment-digest-0730",
    "newsroom-pipeline-3x-daily",
}
# Cloud Run job -> --max-retries. A separate layer from Scheduler retry; #566 and #567 leave it as it was.
CLOUD_RUN_MAX_RETRIES = {
    "purge-deleted-authors": 1,
    "announce-news": 0,
    "line-daily": 2,
    "line-weekly": 1,
    "comment-digest": 2,
    "regulatory-watch": 0,
    "regulatory-watch-retry": 0,
    "paper-watch": 0,
    "search-index": 1,
    "newsroom-pipeline": 0,
}

# Any Cloud Scheduler retry setting: --max-retry-attempts, --max-retry-duration, --min-backoff, --max-backoff,
# --max-doublings, --attempt-deadline. Cloud Run's --max-retries does not match.
RETRY_FLAG = re.compile(r"--[a-z-]*(?:retry|backoff|doublings|attempt-deadline)[a-z-]*")
ARGS_ARRAY = re.compile(r"^[ \t]*(?:local[ \t]+)?ARGS=\((.*?)\)[ \t]*$", re.MULTILINE | re.DOTALL)
SCHEDULER_CALL = re.compile(r"^[ \t]*gcloud scheduler jobs (?:create|update) http (\S+)", re.MULTILINE)
WATCH_REF = '"$3"'  # deploy_watch passes the scheduler job name as its third argument


@dataclass(frozen=True)
class SchedulerJob:
    step: str
    script: str
    ref: str  # how the create/update calls name the job: the literal name, or "$3" inside deploy_watch
    args: tuple[str, ...]  # the ARGS array, one token per element


@cache
def _steps() -> dict[str, str]:
    workflow = yaml.safe_load(DEPLOY.read_text(encoding="utf-8"))
    return {step["name"]: step["run"] for job in workflow["jobs"].values() for step in job["steps"] if "run" in step}


def _deploy_watch_calls(script: str) -> list[list[str]]:
    """Each `deploy_watch <job> <extra args> <scheduler> <cron>` call, split as the shell would."""
    return [shlex.split(line) for line in script.splitlines() if line.strip().startswith("deploy_watch ")]


def _flag(args: tuple[str, ...], name: str) -> list[str]:
    return [arg.split("=", 1)[1] for arg in args if arg.split("=", 1)[0] == name]


@cache
def _scheduler_jobs() -> dict[str, SchedulerJob]:
    jobs: dict[str, SchedulerJob] = {}
    for step, script in _steps().items():
        refs = set(SCHEDULER_CALL.findall(script))
        if not refs:
            continue
        assert len(refs) == 1, f"{step!r}: create/update name different scheduler jobs: {sorted(refs)}"
        arrays = ARGS_ARRAY.findall(script)
        assert len(arrays) == 1, f"{step!r}: expected one ARGS array, found {len(arrays)}"
        args = tuple(shlex.split(arrays[0]))
        (ref,) = refs
        if ref == WATCH_REF:
            for _, cloud_run_job, _, name, cron in _deploy_watch_calls(script):
                expanded = tuple(arg.replace("$4", cron).replace("$1", cloud_run_job) for arg in args)
                jobs[name] = SchedulerJob(step, script, ref, expanded)
        else:
            jobs[ref] = SchedulerJob(step, script, ref, args)
    return jobs


def _cloud_run_max_retries() -> dict[str, list[int]]:
    found: dict[str, list[int]] = {}
    for script in _steps().values():
        joined = script.replace("\\\n", " ")
        for name, rest in re.findall(r"gcloud run jobs deploy (\S+)([^\n]*)", joined):
            retries = [int(value) for value in re.findall(r"--max-retries=(\d+)", rest)]
            names = [call[1] for call in _deploy_watch_calls(script)] if name == '"$1"' else [name]
            for cloud_run_job in names:
                found[cloud_run_job] = retries
    return found


def test_every_scheduler_job_has_a_retry_decision():
    jobs = set(_scheduler_jobs())
    assert len(jobs) == 10, f"expected 10 Cloud Scheduler jobs in deploy.yml, found {len(jobs)}: {sorted(jobs)}"
    assert not set(R1_JOBS) & NO_RETRY_JOBS
    undecided = jobs - set(R1_JOBS) - NO_RETRY_JOBS
    assert not undecided, f"scheduler jobs with no retry decision (add them to R1_JOBS or NO_RETRY_JOBS): {undecided}"
    missing = (set(R1_JOBS) | NO_RETRY_JOBS) - jobs
    assert not missing, f"scheduler jobs this test expects but deploy.yml no longer defines: {missing}"


@pytest.mark.parametrize("name", sorted(R1_JOBS))
def test_r1_jobs_carry_exactly_the_r1_retry_flags(name: str):
    args = _scheduler_jobs()[name].args
    retry_flags = sorted(arg for arg in args if RETRY_FLAG.fullmatch(arg.split("=", 1)[0]))
    assert retry_flags == R1_FLAGS, f"{name}: Scheduler retry flags in ARGS should be exactly R1 once each"


@pytest.mark.parametrize("name", sorted(R1_JOBS))
def test_r1_jobs_keep_their_schedule(name: str):
    assert _flag(_scheduler_jobs()[name].args, "--schedule") == [R1_JOBS[name]], f"{name}: schedule changed"


def test_regulatory_pair_shares_deploy_watch():
    jobs = _scheduler_jobs()
    assert jobs["regulatory-watch-daily"].ref == WATCH_REF
    assert jobs["regulatory-watch-retry-noon"].ref == WATCH_REF
    calls = [(call[3], call[4]) for call in _deploy_watch_calls(jobs["regulatory-watch-daily"].script)]
    assert calls == [("regulatory-watch-retry-noon", "0 12 * * *"), ("regulatory-watch-daily", "0 9 * * *")], (
        "both regulatory scheduler jobs must go through deploy_watch with their schedules"
    )


@pytest.mark.parametrize("name", sorted(set(R1_JOBS) | NO_RETRY_JOBS))
def test_scheduler_create_and_update_share_the_args_array(name: str):
    job = _scheduler_jobs()[name]
    expected = {f'gcloud scheduler jobs {verb} http {job.ref} "${{ARGS[@]}}"' for verb in ("create", "update")}
    calls = [line.strip() for line in job.script.splitlines() if SCHEDULER_CALL.match(line)]
    assert sorted(calls) == sorted(expected), (
        f"{name}: create and update must each appear once and pass only the ARGS array, so they cannot diverge"
    )


@pytest.mark.parametrize("name", sorted(NO_RETRY_JOBS))
def test_other_scheduler_jobs_have_no_scheduler_retry(name: str):
    job = _scheduler_jobs()[name]
    retry_flags = [arg for arg in job.args if RETRY_FLAG.search(arg)]
    assert not retry_flags, f"{name}: no Scheduler retry was decided for this job (#566), found {retry_flags}"
    mentions = RETRY_FLAG.findall(job.script)
    assert not mentions, f"{name}: step {job.step!r} mentions Scheduler retry flags: {mentions}"


def test_paper_watch_gets_r1_but_keeps_cloud_run_max_retries_0():
    args = _scheduler_jobs()["paper-watch-daily"].args
    for flag in R1_FLAGS:
        assert args.count(flag) == 1, f"paper-watch-daily: expected {flag} once in ARGS (#567)"
    assert _flag(args, "--schedule") == ["0 16 * * *"], "paper-watch-daily: schedule changed"
    assert _cloud_run_max_retries()["paper-watch"] == [0], "paper-watch: Cloud Run --max-retries must stay 0"


def test_announce_news_never_gets_retry():
    job = _scheduler_jobs()["announce-news-every-30-minutes"]
    assert not RETRY_FLAG.findall(job.script), "announce-news never gets retry: no Scheduler retry flags in its step"
    assert _cloud_run_max_retries()["announce-news"] == [0], "announce-news never gets retry: --max-retries must be 0"


def test_cloud_run_max_retries_are_unchanged():
    found = _cloud_run_max_retries()
    actual = {job: found.get(job) for job in CLOUD_RUN_MAX_RETRIES}
    expected = {job: [retries] for job, retries in CLOUD_RUN_MAX_RETRIES.items()}
    assert actual == expected, "Cloud Run --max-retries is a separate layer from Scheduler retry; #566 does not move it"


def test_deploy_yml_differs_from_96c35d0_only_by_the_r1_lines():
    lines = DEPLOY.read_bytes().splitlines(keepends=True)
    r1 = [line for line in lines if line.strip() == R1_LINE.encode()]
    assert len(r1) == 4, f"expected exactly 4 R1 lines in deploy.yml, found {len(r1)}"
    rest = b"".join(line for line in lines if line.strip() != R1_LINE.encode())
    assert hashlib.sha256(rest).hexdigest() == BASELINE_SHA256, (
        "deploy.yml changed beyond the four R1 lines; if the change is intended, update BASELINE_SHA256 "
        "in the same PR (see the module docstring)"
    )
