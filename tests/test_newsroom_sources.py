"""Tests for N2 #287: 6 initial direct sources, SSRF defense, deterministic dedup, and fault isolation."""

import json
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

import pytest
from newsroom.sources import (
    INITIAL_SOURCES,
    CandidateEvent,
    FetchResult,
    ResponseTooLargeError,
    SourceDefinition,
    SSRFFetchError,
    _https_fda_link,
    _parse_iso_date,
    canonicalize_url,
    collect_sources,
    deduplicate_events,
    make_dedup_key,
    parse_clinicaltrials_v2,
    parse_crossref_works,
    parse_fda_oncology_feed,
    parse_oncology_news_feed,
    parse_regulatory_watch_findings,
    parse_society_rss_or_html,
    parse_tscrs_news,
    safe_fetch,
    validate_safe_url,
)


def _public_resolver(host: str, _port: int) -> list[str]:
    if host == "metadata.internal":
        return ["169.254.169.254"]
    if host == "private.corp":
        return ["10.0.1.5"]
    if host == "localhost.evil":
        return ["127.0.0.1"]
    return ["93.184.216.34"]


def test_initial_six_sources_have_terms_and_five_are_polled() -> None:
    ids = [s.id for s in INITIAL_SOURCES]
    assert ids == [
        "tw-nhi-tfda",
        "fda-oncology",
        "ascrs-escp",
        "clinicaltrials-gov",
        "tw-crs-society",
        "eras-esge",
        "onclive",
        "cancernetwork",
        "targetedonc",
        "prnewswire-health",
        "journals-online-first",
    ]
    for src in INITIAL_SOURCES:
        assert src.base_url.startswith("https://")
        assert src.terms_reviewed_at >= "2026-11-27"
        # N15: NHI/TFDA candidates come from the regulatory watch job; the other five are polled.
        assert src.enabled is (src.id != "tw-nhi-tfda")


def test_ssrf_blocks_non_https_private_metadata_and_redirect_to_metadata() -> None:
    for bad_url in (
        "http://www.fda.gov/drugs",
        "file:///etc/passwd",
        "https://127.0.0.1/admin",
        "https://169.254.169.254/latest/meta-data/",
        "https://[::1]/secret",
        "https://metadata.internal/token",
        "https://private.corp/db",
        "https://localhost.evil/api",
        "https://user:pass@example.com/",
    ):
        with pytest.raises(SSRFFetchError):
            validate_safe_url(bad_url, resolver=_public_resolver)

    # Redirect hop to AWS/GCP cloud metadata IP must be blocked before opening hop 2.
    def redirect_to_metadata(_parsed, _headers, _timeout):
        return 302, {"Location": "https://169.254.169.254/computeMetadata/v1/"}, b""

    with pytest.raises(SSRFFetchError, match="blocked private/metadata IP"):
        safe_fetch("https://example.com/start", resolver=_public_resolver, opener=redirect_to_metadata)

    # Response size limit must abort oversized bodies.
    def oversized(_parsed, _headers, _timeout):
        return 200, {"Content-Type": "text/plain"}, b"x" * 2048

    with pytest.raises(ResponseTooLargeError):
        safe_fetch("https://example.com/big", max_bytes=1024, resolver=_public_resolver, opener=oversized)


