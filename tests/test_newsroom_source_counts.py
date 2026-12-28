"""#452: each direct source reports how many items its response held before any filter (raw) beside the ones its parser
kept (parsed), so a quiet source tells an empty feed from a feed whose items were all filtered out. Fake fetchers and a
fake connection only: no network, no database."""

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import newsroom.pipeline as pipeline
import pytest
from newsroom.pipeline import collect_direct
from newsroom.sources import (
    INITIAL_SOURCES,
    FetchResult,
    SourceHealth,
    Tally,
    UpstreamHTTPError,
    collect_sources,
    error_kind,
    parse_clinicaltrials_v2,
    parse_crossref_works,
    parse_fda_oncology_feed,
    parse_oncology_news_feed,
    parse_regulatory_watch_findings,
    parse_society_rss_or_html,
    parse_tscrs_news,
)

from test_newsroom_candidate_age import FakeConn
from test_newsroom_sources import TSCRS_ITEMS, TSCRS_LIST

NOW = datetime(2026, 12, 12, 3, 0, tzinfo=UTC)
PUB = "Fri, 11 Dec 2026 10:00:00 GMT"
CRC_TITLE = "FDA Grants Fast Track Designation to ARR-217 in Metastatic Colorectal Cancer"
SECRET = "外洩標題 https://leak.example/a?token=abc123"


def _src(sid: str) -> Any:
    return replace(next(s for s in INITIAL_SOURCES if s.id == sid), enabled=True)


def _rss(items: list[tuple[str, str, str]]) -> bytes:
    body = "".join(
        f"<item><title>{title}</title><link>{link}</link><description>{desc}</description><pubDate>{PUB}</pubDate></item>"
        for title, link, desc in items
    )
    return f'<?xml version="1.0"?><rss version="2.0"><channel>{body}</channel></rss>'.encode()


def _news_feed(host: str) -> bytes:
    """Twenty items, one of them about colorectal cancer."""
    other = [
        (f"Lung Cancer Screening Update {i}", f"https://{host}/view/lung-{i}", "Not the bowel.") for i in range(19)
    ]
    return _rss([*other, (CRC_TITLE, f"https://{host}/view/arr-217", "mCRC")])


def _only(source_id: str, fetch: Any, **kwargs: Any) -> SourceHealth:
    _, health = collect_sources((_src(source_id),), fetcher=fetch, **kwargs)
    (h,) = health
    return h


def _answer(body: bytes) -> Any:
    return lambda url: FetchResult(url=url, status=200, body=body)


def _no_drops() -> dict[str, int]:
    """The dropped counts a #551 parser's tally starts with."""
    return {"dropped_invalid": 0, "dropped_not_crc": 0, "dropped_not_research": 0, "dropped_no_abstract": 0}


# --- per source: raw vs parsed ----------------------------------------------------------------------------------------


@pytest.mark.parametrize(("sid", "host"), [("onclive", "www.onclive.com"), ("prnewswire-health", "www.prnewswire.com")])
def test_a_news_or_press_release_feed_of_twenty_with_one_colorectal_item_is_raw_20_parsed_1(
    sid: str, host: str
) -> None:
    body = _news_feed(host)
    tally: Tally = {}
    assert len(parse_oncology_news_feed(body, source_id=sid, evidence_status="press_release", tally=tally)) == 1
    # #551: the parser also counts the items each filter dropped.
    assert tally == {"raw": 20, **_no_drops(), "dropped_not_crc": 19}

    h = _only(sid, _answer(body))
    assert (h.ok, h.items_raw, h.items_collected) == (True, 20, 1)


def test_items_without_a_title_or_an_https_link_count_as_raw_but_are_not_parsed() -> None:
    body = _rss(
        [
            (CRC_TITLE, "https://www.onclive.com/view/kept", "mCRC"),
            ("Colorectal Cancer Story Behind Plain HTTP", "http://www.onclive.com/view/http", "mCRC"),
            ("", "https://www.onclive.com/view/untitled", "colorectal cancer"),
        ]
    )
    h = _only("onclive", _answer(body))
    assert (h.items_raw, h.items_collected) == (3, 1)
    # #551: both count as invalid, not as off topic, although both name colorectal cancer.
    assert h.items_dropped == {"invalid": 2, "not_crc": 0, "not_research": 0, "no_abstract": 0}


