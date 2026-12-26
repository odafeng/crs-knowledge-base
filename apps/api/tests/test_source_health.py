"""The Newsroom source freshness and liveness alerts (ADR-0050) without a database: which source is flagged when, and
what the mail says. Every time is fixed; nothing reads the clock.

The database-backed side (the view, the once-a-day mail and its retry) is in test_source_health_db.py.
"""

import logging
import re
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from guthub_api import maintenance
from guthub_api.daily import TAIPEI
from guthub_api.source_health import (
    Finding,
    Source,
    SourceRun,
    all_filtered,
    evaluate,
    expected_days,
    line,
    polled,
    render,
    send_source_health_alerts,
)

NOW = datetime(2026, 12, 8, 23, 30, tzinfo=UTC)  # 07:30 on 12-09 in Taipei, when the comment-digest job runs
FIRST = datetime(2026, 11, 1, 7, 30, tzinfo=TAIPEI)


def at(day: str, hm: str = "07:30") -> datetime:
    return datetime.fromisoformat(f"{day}T{hm}").replace(tzinfo=TAIPEI)


def run(when: datetime, entries: dict[str, tuple[bool, int]]) -> list[SourceRun]:
    """One pipeline run: per listed source, (fetched, new)."""
    return [SourceRun(when.isoformat(), sid, when, fetched, new) for sid, (fetched, new) in entries.items()]


def source(
    sid: str, source_type: str | None = "news", first_seen_at: datetime = FIRST, last_new_before: datetime | None = None
) -> Source:
    return Source(sid, source_type, first_seen_at, last_new_before)


def quiet_runs(sid: str, *days: str) -> list[SourceRun]:
    """Three healthy runs a day that found nothing new."""
    return [r for day in days for hm in ("07:30", "12:30", "18:30") for r in run(at(day, hm), {sid: (True, 0)})]


# --- freshness --------------------------------------------------------------------------------------------------------


def test_exactly_the_expected_interval_is_fine_and_one_day_more_is_stale() -> None:
    quiet = quiet_runs("cancernetwork", "2026-12-07", "2026-12-08")
    on_time = [*run(at("2026-12-06", "18:30"), {"cancernetwork": (True, 2)}), *quiet]
    assert evaluate([source("cancernetwork")], on_time, NOW) == []  # 12-06 to 12-09: 3 days, news expects 3

    late = [*run(at("2026-12-05", "18:30"), {"cancernetwork": (True, 1)}), *quiet]
    (finding,) = evaluate([source("cancernetwork")], late, NOW)
    assert finding == Finding("cancernetwork", "stale", at("2026-12-05", "18:30"), days=4, expected_days=3, new=True)


def test_a_source_that_never_had_new_data_is_measured_from_its_first_listing() -> None:
    runs = quiet_runs("journals-online-first", "2026-12-08")
    week = source("journals-online-first", "journal", first_seen_at=at("2026-12-02"))
    assert evaluate([week], runs, NOW) == []  # 7 days, journal expects 7
    first = source("journals-online-first", "journal", first_seen_at=at("2026-12-01", "12:30"))
    (finding,) = evaluate([first], runs, NOW)
    assert finding.never_new and finding.days == 8 and finding.since == at("2026-12-01", "12:30")
    assert line(finding) == "【新】journals-online-first: 自紀錄開始（2026-12-01）起無新資料（8 天，預期 7 天內）"


def test_new_data_older_than_the_loaded_runs_still_counts() -> None:
    runs = quiet_runs("ascrs-escp", "2026-12-08")
    old = source("ascrs-escp", "society", last_new_before=at("2026-11-26", "12:30"))
    assert evaluate([old], runs, NOW) == []  # 13 days, society expects 14
    older = source("ascrs-escp", "society", last_new_before=at("2026-11-20"))
    (finding,) = evaluate([older], runs, NOW)
    assert (finding.days, finding.never_new, finding.new) == (19, False, False)
    # A newer run with new data in the window wins over the older date.
    fresh = [*run(at("2026-12-08", "12:30"), {"ascrs-escp": (True, 1)}), *runs]
    assert evaluate([older], fresh, NOW) == []


