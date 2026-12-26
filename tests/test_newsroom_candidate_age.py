"""#460: direct-source items published more than CANDIDATE_MAX_AGE_DAYS before the run, or undated outside
UNDATED_ALLOWED_SOURCES, never become candidates. Runs collect_direct against a fake connection, no database."""

import logging
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import newsroom.pipeline as pipeline
import pytest
from newsroom.pipeline import (
    CANDIDATE_MAX_AGE_DAYS,
    CANDIDATE_MAX_FUTURE_DAYS,
    TAIPEI,
    UNDATED_ALLOWED_SOURCES,
    collect_direct,
)
from newsroom.sources import CandidateEvent, SourceHealth, make_dedup_key, parse_fda_oncology_feed
from newsroom.story import merge_story_events

NOW = datetime(2026, 12, 9, 3, 0, tzinfo=UTC)
TODAY = NOW.date()
FDA_FIXTURE = Path(__file__).parent / "fixtures" / "fda" / "press-releases-excerpt.xml"


class FakeConn:
    """Answers collect_direct's queries: every source polled before, nothing known yet; records inserts."""

    def __init__(self) -> None:
        self.inserted: list[tuple[Any, ...]] = []

    def execute(self, sql: str, params: tuple[Any, ...] | None = None) -> Any:
        if sql.startswith("select id from app.news_source_registry"):
            return [(sid,) for sid in ("onclive", "targetedonc", "fda-oncology", *UNDATED_ALLOWED_SOURCES)]
        if sql.startswith("insert into app.news_candidates"):
            assert params is not None
            self.inserted.append(params)
            return SimpleNamespace(rowcount=1)
        return []

    def inserted_urls(self) -> list[str]:
        return [row[3] for row in self.inserted]

    def statuses(self) -> list[str]:
        return [row[12] for row in self.inserted]


@pytest.fixture(autouse=True)
def _no_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "sync_source_registry", lambda conn: 0)
    monkeypatch.setattr(pipeline, "load_existing_stories", lambda conn, today: [])


def _ev(published: str | None, *, source_id: str = "onclive", url: str = "https://www.onclive.com/view/a") -> Any:
    return CandidateEvent(
        source_id=source_id,
        title="Secret headline that must not reach the log",
        canonical_url=url,
        event_type="society",
        milestone_stage="announcement",
        dedup_key=make_dedup_key(canonical_url=url, event_type="society"),
        published_at=published,
        event_date=published,
        geography="us",
    )


def _days_ago(days: int) -> str:
    return (TODAY - timedelta(days=days)).isoformat()


def _run(events: list[Any], now: datetime = NOW) -> tuple[FakeConn, dict[str, Any]]:
    conn = FakeConn()
    ids = sorted({ev.source_id for ev in events})
    health = [
        SourceHealth(source_id=sid, ok=True, items_collected=sum(e.source_id == sid for e in events)) for sid in ids
    ]
    out = collect_direct(conn, lambda: (events, health), date(2026, 12, 9), now)
    return conn, out


@pytest.mark.parametrize(
    ("days", "kept"),
    [(13, True), (CANDIDATE_MAX_AGE_DAYS, True), (CANDIDATE_MAX_AGE_DAYS + 1, False), (-2, True)],
    ids=["13-days", "exactly-14-days", "15-days", "future"],
)
def test_items_older_than_the_limit_are_skipped_and_the_rest_become_new_candidates(days: int, kept: bool) -> None:
    conn, out = _run([_ev(_days_ago(days))])
    assert conn.inserted_urls() == (["https://www.onclive.com/view/a"] if kept else [])
    assert conn.statuses() == (["new"] if kept else [])
    stats = out["sources"]["onclive"]
    assert (stats["new"], stats["stale"], stats["undated"]) == ((1, 0, 0) if kept else (0, 1, 0))
    assert out["candidates_inserted"] == (1 if kept else 0)