def test_a_parser_called_without_a_tally_returns_the_same_events() -> None:
    body = _news_feed("www.onclive.com")
    plain = parse_oncology_news_feed(body, source_id="onclive", evidence_status="press_release")
    assert plain == parse_oncology_news_feed(body, source_id="onclive", evidence_status="press_release", tally={})


def _fda_feed(count: int, *, crc_link: str = "http://www.fda.gov/news/crc-approval") -> bytes:
    other = [
        (f"FDA approves drug {i} for lung cancer", f"http://www.fda.gov/news/lung-{i}", "lung") for i in range(count)
    ]
    return _rss([*other, ("FDA approves drug for metastatic colorectal cancer", crc_link, "colorectal")])


def _fda_fetch(drugs: bytes | int, press: bytes | int) -> Any:
    fda = _src("fda-oncology")
    pages = {fda.base_url: drugs, fda.extra_urls[0]: press}

    def fetch(url: str) -> FetchResult:
        answer = pages[url]
        if isinstance(answer, int):
            raise UpstreamHTTPError(answer, url)
        return FetchResult(url=url, status=200, body=answer)

    return fetch


def test_fda_raw_adds_up_both_feeds_and_parsed_is_the_deduplicated_colorectal_items() -> None:
    # The same approval in both feeds: two raw items, one parsed event.
    tally: Tally = {}
    assert len(parse_fda_oncology_feed(_fda_feed(4), tally=tally)) == 1 and tally == {"raw": 5}
    h = _only("fda-oncology", _fda_fetch(_fda_feed(4), _fda_feed(2)))
    assert (h.ok, h.items_raw, h.items_collected) == (True, 5 + 3, 1)


@pytest.mark.parametrize(("failed", "raw"), [("drugs", 3), ("press", 5)])
def test_fda_raw_leaves_out_a_feed_that_failed(failed: str, raw: int) -> None:
    drugs = 500 if failed == "drugs" else _fda_feed(4)
    press = 500 if failed == "press" else _fda_feed(2)
    h = _only("fda-oncology", _fda_fetch(drugs, press))
    assert (h.ok, h.items_raw, h.items_collected) == (True, raw, 1)


def test_fda_with_both_feeds_failing_is_raw_0() -> None:
    h = _only("fda-oncology", _fda_fetch(500, 403))
    assert (h.ok, h.items_raw, h.items_collected) == (False, 0, 0)


def _study(nct: str | None, title: str, status: str, *, results: bool = False) -> dict[str, Any]:
    return {
        "protocolSection": {
            "identificationModule": {"nctId": nct, "briefTitle": title},
            "statusModule": {"overallStatus": status, "lastUpdatePostDateStruct": {"date": "2026-12-10"}},
        },
        "hasResults": results,
    }


CTGOV = json.dumps(
    {
        "studies": [
            _study("NCT00000001", "Colorectal Cancer Trial A", "COMPLETED", results=True),
            _study("NCT00000002", "Rectal Cancer Trial B", "TERMINATED"),
            _study("NCT00000003", "Colorectal Cancer Trial C", "RECRUITING"),
            _study("NCT00000004", "Lung Cancer Trial D", "TERMINATED"),
            _study(None, "Colorectal Cancer Trial Without An Id", "TERMINATED"),
        ]
    }
).encode()


def test_clinicaltrials_raw_is_every_study_and_parsed_only_the_newsworthy_colorectal_milestones() -> None:
    tally: Tally = {}
    assert len(parse_clinicaltrials_v2(CTGOV, tally=tally)) == 4 and tally == {"raw": 5}
    h = _only("clinicaltrials-gov", _answer(CTGOV))
    assert (h.ok, h.items_raw, h.items_collected) == (True, 5, 2)


def _work(doi: str | None, title: str, abstract: str = "") -> dict[str, Any]:
    return {
        "DOI": doi,
        "title": [title],
        "abstract": abstract,
        "container-title": ["Journal of Clinical Oncology"],
        "created": {"date-time": "2026-12-10T00:00:00Z"},
    }