def test_baseline_or_known_items_are_not_new_data() -> None:
    # The view's new_items excludes baseline and known items; a run that only fetched counts nothing.
    runs = [*run(at("2026-12-04"), {"cancernetwork": (True, 0)}), *quiet_runs("cancernetwork", "2026-12-08")]
    (finding,) = evaluate([source("cancernetwork", first_seen_at=at("2026-12-04"))], runs, NOW)
    assert finding.kind == "stale" and finding.never_new


def test_the_day_count_uses_taipei_dates_not_utc_dates() -> None:
    quiet = quiet_runs("cancernetwork", "2026-12-08")
    # 15:30 UTC on 12-05 is 23:30 on 12-05 in Taipei: four Taipei days before 12-09, though only three UTC days.
    before_midnight = [*run(datetime(2026, 12, 5, 15, 30, tzinfo=UTC), {"cancernetwork": (True, 1)}), *quiet]
    assert [f.days for f in evaluate([source("cancernetwork")], before_midnight, NOW)] == [4]
    # 16:30 UTC on 12-05 is already 12-06 in Taipei: three days, not stale.
    after_midnight = [*run(datetime(2026, 12, 5, 16, 30, tzinfo=UTC), {"cancernetwork": (True, 1)}), *quiet]
    assert evaluate([source("cancernetwork")], after_midnight, NOW) == []


def test_intervals_come_from_the_source_then_its_type_then_a_default() -> None:
    assert expected_days("fda-oncology", "regulatory") == 30
    assert expected_days("eras-esge", "guideline") == 60
    assert expected_days("clinicaltrials-gov", "trial_registry") == 7
    assert expected_days("tw-crs-society", "society") == 14
    assert expected_days("someday", None) == 14
    # #551: the three general-oncology feeds kept only for colorectal items; the rest of their type keeps its interval.
    assert expected_days("onclive", "news") == 21
    assert expected_days("targetedonc", "news") == 21
    assert expected_days("prnewswire-health", "press_release") == 21
    assert expected_days("cancernetwork", "news") == 3
    assert expected_days("journals-online-first", "journal") == 7


# --- liveness ---------------------------------------------------------------------------------------------------------


def failures(sid: str, *whens: datetime, ok: bool = False) -> list[SourceRun]:
    return [r for when in whens for r in run(when, {sid: (ok, 0)})]


def fresh(sid: str) -> list[SourceRun]:
    return run(at("2026-12-07", "07:30"), {sid: (True, 1)})


def test_three_failed_fetches_in_a_row_flag_a_source_and_two_do_not() -> None:
    sid = "fda-oncology"
    two = [*fresh(sid), *failures(sid, at("2026-12-08", "12:30"), at("2026-12-08", "18:30"))]
    assert evaluate([source(sid, "regulatory")], two, NOW) == []
    three = [*two, *failures(sid, at("2026-12-08", "07:30"))]
    (finding,) = evaluate([source(sid, "regulatory")], three, NOW)
    assert finding == Finding(sid, "failing", at("2026-12-08", "07:30"), failures=3, new=True)
    assert line(finding) == "【新】fda-oncology: 連續 3 次抓取失敗，自 2026-12-08 07:30 起"


def test_runs_without_the_source_or_no_run_at_all_neither_extend_nor_break_a_streak() -> None:
    # A run whose direct setup failed, or that ran with collection off, lists no source and so has no row; days with
    # no run at all have none either. The three failures still count as consecutive.
    sid = "onclive"
    runs = [
        *run(at("2026-12-04"), {sid: (True, 1)}),
        *failures(sid, at("2026-12-05", "18:30"), at("2026-12-07", "12:30"), at("2026-12-08", "18:30")),
    ]
    findings = evaluate([source(sid)], runs, NOW)
    assert [(f.kind, f.failures, f.since) for f in findings if f.kind == "failing"] == [
        ("failing", 3, at("2026-12-05", "18:30"))
    ]