def test_the_limit_is_fourteen_days() -> None:
    assert CANDIDATE_MAX_AGE_DAYS == 14


@pytest.mark.parametrize("published", [None, "", "not-a-date"])
def test_an_undated_item_from_an_ordinary_source_is_skipped(published: str | None) -> None:
    conn, out = _run([_ev(published)])
    assert conn.inserted == []
    assert (out["sources"]["onclive"]["stale"], out["sources"]["onclive"]["undated"]) == (0, 1)


def test_only_the_two_html_list_sources_may_be_undated() -> None:
    assert {"ascrs-escp", "eras-esge"} == UNDATED_ALLOWED_SOURCES
    assert "fda-oncology" not in UNDATED_ALLOWED_SOURCES


@pytest.mark.parametrize("source_id", sorted(UNDATED_ALLOWED_SOURCES))
def test_an_allowed_html_source_keeps_its_undated_items(source_id: str) -> None:
    conn, out = _run([_ev(None, source_id=source_id, url=f"https://example.org/{source_id}/guideline")])
    assert conn.statuses() == ["new"]
    assert out["sources"][source_id]["undated"] == 0
    assert out["sources"][source_id]["undated_allowed"] == 1
    summary = pipeline.run_summary({"direct": out}, "ok")
    assert summary["sources"][source_id]["undated_allowed"] == 1


@pytest.mark.parametrize("source_id", sorted(UNDATED_ALLOWED_SOURCES))
def test_an_allowed_html_source_dated_item_does_not_increment_undated_allowed(source_id: str) -> None:
    conn, out = _run([_ev(_days_ago(1), source_id=source_id, url=f"https://example.org/{source_id}/fresh")])
    assert conn.statuses() == ["new"]
    assert out["sources"][source_id]["undated_allowed"] == 0


@pytest.mark.parametrize("source_id", sorted(UNDATED_ALLOWED_SOURCES))
def test_an_allowed_html_source_still_loses_an_item_dated_past_the_limit(source_id: str) -> None:
    conn, out = _run([_ev(_days_ago(15), source_id=source_id, url=f"https://example.org/{source_id}/old")])
    assert conn.inserted == []
    assert out["sources"][source_id]["stale"] == 1


def test_the_fda_rectal_cancer_approval_of_2026_10_19_is_skipped_as_stale_not_undated() -> None:
    parsed = parse_fda_oncology_feed(FDA_FIXTURE.read_bytes())
    assert len(parsed) == 1 and "Rectal Cancer" in parsed[0].title
    # Before #457 the fixture's "EDT" pubDate parses to None; set the date the feed states to test the age rule.
    approval = replace(parsed[0], published_at="2026-10-19", event_date="2026-10-19")
    assert pipeline.candidate_age_days(approval, NOW) == 51

    conn, out = _run([approval])
    assert conn.inserted == []
    assert (out["sources"]["fda-oncology"]["stale"], out["sources"]["fda-oncology"]["undated"]) == (1, 0)


@pytest.mark.parametrize(
    ("effective", "kept"),
    [
        (_days_ago(0), True),  # an old notice taking effect today is news (#475)
        (_days_ago(-30), True),  # still ahead
        (_days_ago(CANDIDATE_MAX_AGE_DAYS), True),
        (_days_ago(CANDIDATE_MAX_AGE_DAYS + 1), False),
        (None, False),
        ("not-a-date", False),
    ],
    ids=["today", "ahead", "exactly-14-days", "15-days", "none", "unreadable"],
)
def test_an_old_item_that_takes_effect_within_the_limit_is_kept(effective: str | None, kept: bool) -> None:
    conn, out = _run([replace(_ev(_days_ago(52)), effective_date=effective)])
    assert conn.statuses() == (["new"] if kept else [])
    assert out["sources"]["onclive"]["stale"] == (0 if kept else 1)


