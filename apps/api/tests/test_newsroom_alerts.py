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


def run(hours_ago: float, **numbers: int | str | bool) -> Run:
    """A healthy run unless told otherwise: one source listed items, nothing stuck in the inbox."""
    base: dict[str, int | str | bool] = {"sources_fetched": 5, "sources_with_items": 2}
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


def test_no_events_published_stays_quiet_while_auto_publish_is_off() -> None:
    # Off, every passing event is kept as a draft, so a day without a published event is expected.
    off = [*healthy_day()[:-1], run(13, auto_publish=False)]
    assert evaluate(off, events_published=0, held=0, rejected=0, now=NOW) == []
    # The latest run decides: switched back on, the alert returns.
    back_on = [run(19, auto_publish=False), run(13)]
    assert ids(evaluate(back_on, events_published=0, held=0, rejected=0, now=NOW)) == ["no_events_published"]


def test_a_pipeline_stopped_over_48_hours_ago_keeps_its_last_auto_publish_flag() -> None:
    # No summary row in 48 hours: the newest row of any age decides. Off, only the stop itself is reported.
    stale_off = evaluate([], events_published=0, held=0, rejected=0, now=NOW, last_auto_publish=False)
    assert ids(stale_off) == ["no_source_items"]
    stale_on = evaluate([], events_published=0, held=0, rejected=0, now=NOW, last_auto_publish=True)
    assert ids(stale_on) == ["no_source_items", "no_events_published"]
    assert stale_on[1].numbers == {"runs": 0, "events_published": 0, "published_by_runs": 0}
    # A flag that was never recorded counts as on, as the view does.
    assert ids(evaluate([], events_published=0, held=0, rejected=0, now=NOW)) == [
        "no_source_items",
        "no_events_published",
    ]


def test_a_run_inside_48_hours_still_decides_over_the_last_known_flag() -> None:
    recent_off = [run(40, auto_publish=False)]
    assert ids(evaluate(recent_off, events_published=0, held=0, rejected=0, now=NOW)) == ["no_source_items"]
    recent_on = [run(40)]
    assert ids(evaluate(recent_on, events_published=0, held=0, rejected=0, now=NOW)) == [
        "no_source_items",
        "no_events_published",
    ]


# The Taipei day before NOW (12-08) has its runs at 07:30, 12:30 and 18:30, 24, 19 and 13 hours before NOW; 37 hours
# before NOW is the 18:30 run of 12-07.
def day(first: dict[str, int | str], second: dict[str, int | str], third: dict[str, int | str]) -> list[Run]:
    return [run(37), run(24 - 0.01, **first), run(19, **second), run(13, **third)]


def budget(cap: str, drafts_today: int) -> dict[str, int | str]:
    return {"draft_status": "budget_stopped", "budget_cap": cap, "drafts_today": drafts_today}


def test_stops_after_the_daily_draft_cap_was_used_up_raise_nothing() -> None:
    # 07:30 wrote the day's three drafts and stopped on the fourth; 12:30 and 18:30 stop at once. That is the cap.
    runs = day(budget("daily_drafts", 3), budget("daily_drafts", 3), budget("daily_drafts", 3))
    assert evaluate(runs, events_published=1, held=0, rejected=0, now=NOW) == []


def test_two_consecutive_stops_on_the_monthly_budget_raise_budget_stopped_twice() -> None:
    runs = day({}, budget("monthly", 2), budget("monthly", 2))
    (alert,) = evaluate(runs, events_published=1, held=0, rejected=0, now=NOW)
    assert alert == Alert(
        "budget_stopped_twice", {"monthly_consecutive_runs": 2, "first_runs_short": 0, "drafts_today": 0, "runs": 3}
    )


def test_a_single_monthly_stop_later_in_the_day_waits_for_the_next_run() -> None:
    assert evaluate(day({}, {}, budget("monthly", 2)), events_published=1, held=0, rejected=0, now=NOW) == []
    # A daily-cap stop in between breaks the streak.
    runs = day({}, budget("monthly", 2), budget("daily_drafts", 3))
    assert evaluate(runs, events_published=1, held=0, rejected=0, now=NOW) == []


def test_a_first_run_of_the_day_stopped_before_the_days_drafts_raises_budget_stopped_twice() -> None:
    runs = day(budget("daily_candidates", 1), {}, {})
    (alert,) = evaluate(runs, events_published=1, held=0, rejected=0, now=NOW)
    assert alert == Alert(
        "budget_stopped_twice", {"monthly_consecutive_runs": 0, "first_runs_short": 1, "drafts_today": 1, "runs": 3}
    )
    # A month that ran out overnight stops the first run with no draft at all.
    first = day(budget("monthly", 0), {}, {})
    assert ids(evaluate(first, events_published=1, held=0, rejected=0, now=NOW)) == ["budget_stopped_twice"]