def test_a_successful_fetch_resets_the_streak() -> None:
    sid = "clinicaltrials-gov"
    early = (at("2026-12-07", "07:30"), at("2026-12-07", "12:30"), at("2026-12-07", "18:30"))
    runs = [
        *failures(sid, *early),
        *run(at("2026-12-08", "07:30"), {sid: (True, 1)}),
        *failures(sid, at("2026-12-08", "12:30"), at("2026-12-08", "18:30")),
    ]
    assert evaluate([source(sid, "trial_registry")], runs, NOW) == []
    recovered = [*failures(sid, *early), *run(at("2026-12-08", "18:30"), {sid: (True, 1)})]
    assert evaluate([source(sid, "trial_registry")], recovered, NOW) == []


def test_a_streak_that_already_held_a_day_earlier_is_continuing() -> None:
    sid = "targetedonc"
    days = ("2026-12-07", "2026-12-08")
    runs = [
        *run(at("2026-12-06", "18:30"), {sid: (True, 1)}),
        *failures(sid, *(at(d, hm) for d in days for hm in ("07:30", "12:30", "18:30"))),
    ]
    (finding,) = evaluate([source(sid)], runs, NOW)
    assert (finding.kind, finding.failures, finding.new) == ("failing", 6, False)
    assert line(finding).startswith("【續】targetedonc: 連續 6 次")


def test_a_failing_source_can_be_stale_too_and_gets_both_lines() -> None:
    sid = "cancernetwork"
    runs = [
        *run(at("2026-12-01"), {sid: (True, 3)}),
        *failures(sid, at("2026-12-08", "07:30"), at("2026-12-08", "12:30"), at("2026-12-08", "18:30")),
    ]
    findings = evaluate([source(sid)], runs, NOW)
    assert [(f.kind, f.new) for f in findings] == [("stale", False), ("failing", True)]


# --- which sources --------------------------------------------------------------------------------------------------


def test_only_sources_the_latest_listing_run_polled_are_evaluated() -> None:
    # tw-nhi-tfda was polled once, long ago, and failed; the pipeline no longer polls it (enabled=False in code).
    runs = [
        *failures("tw-nhi-tfda", at("2026-11-10"), at("2026-11-11"), at("2026-11-12")),
        *quiet_runs("onclive", "2026-12-08"),
    ]
    sources = [source("tw-nhi-tfda", "regulatory"), source("onclive", first_seen_at=at("2026-12-08"))]
    assert polled(runs, NOW) == {"onclive"}
    assert evaluate(sources, runs, NOW) == []
    # A source with history but no listing in the window is not evaluated either.
    assert evaluate([source("eras-esge", "guideline", last_new_before=at("2026-01-01"))], runs, NOW) == []


def test_no_runs_flag_nothing_and_runs_after_now_are_ignored() -> None:
    assert evaluate([source("onclive")], [], NOW) == []
    later = run(datetime(2026, 12, 9, 0, 0, tzinfo=UTC), {"other": (True, 0)})
    assert polled([*quiet_runs("onclive", "2026-12-08"), *later], NOW) == {"onclive"}


def test_a_source_first_listed_since_yesterday_is_new() -> None:
    sid = "prnewswire-health"
    runs = failures(sid, at("2026-12-08", "07:30"), at("2026-12-08", "12:30"), at("2026-12-08", "18:30"))
    (finding,) = evaluate([source(sid, "press_release", first_seen_at=at("2026-12-08"))], runs, NOW)
    assert finding.kind == "failing" and finding.new


# --- filtered, not stale (#551) ---------------------------------------------------------------------------------------

DAY_8 = (at("2026-12-08", "07:30"), at("2026-12-08", "12:30"), at("2026-12-08", "18:30"))
NOT_CRC_30 = {"invalid": 0, "not_crc": 30, "not_research": 0, "no_abstract": 0}