def test_age_counts_from_the_utc_date_not_the_taipei_date() -> None:
    # 2026-12-08T16:30Z is already 2026-12-09 00:30 in Taipei. From the UTC date the item is 14 days old (kept);
    # from the Taipei date it would be 15 (skipped).
    instant = datetime(2026, 12, 8, 16, 30, tzinfo=UTC)
    for now in (instant, instant.astimezone(TAIPEI)):
        conn, out = _run([_ev("2026-11-24")], now=now)
        assert conn.statuses() == ["new"], now
        assert out["sources"]["onclive"]["stale"] == 0


def test_a_skipped_item_logs_its_source_and_age_but_no_title_or_url(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="newsroom.pipeline")
    _run([_ev(_days_ago(15)), _ev(None, url="https://www.onclive.com/view/b")])

    messages = [r.getMessage() for r in caplog.records if r.name == "newsroom.pipeline"]
    assert all(r.levelno == logging.INFO for r in caplog.records if r.name == "newsroom.pipeline")
    assert messages == [
        "newsroom candidate skipped: source=onclive stale age_days=15",
        "newsroom candidate skipped: source=onclive undated",
    ]
    for text in messages:
        assert "Secret headline" not in text and "http" not in text


def test_a_stale_outlet_does_not_take_a_fresh_outlet_of_the_same_story_with_it() -> None:
    def arr217(source_id: str, title: str, url: str, published: str) -> Any:
        return CandidateEvent(
            source_id=source_id,
            title=title,
            canonical_url=url,
            event_type="regulatory",
            milestone_stage="announcement",
            dedup_key=make_dedup_key(canonical_url=url, event_type="regulatory"),
            published_at=published,
            geography="us",
            raw_metadata={"evidence_status": "press_release"},
        )

    old_url = "https://www.targetedonc.com/view/arr-217-fast-track-relapsed-mcrc"
    new_url = "https://www.onclive.com/view/fda-grants-fast-track-designation-to-arr-217-in-r-r-mcrc"
    old = arr217(
        "targetedonc",
        "ARR-217 Receives FDA Fast Track Designation in Relapsed Metastatic Colorectal Cancer",
        old_url,
        _days_ago(30),
    )
    new = arr217("onclive", "FDA Grants Fast Track Designation to ARR-217 in R/R mCRC", new_url, _days_ago(2))
    # Precondition: merged together, the old outlet would be the one kept, so filtering after the merge drops both.
    merged = merge_story_events([old, new])
    assert [ev.canonical_url for ev in merged] == [old_url]

    conn, out = _run([old, new])
    assert conn.inserted_urls() == [new_url]
    assert conn.statuses() == ["new"]
    assert out["sources"]["targetedonc"]["stale"] == 1
    assert out["sources"]["onclive"]["new"] == 1


def test_baseline_and_fresh_on_first_poll_still_apply_to_recent_items() -> None:
    # A source never polled before keeps recent items as baseline; a FRESH_ON_FIRST_POLL source keeps its last few
    # days as news. The age limit sits in front of both and does not change them.
    class FirstPoll(FakeConn):
        def execute(self, sql: str, params: tuple[Any, ...] | None = None) -> Any:
            if sql.startswith("select id from app.news_source_registry"):
                return []
            return super().execute(sql, params)

    conn = FirstPoll()
    events = [
        _ev(_days_ago(1)),
        _ev(_days_ago(10), url="https://www.onclive.com/view/older"),
        _ev(_days_ago(20), url="https://www.onclive.com/view/stale"),
    ]
    health = [SourceHealth(source_id="onclive", ok=True, items_collected=3)]
    out = collect_direct(conn, lambda: (events, health), date(2026, 12, 9), NOW)
    assert "onclive" in pipeline.FRESH_ON_FIRST_POLL
    assert dict(zip(conn.inserted_urls(), conn.statuses(), strict=True)) == {
        "https://www.onclive.com/view/a": "new",
        "https://www.onclive.com/view/older": "rejected",
    }
    assert out["sources"]["onclive"] == {
        "ok": True, "items": 3, "raw": 3, "new": 1, "baseline": 1, "known": 0,
        "stale": 1, "undated": 0, "undated_allowed": 0, "future": 0,
    }  # fmt: skip