def test_a_later_run_stopped_on_the_daily_candidate_cap_raises_nothing() -> None:
    # Only the day's first run counts when it stops short; later runs inherit the day's candidate count by design.
    runs = day({}, budget("daily_candidates", 1), budget("daily_candidates", 1))
    assert evaluate(runs, events_published=1, held=0, rejected=0, now=NOW) == []


def test_a_monthly_stop_pairs_with_the_run_just_before_the_window() -> None:
    # 26 hours before NOW is 05:30 on 12-08, outside the window; 20 hours before is 11:30, inside it.
    runs = [run(37), run(26, **budget("monthly", 0)), run(20, **budget("monthly", 0)), run(2)]
    (alert,) = evaluate(runs, events_published=1, held=0, rejected=0, now=NOW)
    assert alert.numbers["monthly_consecutive_runs"] == 2 and alert.numbers["first_runs_short"] == 0


def test_budget_stops_that_are_not_consecutive_or_both_old_raise_nothing() -> None:
    apart = [run(37), run(24 - 0.01), run(20, **budget("monthly", 0)), run(10), run(9, **budget("monthly", 0))]
    assert evaluate(apart, events_published=1, held=0, rejected=0, now=NOW) == []
    old = [run(40, **budget("monthly", 0)), run(30, **budget("monthly", 0)), run(2)]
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


ROUTES = {"editorial_reject": 1, "classification_hold": 2, "gate_hold": 3, "gate_reject": 4}


def test_gate_failures_count_each_gate_route_after_held_and_rejected() -> None:
    (alert,) = evaluate(healthy_day(), events_published=1, held=5, rejected=5, now=NOW, routes=dict(ROUTES))
    assert alert == Alert("gate_failures", {"held": 5, "rejected": 5, **ROUTES})
    assert list(alert.numbers) == ["held", "rejected", "editorial_reject", "classification_hold", "gate_hold",
                                   "gate_reject"]  # fmt: skip
    route_counts = [alert.numbers[r] for r in ROUTES]
    assert sum(route_counts) == alert.numbers["held"] + alert.numbers["rejected"]


def test_a_route_the_query_did_not_return_is_listed_as_0_and_no_other_key_is_added() -> None:
    routes = {"gate_hold": 1, "title": 7}
    (alert,) = evaluate(healthy_day(), events_published=1, held=1, rejected=0, now=NOW, routes=routes)
    assert alert.numbers == {"held": 1, "rejected": 0, "editorial_reject": 0, "classification_hold": 0,
                             "gate_hold": 1, "gate_reject": 0}  # fmt: skip


def test_route_counts_alone_raise_no_gate_failures() -> None:
    assert evaluate(healthy_day(), events_published=1, held=0, rejected=0, now=NOW, routes=dict(ROUTES)) == []


def test_the_gate_failure_mail_lists_the_route_counts_and_no_title_url_or_reason() -> None:
    (alert,) = evaluate(healthy_day(), events_published=1, held=5, rejected=5, now=NOW, routes=dict(ROUTES))
    mail = render_alert(alert, ["a@example.test"], "https://guthub.tw/")
    lines = mail["text"].splitlines()
    assert lines[:7] == [
        "alert: gate_failures",
        "held: 5",
        "rejected: 5",
        "editorial_reject: 1",
        "classification_hold: 2",
        "gate_hold: 3",
        "gate_reject: 4",
    ]
    assert lines[7:] == ["", "https://guthub.tw/admin/newsroom/"]
    for line in lines[1:7]:
        assert re.fullmatch(r"[a-z_]+: \d+", line)
    assert mail["text"].count("http") == 1  # the admin page only
    assert f"<pre>{mail['text']}</pre>" == mail["html"]


def test_an_unreachable_database_is_reported_by_type_and_never_raises(caplog: pytest.LogCaptureFixture) -> None:
    secret = "postgresql://user:s3cret-password@127.0.0.1:1/none?connect_timeout=1"
    with caplog.at_level(logging.WARNING):
        result = send_newsroom_alerts(secret, "https://guthub.tw", "re_key_never_logged", now=NOW)
    assert result["status"] == "failed" and result["error"]
    logged = caplog.text + "".join(repr(vars(r)) for r in caplog.records)
    assert "s3cret-password" not in logged and "re_key_never_logged" not in logged
