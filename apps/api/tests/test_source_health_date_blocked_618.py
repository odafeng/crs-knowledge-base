"""The #618 date_blocked check without a database: a direct source or the inbox whose whole batch the candidate date
rules blocked in its last two listings in a row. Every time is fixed.

The database-backed side (the view's future_items and the once-a-day mail) is in
test_source_health_date_blocked_618_db.py.
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from guthub_api.daily import TAIPEI
from guthub_api.source_health import (
    InboxRun,
    Source,
    SourceRun,
    evaluate,
    inbox_date_blocked,
    line,
    source_date_blocked,
)

NOW = datetime(2026, 12, 8, 23, 30, tzinfo=UTC)  # 07:30 on 12-09 in Taipei
SRC = "cancernetwork"


def at(day: str, hm: str = "07:30") -> datetime:
    return datetime.fromisoformat(f"{day}T{hm}").replace(tzinfo=TAIPEI)


T1, T2, T3 = at("2026-12-08", "07:30"), at("2026-12-08", "12:30"), at("2026-12-08", "18:30")


def blocked(
    when: datetime,
    *,
    sid: str = SRC,
    stale_items: int = 0,
    undated_items: int = 0,
    future_items: int = 0,
    new_items: int = 0,
    baseline_items: int = 0,
    known_items: int = 0,
) -> SourceRun:
    """A listing whose items the date rules all skipped (three stale unless other skip counts are given)."""
    if stale_items == undated_items == future_items == 0:
        stale_items = 3
    return SourceRun(
        when.isoformat(),
        sid,
        when,
        True,
        new_items=new_items,
        parsed=3,
        raw=3,
        stale_items=stale_items,
        undated_items=undated_items,
        future_items=future_items,
        baseline_items=baseline_items,
        known_items=known_items,
    )


def normal(when: datetime, *, sid: str = SRC) -> SourceRun:
    """Fetched, items got past the date rules, all already known."""
    return SourceRun(when.isoformat(), sid, when, True, known_items=3, parsed=3, raw=3)


def failed(when: datetime, sid: str = SRC) -> SourceRun:
    return SourceRun(when.isoformat(), sid, when, False)


def sources(*ids: str) -> list[Source]:
    return [Source(sid, "news", T1 - timedelta(days=1)) for sid in ids]


def date_blocked(findings: list) -> list:  # pyright: ignore[reportMissingTypeArgument, reportUnknownParameterType]
    return [f for f in findings if f.kind == "date_blocked"]


# --- one listing ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "counts",
    [
        {"stale_items": 3},
        {"undated_items": 2},
        {"future_items": 1},
        {"stale_items": 1, "undated_items": 1, "future_items": 1},
    ],
)
def test_a_listing_whose_items_the_date_rules_all_skipped_is_blocked(counts: dict[str, int]) -> None:
    assert source_date_blocked(replace(blocked(T1), **counts))


def test_future_alone_counts_as_blocked() -> None:
    assert source_date_blocked(blocked(T1, stale_items=0, future_items=4))


def test_a_failed_fetch_is_not_blocked_even_with_skip_counts() -> None:
    run = SourceRun(T1.isoformat(), SRC, T1, False, stale_items=3)
    assert not source_date_blocked(run)


def test_an_empty_response_or_an_all_filtered_response_is_not_blocked() -> None:
    assert not source_date_blocked(SourceRun(T1.isoformat(), SRC, T1, True, raw=0))
    assert not source_date_blocked(SourceRun(T1.isoformat(), SRC, T1, True, raw=5, parsed=0))


@pytest.mark.parametrize("field", ["new_items", "baseline_items", "known_items"])
def test_any_item_that_got_past_the_date_rules_means_not_blocked(field: str) -> None:
    assert not source_date_blocked(replace(blocked(T1), **{field: 1}))


def test_a_row_from_before_the_skip_counts_is_not_blocked() -> None:
    assert not source_date_blocked(SourceRun(T1.isoformat(), SRC, T1, True, parsed=3, raw=3))


def test_the_inbox_is_blocked_when_no_item_got_past_and_a_date_rule_skipped_some() -> None:
    assert inbox_date_blocked(InboxRun("a", T1, items=0, items_stale=2))
    assert inbox_date_blocked(InboxRun("a", T1, items=0, items_undated=1))
    assert inbox_date_blocked(InboxRun("a", T1, items=0, items_future=1))
    assert not inbox_date_blocked(InboxRun("a", T1, items=0))
    assert not inbox_date_blocked(InboxRun("a", T1, items=2, items_stale=2))


# --- consecutive listings ---------------------------------------------------------------------------------------------


def test_two_blocked_listings_in_a_row_flag_the_source() -> None:
    runs = [normal(T1), blocked(T2), blocked(T3, undated_items=1, stale_items=2)]
    [finding] = date_blocked(evaluate(sources(SRC), runs, NOW))
    assert (finding.source_id, finding.blocked, finding.since, finding.new) == (SRC, 2, T2, True)
    assert finding.skipped == (2, 1, 0)
    assert line(finding) == (
        "【新】cancernetwork: 連續 2 次整批被日期規則擋下，自 2026-12-08 12:30 起（最近一次 stale 2、undated 1、future 0）"
    )


def test_one_blocked_listing_does_not_flag() -> None:
    assert date_blocked(evaluate(sources(SRC), [blocked(T2), normal(T1), normal(T3)], NOW)) == []
    assert date_blocked(evaluate(sources(SRC), [normal(T1), normal(T2), blocked(T3)], NOW)) == []


def test_a_normal_listing_in_between_resets_the_streak() -> None:
    assert date_blocked(evaluate(sources(SRC), [blocked(T1), normal(T2), blocked(T3)], NOW)) == []


def test_a_later_normal_listing_clears_the_finding() -> None:
    assert date_blocked(evaluate(sources(SRC), [blocked(T1), blocked(T2), normal(T3)], NOW)) == []


def test_a_failed_fetch_breaks_the_streak() -> None:
    assert date_blocked(evaluate(sources(SRC), [blocked(T1), failed(T2), blocked(T3)], NOW)) == []


def test_a_run_that_does_not_list_the_source_neither_extends_nor_breaks_the_streak() -> None:
    other = "onclive"
    runs = [blocked(T1), normal(T2, sid=other), blocked(T3)]
    flagged = date_blocked(evaluate(sources(SRC, other), runs, NOW))
    assert [f.source_id for f in flagged] == [SRC]


def test_a_longer_streak_reports_its_length_and_first_run() -> None:
    [finding] = date_blocked(evaluate(sources(SRC), [blocked(T1), blocked(T2), blocked(T3)], NOW))
    assert (finding.blocked, finding.since) == (3, T1)


def test_a_source_the_latest_run_did_not_poll_is_not_checked() -> None:
    other = "onclive"
    runs = [blocked(T1), blocked(T2), normal(T3, sid=other)]
    assert date_blocked(evaluate(sources(SRC, other), runs, NOW)) == []


def test_a_finding_that_held_a_day_earlier_is_marked_continued() -> None:
    runs = [blocked(T1 - timedelta(days=2)), blocked(T2 - timedelta(days=2)), blocked(T3)]
    [finding] = date_blocked(evaluate(sources(SRC), runs, NOW))
    assert finding.new is False and finding.blocked == 3
    assert line(finding).startswith("【續】")


def test_the_existing_checks_are_unchanged_by_the_new_counts() -> None:
    runs = [normal(T1), blocked(T2), blocked(T3)]
    plain = [SourceRun(r.run_id, r.source_id, r.started_at, r.fetched, r.new_items, r.parsed, r.raw) for r in runs]
    with_counts = [f for f in evaluate(sources(SRC), runs, NOW) if f.kind != "date_blocked"]
    assert with_counts == evaluate(sources(SRC), plain, NOW)


# --- the inbox --------------------------------------------------------------------------------------------------------


def inbox(when: datetime, **counts: int) -> InboxRun:
    return InboxRun(when.isoformat(), when, **counts)


def test_the_inbox_is_flagged_after_two_blocked_runs_in_a_row() -> None:
    runs = [inbox(T1, items=3), inbox(T2, items_future=2), inbox(T3, items_stale=1, items_undated=1)]
    [finding] = date_blocked(evaluate([], [], NOW, runs))
    assert (finding.source_id, finding.blocked, finding.since) == ("inbox", 2, T2)
    assert finding.skipped == (1, 1, 0)


def test_the_inbox_is_not_flagged_after_one_blocked_run_or_when_a_run_in_between_was_normal() -> None:
    assert date_blocked(evaluate([], [], NOW, [inbox(T2, items_stale=2), inbox(T3, items=1)])) == []
    runs = [inbox(T1, items_stale=2), inbox(T2), inbox(T3, items_stale=2)]
    assert date_blocked(evaluate([], [], NOW, runs)) == []


def test_without_inbox_runs_the_inbox_is_not_checked() -> None:
    assert evaluate([], [], NOW) == []