def test_six_source_adapters_parse_fixtures_and_filter_noise() -> None:
    # 1. Taiwan NHI / TFDA bridge from regulatory_watch.Finding
    @dataclass
    class FakeFinding:
        title: str
        body: str

    reg_events = parse_regulatory_watch_findings(
        [
            FakeFinding(
                title="[G5 監測] 健保給付規定 9.134. 有新版 20261201",
                body="PDF: https://info.nhi.gov.tw/api/INAE3000/INAE3000S01/getPDF?DurgFileName=9.134._20261201.pdf",
            )
        ]
    )
    assert len(reg_events) == 1
    assert reg_events[0].geography == "taiwan"
    assert reg_events[0].milestone_stage == "nhi_clause_update"

    # 2. FDA Oncology RSS keeps CRC, filters out non-CRC lung cancer
    fda_xml = b"""<?xml version="1.0"?>
    <rss><channel>
      <item>
        <title>FDA approves encorafenib combination for BRAF V600E metastatic colorectal cancer</title>
        <link>https://www.fda.gov/drugs/mcrc-2026?utm_source=rss</link>
        <pubDate>Thu, 26 Nov 2026 00:00:00 GMT</pubDate>
        <description>First-line mCRC approval.</description>
      </item>
      <item>
        <title>FDA approves osimertinib for non-small cell lung cancer</title>
        <link>https://www.fda.gov/drugs/nsclc-2026</link>
        <pubDate>Thu, 26 Nov 2026 00:00:00 GMT</pubDate>
        <description>NSCLC indication.</description>
      </item>
    </channel></rss>"""
    fda_events = parse_fda_oncology_feed(fda_xml)
    assert len(fda_events) == 1
    assert fda_events[0].canonical_url == "https://www.fda.gov/drugs/mcrc-2026"

    # 3. ClinicalTrials.gov v2 keeps substantive results & skips routine admin metadata edit
    ct_payload = json.dumps(
        {
            "studies": [
                {
                    "hasResults": True,
                    "protocolSection": {
                        "identificationModule": {"nctId": "NCT04607421", "briefTitle": "BREAKWATER mCRC"},
                        "statusModule": {
                            "overallStatus": "ACTIVE_NOT_RECRUITING",
                            "resultsFirstPostDateStruct": {"date": "2026-11-20"},
                        },
                    },
                },
                {
                    "hasResults": False,
                    "protocolSection": {
                        "identificationModule": {"nctId": "NCT00000002", "briefTitle": "Admin edit trial"},
                        "statusModule": {
                            "overallStatus": "RECRUITING",
                            "lastUpdatePostDateStruct": {"date": "2026-11-25"},
                        },
                    },
                },
            ]
        }
    ).encode()
    ct_events = parse_clinicaltrials_v2(
        ct_payload,
        previous_states={"NCT00000002": {"overallStatus": "RECRUITING", "hasResults": False}},
    )
    assert [e.external_id for e in ct_events] == ["NCT04607421"]
    assert ct_events[0].milestone_stage == "primary_results"

    # 4-6. ASCRS/ESCP, TSCRS (crs.org.tw), ERAS/ESGE
    eras_html = b"""<html><body>
      <a href="/guidelines/colorectal-2026/">Updated ERAS Colorectal Surgery Guideline 2026</a>
      <a href="/guidelines/esd-2026/">ESGE Colorectal ESD Consensus Update</a>
    </body></html>"""
    eras_events = parse_society_rss_or_html(
        eras_html,
        source_id="eras-esge",
        base_url="https://erassociety.org/guidelines/",
        geography="eu",
        default_domain="perioperative-care-nutrition",
    )
    assert len(eras_events) == 2
    assert {e.primary_domain_hint for e in eras_events} == {"perioperative-care-nutrition", "endoscopy"}

    tscrs_html = (
        '<html><body><a href="/news/annual-2026">2026 大腸直腸外科醫學會年會最新指引公告</a></body></html>'.encode()
    )
    tscrs_events = parse_society_rss_or_html(
        tscrs_html,
        source_id="tw-crs-society",
        base_url="https://www.crs.org.tw/",
        geography="taiwan",
        default_domain="colorectal-oncology",
    )
    assert len(tscrs_events) == 1
    assert tscrs_events[0].geography == "taiwan"


def _crc_fda_item(link: str) -> bytes:
    return f"""<?xml version="1.0"?><rss version="2.0"><channel><item>
<title>FDA approves a therapy for metastatic colorectal cancer</title><link>{escape(link)}</link>
<description>mCRC approval.</description><pubDate>Mon, 19 Oct 2026 12:00:00 EDT</pubDate>
</item></channel></rss>""".encode()