def listing(
    when: datetime,
    sid: str = "onclive",
    *,
    raw: int | None = 30,
    parsed: int = 0,
    dropped: dict[str, int] | None = NOT_CRC_30,
    fetched: bool = True,
) -> SourceRun:
    return SourceRun(when.isoformat(), sid, when, fetched, 0, parsed, raw, dropped)


def quiet_onclive(last_new: str = "2026-11-17") -> Source:
    """onclive's last new data: 2026-11-17 is 22 Taipei days before the evaluation, one more than its 21."""
    return source("onclive", last_new_before=at(last_new))


def test_three_all_filtered_listings_turn_a_stale_finding_into_info() -> None:
    runs = [listing(when) for when in DAY_8]
    assert all_filtered(runs[0])
    (finding,) = evaluate([quiet_onclive()], runs, NOW)
    assert finding == Finding(
        "onclive", "filtered", at("2026-11-17"), days=22, expected_days=21, never_new=False, new=True
    )


@pytest.mark.parametrize("broken", [0, 1, 2], ids=["oldest", "middle", "latest"])
def test_each_of_the_last_three_listings_must_be_all_filtered(broken: int) -> None:
    runs = [listing(when) for when in DAY_8]
    runs[broken] = listing(DAY_8[broken], dropped={**NOT_CRC_30, "not_crc": 29, "invalid": 1})
    (finding,) = evaluate([quiet_onclive()], runs, NOW)
    assert (finding.kind, finding.days) == ("stale", 22)


def test_fewer_than_three_listings_keep_the_old_rule_and_older_ones_do_not_count() -> None:
    two = [listing(when) for when in DAY_8[1:]]
    assert [f.kind for f in evaluate([quiet_onclive()], two, NOW)] == ["stale"]
    # Three filtered listings followed by one that is not: only the last three count.
    four = [*(listing(when) for when in DAY_8), listing(at("2026-12-09", "07:00"), raw=None, dropped=None)]
    assert [f.kind for f in evaluate([quiet_onclive()], four, NOW)] == ["stale"]


@pytest.mark.parametrize(
    "run_kwargs",
    [
        {"raw": 0, "dropped": {"invalid": 0, "not_crc": 0, "not_research": 0, "no_abstract": 0}},
        {"raw": None},
        {"dropped": None},
        {"raw": None, "dropped": None},
        {"dropped": {**NOT_CRC_30, "not_crc": 29}},
        {"dropped": {**NOT_CRC_30, "not_crc": 31}},
        {"dropped": {**NOT_CRC_30, "not_crc": 29, "invalid": 1}},
        {"dropped": {"invalid": 30, "not_crc": 0, "not_research": 0, "no_abstract": 0}},
        {"parsed": 2},
        {"dropped": {}},
    ],
    ids=[
        "raw-0",
        "raw-null",
        "dropped-null",
        "old-row",
        "sum-below-raw",
        "sum-above-raw",
        "one-invalid",
        "only-invalid",
        "parsed-not-0",
        "no-reasons",
    ],
)
def test_a_listing_that_is_not_all_filtered_keeps_the_stale_alert(run_kwargs: dict[str, Any]) -> None:
    """raw 0, missing (NULL) or old counts, counts that do not add up to raw, and any invalid item are faults or
    unknowns: the freshness rule applies as before. An item without a title or a body counts as invalid (Quincy's
    condition 1), so a feed of such items keeps alerting."""
    runs = [listing(when, **run_kwargs) for when in DAY_8]
    assert not all_filtered(runs[-1])
    (finding,) = evaluate([quiet_onclive()], runs, NOW)
    assert (finding.kind, finding.days, finding.expected_days) == ("stale", 22, 21)


