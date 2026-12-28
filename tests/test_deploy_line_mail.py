"""The LINE jobs can mail the maintainer (#638, ADR-0065).

line-weekly failed four Mondays in a row because deploy.yml mounted its maintainer credentials only behind a switch
nobody had set, for secrets that did not exist. Both LINE jobs now mail with the comment digest's Resend key, so their
deploy steps must mount that key exactly as the digest's own step does, and run as the same service account.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

DEPLOY = Path(__file__).resolve().parent.parent / ".github/workflows/deploy.yml"
RESEND = "GUTHUB_RESEND_API_KEY=resend-api-key:latest"


def _step(job: str) -> dict:
    workflow = yaml.safe_load(DEPLOY.read_text(encoding="utf-8"))
    steps = [step for part in workflow["jobs"].values() for step in part["steps"]]
    [found] = [step for step in steps if f"gcloud run jobs deploy {job} " in step.get("run", "")]
    return found


@pytest.mark.parametrize("job", ["line-daily", "line-weekly"])
def test_the_line_jobs_get_the_resend_key_with_the_comment_digests_switch(job: str):
    step = _step(job)
    assert step["env"]["DIGEST"] == "${{ vars.COMMENT_DIGEST_ENABLED }}"
    assert f'[ "$DIGEST" = true ] && SECRETS="$SECRETS,{RESEND}"' in step["run"]
    assert '--set-secrets="$SECRETS"' in step["run"]
    assert "paper-watch-line" not in step["run"]


def test_the_comment_digest_reads_the_same_key_as_the_same_service_account():
    digest = _step("comment-digest")
    assert digest["if"] == "vars.COMMENT_DIGEST_ENABLED == 'true'" and RESEND in digest["run"]
    for job in ("comment-digest", "line-daily", "line-weekly"):
        assert '--service-account="$API_RUNTIME"' in _step(job)["run"]
