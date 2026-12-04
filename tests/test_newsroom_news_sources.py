"""Oncology trade news, press releases, Crossref online-first and the FDA fallback (fixtures copied from the real
feeds on 2026-12-04)."""

import gzip
import json
from datetime import UTC, datetime

import pytest
from newsroom.sources import (
    FRESH_ON_FIRST_POLL,
    INITIAL_SOURCES,
    REQUEST_HEADERS,
    WAYBACK_LATEST,
    FetchResult,
    UpstreamHTTPError,
    collect_sources,
    crossref_url,
    parse_crossref_works,
    parse_oncology_news_feed,
)

ONCLIVE = b"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>OncLive</title>
<item><title>&lt;![CDATA[FDA Grants Fast Track Designation to ARR-217 in R/R mCRC]]&gt;</title>
<link>https://www.onclive.com/view/fda-grants-fast-track-designation-to-arr-217-in-r-r-mcrc?utm_source=rss</link>
<description>&lt;![CDATA[The FDA has granted fast track designation to ARR-217 for relapsed/refractory metastatic
colorectal cancer.]]&gt;</description><pubDate>Thu, 03 Dec 2026 15:12:00 GMT</pubDate></item>
<item><title>&lt;![CDATA[FDA Accepts sBLAs for IV and Subcutaneous Pembrolizumab in Frontline dMMR Endometrial Cancer]]&gt;</title>
<link>https://www.onclive.com/view/fda-accepts-sblas-pembrolizumab-dmmr-endometrial</link>
<description>dMMR endometrial cancer</description><pubDate>Thu, 03 Dec 2026 14:00:00 GMT</pubDate></item>
<item><title>Lung Cancer Screening Uptake Rises</title><link>https://www.onclive.com/view/lung</link>
<description>Not colorectal at all.</description><pubDate>Thu, 03 Dec 2026 13:00:00 GMT</pubDate></item>
</channel></rss>"""

TARGETEDONC = b"""<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>FDA Grants Fast Track Designation to STC-1010 for First-Line MSS mCRC</title>
<link>https://www.targetedonc.com/view/stc-1010-fast-track-mss-metastatic-colorectal-cancer</link>
<description>Brenus Pharma</description><pubDate>Tue, 01 Dec 2026 18:00:00 GMT</pubDate></item>
<item><title>CheckMate 8HW: Lonardi on Final OS in MSI-H/dMMR mCRC</title>
<link>https://www.targetedonc.com/view/lonardi-final-checkmate-8hw</link><description>phase 3 trial</description>
<pubDate>Mon, 30 Nov 2026 18:00:00 GMT</pubDate></item>
</channel></rss>"""

CROSSREF = {
    "message": {
        "items": [
            {
                "DOI": "10.1038/S41591-026-04727-6",
                "title": [
                    "Cord-blood-derived natural killer cells plus cetuximab for ctDNA-positive molecular residual"
                    " disease in colorectal cancer: a phase 1 trial"
                ],
                "container-title": ["Nature Medicine"],
                "created": {"date-time": "2026-12-02T10:04:11Z"},
                "abstract": "<jats:p>Patients with colorectal cancer and ctDNA-positive MRD...</jats:p>",
            },
            {
                "DOI": "10.1016/x1",
                "title": ["Correspondence: colorectal cancer screening age"],
                "container-title": ["The Lancet"],
                "created": {"date-time": "2026-12-02T00:00:00Z"},
            },
            {
                "DOI": "10.1056/x2",
                "title": ["Adjuvant therapy in resected lung cancer: a randomized trial"],
                "container-title": ["New England Journal of Medicine"],
                "created": {"date-time": "2026-12-02T00:00:00Z"},
                "abstract": "<jats:p>NSCLC</jats:p>",
            },
        ]
    }
}

FDA_RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>FDA approves drug X for KRAS G12C colorectal cancer</title>
<link>https://www.fda.gov/drugs/resources-information-approved-drugs/fda-approves-x-crc</link>
<description>metastatic colorectal cancer</description><pubDate>Wed, 02 Dec 2026 15:00:00 EST</pubDate></item>
</channel></rss>"""


def _src(sid: str):
    return next(s for s in INITIAL_SOURCES if s.id == sid)