def test_a_fetch_failure_streak_still_alerts_after_filtered_listings() -> None:
    runs = [
        *(listing(when) for when in DAY_8),
        *(listing(at("2026-12-09", hm), fetched=False, raw=0, dropped=None) for hm in ("01:00", "02:00", "03:00")),
    ]
    assert [(f.kind, f.failures) for f in evaluate([quiet_onclive()], runs, NOW)] == [("stale", 0), ("failing", 3)]


def test_the_21_days_hold_for_the_three_feeds_and_no_other_source() -> None:
    for sid in ("onclive", "targetedonc", "prnewswire-health"):
        runs = [listing(when, sid, raw=None, dropped=None) for when in DAY_8]
        day_21 = source(sid, "press_release" if sid.startswith("pr") else "news", last_new_before=at("2026-11-18"))
        assert evaluate([day_21], runs, NOW) == [], sid
        day_22 = replace(day_21, last_new_before=at("2026-11-17"))
        assert [(f.kind, f.days, f.expected_days) for f in evaluate([day_22], runs, NOW)] == [("stale", 22, 21)]
    # cancernetwork is the same kind of feed but keeps its type's 3 days, filtered or not: it is flagged on day 4, and
    # as it is not in FILTERED_INFO_SOURCES, an all-filtered streak keeps it a stale alert.
    runs = [listing(when, "cancernetwork") for when in DAY_8]
    day_4 = source("cancernetwork", last_new_before=at("2026-12-05"))
    assert [(f.kind, f.days, f.expected_days) for f in evaluate([day_4], runs, NOW)] == [("stale", 4, 3)]
    unfiltered = [listing(when, "cancernetwork", raw=None, dropped=None) for when in DAY_8]
    assert [(f.kind, f.days, f.expected_days) for f in evaluate([day_4], unfiltered, NOW)] == [("stale", 4, 3)]


def test_a_stale_alert_that_was_only_info_a_day_earlier_is_new() -> None:
    # At 07:30 on 12-08 (a day before NOW) onclive was 22 days quiet and its last three listings, the one at 07:30
    # included, were all filtered: info. Since then two listings were not: a stale alert, never mailed before.
    yesterday = [listing(when) for when in (at("2026-12-07", "12:30"), at("2026-12-07", "18:30"), DAY_8[0])]
    today = [listing(when, raw=None, dropped=None) for when in DAY_8[1:]]
    quiet = quiet_onclive("2026-11-16")
    assert [f.kind for f in evaluate([quiet], yesterday, DAY_8[0])] == ["filtered"]
    (finding,) = evaluate([quiet], [*yesterday, *today], NOW)
    assert (finding.kind, finding.days, finding.new) == ("stale", 23, True)
    assert line(finding) == "【新】onclive: 仍無新資料，自 2026-11-16 起（23 天，預期 21 天內）"
    assert render([finding], 1, NOW, [])["text"].splitlines()[6:] == [line(finding)]


def test_journals_online_first_stays_stale_after_three_all_filtered_listings() -> None:
    """Quincy on #559: only FILTERED_INFO_SOURCES turn into info. A broken Crossref query that drops every item must
    keep alerting."""
    runs = [listing(when, "journals-online-first") for when in DAY_8]
    assert all(all_filtered(r) for r in runs)
    week = source("journals-online-first", "journal", last_new_before=at("2026-12-01"))
    (finding,) = evaluate([week], runs, NOW)
    assert finding == Finding("journals-online-first", "stale", at("2026-12-01"), days=8, expected_days=7, new=True)
    assert line(finding) == "【新】journals-online-first: 仍無新資料，自 2026-12-01 起（8 天，預期 7 天內）"


def test_cancernetwork_stays_stale_after_three_all_filtered_listings() -> None:
    """Quincy on #559: cancernetwork is not in FILTERED_INFO_SOURCES, so an all-filtered streak stays a stale alert."""
    runs = [listing(when, "cancernetwork") for when in DAY_8]
    assert all(all_filtered(r) for r in runs)
    (finding,) = evaluate([source("cancernetwork", last_new_before=at("2026-12-05"))], runs, NOW)
    assert finding == Finding("cancernetwork", "stale", at("2026-12-05"), days=4, expected_days=3, new=True)
    assert line(finding) == "【新】cancernetwork: 仍無新資料，自 2026-12-05 起（4 天，預期 3 天內）"