CROSSREF = {
    "message": {
        "items": [
            _work("10.1000/crc-1", "Randomized trial of adjuvant therapy in colorectal cancer", "Stage III colon."),
            _work("10.1000/crc-2", "Correction to: colorectal cancer cohort study"),
            _work("10.1000/lung-1", "Randomized trial in lung cancer", "Lung."),
            _work(None, "Randomized trial of colorectal cancer screening", "Colon."),
        ]
    }
}


def test_crossref_raw_is_every_work_and_parsed_the_colorectal_research() -> None:
    body = json.dumps(CROSSREF).encode()
    tally: Tally = {}
    assert len(parse_crossref_works(body, tally=tally)) == 1
    # #551: the correction, the lung trial and the work without a DOI, one reason each.
    assert tally == {"raw": 4, **_no_drops(), "dropped_invalid": 1, "dropped_not_crc": 1, "dropped_not_research": 1}
    h = _only("journals-online-first", _answer(body))
    assert (h.ok, h.items_raw, h.items_collected) == (True, 4, 1)


SOCIETY_RSS = (
    b'<?xml version="1.0"?><rss version="2.0"><channel>'
    b"<item><title>ASCRS guideline for rectal cancer</title><link>https://fascrs.org/news/a</link></item>"
    b"<item><title>Annual meeting registration</title><link>/news/b</link></item>"
    b"<item><title>An item without a link</title></item>"
    b"</channel></rss>"
)
SOCIETY_ATOM = (
    b'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom">'
    b'<entry><title>ERAS colorectal guideline</title><link href="https://erassociety.org/g/1"/></entry>'
    b'<entry><title></title><link href="https://erassociety.org/g/2"/></entry>'
    b"</feed>"
)
SOCIETY_HTML = (
    b"<html><body>"
    b'<a href="/guidelines/colorectal">ERAS Colorectal Guideline 2026</a>'
    b'<a href="#top">Back to the top of the page</a>'
    b'<a href="mailto:office@erassociety.org">Write to the society office</a>'
    b'<a href="/about">About</a>'
    b'<a href="/shop">Shop membership merchandise</a>'
    b"</body></html>"
)


@pytest.mark.parametrize(
    ("sid", "body", "raw", "parsed"),
    [("ascrs-escp", SOCIETY_RSS, 3, 2), ("eras-esge", SOCIETY_ATOM, 2, 1), ("eras-esge", SOCIETY_HTML, 5, 1)],
    ids=["rss", "atom", "html-anchors"],
)
def test_a_society_page_counts_every_item_or_anchor_as_raw(sid: str, body: bytes, raw: int, parsed: int) -> None:
    src = _src(sid)
    tally: Tally = {}
    events = parse_society_rss_or_html(
        body, source_id=sid, base_url=src.base_url, geography=src.geography, default_domain="endoscopy", tally=tally
    )
    assert (tally, len(events)) == ({"raw": raw}, parsed)
    h = _only(sid, _answer(body))
    assert (h.ok, h.items_raw, h.items_collected) == (True, raw, parsed)


def _tscrs_fetch(items: list[Any]) -> Any:
    def fetch(url: str) -> FetchResult:
        if url == _src("tw-crs-society").base_url:
            return FetchResult(url=url, status=200, body=TSCRS_LIST)
        script = (
            "const x=1;" if "0f0f0f" in url else f"const App={{setup(){{const listArr=reactive({json.dumps(items)});"
        )
        return FetchResult(url=url, status=200, body=script.encode())

    return fetch


def test_tscrs_raw_is_every_list_entry_and_parsed_the_colorectal_ones() -> None:
    # Four entries (exam results and a relayed notice among them) and one that is not an entry at all.
    items = [*TSCRS_ITEMS, "not an entry"]
    tally: Tally = {}
    src = _src("tw-crs-society")
    assert len(parse_tscrs_news(TSCRS_LIST, base_url=src.base_url, fetch=_tscrs_fetch(items), tally=tally)) == 2
    assert tally == {"raw": 4}
    h = _only("tw-crs-society", _tscrs_fetch(items))
    assert (h.ok, h.items_raw, h.items_collected) == (True, 4, 2)


