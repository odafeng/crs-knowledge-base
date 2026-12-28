"""#551: the oncology news RSS parser (onclive, targetedonc, prnewswire-health and cancernetwork) and the Crossref parser
count, per reason, the raw items their filters dropped, and the run summary carries the counts as `dropped`, so the
source health alert can tell a general-oncology feed that merely had no colorectal item from a broken one.

The samples are shortened copies of real responses (fixtures/newsroom-551); the filters themselves do not change, so
what the parsers return must equal what main returned for the same input (golden-parsed.json). Fakes only: no network,
no database."""

import json
from pathlib import Path
from typing import Any

import newsroom.pipeline as pipeline
import pytest
from newsroom.pipeline import collect_direct
from newsroom.sources import (
    DROP_REASONS,
    FetchResult,
    Tally,
    UpstreamHTTPError,
    collect_sources,
    parse_crossref_works,
    parse_oncology_news_feed,
)

from newsroom_551_samples import CROSSREF, FEEDS, GOLDEN, as_fields, inject_crc, parse, sample
from test_newsroom_candidate_age import FakeConn
from test_newsroom_source_counts import CTGOV, NOW, SECRET, _only, _rss, _src, _work

ADR_DIR = Path(__file__).resolve().parent.parent / "docs/adr"


def _counts(feed: str, body: bytes) -> tuple[int, int, dict[str, int]]:
    """raw, parsed and the dropped counts of one parse."""
    tally: Tally = {}
    events = parse(feed, body, tally)
    assert set(tally) == {"raw", *(f"dropped_{r}" for r in DROP_REASONS)}
    return tally["raw"], len(events), {r: tally[f"dropped_{r}"] for r in DROP_REASONS}


def _dropped(**counts: int) -> dict[str, int]:
    return {"invalid": 0, "not_crc": 0, "not_research": 0, "no_abstract": 0, **counts}


# --- the real samples -------------------------------------------------------------------------------------------------


def test_real_onclive_sample_drops_30_not_crc() -> None:
    assert _counts("onclive", sample("onclive")) == (30, 0, _dropped(not_crc=30))


def test_real_targetedonc_sample_drops_30_not_crc() -> None:
    assert _counts("targetedonc", sample("targetedonc")) == (30, 0, _dropped(not_crc=30))


def test_real_prnewswire_health_sample_drops_20_not_crc() -> None:
    assert _counts("prnewswire-health", sample("prnewswire-health")) == (20, 0, _dropped(not_crc=20))


def test_real_crossref_sample_drops_2_not_research_and_18_not_crc() -> None:
    assert _counts(CROSSREF, sample(CROSSREF)) == (20, 0, _dropped(not_research=2, not_crc=18))


def test_injecting_one_crc_item_into_each_real_feed_parses_exactly_one() -> None:
    for feed in FEEDS:
        raw, parsed, dropped = _counts(feed, sample(feed))
        assert _counts(feed, inject_crc(feed, sample(feed))) == (raw + 1, parsed + 1, dropped), feed
        (event,) = parse(feed, inject_crc(feed, sample(feed)))
        assert "colorectal" in event.title.lower() or "colon" in event.title.lower()


@pytest.mark.parametrize("feed", FEEDS)
@pytest.mark.parametrize("injected", [False, True], ids=["sample", "with-one-crc-item"])
def test_raw_is_parsed_plus_the_dropped_counts(feed: str, injected: bool) -> None:
    body = inject_crc(feed, sample(feed)) if injected else sample(feed)
    raw, parsed, dropped = _counts(feed, body)
    assert raw > 0 and raw == parsed + sum(dropped.values())


@pytest.mark.parametrize("feed", FEEDS)
def test_the_parsed_output_equals_mains_golden_item_by_item(feed: str) -> None:
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))[feed]
    assert as_fields(parse(feed, sample(feed))) == golden["fixture"]
    got = as_fields(parse(feed, inject_crc(feed, sample(feed))))
    assert len(got) == len(golden["injected"]) == 1
    for ours, mains in zip(got, golden["injected"], strict=True):
        assert ours == mains


def test_the_golden_holds_the_four_injected_items_and_nothing_from_the_samples() -> None:
    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert set(golden) == set(FEEDS)
    assert [len(g["fixture"]) for g in golden.values()] == [0, 0, 0, 0]
    assert [len(g["injected"]) for g in golden.values()] == [1, 1, 1, 1]


@pytest.mark.parametrize(
    ("feed", "dropped"),
    [
        ("onclive", _dropped(not_crc=30)),
        ("prnewswire-health", _dropped(not_crc=20)),
        (CROSSREF, _dropped(not_research=2, not_crc=18)),
    ],
)
def test_the_collector_reports_a_real_samples_drops_in_its_health(feed: str, dropped: dict[str, int]) -> None:
    h = _only(feed, lambda url: FetchResult(url=url, status=200, body=sample(feed)))
    assert (h.ok, h.items_raw, h.items_collected, h.items_dropped) == (True, sum(dropped.values()), 0, dropped)


