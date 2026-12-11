"""#462: the one age rule for direct sources and the inbox (newsroom/freshness.py). No database."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import newsroom.intake as intake
import pytest
from newsroom.freshness import (
    CANDIDATE_MAX_AGE_DAYS,
    CANDIDATE_MAX_FUTURE_DAYS,
    EFFECTIVE_DATE_MAX_AHEAD_DAYS,
    read_date,
    require_aware,
    skip_reason,
)
from newsroom.intake import IntakeValidationError, _item_event, ingest_batch, parse_intake_body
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
        skip_reason(_ev(_day(0)), datetime(2026, 12, 9, 3, 0), allow_effective_date_exception=True)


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
    assert skip_reason(_ev(published), NOW, allow_effective_date_exception=False) == reason
    assert skip_reason(_ev(published, source_id="onclive"), NOW, allow_effective_date_exception=True) == reason


@pytest.mark.parametrize("source_id", ["", "ASCRS-ESCP", " ascrs-escp", "eras-esge "])
def test_only_the_exact_allowed_source_ids_may_be_undated(source_id: str) -> None:
    assert skip_reason(_ev(None, source_id=source_id), NOW, allow_effective_date_exception=True) == "undated"
    assert skip_reason(_ev(None, source_id="ascrs-escp"), NOW, allow_effective_date_exception=True) is None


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
    assert skip_reason(ev, NOW, allow_effective_date_exception=False) == "undated"


def test_ingest_batch_refuses_a_naive_run_time_before_touching_the_database() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        ingest_batch(None, None, now=datetime(2026, 12, 9, 3, 0))  # type: ignore[arg-type]


def _inbox_body(items: list[dict[str, Any]], batch_id: str = "b-0054") -> str:
    payload = {
        "schema_version": "1.1",
        "taxonomy_version": "1.0",
        "producer": "chatgpt-news-radar",
        "batch_id": batch_id,
        "test_mode": False,
        "publish_allowed": True,
        "items": items,
    }
    return f"```json\n{json.dumps(payload)}\n```\n"


def _inbox_item(n: int, **dates: str) -> dict[str, Any]:
    return {
        "title": f"Item {n}",
        "canonical_url": f"https://example.org/item-{n}",
        "event_type": "regulatory",
        "evidence_status": "press_release",
        "geography": "us",
        "primary_domain_hint": None,
        "secondary_domain_hints": [],
        **dates,
    }


class _InboxConn:
    """Just enough of a psycopg connection for ingest_batch: the batch is new, nothing is known yet. Records the
    candidate inserts."""

    rowcount = 1

    def __init__(self) -> None:
        self.candidates: list[tuple[Any, ...]] = []

    @contextmanager
    def transaction(self) -> Iterator[None]:
        yield

    @contextmanager
    def cursor(self) -> Iterator["_InboxConn"]:
        yield self

    def execute(self, sql: str, params: tuple[Any, ...] | None = None) -> Any:
        if sql.startswith("select id, payload_hash, status from app.news_ingest_batches"):
            return SimpleNamespace(fetchone=lambda: None)
        if sql.startswith("insert into app.news_ingest_batches"):
            return SimpleNamespace(fetchone=lambda: ("batch-uuid",))
        if sql.startswith("insert into app.news_candidates"):
            assert params is not None
            self.candidates.append(params)
            return self
        raise AssertionError(f"unexpected query: {sql[:60]}")


# ADR-0054, A: the inbox is judged by published_at alone; a near or future effective_date excuses nothing.


@pytest.mark.parametrize(
    ("published", "reason"),
    [
        (_day(-52), "stale"),
        (None, "undated"),
        ("2026-12-09abc", "undated"),
        (_day(CANDIDATE_MAX_FUTURE_DAYS + 1), "future"),
    ],
    ids=["stale", "undated", "unreadable", "future"],
)
@pytest.mark.parametrize("effective", [_day(0), _day(30)], ids=["effective-today", "effective-ahead"])
def test_an_inbox_item_is_not_excused_by_its_effective_date(published: str | None, reason: str, effective: str) -> None:
    assert skip_reason(_ev(published, effective=effective), NOW, allow_effective_date_exception=False) == reason


def test_ingest_batch_skips_stale_and_undated_items_with_a_near_effective_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(intake, "load_existing_stories", lambda conn, today: [])
    batch = parse_intake_body(
        _inbox_body(
            [
                _inbox_item(1, published_at=_day(0)),
                _inbox_item(2, published_at=_day(-52), effective_date=_day(0)),
                _inbox_item(3, effective_date=_day(0)),
            ]
        )
    )
    conn = _InboxConn()
    out = ingest_batch(conn, batch, now=NOW)
    assert out["outcome"] == "ingested"
    assert [row[3] for row in conn.candidates] == ["https://example.org/item-1"]
    assert (out["candidates_inserted"], out["stale"], out["undated"], out["future"]) == (1, 1, 1, 0)


# ADR-0054, the #478 fix: a direct source's effective-date exception needs a readable published_at and an effective
# date no more than EFFECTIVE_DATE_MAX_AHEAD_DAYS ahead. Otherwise the ordinary rule decides.


@pytest.mark.parametrize(
    ("published", "effective", "reason"),
    [
        (_day(-52), _day(0), None),  # #475 still holds: an old notice taking effect today is kept
        (_day(-52), _day(-CANDIDATE_MAX_AGE_DAYS), None),
        (_day(-52), _day(-CANDIDATE_MAX_AGE_DAYS - 1), "stale"),
        (_day(-52), _day(EFFECTIVE_DATE_MAX_AHEAD_DAYS), None),
        (_day(-52), _day(EFFECTIVE_DATE_MAX_AHEAD_DAYS + 1), "stale"),
        (_day(-52), "2099-01-01", "stale"),
        (_day(-52), "9999-12-31", "stale"),
        (None, _day(0), "undated"),
        ("", _day(0), "undated"),
        ("2026-12-09abc", _day(0), "undated"),
        ("2026-02-30", _day(0), "undated"),
    ],
    ids=[
        "old-effective-today",
        "old-effective-14-days-ago",
        "old-effective-15-days-ago",
        "old-effective-plus-365",
        "old-effective-plus-366",
        "old-effective-2099",
        "old-effective-9999",
        "no-published",
        "empty-published",
        "unreadable-published",
        "impossible-published",
    ],
)
def test_the_effective_date_exception_needs_a_readable_published_date_and_a_near_effective_date(
    published: str | None, effective: str, reason: str | None
) -> None:
    ev = _ev(published, source_id="onclive", effective=effective)
    assert skip_reason(ev, NOW, allow_effective_date_exception=True) == reason


def test_the_effective_date_limit_is_a_year() -> None:
    assert EFFECTIVE_DATE_MAX_AHEAD_DAYS == 365


def test_an_allowed_undated_source_is_still_excused_without_the_exception() -> None:
    ev = _ev(None, source_id="ascrs-escp", effective="9999-12-31")
    assert skip_reason(ev, NOW, allow_effective_date_exception=True) is None


@pytest.mark.parametrize("field", ["published_at", "event_date", "effective_date"])
@pytest.mark.parametrize("value", ["2026-12-09\n", "2026-12-09\r\n", " 2026-12-09", "2026-12-09 "])
def test_the_inbox_refuses_a_date_with_anything_around_it(field: str, value: str) -> None:
    with pytest.raises(IntakeValidationError, match=field):
        parse_intake_body(_inbox_body([_inbox_item(1, **{field: value})]))


def test_the_inbox_accepts_a_bare_date() -> None:
    (item,) = parse_intake_body(_inbox_body([_inbox_item(1, published_at="2026-12-09")])).items
    assert item["published_at"] == "2026-12-09"