# #452: both FDA feeds list every item as http://www.fda.gov/..., so only that exact host is upgraded to https.
@pytest.mark.parametrize(
    ("link", "expected"),
    [
        ("http://www.fda.gov/x", "https://www.fda.gov/x"),  # upgraded
        ("http://www.FDA.gov/x", "https://www.fda.gov/x"),  # upgraded: hostname is case-insensitive
        ("http://www.fda.gov:80/x", "https://www.fda.gov/x"),  # upgraded: default port dropped
        ("http://www.fda.gov/x?b=2&a=1", "https://www.fda.gov/x?b=2&a=1"),  # upgraded, query kept
        ("http://www.fda.gov.evil.com/x", None),  # dropped: hostname is www.fda.gov.evil.com
        ("http://fda.gov.evil.com/x", None),  # dropped: hostname is fda.gov.evil.com
        ("http://evilfda.gov/x", None),  # dropped: suffix match is not www.fda.gov
        ("http://www.fda.gov@evil.com/x", None),  # dropped: userinfo + host is evil.com
        ("http://fda.gov@evil.com/x", None),  # dropped: hostname is evil.com, and it has userinfo
        ("http://www.fda.gov:8080/x", None),  # dropped: non-default port
        ("http://www.fda.gov:abc/x", None),  # dropped: unparseable port
        ("http://user@www.fda.gov/x", None),  # dropped: userinfo
        ("http://user:pw@www.fda.gov/x", None),  # dropped: userinfo with password
        ("http://example.com/x", None),  # dropped: other host
        ("http://fda.gov/x", None),  # dropped: bare fda.gov is not www.fda.gov
        ("ftp://www.fda.gov/x", None),  # dropped: not http/https
        ("javascript:alert(1)", None),  # dropped: non-http scheme
        ("data:text/html,x", None),  # dropped: non-http scheme
        ("//www.fda.gov/x", None),  # dropped: scheme-relative URL
        ("www.fda.gov/x", None),  # dropped: no scheme
        ("https://www.fda.gov/drugs/x?utm_source=rss", "https://www.fda.gov/drugs/x?utm_source=rss"),  # https kept
        ("HTTPS://www.fda.gov/drugs/x?utm_source=rss", "https://www.fda.gov/drugs/x?utm_source=rss"),  # uppercase HTTPS
        ("HTTPS://www.FDA.gov:443/x", "https://www.fda.gov/x"),  # uppercase HTTPS + default port
        ("https://www.fda.gov:8443/x", None),  # dropped: non-default https port
        ("https://www.fda.gov:80/x", None),  # dropped: http port on https
        ("https://example.com/x", None),  # dropped: https now checks host (#454 / #443)
        ("https://www.fda.gov@evil.com/x", None),  # dropped: https userinfo + wrong host
        ("https://user@www.fda.gov/x", None),  # dropped: https userinfo
        ("https://user:pw@www.fda.gov/x", None),  # dropped: https userinfo with password
    ],
)
def test_fda_feed_links_upgrade_only_plain_http_www_fda_gov(link: str, expected: str | None) -> None:
    assert _https_fda_link(link) == expected
    events = parse_fda_oncology_feed(_crc_fda_item(link))
    if expected is None:
        assert events == []
    else:
        assert [e.canonical_url for e in events] == [canonicalize_url(expected)]


FDA_FIXTURES = Path(__file__).parent / "fixtures" / "fda"


def test_real_fda_press_releases_excerpt_yields_only_the_rectal_cancer_approval() -> None:
    # Excerpt of the real press-releases feed (#452): every link is http://www.fda.gov/..., and the four other
    # cancer approvals (brain, breast, head and neck, bladder) are not colorectal, so they must still be filtered.
    events = parse_fda_oncology_feed((FDA_FIXTURES / "press-releases-excerpt.xml").read_bytes())

    assert len(events) == 1
    ev = events[0]
    assert ev.title.startswith("FDA Approves Immunotherapy That May Allow Certain Patients with Rectal Cancer")
    assert ev.canonical_url.startswith("https://www.fda.gov/")
    assert ev.canonical_url == (
        "https://www.fda.gov/news-events/press-announcements/"
        "fda-approves-immunotherapy-may-allow-certain-patients-rectal-cancer-avoid-chemotherapy-radiation-and"
    )
    assert (ev.event_type, ev.milestone_stage) == ("regulatory", "approval")
    # #455: the feed's "Mon, 19 Oct 2026 12:19:38 EDT" used to parse to None.
    assert (ev.published_at, ev.event_date) == ("2026-10-19", "2026-10-19")


def test_real_fda_drugs_excerpt_yields_nothing_without_raising() -> None:
    assert parse_fda_oncology_feed((FDA_FIXTURES / "drugs-excerpt.xml").read_bytes()) == []