def test_new_sources_are_registered_polled_and_fresh_on_first_poll() -> None:
    for sid in ("onclive", "cancernetwork", "targetedonc", "prnewswire-health", "journals-online-first"):
        src = _src(sid)
        assert src.enabled and src.base_url.startswith("https://")
        assert sid in FRESH_ON_FIRST_POLL
    # The first six keep the baseline rule.
    assert "fda-oncology" not in FRESH_ON_FIRST_POLL
    assert "Mozilla/5.0" in REQUEST_HEADERS["User-Agent"]
    assert REQUEST_HEADERS["Accept"].startswith("text/html")


def test_trade_news_keeps_colorectal_items_only_and_reads_escaped_cdata() -> None:
    events = parse_oncology_news_feed(ONCLIVE, source_id="onclive", evidence_status="press_release")
    assert [e.title for e in events] == ["FDA Grants Fast Track Designation to ARR-217 in R/R mCRC"]
    ev = events[0]
    assert ev.event_type == "regulatory"
    assert ev.geography == "us"
    assert ev.published_at == "2026-12-03"
    assert "utm_source" not in ev.canonical_url
    # A designation story is a press release, not an approval.
    assert ev.raw_metadata["evidence_status"] == "press_release"


def test_trade_news_types_trials_and_designations() -> None:
    events = parse_oncology_news_feed(TARGETEDONC, source_id="targetedonc", evidence_status="press_release")
    by_title = {e.title: e for e in events}
    assert by_title["FDA Grants Fast Track Designation to STC-1010 for First-Line MSS mCRC"].event_type == "regulatory"
    assert len(events) == 2


def test_crossref_keeps_colorectal_research_and_drops_letters_and_other_cancers() -> None:
    events = parse_crossref_works(json.dumps(CROSSREF).encode())
    assert len(events) == 1
    ev = events[0]
    assert ev.canonical_url == "https://doi.org/10.1038/s41591-026-04727-6"
    assert ev.event_type == "trial"
    assert ev.published_at == "2026-12-02"
    assert ev.raw_metadata["evidence_status"] == "peer_reviewed"
    assert "Nature Medicine" in ev.title


def test_crossref_url_filters_the_journals_and_recent_days() -> None:
    url = crossref_url(datetime(2026, 12, 4, 0, 0, tzinfo=UTC))
    assert url.startswith("https://api.crossref.org/works?")
    assert "from-created-date%3A2026-12-01" in url
    assert "issn%3A1546-170X" in url or "issn%3A1078-8956" in url


def test_fda_falls_back_to_the_archived_feed_when_fda_refuses() -> None:
    fda = _src("fda-oncology")
    asked: list[str] = []

    def fetch(url: str) -> FetchResult:
        asked.append(url)
        if url.startswith("https://www.fda.gov/"):
            raise UpstreamHTTPError(401, url)
        if url == WAYBACK_LATEST + fda.base_url:
            return FetchResult(url, 200, gzip.compress(FDA_RSS))
        raise UpstreamHTTPError(404, url)

    events, health = collect_sources((fda,), fetcher=fetch)
    assert health[0].ok
    assert [e.title for e in events] == ["FDA approves drug X for KRAS G12C colorectal cancer"]
    assert WAYBACK_LATEST + fda.base_url in asked


def test_fda_fails_only_when_every_feed_and_archive_fails() -> None:
    fda = _src("fda-oncology")

    def fetch(url: str) -> FetchResult:
        raise UpstreamHTTPError(401, url)

    events, health = collect_sources((fda,), fetcher=fetch)
    assert events == []
    assert not health[0].ok
    assert "401" in (health[0].last_error or "")


@pytest.mark.parametrize("sid", ["onclive", "targetedonc"])
def test_news_sources_dispatch_to_the_news_parser(sid: str) -> None:
    body = ONCLIVE if sid == "onclive" else TARGETEDONC

    def fetch(url: str) -> FetchResult:
        return FetchResult(url, 200, body)

    events, health = collect_sources((_src(sid),), fetcher=fetch)
    assert health[0].ok and health[0].items_collected == len(events) > 0
    assert all(e.source_id == sid for e in events)