# --- Quincy's condition 1: an empty title or body is invalid, never not_crc --------------------------------------------

CRC_TITLE = "FDA Grants Fast Track Designation to ARR-217 in Metastatic Colorectal Cancer"


def test_an_rss_item_without_a_title_is_invalid_even_when_its_body_names_colorectal_cancer() -> None:
    tally: Tally = {}
    body = _rss([("", "https://www.onclive.com/view/untitled", "Metastatic colorectal cancer data.")])
    assert parse_oncology_news_feed(body, source_id="onclive", evidence_status="press_release", tally=tally) == []
    assert tally["dropped_invalid"] == 1 and tally["dropped_not_crc"] == 0


def test_an_rss_item_without_an_https_link_is_invalid_even_when_it_is_off_topic() -> None:
    tally: Tally = {}
    body = _rss([("Lung Cancer Screening Update", "http://www.onclive.com/view/lung", "Not the bowel.")])
    assert parse_oncology_news_feed(body, source_id="onclive", evidence_status="press_release", tally=tally) == []
    assert tally["dropped_invalid"] == 1 and tally["dropped_not_crc"] == 0


def test_an_off_topic_rss_item_with_an_empty_description_is_invalid_not_not_crc() -> None:
    items = [
        ("Lung Cancer Screening Update", "https://www.onclive.com/view/lung-empty", ""),
        ("Lung Cancer Screening Update 2", "https://www.onclive.com/view/lung-blank", "<p> </p>"),
        ("Lung Cancer Screening Update 3", "https://www.onclive.com/view/lung-text", "Not the bowel."),
    ]
    tally: Tally = {}
    assert (
        parse_oncology_news_feed(_rss(items), source_id="onclive", evidence_status="press_release", tally=tally) == []
    )
    assert tally == {"raw": 3, "dropped_invalid": 2, "dropped_not_crc": 1, "dropped_not_research": 0,
                     "dropped_no_abstract": 0}  # fmt: skip


def test_an_empty_description_changes_only_the_reason_never_whether_an_item_is_kept() -> None:
    items = [
        (CRC_TITLE, "https://www.onclive.com/view/kept-without-description", ""),
        ("Lung Cancer Screening Update", "https://www.onclive.com/view/lung-empty", ""),
    ]
    tally: Tally = {}
    events = parse_oncology_news_feed(_rss(items), source_id="onclive", evidence_status="press_release", tally=tally)
    assert [e.canonical_url for e in events] == ["https://www.onclive.com/view/kept-without-description"]
    assert events == parse_oncology_news_feed(_rss(items), source_id="onclive", evidence_status="press_release")
    assert (tally["dropped_invalid"], tally["dropped_not_crc"]) == (1, 0)


def test_crossref_counts_a_work_without_a_title_as_invalid_and_a_missing_abstract_as_a_content_rule() -> None:
    works = [
        _work("10.1000/untitled", ""),
        _work(None, "Randomized trial of colorectal cancer screening", "Colon."),
        # No abstract: off topic is not_crc, and a colorectal title that does not read like research is no_abstract.
        _work("10.1000/lung", "Randomized trial in lung cancer"),
        _work("10.1000/crc-view", "Colorectal cancer care in 2026: a view"),
        _work("10.1000/crc-reply", "Authors' reply: colorectal cancer screening"),
        _work("10.1000/crc-kept", "Randomized trial of adjuvant therapy in colorectal cancer"),
    ]
    tally: Tally = {}
    events = parse_crossref_works(json.dumps({"message": {"items": works}}).encode(), tally=tally)
    assert [e.external_id for e in events] == ["doi:10.1000/crc-kept"]
    assert tally == {"raw": 6, "dropped_invalid": 2, "dropped_not_crc": 1, "dropped_not_research": 1,
                     "dropped_no_abstract": 1}  # fmt: skip


# --- the run summary --------------------------------------------------------------------------------------------------


@pytest.fixture
def no_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "sync_source_registry", lambda conn: 0)
    monkeypatch.setattr(pipeline, "load_existing_stories", lambda conn, today: [])


