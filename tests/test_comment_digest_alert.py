"""The comment-digest liveness alert (#482): the policy file, and its setup script against a fake Monitoring API.

No gcloud and no network: every test replaces setup_monitoring.call, the only function that uses either.
"""

import io
import json
import re
import sys
import urllib.error
from email.message import Message
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import setup_comment_digest_alert as alert
import setup_monitoring

PROJECT = "test-project"
CHANNELS = f"projects/{PROJECT}/notificationChannels"
OLD, NEW = f"{CHANNELS}/old", f"{CHANNELS}/new"


class FakeMonitoring:
    def __init__(self) -> None:
        self.channels: list[dict] = []
        self.policies: list[dict] = []
        self.calls: list[str] = []
        self.masks: list[str] = []

    def __call__(self, method: str, url: str, body: dict | None = None) -> dict:
        self.calls.append(method)
        path = url.removeprefix(setup_monitoring.API + "/").split("?")[0]
        if method == "GET":
            store = {"notificationChannels": self.channels, "alertPolicies": self.policies}
            collection = path.rsplit("/", 1)[-1]
            return {collection: store[collection]}
        assert body is not None
        if method == "POST":
            assert path == f"projects/{PROJECT}/alertPolicies"
            policy = {**json.loads(json.dumps(body)), "name": f"{path}/{len(self.policies) + 1}"}
            self.policies.append(policy)
            return policy
        assert method == "PATCH"
        [mask] = parse_qs(urlparse(url).query)["updateMask"]
        assert mask.split(",") == list(body)
        self.masks.append(mask)
        policy = next(p for p in self.policies if p["name"] == path)
        policy.update(json.loads(json.dumps(body)))
        return policy

    @property
    def writes(self) -> list[str]:
        return [method for method in self.calls if method != "GET"]


@pytest.fixture(autouse=True)
def api(monkeypatch: pytest.MonkeyPatch) -> FakeMonitoring:
    fake = FakeMonitoring()
    monkeypatch.setattr(setup_monitoring, "call", fake)
    return fake


def run(*args: str) -> int:
    return alert.main(["--project", PROJECT, *args])


# --- the policy file ---------------------------------------------------------------------------------------------


def test_the_policy_is_a_promql_alert() -> None:
    policy = json.loads(alert.DEFINITION.read_text(encoding="utf-8"))
    assert policy["displayName"] and policy["combiner"] == "OR" and policy["enabled"] is True
    [condition] = policy["conditions"]
    assert condition["displayName"]
    promql = condition["conditionPrometheusQueryLanguage"]
    assert promql["duration"] == "0s"
    seconds = int(promql["evaluationInterval"].removesuffix("s"))
    assert seconds > 0 and seconds % 30 == 0
    assert policy["documentation"]["mimeType"] == "text/markdown"
    content = policy["documentation"]["content"]
    assert "gcloud run jobs executions list --job comment-digest --region asia-northeast1" in content
    assert "不會觸發這個警示" in content


def test_the_query_covers_a_missing_series_and_a_zero() -> None:
    policy = json.loads(alert.DEFINITION.read_text(encoding="utf-8"))
    query = policy["conditions"][0]["conditionPrometheusQueryLanguage"]["query"]
    for part in (
        "run_googleapis_com:job_completed_execution_count",
        'job_name="comment-digest"',
        'result="succeeded"',
        "[26h]",
    ):
        assert part in query
    # absent() must wrap the comparison: absent(x) > 0 would stay silent on a series whose value is 0.
    assert query.startswith("absent(") and query.endswith("> 0)")


def test_the_file_names_no_channel_address_or_project() -> None:
    text = alert.DEFINITION.read_text(encoding="utf-8")
    assert not json.loads(text).get("notificationChannels")
    assert "notificationChannels/" not in text and "projects/" not in text
    assert not re.search(r"[\w.+-]+@[\w-]+\.\w+", text)
    assert "guthub-prod" not in text and "guthub-staging" not in text


# --- dry run and arguments ---------------------------------------------------------------------------------------


def test_dry_run_prints_the_policy_with_its_channels(api: FakeMonitoring, capsys: pytest.CaptureFixture[str]) -> None:
    assert run("--dry-run", "--channel", OLD, "--channel", NEW) == 0
    policy = json.loads(capsys.readouterr().out)
    assert policy["notificationChannels"] == [OLD, NEW]
    assert api.calls == []


def test_dry_run_only_reads_the_existing_email_channels(
    api: FakeMonitoring, capsys: pytest.CaptureFixture[str]
) -> None:
    api.channels = [{"name": OLD, "type": "email"}, {"name": f"{CHANNELS}/hook", "type": "webhook_tokenauth"}]
    assert run("--dry-run", "--use-existing-channels") == 0
    assert json.loads(capsys.readouterr().out)["notificationChannels"] == [OLD]
    assert api.calls == ["GET"]