# #455: RFC 822 pubDates keep the calendar day written in their own offset (never converted to UTC or Taipei).
RFC822_CASES = [
    ("Mon, 19 Oct 2026 12:19:38 EDT", "2026-10-19"),
    ("Mon, 07 Dec 2026 14:46:39 EST", "2026-12-07"),
    ("Mon, 19 Oct 2026 23:30:00 EDT", "2026-10-19"),  # already 10/20 11:30 in Asia/Taipei
    ("Mon, 19 Oct 2026 22:00:00 CDT", "2026-10-19"),
    ("Mon, 07 Dec 2026 22:00:00 CST", "2026-12-07"),
    ("Mon, 19 Oct 2026 22:00:00 MDT", "2026-10-19"),
    ("Mon, 07 Dec 2026 22:00:00 MST", "2026-12-07"),
    ("Mon, 19 Oct 2026 22:00:00 PDT", "2026-10-19"),
    ("Mon, 07 Dec 2026 22:00:00 PST", "2026-12-07"),
    ("Thu, 26 Nov 2026 00:00:00 GMT", "2026-11-26"),
    ("Thu, 26 Nov 2026 00:00:00 UTC", "2026-11-26"),
    ("Thu, 26 Nov 2026 00:00:00 +0000", "2026-11-26"),
    ("Mon, 19 Oct 2026 23:30:00 -0400", "2026-10-19"),
    ("Tue, 20 Oct 2026 07:00:00 +0900", "2026-10-20"),  # still 10/19 in UTC
]


@pytest.mark.parametrize(("raw", "expected"), RFC822_CASES)
def test_rfc822_pubdate_keeps_the_day_in_its_own_offset(raw: str, expected: str) -> None:
    assert _parse_iso_date(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-11-20", "2026-11-20"),  # ISO date
        ("2026-11-20T23:30:00-04:00", "2026-11-20"),  # ISO timestamp: first YYYY-MM-DD wins, as before
        ("Posted 2026-11-20 by FDA", "2026-11-20"),  # ISO date searched anywhere in the string
        ("2026/11/20", "2026-11-20"),  # %Y/%m/%d
        ("Thu, 26 Nov 2026 00:00:00 -0000", "2026-11-26"),  # %z: parsedate returns naive, strptime keeps it
        ("Thu, 26 Nov 2026 23:00:00 +00:00", "2026-11-26"),  # %z with a colon, same path
    ],
)
def test_previously_parseable_dates_are_unchanged(raw: str, expected: str) -> None:
    assert _parse_iso_date(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "Thu, 26 Nov 2026 00:00:00 XYZ",
        "not a date",
        "20261120",
        "Mon, 19 Oct 0000 12:19:38 EDT",
        "Mon, 19 Oct 26 12:19:38 EDT",
        "0000-10-19",
        "0000/10/19",
    ],
)
def test_unparseable_or_naive_dates_return_none(raw: str) -> None:
    # An unknown zone makes parsedate return a naive datetime; year 0000 / 2-digit years must not map to 2000.
    assert _parse_iso_date(raw) is None


@pytest.mark.parametrize("exc_type", [IndexError, OverflowError])
def test_parse_iso_date_catches_index_and_overflow_errors(
    monkeypatch: pytest.MonkeyPatch, exc_type: type[Exception]
) -> None:
    def boom(_raw: str) -> object:
        raise exc_type("bad date")

    monkeypatch.setattr("newsroom.sources.parsedate_to_datetime", boom)
    assert _parse_iso_date("Mon, 19 Oct 2026 12:19:38 EDT") is None