@pytest.mark.parametrize(
    ("findings", "raw", "parsed"),
    [
        ([], 0, 0),
        (
            [
                SimpleNamespace(title="健保給付修訂：大腸直腸癌", body="https://info.nhi.gov.tw/x"),
                SimpleNamespace(title="", body="no title"),
            ],
            2,
            1,
        ),
    ],  # fmt: skip
    ids=["empty", "one-without-title"],
)
def test_regulatory_findings_count_every_finding_as_raw(findings: list[Any], raw: int, parsed: int) -> None:
    tally: Tally = {}
    assert len(parse_regulatory_watch_findings(findings, tally=tally)) == parsed and tally == {"raw": raw}

    def no_fetch(url: str) -> FetchResult:
        raise AssertionError("the regulatory source fetches nothing")

    h = _only("tw-nhi-tfda", no_fetch, regulatory_findings_fn=lambda: findings)
    assert (h.ok, h.items_raw, h.items_collected) == (True, raw, parsed)


# --- failures and not-modified ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("sid", ["onclive", "clinicaltrials-gov", "journals-online-first", "eras-esge"])
def test_a_source_that_cannot_be_fetched_is_raw_0(sid: str) -> None:
    def fail(url: str) -> FetchResult:
        raise OSError("upstream HTTP 503")

    h = _only(sid, fail)
    assert (h.ok, h.items_raw, h.items_collected) == (False, 0, 0)


@pytest.mark.parametrize(
    ("sid", "body"),
    [
        ("journals-online-first", json.dumps({"message": {"items": [CROSSREF["message"]["items"][0], "junk"]}})),
        ("clinicaltrials-gov", json.dumps({"studies": [_study("NCT00000001", "Colorectal A", "TERMINATED"), "junk"]})),
    ],
    ids=["crossref", "clinicaltrials"],
)
def test_a_parser_that_counted_its_items_and_then_raised_reports_raw_0(sid: str, body: str) -> None:
    h = _only(sid, _answer(body.encode()))
    assert not h.ok and (h.items_raw, h.items_collected) == (0, 0)


@pytest.mark.parametrize("sid", ["clinicaltrials-gov", "eras-esge", "ascrs-escp"])
def test_a_not_modified_answer_is_fetched_with_raw_0(sid: str) -> None:
    def not_modified(url: str) -> FetchResult:
        return FetchResult(url=url, status=304, body=b"", not_modified=True)

    h = _only(sid, not_modified)
    assert (h.ok, h.items_raw, h.items_collected) == (True, 0, 0)


# --- collect_direct and the run summary -------------------------------------------------------------------------------

OLD_SOURCE_KEYS = {"fetched", "parsed", "new", "baseline", "known", "stale", "undated", "undated_allowed", "future"}


@pytest.fixture
def no_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "sync_source_registry", lambda conn: 0)
    monkeypatch.setattr(pipeline, "load_existing_stories", lambda conn, today: [])