def test_disabled_email_channels_are_skipped(api: FakeMonitoring, capsys: pytest.CaptureFixture[str]) -> None:
    disabled = f"{CHANNELS}/disabled"
    api.channels = [
        {"name": OLD, "type": "email", "enabled": True},
        {"name": NEW, "type": "email"},
        {"name": disabled, "type": "email", "enabled": False},
        {"name": f"{CHANNELS}/hook", "type": "webhook_tokenauth", "enabled": True},
    ]
    assert run("--dry-run", "--use-existing-channels") == 0
    assert json.loads(capsys.readouterr().out)["notificationChannels"] == [OLD, NEW]

    api.channels = [{"name": disabled, "type": "email", "enabled": False}]
    assert run("--dry-run", "--use-existing-channels") == 1
    assert "no email notification channel" in capsys.readouterr().err


def test_the_region_changes_the_documentation_only(capsys: pytest.CaptureFixture[str]) -> None:
    assert run("--dry-run") == 0
    default = json.loads(capsys.readouterr().out)
    assert run("--dry-run", "--region", "europe-west1") == 0
    other = json.loads(capsys.readouterr().out)
    assert other["conditions"] == default["conditions"]
    assert "--region europe-west1" in other["documentation"]["content"]
    assert "asia-northeast1" not in other["documentation"]["content"]


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        ([], "--project"),
        (["--project", ""], "--project must not be empty"),
        (["--project", PROJECT, "--channel", "projects/other/notificationChannels/1"], "--channel must start with"),
    ],
)
def test_bad_arguments_stop_before_any_call(
    api: FakeMonitoring, capsys: pytest.CaptureFixture[str], argv: list[str], message: str
) -> None:
    with pytest.raises(SystemExit) as stopped:
        alert.main(argv)
    assert stopped.value.code == 2
    assert message in capsys.readouterr().err
    assert api.calls == []


# --- applying ----------------------------------------------------------------------------------------------------


def test_the_policy_is_created_once(api: FakeMonitoring) -> None:
    assert run("--channel", OLD) == 0
    assert api.writes == ["POST"] and api.policies[0]["notificationChannels"] == [OLD]
    assert run("--channel", OLD) == 0
    assert run() == 0  # no channel given: the attached one stays
    assert api.writes == ["POST"] and len(api.policies) == 1


def test_missing_channels_are_added_and_old_ones_kept(api: FakeMonitoring) -> None:
    run("--channel", OLD)
    api.channels = [{"name": NEW, "type": "email"}]
    assert run("--use-existing-channels") == 0
    assert api.policies[0]["notificationChannels"] == [OLD, NEW]
    assert api.masks == ["notificationChannels"]


def test_only_the_fields_that_differ_are_updated(api: FakeMonitoring) -> None:
    run("--channel", OLD)
    wanted = json.loads(json.dumps(api.policies[0]))
    live = api.policies[0]
    live["conditions"][0]["conditionPrometheusQueryLanguage"]["query"] = "vector(1)"
    live["enabled"] = False
    assert run() == 0
    assert api.masks == ["conditions,enabled"] and api.policies == [wanted]
    live["documentation"]["content"] = "old text"
    assert run() == 0
    assert api.masks[1:] == ["documentation"] and api.policies == [wanted]


def test_fields_the_api_adds_or_omits_are_not_a_difference(api: FakeMonitoring) -> None:
    run("--channel", OLD)
    live = api.policies[0]
    live["creationRecord"] = {"mutatedBy": "someone"}
    live["conditions"][0]["name"] = f"{live['name']}/conditions/1"
    del live["conditions"][0]["conditionPrometheusQueryLanguage"]["duration"]  # the default, 0s
    assert run() == 0
    assert api.writes == ["POST"]


def test_no_email_channel_to_reuse_is_an_error(api: FakeMonitoring, capsys: pytest.CaptureFixture[str]) -> None:
    assert run("--use-existing-channels") == 1
    assert "no email notification channel" in capsys.readouterr().err
    assert api.writes == []


def test_applying_without_any_channel_warns(capsys: pytest.CaptureFixture[str]) -> None:
    assert run() == 0
    assert "no notification channel" in capsys.readouterr().err


def test_an_api_refusal_is_reported_with_its_reason(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def refuse(method: str, url: str, body: dict | None = None) -> dict:
        raise urllib.error.HTTPError(url, 400, "Bad Request", Message(), io.BytesIO(b"invalid query"))

    monkeypatch.setattr(setup_monitoring, "call", refuse)
    assert run("--channel", OLD) == 1
    assert "400: invalid query" in capsys.readouterr().err


# --- verifying ---------------------------------------------------------------------------------------------------


def test_verify_accepts_an_applied_policy_and_writes_nothing(api: FakeMonitoring) -> None:
    run("--channel", OLD)
    api.calls.clear()
    assert run("--verify") == 0
    assert api.calls == ["GET"]


def test_verify_fails_without_the_policy(api: FakeMonitoring, capsys: pytest.CaptureFixture[str]) -> None:
    assert run("--verify") == 1
    assert "does not exist" in capsys.readouterr().err
    assert api.writes == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"enabled": False}, "enabled differs"),
        ({"notificationChannels": []}, "no notification channel"),
        ({"conditions": []}, "conditions differs"),
    ],
)
def test_verify_fails_on_a_policy_that_would_not_alert(
    api: FakeMonitoring, capsys: pytest.CaptureFixture[str], change: dict, message: str
) -> None:
    run("--channel", OLD)
    api.policies[0].update(change)
    api.calls.clear()
    assert run("--verify") == 1
    assert message in capsys.readouterr().err
    assert api.calls == ["GET"]