def test_non_fda_parsers_log_unparseable_dates_with_source_id(caplog: pytest.LogCaptureFixture) -> None:
    raw_bad = "sometime next quarter"
    ct_payload = json.dumps(
        {
            "studies": [
                {
                    "hasResults": False,
                    "protocolSection": {
                        "identificationModule": {"nctId": "NCT99990001", "briefTitle": "CRC Trial"},
                        "statusModule": {
                            "overallStatus": "RECRUITING",
                            "lastUpdatePostDateStruct": {"date": raw_bad},
                        },
                    },
                }
            ]
        }
    ).encode()
    society_xml = f"""<?xml version="1.0"?><rss version="2.0"><channel><item>
<title>ASCRS colorectal guideline</title><link>https://fascrs.org/news/1</link><pubDate>{raw_bad}</pubDate>
</item></channel></rss>""".encode()
    oncology_xml = f"""<?xml version="1.0"?><rss version="2.0"><channel><item>
<title>Colorectal cancer trial update</title><link>https://www.onclive.com/view/1</link>
<description>mCRC study readout.</description><pubDate>{raw_bad}</pubDate>
</item></channel></rss>""".encode()
    crossref_payload = json.dumps(
        {
            "message": {
                "items": [
                    {
                        "DOI": "10.1056/NEJMoa9999999",
                        "title": ["Phase 3 trial in metastatic colorectal cancer"],
                        "abstract": "<p>Randomized trial in mCRC.</p>",
                        "container-title": ["New England Journal of Medicine"],
                        "created": {"date-time": raw_bad},
                    }
                ]
            }
        }
    ).encode()
    tscrs_list = b'<html><base href="/zh-tw/"><script src="../data/compress/page-a.js"></script></html>'
    tscrs_items = [{"name": "大腸直腸癌指引更新", "thisUrl": "/news/1", "cat_id": 1, "public_date": raw_bad}]

    def fetch_tscrs(url: str) -> FetchResult:
        body = f"const App={{setup(){{const listArr=reactive({json.dumps(tscrs_items)});"
        return FetchResult(url=url, status=200, body=body.encode())

    with caplog.at_level(logging.WARNING, logger="newsroom.sources"):
        parse_clinicaltrials_v2(ct_payload)
        parse_society_rss_or_html(
            society_xml,
            source_id="ascrs-escp",
            base_url="https://fascrs.org/",
            default_domain="colorectal-oncology",
            geography="global",
        )
        parse_tscrs_news(tscrs_list, base_url="https://www.crs.org.tw/zh-tw/news/list", fetch=fetch_tscrs)
        parse_oncology_news_feed(oncology_xml, source_id="onclive", evidence_status="press_release")
        parse_crossref_works(crossref_payload, source_id="journals-online-first")

    messages = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    for expected_source in ("clinicaltrials-gov", "ascrs-escp", "tw-crs-society", "onclive", "journals-online-first"):
        assert any(expected_source in m and str(len(raw_bad)) in m for m in messages), (
            f"missing warning for {expected_source}: {messages}"
        )
    for m in messages:
        assert raw_bad not in m


def test_result_does_not_depend_on_the_machine_time_zone(monkeypatch: pytest.MonkeyPatch) -> None:
    raws = [raw for raw, _ in RFC822_CASES]
    baseline = [_parse_iso_date(raw) for raw in raws]
    monkeypatch.setenv("TZ", "Asia/Taipei")
    time.tzset()
    try:
        assert time.localtime(0).tm_hour == 8  # the switch to UTC+8 really took effect
        assert [_parse_iso_date(raw) for raw in raws] == baseline == [expected for _, expected in RFC822_CASES]
    finally:
        monkeypatch.undo()
        time.tzset()


def _crc_fda_item_dated(pub_date_xml: str) -> bytes:
    return f"""<?xml version="1.0"?><rss version="2.0"><channel><item>
<title>FDA approves a therapy for metastatic colorectal cancer</title><link>http://www.fda.gov/x</link>
<description>mCRC approval.</description>{pub_date_xml}
</item></channel></rss>""".encode()


def test_fda_item_with_unparseable_pubdate_is_kept_undated_and_logged(caplog: pytest.LogCaptureFixture) -> None:
    raw = "sometime in late October"
    with caplog.at_level(logging.WARNING, logger="newsroom.sources"):
        events = parse_fda_oncology_feed(_crc_fda_item_dated(f"<pubDate>{raw}</pubDate>"))

    assert len(events) == 1
    assert (events[0].published_at, events[0].event_date) == (None, None)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "fda-oncology" in message
    assert str(len(raw)) in message
    for leaked in (raw, "colorectal", "FDA approves", "fda.gov", "mCRC"):
        assert leaked not in message


@pytest.mark.parametrize("pub_date_xml", ["", "<pubDate></pubDate>"])
def test_fda_item_without_pubdate_is_undated_without_warning(
    pub_date_xml: str, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="newsroom.sources"):
        events = parse_fda_oncology_feed(_crc_fda_item_dated(pub_date_xml))

    assert len(events) == 1
    assert (events[0].published_at, events[0].event_date) == (None, None)
    assert caplog.records == []