@pytest.mark.usefixtures("no_database")
def test_raw_travels_from_the_collector_through_collect_direct_into_the_run_summary() -> None:
    sources = (_src("onclive"), _src("clinicaltrials-gov"), _src("fda-oncology"))
    fda = _src("fda-oncology")

    def fetch(url: str) -> FetchResult:
        if url in (fda.base_url, *fda.extra_urls):
            raise UpstreamHTTPError(500, url)
        body = _news_feed("www.onclive.com") if "onclive" in url else CTGOV
        return FetchResult(url=url, status=200, body=body)

    direct = collect_direct(FakeConn(), lambda: collect_sources(sources, fetcher=fetch), NOW.date(), NOW)
    assert direct["sources"]["onclive"]["raw"] == 20 and direct["sources"]["onclive"]["items"] == 1
    summary = pipeline.run_summary({"direct": direct}, "partial")
    assert summary["sources"]["onclive"] == {
        "fetched": 1, "raw": 20, "parsed": 1, "new": 1, "baseline": 0, "known": 0, "stale": 0, "undated": 0,
        "undated_allowed": 0, "future": 0,
        "dropped": {"invalid": 0, "not_crc": 19, "not_research": 0, "no_abstract": 0},
    }  # fmt: skip
    assert summary["sources"]["clinicaltrials-gov"]["raw"] == 5
    assert summary["sources"]["clinicaltrials-gov"]["parsed"] == 2
    assert summary["sources"]["fda-oncology"] == {
        **dict.fromkeys(["fetched", "raw", *sorted(OLD_SOURCE_KEYS - {"fetched"})], 0),
        "error_kind": "RuntimeError",  # #632: both FDA feeds failed; the kind of failure, never its text
    }
    for sid, counts in summary["sources"].items():
        # #551: only onclive's parser counts its drops; the others have no dropped key.
        extra = {"dropped"} if sid == "onclive" else {"error_kind"} if sid == "fda-oncology" else set()
        assert set(counts) == OLD_SOURCE_KEYS | {"raw"} | extra
        assert counts["raw"] >= counts["parsed"]
    assert summary["sources_fetched"] == 2 and summary["sources_with_items"] == 2
    text = json.dumps(summary, ensure_ascii=False)
    for leaked in ("http", "Colorectal", "Lung", "HTTP 500", "NCT0"):
        assert leaked not in text


@pytest.mark.usefixtures("no_database")
def test_collect_direct_keeps_raw_apart_from_items_and_never_below_them() -> None:
    def collect() -> tuple[list[Any], list[SourceHealth]]:
        return [], [
            SourceHealth(source_id="onclive", ok=True, items_collected=0, items_raw=20),
            # A collector that does not count raw items (an older one, or a fake) reports its kept items as raw.
            SourceHealth(source_id="targetedonc", ok=True, items_collected=3),
            SourceHealth(source_id="fda-oncology", ok=False, last_error=SECRET),
        ]

    direct = collect_direct(FakeConn(), collect, NOW.date(), NOW)
    assert {sid: (s["raw"], s["items"]) for sid, s in direct["sources"].items()} == {
        "onclive": (20, 0),
        "targetedonc": (3, 3),
        "fda-oncology": (0, 0),
    }
    summary = pipeline.run_summary({"direct": direct}, "partial")
    assert {sid: (s["fetched"], s["raw"], s["parsed"]) for sid, s in summary["sources"].items()} == {
        "fda-oncology": (0, 0, 0),
        "onclive": (1, 20, 0),
        "targetedonc": (1, 3, 3),
    }
    # A source whose items were all filtered out is fetched but has no items.
    assert summary["sources_fetched"] == 2 and summary["sources_with_items"] == 1
    assert "leak.example" not in json.dumps(summary, ensure_ascii=False)


def test_the_summary_adds_raw_beside_parsed_and_keeps_parsed_as_the_filtered_count() -> None:
    out = {
        "direct": {
            "sources": {
                "onclive": {"ok": True, "items": 1, "raw": 20, "new": 1},
                "targetedonc": {"ok": True, "items": 0, "raw": 7},
                "prnewswire-health": {"ok": True, "items": 0, "raw": 0},
            }
        }
    }
    summary = pipeline.run_summary(out, "ok")
    assert {sid: (s["raw"], s["parsed"]) for sid, s in summary["sources"].items()} == {
        "onclive": (20, 1),
        "prnewswire-health": (0, 0),
        "targetedonc": (7, 0),
    }
    for counts in summary["sources"].values():
        assert set(counts) == OLD_SOURCE_KEYS | {"raw"}
    # sources_with_items still counts parsed items: targetedonc listed 7 and kept none.
    assert summary["sources_fetched"] == 3 and summary["sources_with_items"] == 1


@pytest.mark.parametrize("raw", ["20", -1, True, 1.5, None, [3], {"n": 3}])
def test_a_raw_count_that_is_not_a_non_negative_int_reads_as_0(raw: Any) -> None:
    summary = pipeline.run_summary({"direct": {"sources": {"onclive": {"ok": True, "items": 0, "raw": raw}}}}, "ok")
    assert summary["sources"]["onclive"]["raw"] == 0


