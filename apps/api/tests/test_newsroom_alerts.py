"""The Newsroom staleness alerts (ADR-0048) without a database: which alert holds when, and what a mail may carry.

The database-backed side (the views, the once-a-day record, the admin list and a refused send) is in
test_newsroom_admin_db.py.
"""

import logging
import re
from datetime import UTC, datetime, timedelta

import pytest

from guthub_api.newsroom_admin import Alert, Run, evaluate, render_alert, send_newsroom_alerts

NOW = datetime(2026, 12, 8, 23, 30, tzinfo=UTC)  # 07:30 on 12-09 in Taipei, when the comment-digest job runs


def run(hours_ago: float, **numbers: int | str) -> Run:
    """A healthy run unless told otherwise: one source listed items, nothing stuck in the inbox."""
    base: dict[str, int | str] = {"sources_fetched": 5, "sources_with_items": 2}
    return Run(started_at=NOW - timedelta(hours=hours_ago), **{**base, **numbers})  # pyright: ignore[reportArgumentType]


def healthy_day() -> list[Run]:
    # The 07:30, 12:30 and 18:30 runs of the day before, plus one older run for budget pairing.
    return [
        run(30),
        run(24 - 0.01, issues_with_items=1, items=3, candidates_inserted=3),
        run(19),
        run(13, issues_with_items=1, items=2, items_known=2),  # all already known: no alert
    ]


def ids(alerts: list[Alert]) -> list[str]:
    return [a.id for a in alerts]


def test_a_normal_day_raises_no_alert() -> None:
    assert evaluate(healthy_day(), events_published=2, held=0, rejected=0, now=NOW) == []


def test_inbox_items_with_no_candidate_raise_inbox_unprocessed() -> None:
    runs = [*healthy_day(), run(1, issues_with_items=2, items=4, items_known=1, candidates_inserted=0)]
    (alert,) = evaluate(runs, events_published=2, held=0, rejected=0, now=NOW)
    assert alert == Alert(
        "inbox_unprocessed",
        {
            "runs": 1,
            "issues_with_items": 2,
            "issues_invalid": 0,
            "items": 4,
            "items_known": 1,
            "candidates_inserted": 0,
        },
    )


def test_an_issue_intake_cannot_parse_also_raises_inbox_unprocessed() -> None:
    runs = [*healthy_day(), run(1, issues_invalid=1)]
    assert ids(evaluate(runs, events_published=2, held=0, rejected=0, now=NOW)) == ["inbox_unprocessed"]


def test_inbox_alert_ignores_runs_outside_the_window_and_runs_that_inserted_something() -> None:
    runs = [run(30, issues_with_items=1, items=1), run(2, issues_invalid=1, candidates_inserted=1), *healthy_day()[1:]]
    assert evaluate(runs, events_published=2, held=0, rejected=0, now=NOW) == []


def test_no_source_listing_an_item_in_24_hours_raises_no_source_items() -> None:
    runs = [run(30), run(20, sources_with_items=0, sources_fetched=3), run(4, sources_with_items=0, sources_fetched=0)]
    (alert,) = evaluate(runs, events_published=1, held=0, rejected=0, now=NOW)
    assert alert == Alert("no_source_items", {"runs": 2, "sources_fetched": 3})


def test_no_run_at_all_in_24_hours_raises_the_source_and_event_alerts() -> None:
    # The pipeline itself stopped: the alerts are evaluated by the API, so they still fire.
    alerts = evaluate([run(40)], events_published=0, held=0, rejected=0, now=NOW)
    assert ids(alerts) == ["no_source_items", "no_events_published"]
    assert alerts[1].numbers == {"runs": 0, "events_published": 0, "published_by_runs": 0}


def test_no_event_first_published_in_24_hours_raises_no_events_published() -> None:
    (alert,) = evaluate(healthy_day(), events_published=0, held=0, rejected=0, now=NOW)
    assert alert.id == "no_events_published"


def test_two_consecutive_budget_stops_raise_budget_stopped_twice() -> None:
    runs = [*healthy_day(), run(6, draft_status="budget_stopped"), run(1, draft_status="budget_stopped")]
    (alert,) = evaluate(runs, events_published=1, held=0, rejected=0, now=NOW)
    assert alert == Alert("budget_stopped_twice", {"consecutive_runs": 2, "runs": 5})


def test_a_budget_stop_pairs_with_the_run_just_before_the_window() -> None:
    runs = [run(26, draft_status="budget_stopped"), run(20, draft_status="budget_stopped"), run(2)]
    assert ids(evaluate(runs, events_published=1, held=0, rejected=0, now=NOW)) == ["budget_stopped_twice"]


def test_budget_stops_that_are_not_consecutive_or_both_old_raise_nothing() -> None:
    apart = [run(20, draft_status="budget_stopped"), run(10), run(2, draft_status="budget_stopped")]
    assert evaluate(apart, events_published=1, held=0, rejected=0, now=NOW) == []
    old = [run(40, draft_status="budget_stopped"), run(30, draft_status="budget_stopped"), run(2)]
    assert evaluate(old, events_published=1, held=0, rejected=0, now=NOW) == []


def test_held_or_rejected_candidates_raise_gate_failures() -> None:
    (alert,) = evaluate(healthy_day(), events_published=1, held=2, rejected=1, now=NOW)
    assert alert == Alert("gate_failures", {"held": 2, "rejected": 1})


def test_a_mail_carries_the_alert_id_and_numbers_only() -> None:
    alert = Alert("inbox_unprocessed", {"runs": 1, "issues_with_items": 2, "candidates_inserted": 0})
    mail = render_alert(alert, ["admin@example.test"], "https://guthub.tw/")
    assert mail["to"] == ["admin@example.test"]
    assert mail["subject"] == "GutHub｜Newsroom 警示 inbox_unprocessed"
    assert mail["text"] == "alert: inbox_unprocessed\nruns: 1\nissues_with_items: 2\ncandidates_inserted: 0"
    assert "http" not in mail["text"] and "http" not in mail["html"]
    for line in mail["text"].splitlines()[1:]:
        assert re.fullmatch(r"[a-z_]+: \d+", line)


def test_the_gate_failure_mail_also_names_the_admin_page() -> None:
    mail = render_alert(Alert("gate_failures", {"held": 1, "rejected": 0}), ["a@example.test"], "https://guthub.tw/")
    assert mail["text"].splitlines()[-1] == "https://guthub.tw/admin/newsroom/"
    assert "&lt;" not in mail["html"] and mail["html"].startswith("<pre>")


def test_an_unreachable_database_is_reported_by_type_and_never_raises(caplog: pytest.LogCaptureFixture) -> None:
    secret = "postgresql://user:s3cret-password@127.0.0.1:1/none?connect_timeout=1"
    with caplog.at_level(logging.WARNING):
        result = send_newsroom_alerts(secret, "https://guthub.tw", "re_key_never_logged", now=NOW)
    assert result["status"] == "failed" and result["error"]
    logged = caplog.text + "".join(repr(vars(r)) for r in caplog.records)
    assert "s3cret-password" not in logged and "re_key_never_logged" not in logged