def test_deterministic_dedup_preserves_distinct_trial_milestones() -> None:
    assert canonicalize_url("https://Example.com/news/1/?utm_source=x&id=2#top") == "https://example.com/news/1?id=2"

    k_recruit = make_dedup_key(
        canonical_url="https://clinicaltrials.gov/study/NCT04607421",
        event_type="trial",
        milestone_stage="recruitment",
        nct_id="NCT04607421",
    )
    k_results = make_dedup_key(
        canonical_url="https://clinicaltrials.gov/study/NCT04607421",
        event_type="trial",
        milestone_stage="primary_results",
        nct_id="NCT04607421",
    )
    k_correction = make_dedup_key(
        canonical_url="https://clinicaltrials.gov/study/NCT04607421",
        event_type="trial",
        milestone_stage="correction",
        nct_id="NCT04607421",
    )
    assert len({k_recruit, k_results, k_correction}) == 3

    dup_list = [
        CandidateEvent(
            "clinicaltrials-gov",
            "Trial",
            "https://clinicaltrials.gov/study/NCT04607421",
            "trial",
            "primary_results",
            k_results,
        ),
        CandidateEvent(
            "clinicaltrials-gov",
            "Trial dup",
            "https://clinicaltrials.gov/study/NCT04607421",
            "trial",
            "primary_results",
            k_results,
        ),
        CandidateEvent(
            "clinicaltrials-gov",
            "Trial corr",
            "https://clinicaltrials.gov/study/NCT04607421",
            "trial",
            "correction",
            k_correction,
        ),
    ]
    assert len(deduplicate_events(dup_list)) == 2


def test_single_source_failure_does_not_block_other_sources() -> None:
    sources = (
        SourceDefinition(
            "fda-oncology", "FDA", "regulatory", "https://fda.example/rss", "2026-11-27", 360, "tier1", enabled=True
        ),
        SourceDefinition(
            "eras-esge",
            "ERAS",
            "guideline",
            "https://eras.example/g",
            "2026-11-27",
            360,
            "tier1",
            enabled=True,
            default_domains=("perioperative-care-nutrition",),
        ),
    )

    def flaky_fetcher(url: str) -> FetchResult:
        if "fda.example" in url:
            raise OSError("connection timed out")
        return FetchResult(
            url=url,
            status=200,
            body=b'<a href="https://eras.example/2026">Updated ERAS Guideline for Colorectal Surgery</a>',
        )

    events, reports = collect_sources(sources, fetcher=flaky_fetcher)
    assert len(events) == 1
    by_id = {r.source_id: r for r in reports}
    assert by_id["fda-oncology"].ok is False and "timed out" in (by_id["fda-oncology"].last_error or "")
    assert by_id["eras-esge"].ok is True and by_id["eras-esge"].last_success_at is not None


def test_a_clinicaltrials_study_page_is_read_through_the_api_v2_url() -> None:
    # #333: the study page is a JavaScript shell; only the API carries the trial text.
    from newsroom.sources import ctgov_api_url

    api = "https://clinicaltrials.gov/api/v2/studies/NCT04607421"
    assert ctgov_api_url("https://clinicaltrials.gov/study/NCT04607421") == api
    assert ctgov_api_url("https://www.clinicaltrials.gov/study/nct04607421?tab=results") == api
    assert ctgov_api_url("https://clinicaltrials.gov/ct2/show/NCT04607421") == api
    for other in (
        "https://clinicaltrials.gov/search?cond=colorectal",
        "https://clinicaltrials.gov/api/v2/studies/NCT04607421",
        "https://example.org/study/NCT04607421",
        "http://clinicaltrials.gov/study/NCT04607421",
    ):
        assert ctgov_api_url(other) is None