# --- the mail ---------------------------------------------------------------------------------------------------------


def test_the_mail_lists_one_line_per_flagged_check_with_ids_dates_and_numbers_only() -> None:
    findings = [
        Finding("cancernetwork", "stale", at("2026-12-01"), days=8, expected_days=3, new=False),
        Finding("fda-oncology", "failing", at("2026-12-07", "12:30"), failures=4, new=True),
        Finding("fda-oncology", "stale", at("2026-11-02"), days=37, expected_days=30, never_new=True, new=True),
    ]
    mail = render(findings, 10, NOW, ["admin@example.test"])
    assert mail["to"] == ["admin@example.test"]
    assert mail["subject"] == "GutHub｜Newsroom 來源警示 source_health（2 個來源）"
    assert mail["text"] == "\n".join(
        [
            "alert: source_health",
            "evaluated_at: 2026-12-09 07:30 (Asia/Taipei)",
            "sources_evaluated: 10",
            "sources_flagged: 2",
            "rule: 超過預期天數沒有新資料，或連續 3 次以上抓取失敗、或連續 2 次整批被日期規則擋下。【新】昨天同一時間還沒有這項警示",
            "",
            "【續】cancernetwork: 仍無新資料，自 2026-12-01 起（8 天，預期 3 天內）",
            "【新】fda-oncology: 連續 4 次抓取失敗，自 2026-12-07 12:30 起",
            "【新】fda-oncology: 自紀錄開始（2026-11-02）起無新資料（37 天，預期 30 天內）",
        ]
    )
    assert mail["html"].startswith("<pre>") and "http" not in mail["text"]
    for text in mail["text"].splitlines()[6:]:
        assert re.fullmatch(r"【[新續]】[a-z0-9-]+: [^/@<>]+", text)


def test_an_unreachable_database_is_reported_by_type_and_never_raises(caplog: pytest.LogCaptureFixture) -> None:
    secret = "postgresql://user:s3cret-password@127.0.0.1:1/none?connect_timeout=1"
    with caplog.at_level(logging.WARNING):
        result = send_source_health_alerts(secret, "re_key_never_logged", now=NOW)
    assert result["status"] == "failed" and result["error"]
    logged = caplog.text + "".join(repr(vars(r)) for r in caplog.records)
    assert "s3cret-password" not in logged and "re_key_never_logged" not in logged


@pytest.mark.parametrize(("health", "code"), [("sent", 0), ("nothing", 0), ("dry-run", 0), ("failed", 1)])
def test_the_morning_job_runs_the_source_check_and_fails_when_it_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], health: str, code: int
) -> None:
    monkeypatch.setenv("GUTHUB_DATABASE_URL", "postgresql://unused")
    monkeypatch.setenv("GUTHUB_RESEND_API_KEY", "re_test")
    calls: list[tuple[str, str | None]] = []
    monkeypatch.setattr(maintenance, "send_digests", lambda *a: {"status": "sent"})
    monkeypatch.setattr(maintenance, "send_feedback_digest", lambda *a: {"status": "nothing"})
    monkeypatch.setattr(maintenance, "send_newsroom_alerts", lambda *a: {"status": "nothing"})
    monkeypatch.setattr(maintenance, "send_reviewer_alerts", lambda *a: {"status": "nothing"})
    monkeypatch.setattr(
        maintenance, "send_source_health_alerts", lambda url, key: calls.append((url, key)) or {"status": health}
    )
    assert maintenance.main(["comment-digest", "--date", "2026-12-07"]) == code
    assert calls == [("postgresql://unused", "re_test")]
    assert f'"source_health": {{"status": "{health}"}}' in capsys.readouterr().out