def test_a_missing_raw_count_reads_as_0() -> None:
    summary = pipeline.run_summary({"direct": {"sources": {"onclive": {"ok": True}}}}, "ok")
    assert summary["sources"]["onclive"]["raw"] == 0 and summary["sources"]["onclive"]["parsed"] == 0


def test_the_summary_carries_no_title_url_or_error_text_beside_raw() -> None:
    out = {
        "direct": {
            "sources": {
                "onclive": {"ok": True, "items": 1, "raw": 20, "title": SECRET, "url": SECRET},
                "fda-oncology": {"ok": False, "items": 0, "raw": 0, "error": f"HTTP 403 {SECRET}"},
            },
            "failed": ["fda-oncology"],
        }
    }
    summary = pipeline.run_summary(out, "partial")
    text = json.dumps(summary, ensure_ascii=False)
    for leaked in ("外洩標題", "leak.example", "token=abc123", "http", "HTTP 403"):
        assert leaked not in text
    for counts in summary["sources"].values():
        assert set(counts) == OLD_SOURCE_KEYS | {"raw"}
        assert all(isinstance(v, int) for v in counts.values())


def test_the_adr_notes_the_html_raw_count_and_the_missing_raw_key_of_older_rows() -> None:
    """Quincy's L-1 and L-2 from the #527 review, recorded on #523: the ADR must keep both caveats (#523)."""
    adr = (
        Path(__file__).resolve().parent.parent / "docs/adr/0048-newsroom-run-counts-and-staleness-alerts.md"
    ).read_text(encoding="utf-8")
    text = " ".join(adr.split())
    assert "The raw count of an HTML source (ascrs-escp, eras-esge) is the number of anchors on the page" in text
    assert "cannot be compared across sources and must not be used on its own as an alert threshold" in text
    assert "Summary rows written before #452 have no `raw` key, which reads as 0 today" in text
    assert "must return NULL when the key is missing, kept apart from 0" in text


# --- error_kind (#632) ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("exc", "kind"),
    [
        (UpstreamHTTPError(403, "https://leak.example/a"), "status_403"),
        (OSError("upstream HTTP 503 from https://leak.example/a"), "status_503"),
        (TimeoutError("timed out"), "TimeoutError"),
        (ConnectionResetError(54, "reset by peer"), "ConnectionResetError"),
        (ValueError("TSCRS news data not found in the list page scripts"), "ValueError"),
    ],
)
def test_error_kind_names_the_failure_without_its_text(exc: BaseException, kind: str) -> None:
    assert error_kind(exc) == kind


def test_a_failing_tscrs_list_page_reports_its_kind_in_the_summary_and_no_text() -> None:
    def fetch(url: str) -> FetchResult:
        raise TimeoutError(f"timed out reading {url} {SECRET}")

    h = _only("tw-crs-society", fetch)
    assert (h.ok, h.error_kind) == (False, "TimeoutError")
    direct = {"sources": {"tw-crs-society": {"ok": False, "items": 0, "raw": 0, "error": h.last_error,
                                             "error_kind": h.error_kind}}}  # fmt: skip
    summary = pipeline.run_summary({"direct": direct}, "partial")
    assert summary["sources"]["tw-crs-society"]["error_kind"] == "TimeoutError"
    text = json.dumps(summary, ensure_ascii=False)
    assert "leak.example" not in text and "timed out" not in text


@pytest.mark.parametrize("kind", ["timed out at https://x", "", None, 7, "a" * 65, "TimeoutError\n"])
def test_the_summary_drops_an_error_kind_that_is_not_a_bare_name(kind: Any) -> None:
    direct = {"sources": {"tw-crs-society": {"ok": False, "error_kind": kind}}}
    assert "error_kind" not in pipeline.run_summary({"direct": direct}, "partial")["sources"]["tw-crs-society"]


def test_a_fetched_source_never_carries_an_error_kind() -> None:
    direct = {"sources": {"onclive": {"ok": True, "items": 1, "raw": 1, "error_kind": "TimeoutError"}}}
    assert "error_kind" not in pipeline.run_summary({"direct": direct}, "ok")["sources"]["onclive"]