def test_trial_text_is_flattened_key_modules_first_and_survives_tag_stripping() -> None:
    from newsroom.editorial import extract_plain_source_text
    from newsroom.sources import fetch_primary_source

    study = {
        "protocolSection": {
            "identificationModule": {"nctId": "NCT04607421", "briefTitle": "BREAKWATER"},
            "statusModule": {"overallStatus": "ACTIVE_NOT_RECRUITING"},
            "descriptionModule": {"briefSummary": "Effect held (p<0.05) in patients >65 years."},
            "contactsLocationsModule": {"locations": [{"facility": "Somewhere Hospital"}]},
            "outcomesModule": {"primaryOutcomes": [{"measure": "Planned PFS"}]},
        },
        "resultsSection": {"outcomeMeasuresModule": {"outcomeMeasures": [{"type": "PRIMARY", "value": "12.8"}]}},
    }
    fetched: list[str] = []

    def fetch(url: str) -> FetchResult:
        fetched.append(url)
        return FetchResult(url=url, status=200, body=json.dumps(study).encode())

    text = extract_plain_source_text(fetch_primary_source("https://clinicaltrials.gov/study/NCT04607421", fetch=fetch))

    assert fetched == ["https://clinicaltrials.gov/api/v2/studies/NCT04607421"]
    assert "briefSummary: Effect held (p<0.05) in patients >65 years." in text
    assert "Somewhere Hospital" not in text
    # Posted results come before the planned outcomes, so they land inside the draft prompt's window.
    assert text.index("briefTitle: BREAKWATER") < text.index("value: 12.8") < text.index("Planned PFS")


def test_other_sources_are_fetched_unchanged() -> None:
    from newsroom.sources import fetch_primary_source

    def fetch(url: str) -> FetchResult:
        return FetchResult(url=url, status=200, body=b"<p>FDA page</p>")

    assert fetch_primary_source("https://www.fda.gov/x", fetch=fetch) == b"<p>FDA page</p>"


def _fetch_with(pages: dict[str, int | bytes], calls: list[str]):
    """A fetcher that answers each URL with a body or raises UpstreamHTTPError for an int status."""
    from newsroom.sources import UpstreamHTTPError

    def fetch(url: str) -> FetchResult:
        calls.append(url)
        answer = pages[url]
        if isinstance(answer, int):
            raise UpstreamHTTPError(answer, url)
        return FetchResult(url=url, status=200, body=answer)

    return fetch


@pytest.mark.parametrize("status", [401, 403])
def test_a_source_that_refuses_cloud_egress_is_read_from_its_archived_copy(status: int) -> None:
    import gzip

    from newsroom.sources import WAYBACK_LATEST, fetch_primary_source

    url = "https://www.fda.gov/x"
    calls: list[str] = []
    fetch = _fetch_with({url: status, WAYBACK_LATEST + url: gzip.compress(b"<p>FDA page</p>")}, calls)
    assert fetch_primary_source(url, fetch=fetch) == b"<p>FDA page</p>"
    assert calls == [url, WAYBACK_LATEST + url]


def test_a_blocked_source_with_no_archived_copy_reports_both_failures() -> None:
    from newsroom.sources import WAYBACK_LATEST, fetch_primary_source

    url = "https://www.fda.gov/x"
    fetch = _fetch_with({url: 401, WAYBACK_LATEST + url: 404}, [])
    with pytest.raises(RuntimeError, match=r"HTTP 401 from https://www\.fda\.gov/x; no archived copy: HTTP 404"):
        fetch_primary_source(url, fetch=fetch)


def test_a_missing_source_is_not_looked_up_in_the_archive() -> None:
    from newsroom.sources import UpstreamHTTPError, fetch_primary_source

    calls: list[str] = []
    fetch = _fetch_with({"https://www.fda.gov/gone": 404}, calls)
    with pytest.raises(UpstreamHTTPError, match="HTTP 404"):
        fetch_primary_source("https://www.fda.gov/gone", fetch=fetch)
    assert calls == ["https://www.fda.gov/gone"]


def test_an_archived_copy_that_inflates_past_the_cap_is_refused() -> None:
    import gzip

    from newsroom.sources import _gunzip_capped

    with pytest.raises(ResponseTooLargeError):
        _gunzip_capped(gzip.compress(b"a" * 5000), max_bytes=1000)
    assert _gunzip_capped(b"<p>plain</p>") == b"<p>plain</p>"