def test_the_run_summary_reports_stale_and_undated_per_source() -> None:
    _, direct = _run(
        [
            _ev(_days_ago(20)),
            _ev(None, url="https://www.onclive.com/view/b"),
            _ev(_days_ago(1), url="https://www.onclive.com/view/c"),
        ]
    )
    summary = pipeline.run_summary({"direct": direct}, "ok")
    assert summary["sources"]["onclive"] == {
        "fetched": 1, "raw": 3, "parsed": 3, "new": 1, "baseline": 0, "known": 0,
        "stale": 1, "undated": 1, "undated_allowed": 0, "future": 0,
    }  # fmt: skip


# --- #462: future dates, strict date parsing, an aware run time, exact source ids -------------------------------------


@pytest.mark.parametrize(
    ("published", "kept"),
    [
        (_days_ago(-1), True),
        (_days_ago(-CANDIDATE_MAX_FUTURE_DAYS), True),
        (_days_ago(-CANDIDATE_MAX_FUTURE_DAYS - 1), False),
        ("2099-01-01", False),
        ("9999-12-31", False),
    ],
    ids=["1-day-ahead", "2-days-ahead", "3-days-ahead", "2099", "9999"],
)
def test_an_item_dated_more_than_two_days_ahead_is_skipped_as_future(published: str, kept: bool) -> None:
    conn, out = _run([_ev(published)])
    assert conn.statuses() == (["new"] if kept else [])
    stats = out["sources"]["onclive"]
    assert (stats["new"], stats["stale"], stats["undated"], stats["future"]) == ((1, 0, 0, 0) if kept else (0, 0, 0, 1))


def test_a_near_effective_date_does_not_excuse_a_future_published_date() -> None:
    conn, out = _run([replace(_ev("2099-01-01"), effective_date=_days_ago(0))])
    assert conn.inserted == []
    assert out["sources"]["onclive"]["future"] == 1


def test_the_future_limit_is_two_days() -> None:
    assert CANDIDATE_MAX_FUTURE_DAYS == 2


@pytest.mark.parametrize("published", ["2026-12-09abc", "2026-12-09T10:00:00Z", " 2026-12-09", "2026-02-30"])
def test_a_date_with_anything_besides_yyyy_mm_dd_is_undated(published: str) -> None:
    conn, out = _run([_ev(published)])
    assert conn.inserted == []
    assert out["sources"]["onclive"]["undated"] == 1


def test_a_naive_run_time_is_refused() -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        _run([_ev(_days_ago(1))], now=datetime(2026, 12, 9, 3, 0))


@pytest.mark.parametrize("source_id", ["ASCRS-ESCP", " ascrs-escp", "ascrs-escp ", "Eras-Esge"])
def test_a_source_id_that_only_looks_like_an_allowed_one_is_not_excused(source_id: str) -> None:
    assert source_id not in UNDATED_ALLOWED_SOURCES
    conn, out = _run([_ev(None, source_id=source_id, url="https://example.org/look-alike/guideline")])
    assert conn.inserted == []
    assert out["sources"][source_id]["undated"] == 1


def test_a_future_item_logs_how_far_ahead_it_is(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="newsroom.pipeline")
    _run([_ev(_days_ago(-5))])
    messages = [r.getMessage() for r in caplog.records if r.name == "newsroom.pipeline"]
    assert messages == ["newsroom candidate skipped: source=onclive future days_ahead=5"]


def test_the_run_summary_reports_future_per_source() -> None:
    _, direct = _run([_ev(_days_ago(-5)), _ev(_days_ago(1), url="https://www.onclive.com/view/c")])
    summary = pipeline.run_summary({"direct": direct}, "ok")
    assert summary["sources"]["onclive"]["future"] == 1
    assert summary["sources"]["onclive"]["new"] == 1