@pytest.mark.usefixtures("no_database")
def test_dropped_travels_from_the_parsers_into_the_summary_and_a_source_without_counts_has_no_key() -> None:
    sources = (
        _src("onclive"),
        _src("targetedonc"),
        _src("journals-online-first"),
        _src("clinicaltrials-gov"),
        _src("fda-oncology"),
    )
    fda = _src("fda-oncology")

    def fetch(url: str) -> FetchResult:
        if url in (fda.base_url, *fda.extra_urls):
            raise UpstreamHTTPError(500, url)
        if "targetedonc" in url:
            raise OSError(f"upstream HTTP 503 {SECRET}")
        if "onclive" in url:
            return FetchResult(url=url, status=200, body=inject_crc("onclive", sample("onclive")))
        if "crossref" in url:
            return FetchResult(url=url, status=200, body=sample(CROSSREF))
        return FetchResult(url=url, status=200, body=CTGOV)

    events, health = collect_sources(sources, fetcher=fetch)
    by_id = {h.source_id: h for h in health}
    # A failed poll keeps no counts, like a parser that keeps none.
    assert by_id["targetedonc"].items_dropped is None and by_id["fda-oncology"].items_dropped is None
    assert by_id["clinicaltrials-gov"].items_dropped is None

    direct = collect_direct(FakeConn(), lambda: (events, health), NOW.date(), NOW)
    summary = pipeline.run_summary({"direct": direct}, "partial")
    assert summary["sources"]["onclive"]["dropped"] == _dropped(not_crc=30)
    assert summary["sources"]["journals-online-first"]["dropped"] == _dropped(not_research=2, not_crc=18)
    for sid in ("targetedonc", "fda-oncology", "clinicaltrials-gov"):
        assert "dropped" not in summary["sources"][sid]
    for counts in summary["sources"].values():
        if "dropped" in counts:
            assert counts["raw"] == counts["parsed"] + sum(counts["dropped"].values())

    text = json.dumps(summary, ensure_ascii=False)
    for leaked in ("http", "Colorectal", "Lymphoma", "ARR-551", "leak.example", "外洩標題", "HTTP 5", "doi"):
        assert leaked not in text
    for counts in summary["sources"].values():
        for key, value in counts.items():
            if key == "error_kind":  # #632: a failed source's bare class name or status_<code>
                assert value.isidentifier(), value
                continue
            values = value.values() if key == "dropped" else [value]
            assert all(type(v) is int and v >= 0 for v in values), (key, value)


def test_the_summary_keeps_only_whitelisted_reasons_with_non_negative_int_counts() -> None:
    stats: dict[str, Any] = {
        "ok": True,
        "items": 0,
        "raw": 9,
        "dropped": {
            "invalid": 1,
            "not_crc": 8,
            "not_research": True,
            "no_abstract": -1,
            "duplicate": 3,
            SECRET: 4,
            "title": SECRET,
        },
    }
    summary = pipeline.run_summary({"direct": {"sources": {"onclive": stats}}}, "ok")
    assert summary["sources"]["onclive"]["dropped"] == {"invalid": 1, "not_crc": 8}
    assert "leak.example" not in json.dumps(summary, ensure_ascii=False)


@pytest.mark.parametrize("dropped", [None, [1, 2], "not_crc", 5])
def test_a_dropped_value_that_is_not_a_dict_leaves_the_key_out(dropped: Any) -> None:
    stats = {"ok": True, "items": 0, "raw": 3, "dropped": dropped}
    summary = pipeline.run_summary({"direct": {"sources": {"onclive": stats}}}, "ok")
    assert "dropped" not in summary["sources"]["onclive"]


def test_the_summary_counts_floats_and_strings_as_no_count() -> None:
    stats = {"ok": True, "items": 0, "raw": 3, "dropped": {"invalid": 1.0, "not_crc": "2", "no_abstract": 3}}
    summary = pipeline.run_summary({"direct": {"sources": {"onclive": stats}}}, "ok")
    assert summary["sources"]["onclive"]["dropped"] == {"no_abstract": 3}


# --- the ADRs ---------------------------------------------------------------------------------------------------------


def test_adr_0048_records_the_dropped_counts() -> None:
    text = " ".join((ADR_DIR / "0048-newsroom-run-counts-and-staleness-alerts.md").read_text(encoding="utf-8").split())
    assert "## Dropped counts (#551)" in text
    assert "`invalid`, `not_crc`, `not_research`, `no_abstract`" in text
    assert "A source whose parser keeps no dropped counts has no `dropped` key" in text
    assert "an empty description is invalid" in text
    assert "a missing abstract stays the `no_abstract` content rule" in text
    assert "exact only when the response held no duplicates" in text


def test_adr_0050_records_the_filtered_kind_and_the_21_days() -> None:
    text = " ".join(
        (ADR_DIR / "0050-newsroom-source-freshness-and-liveness-alerts.md").read_text(encoding="utf-8").split()
    )
    assert "## Filtered, not stale (#551)" in text
    assert "`filtered`" in text and "logged at info level and never mailed" in text
    assert "onclive, targetedonc and prnewswire-health: 21 days" in text