TSCRS_LIST = (
    b'<html><head><base href="/zh-tw/"></head><body><div v-for="(list, i) in listArr">{{list.name}}</div>'
    b'<script src="../data/compress/site-1a2b.js"></script>'
    b'<script src="../data/compress/page-0f0f0f.js"></script>'
    b'<script src="../data/compress/page-9e9e9e.js"></script></body></html>'
)
TSCRS_ITEMS = [
    {"thisUrl": "/zh-tw/news/view-131", "public_date": "2026-10-31", "cat_id": "1",
     "name": "115年中華民國大腸直腸外科醫學會年會暨ICRSF國際研討會"},
    {"thisUrl": "/zh-tw/news/view-135", "public_date": "2026-11-23", "cat_id": "4",
     "name": "The 17th International Conference &quot;Russian School of Colorectal Surgery&quot;"},
    {"thisUrl": "/zh-tw/news/view-129", "public_date": "2026-10-22", "cat_id": "1", "name": "喜報-115年甄試金榜"},
    {"thisUrl": "/zh-tw/news/view-136", "public_date": "2026-11-26", "cat_id": "3",
     "name": "大腸直腸癌篩檢政策轉知"},
]  # fmt: skip


def test_tscrs_news_is_read_from_the_data_its_list_page_script_carries() -> None:
    from newsroom.sources import parse_tscrs_news

    asked: list[str] = []

    def fetch(url: str) -> FetchResult:
        asked.append(url)
        body = (
            "const x=1;"
            if "0f0f0f" in url
            else f"const App={{setup(){{const listArr=reactive({json.dumps(TSCRS_ITEMS)});"
        )
        return FetchResult(url=url, status=200, body=body.encode())

    events = parse_tscrs_news(TSCRS_LIST, base_url="https://www.crs.org.tw/zh-tw/news/list", fetch=fetch)
    # The page's <base href="/zh-tw/"> puts "../data" at the site root, and only page-*.js files hold the list.
    assert asked == [
        "https://www.crs.org.tw/data/compress/page-0f0f0f.js",
        "https://www.crs.org.tw/data/compress/page-9e9e9e.js",
    ]
    # Exam results are not colorectal news; relayed government notices (category 3) are left out whatever they say.
    assert [(e.canonical_url, e.published_at, e.geography) for e in events] == [
        ("https://www.crs.org.tw/zh-tw/news/view-131", "2026-10-31", "taiwan"),
        ("https://www.crs.org.tw/zh-tw/news/view-135", "2026-11-23", "taiwan"),
    ]
    assert events[1].title.endswith('"Russian School of Colorectal Surgery"')


def test_tscrs_without_its_list_data_is_a_source_failure_not_an_empty_list() -> None:
    from newsroom.sources import parse_tscrs_news

    def fetch(url: str) -> FetchResult:
        return FetchResult(url=url, status=200, body=b"const x=1;")

    with pytest.raises(ValueError, match="TSCRS news data not found"):
        parse_tscrs_news(TSCRS_LIST, base_url="https://www.crs.org.tw/zh-tw/news/list", fetch=fetch)


def _study(nct: str, title: str, status: str, *, results: bool = False) -> dict[str, object]:
    return {
        "protocolSection": {
            "identificationModule": {"nctId": nct, "briefTitle": title},
            "statusModule": {"overallStatus": status, "lastUpdatePostDateStruct": {"date": "2026-11-30"}},
        },
        "hasResults": results,
    }


def test_polled_trials_keep_only_colorectal_results_and_early_stops() -> None:
    studies = [
        _study("NCT00000001", "Neoadjuvant therapy in rectal cancer", "COMPLETED", results=True),
        _study("NCT00000002", "Watch and wait for colorectal cancer liver metastases", "TERMINATED"),
        _study("NCT00000003", "Robot-assisted colorectal cancer resection", "COMPLETED"),
        _study("NCT00000004", "Men at high genetic risk for prostate cancer", "RECRUITING"),
        _study("NCT00000005", "Prostate cancer imaging", "COMPLETED", results=True),
    ]
    trials = next(s for s in INITIAL_SOURCES if s.id == "clinicaltrials-gov")

    def fetch(url: str) -> FetchResult:
        return FetchResult(url=url, status=200, body=json.dumps({"studies": studies}).encode())

    events, _ = collect_sources((trials,), fetcher=fetch)
    assert [(e.external_id, e.milestone_stage) for e in events] == [
        ("NCT00000001", "primary_results"),
        ("NCT00000002", "status_terminated"),
    ]
