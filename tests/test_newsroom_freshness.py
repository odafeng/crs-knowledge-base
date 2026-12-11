"""#462: the one age rule for direct sources and the inbox (newsroom/freshness.py). No database."""

from datetime import UTC, date, datetime, timedelta

import pytest
from newsroom.freshness import (
    CANDIDATE_MAX_AGE_DAYS,
    CANDIDATE_MAX_FUTURE_DAYS,
    read_date,
    require_aware,
    skip_reason,
)
from newsroom.intake import _item_event, ingest_batch, parse_intake_body
from newsroom.sources import CandidateEvent, make_dedup_key

NOW = datetime(2026, 12, 9, 3, 0, tzinfo=UTC)
TODAY = NOW.date()


def _ev(published: str | None, *, source_id: str = "", effective: str | None = None) -> CandidateEvent:
    url = "https://example.org/a"
    return CandidateEvent(
        source_id=source_id,
        title="t",
        canonical_url=url,
        event_type="regulatory",
        milestone_stage="announcement",
        dedup_key=make_dedup_key(canonical_url=url, event_type="regulatory"),
        published_at=published,
        event_date=published,
        effective_date=effective,
    )


def _day(offset: int) -> str:
    return (TODAY + timedelta(days=offset)).isoformat()


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2026-12-09", date(2026, 12, 9)),
        ("2026-12-09abc", None),
        ("2026-12-09T10:00:00Z", None),
        ("2026-12-9", None),
        ("2026-02-30", None),
        ("", None),
        (None, None),
    ],
)
def test_only_an_exact_yyyy_mm_dd_is_read_as_a_date(value: str | None, expected: date | None) -> None:
    assert read_date(value) == expected


def test_a_naive_run_time_is_refused() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        require_aware(datetime(2026, 12, 9, 3, 0))
    with pytest.raises(ValueError, match="timezone-aware"):
        skip_reason(_ev(_day(0)), datetime(2026, 12, 9, 3, 0))


@pytest.mark.parametrize(
    ("published", "reason"),
    [
        (_day(0), None),
        (_day(-CANDIDATE_MAX_AGE_DAYS), None),
        (_day(-CANDIDATE_MAX_AGE_DAYS - 1), "stale"),
        (_day(CANDIDATE_MAX_FUTURE_DAYS), None),
        (_day(CANDIDATE_MAX_FUTURE_DAYS + 1), "future"),
        ("2099-01-01", "future"),
        ("9999-12-31", "future"),
        (None, "undated"),
        ("2026-12-09abc", "undated"),
    ],
)
def test_an_inbox_item_gets_the_same_reasons_as_a_direct_one(published: str | None, reason: str | None) -> None:
    assert skip_reason(_ev(published), NOW) == reason
    assert skip_reason(_ev(published, source_id="onclive"), NOW) == reason


@pytest.mark.parametrize("source_id", ["", "ASCRS-ESCP", " ascrs-escp", "eras-esge "])
def test_only_the_exact_allowed_source_ids_may_be_undated(source_id: str) -> None:
    assert skip_reason(_ev(None, source_id=source_id), NOW) == "undated"
    assert skip_reason(_ev(None, source_id="ascrs-escp"), NOW) is None


def test_an_inbox_item_with_no_date_is_never_excused() -> None:
    body = (
        '```json\n{"schema_version": "1.1", "taxonomy_version": "1.0", "producer": "chatgpt-news-radar",'
        ' "batch_id": "b-462", "test_mode": false, "publish_allowed": true, "items": [{"title": "No date",'
        ' "canonical_url": "https://example.org/no-date", "event_type": "regulatory",'
        ' "evidence_status": "press_release", "geography": "us", "primary_domain_hint": null,'
        ' "secondary_domain_hints": []}]}\n```\n'
    )
    (item,) = parse_intake_body(body).items
    ev = _item_event(item)
    assert ev.source_id == ""
    assert skip_reason(ev, NOW) == "undated"


def test_ingest_batch_refuses_a_naive_run_time_before_touching_the_database() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        ingest_batch(None, None, now=datetime(2026, 12, 9, 3, 0))  # type: ignore[arg-type]
