"""Alert when the comment-digest job has not succeeded in 26 hours (#482, docs/runbook-cutover.md).

    python3 tools/setup_comment_digest_alert.py --project <id> --use-existing-channels [--dry-run]
    python3 tools/setup_comment_digest_alert.py --project <id> --channel projects/<id>/notificationChannels/<n>
    python3 tools/setup_comment_digest_alert.py --project <id> --verify

A day without comments or feedback sends no mail, so a missing mail does not say whether the job ran. The policy in
tools/comment-digest-alert.json watches the job's successful executions instead. Its query is
absent(sum(increase(...[26h])) > 0): "> 0" drops a sum of 0, and absent() returns 1 for an empty vector, so both "no
series at all" and "a count of 0" alert, and one success in the window does not.

The policy is matched by display name, so reruns change nothing. An existing policy is updated only where it differs
from the file; channels are only ever added. --dry-run prints the policy and --verify checks the live one; neither
writes. Uses the Monitoring REST API with the caller's gcloud credentials, like setup_monitoring.py.
"""

import argparse
import json
import sys
import urllib.error
from pathlib import Path

import setup_monitoring

DEFINITION = Path(__file__).with_name("comment-digest-alert.json")
DEFAULT_REGION = "asia-northeast1"


def render(region: str, channels: list[str]) -> dict:
    """The policy to apply. The region appears only in the documentation's commands, not in the query."""
    policy = json.loads(DEFINITION.read_text(encoding="utf-8"))
    policy["documentation"]["content"] = policy["documentation"]["content"].replace(DEFAULT_REGION, region)
    policy["notificationChannels"] = channels
    return policy


def email_channels(project: str) -> list[str]:
    url = f"{setup_monitoring.API}/projects/{project}/notificationChannels?pageSize=500"
    channels = setup_monitoring.call("GET", url).get("notificationChannels", [])
    return [
        channel["name"]
        for channel in channels
        if channel.get("type") == "email" and channel.get("enabled") is not False
    ]


def differences(policy: dict, wanted: dict) -> list[str]:
    """The top-level fields of the live policy that do not match the file. Fields the API adds are ignored."""
    fields = []
    conditions = policy.get("conditions", [])
    promql = conditions[0].get("conditionPrometheusQueryLanguage", {}) if len(conditions) == 1 else {}
    want = wanted["conditions"][0]["conditionPrometheusQueryLanguage"]
    if any({"duration": "0s", **promql}.get(key) != value for key, value in want.items()):
        fields.append("conditions")
    documentation = policy.get("documentation", {})
    if any(documentation.get(key) != value for key, value in wanted["documentation"].items()):
        fields.append("documentation")
    if policy.get("enabled") is not True:
        fields.append("enabled")
    return fields


def apply(project: str, wanted: dict) -> None:
    name = wanted["displayName"]
    policy = setup_monitoring.existing(project, "alertPolicies", "alertPolicies").get(name)
    if policy is None:
        setup_monitoring.call("POST", f"{setup_monitoring.API}/projects/{project}/alertPolicies", wanted)
        print(f"alert policy created: {name}")
        attached = wanted["notificationChannels"]
    else:
        body = {field: wanted[field] for field in differences(policy, wanted)}
        attached = policy.get("notificationChannels", [])
        missing = [channel for channel in wanted["notificationChannels"] if channel not in attached]
        if missing:
            attached = body["notificationChannels"] = attached + missing
        if body:
            url = f"{setup_monitoring.API}/{policy['name']}?updateMask={','.join(body)}"
            setup_monitoring.call("PATCH", url, body)
            print(f"alert policy updated ({', '.join(body)}): {name}")
        else:
            print(f"alert policy unchanged: {name}")
    if not attached:
        print("warning: the policy has no notification channel, so nobody is told when it fires", file=sys.stderr)


def verify(project: str, wanted: dict) -> list[str]:
    """What is wrong with the live policy; empty when it is in place."""
    policy = setup_monitoring.existing(project, "alertPolicies", "alertPolicies").get(wanted["displayName"])
    if policy is None:
        return ["the policy does not exist"]
    problems = [f"{field} differs from {DEFINITION.name}" for field in differences(policy, wanted)]
    if not policy.get("notificationChannels"):
        problems.append("the policy has no notification channel")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", required=True, help="Google Cloud project ID; there is no default")
    parser.add_argument("--region", default=DEFAULT_REGION, help="region in the documentation's commands")
    who = parser.add_mutually_exclusive_group()
    who.add_argument("--channel", action="append", default=[], help="notification channel resource name; repeatable")
    who.add_argument("--use-existing-channels", action="store_true", help="attach every email channel of the project")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="print the policy as JSON, write nothing")
    mode.add_argument("--verify", action="store_true", help="check the live policy, write nothing")
    args = parser.parse_args(argv)
    if not args.project.strip():
        parser.error("--project must not be empty")
    # Also catches a staging channel passed with the prod project, or the other way round.
    prefix = f"projects/{args.project}/notificationChannels/"
    for channel in args.channel:
        if not channel.startswith(prefix):
            parser.error(f"--channel must start with {prefix}")

    try:
        if args.verify:
            problems = verify(args.project, render(args.region, []))
            for problem in problems:
                print(f"verify failed: {problem}", file=sys.stderr)
            if not problems:
                print("verify ok: the policy matches the file, is enabled and has a notification channel")
            return 1 if problems else 0
        channels = list(dict.fromkeys(args.channel))
        if args.use_existing_channels:
            channels = email_channels(args.project)
            if not channels:
                print(f"no email notification channel in {args.project}", file=sys.stderr)
                return 1
        wanted = render(args.region, channels)
        if args.dry_run:
            print(json.dumps(wanted, ensure_ascii=False, indent=2))
        else:
            apply(args.project, wanted)
    except urllib.error.HTTPError as error:
        # The body says why, e.g. a query the API does not accept.
        print(f"Monitoring API answered {error.code}: {error.read().decode(errors='replace')}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
