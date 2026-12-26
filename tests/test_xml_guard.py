"""#530: XML that declares a DTD is refused before any parser sees it, in the newsroom's three feed parsers, PubMed's
efetch and the two agent tools that read efetch. PubMed's own DOCTYPE is the one declaration let through, and only
where efetch is read. Fake fetchers only: no network, no database."""

import json
import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from newsroom import xml_guard
from newsroom.sources import (
    INITIAL_SOURCES,
    FetchResult,
    collect_sources,
    parse_fda_oncology_feed,
    parse_oncology_news_feed,
    parse_society_rss_or_html,
)
from newsroom.xml_guard import (
    NOT_ALLOWLISTED,
    REFUSED,
    UnsafeXMLError,
    ncbi_doctype_end,
    reject_dtd,
    safe_fromstring,
)

import agent_tools
import fetch_pubmed
import fetch_rss

ROOT = Path(__file__).resolve().parent.parent

# --- Payloads ---------------------------------------------------------------------------------------------------------


def _laughs(root: str) -> tuple[str, str]:
    """Billion laughs: each entity ten of the one before, nine levels deep."""
    decls = ['<!ENTITY lol0 "lol">'] + [f'<!ENTITY lol{i} "{f"&lol{i - 1};" * 10}">' for i in range(1, 10)]
    return f"<!DOCTYPE {root} [{''.join(decls)}]>", "&lol9;"


def _low_amplification(root: str) -> tuple[str, str]:
    """Under expat's 100x amplification limit, but a large expansion all the same."""
    return f'<!DOCTYPE {root} [<!ENTITY bulk "{"x" * 4000}">]>', "&bulk;" * 80


def _xxe_file(root: str) -> tuple[str, str]:
    return f'<!DOCTYPE {root} [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>', "&xxe;"


def _xxe_http(root: str) -> tuple[str, str]:
    return f'<!DOCTYPE {root} [<!ENTITY xxe SYSTEM "http://127.0.0.1:9/x">]>', "&xxe;"


PAYLOADS = {"laughs": _laughs, "low-amplification": _low_amplification, "xxe-file": _xxe_file, "xxe-http": _xxe_http}
# Nothing a refusal says may come from the body.
FRAGMENTS = ("lol", "bulk", "xxx", "xxe", "passwd", "127.0.0.1", "ENTITY", "DOCTYPE", "rss", "Pubmed", "evil")

CRC_TITLE = "FDA Approves Encorafenib for BRAF V600E Metastatic Colorectal Cancer"


def _rss(doctype: str = "", ref: str = "", *, title: str = CRC_TITLE, host: str = "www.onclive.com") -> bytes:
    item = (
        f"<item><title>{title}{ref}</title><link>https://{host}/view/a</link>"
        "<description>mCRC</description><pubDate>Fri, 11 Dec 2026 10:00:00 GMT</pubDate></item>"
    )
    return f'<?xml version="1.0"?>\n{doctype}\n<rss version="2.0"><channel>{item}</channel></rss>'.encode()


def _malicious_rss(kind: str) -> bytes:
    doctype, ref = PAYLOADS[kind]("rss")
    return _rss(doctype, ref)


NCBI_DECL = (
    '<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2025//EN"'
    ' "https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_250101.dtd">'
)
# The article part of tests/conftest.py's sample_pubmed_xml.
ARTICLE = """<PubmedArticle>
    <MedlineCitation>
      <PMID>12345678</PMID>
      <Article>
        <ArticleTitle>Test Article About BRAF V600E in Colorectal Cancer</ArticleTitle>
        <Journal>
          <ISOAbbreviation>N Engl J Med</ISOAbbreviation>
          <JournalIssue><PubDate><Year>2026</Year></PubDate></JournalIssue>
        </Journal>
        <Abstract>
          <AbstractText>This phase 3 trial evaluated encorafenib plus cetuximab in mCRC.</AbstractText>
        </Abstract>
        <AuthorList>
          <Author><LastName>Smith</LastName><Initials>J</Initials></Author>
          <Author><LastName>Doe</LastName><Initials>A</Initials></Author>
        </AuthorList>
      </Article>
    </MedlineCitation>
    <PubmedData>
      <ArticleIdList>
        <ArticleId IdType="doi">10.1056/NEJMoa9999999</ArticleId>
      </ArticleIdList>
    </PubmedData>
  </PubmedArticle>"""


def _efetch_body(decl: str = NCBI_DECL, ref: str = "") -> bytes:
    """The shape of a real efetch answer: XML declaration, NCBI's DOCTYPE, then the article set."""
    article = ARTICLE.replace("in Colorectal Cancer<", f"in Colorectal Cancer{ref}<")
    return f'<?xml version="1.0" ?>\n{decl}\n<PubmedArticleSet>\n  {article}\n</PubmedArticleSet>\n'.encode()


def _malicious_efetch(kind: str) -> bytes:
    doctype, ref = PAYLOADS[kind]("PubmedArticleSet")
    return _efetch_body(doctype, ref)


PUBMED_REFUSED = {
    "ncbi-with-internal-subset": NCBI_DECL[:-1] + ' [ <!ENTITY x "y"> ]>',
    "foreign-system-dtd": '<!DOCTYPE foo SYSTEM "http://evil.example/x.dtd">',
    "other-root": NCBI_DECL.replace("DOCTYPE PubmedArticleSet", "DOCTYPE PubmedArticle"),
    "other-host": NCBI_DECL.replace("dtd.nlm.nih.gov", "dtd.nlm.nih.gov.evil.example"),
    "other-path": NCBI_DECL.replace("/ncbi/pubmed/out/", "/ncbi/evil/out/"),
    "lower-case": NCBI_DECL.replace("<!DOCTYPE", "<!doctype"),
    "mixed-case": NCBI_DECL.replace("<!DOCTYPE", "<!DocType"),
    "public-id-changed": NCBI_DECL.replace("-//NLM//DTD PubMedArticle", "-//EVIL//DTD PubMedArticle"),
    "declaration-after-doctype": NCBI_DECL + '\n<!ENTITY x "y">',
    "doctype-twice": NCBI_DECL + "\n" + NCBI_DECL,
}


# --- Fixtures ---------------------------------------------------------------------------------------------------------


@pytest.fixture
def no_parse(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """ET.fromstring replaced by a sentinel: a refusal must come before any parse, so nothing is expanded."""
    calls: list[Any] = []

    def sentinel(*args: Any, **kwargs: Any) -> Any:
        calls.append(args)
        raise AssertionError("ET.fromstring reached")

    monkeypatch.setattr(ET, "fromstring", sentinel)
    return calls


def _assert_refused(message: str, expected: str = REFUSED) -> None:
    assert message == expected
    assert not [f for f in FRAGMENTS if f in message]


class Counting:
    """A fetcher that answers every URL with the same body and records each one asked for."""

    def __init__(self, body: bytes) -> None:
        self.body = body
        self.urls: list[str] = []

    def feed(self, url: str) -> FetchResult:
        self.urls.append(url)
        return FetchResult(url=url, status=200, body=self.body)

    def raw(self, url: str, **_kwargs: Any) -> bytes:
        self.urls.append(url)
        return self.body


def _src(sid: str) -> Any:
    return replace(next(s for s in INITIAL_SOURCES if s.id == sid), enabled=True)


# --- The newsroom's three feed parsers ----------------------------------------------------------------------------------

NEWSROOM_PARSERS = {
    "fda": lambda body: parse_fda_oncology_feed(body),
    "society": lambda body: parse_society_rss_or_html(
        body,
        source_id="ascrs-escp",
        base_url="https://fascrs.org/",
        geography="us",
        default_domain="colorectal-oncology",
    ),
    "news": lambda body: parse_oncology_news_feed(body, source_id="onclive", evidence_status="press_release"),
}
# Which source each parser runs for in collect_sources.
NEWSROOM_SOURCE = {"fda": "fda-oncology", "society": "ascrs-escp", "news": "onclive"}
NEWSROOM_HOST = {"fda": "www.fda.gov", "society": "fascrs.org", "news": "www.onclive.com"}


@pytest.mark.parametrize("kind", PAYLOADS)
@pytest.mark.parametrize("parser", NEWSROOM_PARSERS)
def test_newsroom_parser_refuses_a_dtd_before_parsing(parser: str, kind: str, no_parse: list[Any]) -> None:
    with pytest.raises(UnsafeXMLError) as exc:
        NEWSROOM_PARSERS[parser](_malicious_rss(kind))
    _assert_refused(str(exc.value))
    assert no_parse == []


@pytest.mark.parametrize("parser", NEWSROOM_PARSERS)
def test_newsroom_parser_refuses_even_pubmeds_doctype(parser: str, no_parse: list[Any]) -> None:
    """Only efetch readers allow NCBI's DOCTYPE; a feed carrying it is refused like any other."""
    with pytest.raises(UnsafeXMLError):
        NEWSROOM_PARSERS[parser](_rss(NCBI_DECL))
    assert no_parse == []


@pytest.mark.parametrize("kind", PAYLOADS)
@pytest.mark.parametrize("parser", NEWSROOM_PARSERS)
def test_collect_sources_reports_the_refusal_as_that_sources_error(parser: str, kind: str, no_parse: list[Any]) -> None:
    """The source fails with the fixed message, and only its own feeds are fetched: no entity is ever resolved."""
    src = _src(NEWSROOM_SOURCE[parser])
    fake = Counting(_malicious_rss(kind))
    events, health = collect_sources((src,), fetcher=fake.feed)
    assert events == []
    assert fake.urls == [src.base_url, *src.extra_urls]
    [report] = health
    assert report.ok is False
    assert report.items_collected == 0
    # Both FDA feeds are refused; the source joins their reasons.
    assert report.last_error == "; ".join([REFUSED] * len(fake.urls))
    assert not [f for f in FRAGMENTS if f in (report.last_error or "")]
    assert no_parse == []


def test_a_refused_feed_leaves_the_rest_of_the_run_alone(caplog: pytest.LogCaptureFixture) -> None:
    """One malicious feed and one ordinary feed in the same run: the first fails, the second is collected."""
    bad, good = _src("onclive"), _src("cancernetwork")
    bodies = {
        bad.base_url: _malicious_rss("laughs"),
        good.base_url: _rss(host="www.cancernetwork.com"),
    }
    urls: list[str] = []

    def fetch(url: str) -> FetchResult:
        urls.append(url)
        return FetchResult(url=url, status=200, body=bodies[url])

    events, health = collect_sources((bad, good), fetcher=fetch)
    assert urls == [bad.base_url, good.base_url]
    by_id = {h.source_id: h for h in health}
    assert by_id["onclive"].ok is False
    _assert_refused(by_id["onclive"].last_error or "")
    assert by_id["cancernetwork"].ok is True
    assert by_id["cancernetwork"].items_collected == 1
    assert [e.source_id for e in events] == ["cancernetwork"]
    assert not [f for f in FRAGMENTS if f in caplog.text]


# Feeds that must still parse.
ATOM = (
    b'<?xml version="1.0" encoding="utf-8"?>\n<feed xmlns="http://www.w3.org/2005/Atom">'
    b"<entry><title>Colorectal guideline update</title>"
    b'<link href="https://fascrs.org/news/a"/><updated>2026-12-11T10:00:00Z</updated></entry></feed>'
)
CDATA_RSS = _rss(title="<![CDATA[<!DOCTYPE html>" + CRC_TITLE + "]]>")
BOM_COMMENT_RSS = b"\xef\xbb\xbf" + _rss("<!-- generated, see <!DOCTYPE rss> notes -->")


@pytest.mark.parametrize(
    "body",
    [_rss(), CDATA_RSS, BOM_COMMENT_RSS, _rss().decode().encode("utf-16")],
    ids=["rss2", "cdata-with-doctype-text", "bom-and-comment", "utf-16"],
)
@pytest.mark.parametrize("parser", ["fda", "news"])
def test_ordinary_feeds_still_parse(parser: str, body: bytes) -> None:
    host = NEWSROOM_HOST[parser]
    if body.startswith((b"\xff\xfe", b"\xfe\xff")):
        payload = body.decode("utf-16").replace("www.onclive.com", host).encode("utf-16")
    else:
        payload = body.replace(b"www.onclive.com", host.encode())
    [event] = NEWSROOM_PARSERS[parser](payload)
    assert event.title.endswith(CRC_TITLE)


@pytest.mark.parametrize(
    "body",
    [_rss(), CDATA_RSS, BOM_COMMENT_RSS, ATOM],
    ids=["rss2", "cdata-with-doctype-text", "bom-and-comment", "atom"],
)
def test_ordinary_society_feeds_still_parse(body: bytes) -> None:
    events = NEWSROOM_PARSERS["society"](body.replace(b"www.onclive.com", b"fascrs.org"))
    assert len(events) == 1


# --- PubMed: efetch and the two agent tools ----------------------------------------------------------------------------


def _efetch(monkeypatch: pytest.MonkeyPatch, body: bytes) -> tuple[Counting, Any]:
    fake = Counting(body)
    monkeypatch.setattr(fetch_pubmed, "fetch_with_retry", fake.raw)
    return fake, lambda: fetch_pubmed.efetch(["12345678"])


def _search_tool(monkeypatch: pytest.MonkeyPatch, body: bytes) -> tuple[Counting, Any]:
    fake = Counting(body)
    monkeypatch.setattr(agent_tools, "fetch_with_retry", fake.raw)
    monkeypatch.setattr(agent_tools, "fetch_json", lambda url: {"esearchresult": {"idlist": ["12345678"]}})
    monkeypatch.setattr(agent_tools.time, "sleep", lambda _s: None)
    return fake, lambda: json.loads(agent_tools.execute_tool("search_pubmed", {"query": "braf"}))


def _details_tool(monkeypatch: pytest.MonkeyPatch, body: bytes) -> tuple[Counting, Any]:
    fake = Counting(body)
    monkeypatch.setattr(agent_tools, "fetch_with_retry", fake.raw)
    return fake, lambda: json.loads(agent_tools.execute_tool("fetch_paper_details", {"pmid": "12345678"}))


EFETCH_READERS = {"efetch": _efetch, "search_pubmed": _search_tool, "fetch_paper_details": _details_tool}


def _refusal(reader: str, run: Any) -> str:
    """efetch raises; the agent tools answer the model with an error naming the tool and the fixed message."""
    if reader == "efetch":
        with pytest.raises(UnsafeXMLError) as exc:
            run()
        return str(exc.value)
    answer = run()
    assert set(answer) == {"error"}
    prefix = f"Parse error in {reader}: "
    assert answer["error"].startswith(prefix)
    return answer["error"][len(prefix) :]


@pytest.mark.parametrize("kind", PAYLOADS)
@pytest.mark.parametrize("reader", EFETCH_READERS)
def test_efetch_readers_refuse_a_dtd_before_parsing(
    reader: str, kind: str, monkeypatch: pytest.MonkeyPatch, no_parse: list[Any]
) -> None:
    fake, run = EFETCH_READERS[reader](monkeypatch, _malicious_efetch(kind))
    _assert_refused(_refusal(reader, run), NOT_ALLOWLISTED)
    assert len(fake.urls) == 1
    assert "efetch" in fake.urls[0]
    assert no_parse == []


@pytest.mark.parametrize("decl", PUBMED_REFUSED.values(), ids=PUBMED_REFUSED.keys())
@pytest.mark.parametrize("reader", EFETCH_READERS)
def test_efetch_readers_allow_only_ncbis_own_doctype(
    reader: str, decl: str, monkeypatch: pytest.MonkeyPatch, no_parse: list[Any]
) -> None:
    _fake, run = EFETCH_READERS[reader](monkeypatch, _efetch_body(decl))
    _assert_refused(_refusal(reader, run), NOT_ALLOWLISTED)
    assert no_parse == []


NCBI_ACCEPTED = {
    "current": NCBI_DECL,
    "older-ncbi-location": (
        '<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2014//EN"'
        ' "http://www.ncbi.nlm.nih.gov/corehtml/query/DTD/pubmed_140101.dtd">'
    ),
    "book-article-set": NCBI_DECL.replace("DOCTYPE PubmedArticleSet", "DOCTYPE PubmedBookArticleSet"),
}


@pytest.mark.parametrize("decl", NCBI_ACCEPTED.values(), ids=NCBI_ACCEPTED.keys())
@pytest.mark.parametrize("reader", EFETCH_READERS)
def test_efetch_readers_parse_a_real_efetch_answer(reader: str, decl: str, monkeypatch: pytest.MonkeyPatch) -> None:
    fake, run = EFETCH_READERS[reader](monkeypatch, _efetch_body(decl))
    result = run()
    if reader == "efetch":
        [article] = result
        assert article["pmid"] == "12345678"
        assert article["doi"] == "10.1056/NEJMoa9999999"
    elif reader == "search_pubmed":
        assert result["count"] == 1
        assert result["results"][0]["pmid"] == "12345678"
    else:
        assert result["pmid"] == "12345678"
        assert "encorafenib" in result["abstract"]
    assert len(fake.urls) == 1


def test_a_refused_efetch_stops_the_pubmed_scan_loudly(monkeypatch: pytest.MonkeyPatch) -> None:
    """The scan fails as it does for any other efetch failure, with the fixed message and nothing from the body."""
    monkeypatch.setattr(fetch_pubmed, "load_queries", lambda: {"mCRC-BRAF-V600E": {"pubmed_query": "q"}})
    monkeypatch.setattr(fetch_pubmed, "load_tracked_dois", lambda: {})
    monkeypatch.setattr(fetch_pubmed, "esearch", lambda *_a, **_k: ["12345678"])
    monkeypatch.setattr(fetch_pubmed.time, "sleep", lambda _s: None)
    fake = Counting(_malicious_efetch("laughs"))
    monkeypatch.setattr(fetch_pubmed, "fetch_with_retry", fake.raw)
    with pytest.raises(UnsafeXMLError) as exc:
        fetch_pubmed.fetch_pubmed(topic="mCRC-BRAF-V600E")
    _assert_refused(str(exc.value), NOT_ALLOWLISTED)
    assert len(fake.urls) == 1


def test_a_refused_journal_feed_is_skipped_with_a_warning(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """fetch_rss degrades per feed: the refused one is reported by the fixed message, the next one still runs."""
    monkeypatch.setattr(
        fetch_rss,
        "load_queries",
        lambda: {
            "mCRC-BRAF-V600E": {"rss_filter_terms": ["BRAF"]},
            "rss_feeds": [
                {"name": "NEJM", "pubmed_journal": "N Engl J Med"},
                {"name": "JCO", "pubmed_journal": "J Clin Oncol"},
            ],
        },
    )
    monkeypatch.setattr(fetch_rss, "load_tracked_dois", lambda: {})
    monkeypatch.setattr(fetch_rss, "esearch", lambda *_a, **_k: ["12345678"])
    monkeypatch.setattr(fetch_rss.time, "sleep", lambda _s: None)
    answers = iter([_malicious_efetch("xxe-http"), _efetch_body()])
    urls: list[str] = []

    def fetch(url: str, **_kwargs: Any) -> bytes:
        urls.append(url)
        return next(answers)

    monkeypatch.setattr(fetch_pubmed, "fetch_with_retry", fetch)
    fetch_rss.fetch_rss()
    out = capsys.readouterr()
    assert f"[WARN] Failed to query NEJM: {NOT_ALLOWLISTED}" in out.err
    assert not [f for f in FRAGMENTS if f in out.err + out.out]
    assert len(urls) == 2


# --- Acceptance cases for the NCBI allowlist (#530) ---------------------------------------------------------------------


def _ncbi_variant(
    public_date: str = "1st January 2025", file_date: str = "250101", path: str = "/ncbi/pubmed/out/"
) -> str:
    return NCBI_DECL.replace("1st January 2025", public_date).replace(
        "/ncbi/pubmed/out/pubmed_250101", f"{path}pubmed_{file_date}"
    )


OTHER_DATES = {
    "later-release": _ncbi_variant("22nd November 2031", "311122"),
    "two-digit-day": _ncbi_variant("2nd March 2026", "260302"),
    "other-year-only": _ncbi_variant("1st January 2030", "300101"),
    # A later annual DTD release: the public ID carries 2026 and the file name 260101.
    "next-annual-release": _ncbi_variant("1st January 2026", "260101"),
    "third-day": _ncbi_variant("3rd February 2026", "260203"),
    "fifteenth-day": _ncbi_variant("15th September 2027", "270915"),
}
# Every day of a month with each of the twelve month names, so a DTD released on any day of any month still passes.
PLAUSIBLE_DATES = {
    f"{day}-{month}": _ncbi_variant(f"{day}{suffix} {month} 2028", f"28{number:02d}{int(day):02d}")
    for day, suffix in (("1", "st"), ("2", "nd"), ("3", "rd"), ("4", "th"), ("11", "th"), ("21", "st"), ("31", "st"))
    for number, month in enumerate(
        [
            "January",
            "February",
            "March",
            "April",
            "May",
            "June",
            "July",
            "August",
            "September",
            "October",
            "November",
            "December",
        ],
        start=1,
    )
}


@pytest.mark.parametrize("decl", OTHER_DATES.values(), ids=OTHER_DATES.keys())
@pytest.mark.parametrize("reader", EFETCH_READERS)
def test_a_different_ncbi_dtd_date_is_accepted(reader: str, decl: str, monkeypatch: pytest.MonkeyPatch) -> None:
    assert ncbi_doctype_end(decl, 0) == len(decl)
    reject_dtd(_efetch_body(decl), allow_ncbi_dtd=True)
    _fake, run = EFETCH_READERS[reader](monkeypatch, _efetch_body(decl))
    assert run()


@pytest.mark.parametrize("decl", PLAUSIBLE_DATES.values(), ids=PLAUSIBLE_DATES.keys())
def test_any_plausible_ncbi_dtd_release_date_is_accepted(decl: str) -> None:
    """Archer: an annual NCBI DTD bump, on any day of any month, must not break PubMed."""
    assert ncbi_doctype_end(decl, 0) == len(decl)
    reject_dtd(_efetch_body(decl), allow_ncbi_dtd=True)


def test_the_fixture_carries_the_doctype_paul_verified() -> None:
    """The efetch fixture's DOCTYPE is the one Paul read from a real public NCBI efetch response."""
    real = (
        '<!DOCTYPE PubmedArticleSet PUBLIC "-//NLM//DTD PubMedArticle, 1st January 2025//EN"'
        ' "https://dtd.nlm.nih.gov/ncbi/pubmed/out/pubmed_250101.dtd">'
    )
    assert real == NCBI_DECL
    assert ncbi_doctype_end(real, 0) == len(real)


def _legacy_variant(old: str, new: str) -> str:
    """The accepted legacy www.ncbi.nlm.nih.gov declaration with one part swapped; fails if `old` is not in it."""
    legacy = NCBI_ACCEPTED["older-ncbi-location"]
    variant = legacy.replace(old, new)
    assert variant != legacy, old
    return variant


_LEGACY_URL = "http://www.ncbi.nlm.nih.gov/corehtml/query/DTD/pubmed_140101.dtd"


def _legacy_url_variant(old: str, new: str) -> str:
    """The legacy declaration with one part of its system URL swapped, leaving the public ID as it is."""
    url = _LEGACY_URL.replace(old, new)
    assert url != _LEGACY_URL, old
    return _legacy_variant(_LEGACY_URL, url)


DIFFERENT_LOCATION = {
    "other-host": NCBI_DECL.replace("dtd.nlm.nih.gov", "dtd.nlm.nih.example"),
    "host-suffix": NCBI_DECL.replace("dtd.nlm.nih.gov/", "dtd.nlm.nih.gov.evil.example/"),
    "userinfo-host": NCBI_DECL.replace("https://dtd.nlm.nih.gov/", "https://dtd.nlm.nih.gov@evil.example/"),
    "other-path": NCBI_DECL.replace("/ncbi/pubmed/out/", "/ncbi/pubmed/in/"),
    "extra-path": NCBI_DECL.replace("/ncbi/pubmed/out/", "/x/ncbi/pubmed/out/"),
    "other-scheme": NCBI_DECL.replace("https://", "ftp://"),
    "file-scheme": NCBI_DECL.replace("https://dtd.nlm.nih.gov/ncbi/pubmed/out/", "file:///etc/"),
    "other-extension": NCBI_DECL.replace(".dtd", ".ent"),
    "other-public-prefix": NCBI_DECL.replace("-//NLM//DTD PubMedArticle", "-//NLM//DTD Evil"),
    # Each dot of the host is a literal dot, not "any character" (#535).
    "host-first-dot-replaced": NCBI_DECL.replace("dtd.nlm.nih.gov", "dtdXnlm.nih.gov"),
    "host-second-dot-replaced": NCBI_DECL.replace("dtd.nlm.nih.gov", "dtd.nlmXnih.gov"),
    "host-third-dot-replaced": NCBI_DECL.replace("dtd.nlm.nih.gov", "dtd.nlm.nihXgov"),
    "extension-dot-replaced": NCBI_DECL.replace("250101.dtd", "250101Xdtd"),
    # The same for the legacy www.ncbi.nlm.nih.gov branch: each host dot and the dot of .dtd (#537).
    "legacy-host-first-dot-replaced": NCBI_ACCEPTED["older-ncbi-location"].replace(
        "www.ncbi.nlm.nih.gov", "wwwXncbi.nlm.nih.gov"
    ),
    "legacy-host-second-dot-replaced": NCBI_ACCEPTED["older-ncbi-location"].replace(
        "www.ncbi.nlm.nih.gov", "www.ncbiXnlm.nih.gov"
    ),
    "legacy-host-third-dot-replaced": NCBI_ACCEPTED["older-ncbi-location"].replace(
        "www.ncbi.nlm.nih.gov", "www.ncbi.nlmXnih.gov"
    ),
    "legacy-host-fourth-dot-replaced": NCBI_ACCEPTED["older-ncbi-location"].replace(
        "www.ncbi.nlm.nih.gov", "www.ncbi.nlm.nihXgov"
    ),
    "legacy-extension-dot-replaced": NCBI_ACCEPTED["older-ncbi-location"].replace("140101.dtd", "140101Xdtd"),
    # The legacy branch's six-digit file date and its /corehtml/query/DTD/ path are as strict as the current ones (#540).
    "legacy-short-file-date": _legacy_variant("pubmed_140101", "pubmed_14010"),
    "legacy-long-file-date": _legacy_variant("pubmed_140101", "pubmed_1401011"),
    "legacy-letter-in-file-date": _legacy_variant("pubmed_140101", "pubmed_14010a"),
    "legacy-letter-o-in-file-date": _legacy_variant("pubmed_140101", "pubmed_1401O1"),
    "legacy-fullwidth-digit-in-file-date": _legacy_variant("pubmed_140101", "pubmed_14０101"),
    "legacy-lowercase-dtd-dir": _legacy_variant("/corehtml/query/DTD/", "/corehtml/query/dtd/"),
    "legacy-other-dtd-dir": _legacy_variant("/corehtml/query/DTD/", "/corehtml/query/DTD2/"),
    "legacy-corehtml-slash-replaced": _legacy_variant("/corehtml/query/DTD/", "/corehtmlXquery/DTD/"),
    "legacy-no-slash-after-dtd-dir": _legacy_variant("/corehtml/query/DTD/", "/corehtml/query/DTD"),
    "legacy-other-top-dir": _legacy_variant("/corehtml/query/DTD/", "/other/query/DTD/"),
    "legacy-traversal-after-dtd-dir": _legacy_variant("/corehtml/query/DTD/", "/corehtml/query/DTD/../"),
    # Every other token of the legacy URL is required and literal too: one missing or swapped part each (#544).
    "legacy-no-dtd-suffix": _legacy_url_variant("140101.dtd", "140101"),
    "legacy-no-pubmed-prefix": _legacy_url_variant("pubmed_140101", "140101"),
    "legacy-no-www": _legacy_url_variant("//www.ncbi.", "//ncbi."),
    "legacy-no-slash-before-corehtml": _legacy_url_variant(".gov/corehtml/", ".govcorehtml/"),
    "legacy-no-slash-before-query": _legacy_url_variant("/corehtml/query/", "/corehtmlquery/"),
    "legacy-no-slash-before-dtd-dir": _legacy_url_variant("/query/DTD/", "/queryDTD/"),
    "legacy-ftp-scheme": _legacy_url_variant("http://", "ftp://"),
    "legacy-no-scheme": _legacy_url_variant("http://", ""),
    "legacy-scheme-relative": _legacy_url_variant("http://", "//"),
    "legacy-empty-scheme": _legacy_url_variant("http://", "://"),
    "legacy-other-ncbi-label": _legacy_url_variant("www.ncbi.nlm", "www.evil.nlm"),
    "legacy-other-nlm-label": _legacy_url_variant("ncbi.nlm.nih", "ncbi.evil.nih"),
    "legacy-other-nih-label": _legacy_url_variant("nlm.nih.gov", "nlm.evil.gov"),
    "legacy-other-tld": _legacy_url_variant("nih.gov/", "nih.com/"),
    "legacy-other-query-dir": _legacy_url_variant("/corehtml/query/DTD/", "/corehtml/evil/DTD/"),
    # dtd.nlm.nih.gov is allowed over https only; the legacy www.ncbi.nlm.nih.gov location keeps http too.
    "plain-http": NCBI_DECL.replace("https://dtd.nlm.nih.gov/", "http://dtd.nlm.nih.gov/"),
}


@pytest.mark.parametrize("decl", DIFFERENT_LOCATION.values(), ids=DIFFERENT_LOCATION.keys())
@pytest.mark.parametrize("reader", EFETCH_READERS)
def test_a_different_host_or_path_is_rejected(
    reader: str, decl: str, monkeypatch: pytest.MonkeyPatch, no_parse: list[Any]
) -> None:
    assert ncbi_doctype_end(decl, 0) is None
    _fake, run = EFETCH_READERS[reader](monkeypatch, _efetch_body(decl))
    _assert_refused(_refusal(reader, run), NOT_ALLOWLISTED)
    assert no_parse == []


NON_DIGIT_DATES = {
    "letter-in-file-date": _ncbi_variant(file_date="25O101"),
    "short-file-date": _ncbi_variant(file_date="25101"),
    "long-file-date": _ncbi_variant(file_date="2501011"),
    "empty-file-date": _ncbi_variant(file_date=""),
    "wildcard-file-date": _ncbi_variant(file_date="25.*01"),
    "path-in-file-date": _ncbi_variant(file_date="25/../1"),
    "fullwidth-digits": _ncbi_variant(file_date="２５０１０１"),
    "letter-in-year": _ncbi_variant("1st January 20x5"),
    "three-digit-year": _ncbi_variant("1st January 205"),
    "not-a-month": _ncbi_variant("1st Januarx 2025"),
    "day-with-letter": _ncbi_variant("1x1st January 2025"),
    "arabic-indic-day": _ncbi_variant("٣rd January 2025"),
}


@pytest.mark.parametrize("decl", NON_DIGIT_DATES.values(), ids=NON_DIGIT_DATES.keys())
@pytest.mark.parametrize("reader", EFETCH_READERS)
def test_a_non_digit_in_the_date_segment_is_rejected(
    reader: str, decl: str, monkeypatch: pytest.MonkeyPatch, no_parse: list[Any]
) -> None:
    assert ncbi_doctype_end(decl, 0) is None
    _fake, run = EFETCH_READERS[reader](monkeypatch, _efetch_body(decl))
    _assert_refused(_refusal(reader, run), NOT_ALLOWLISTED)
    assert no_parse == []


# Days written in digits but outside 1..31 (#535); the accepted days are covered by PLAUSIBLE_DATES.
OUT_OF_RANGE_DAYS = {
    "day-0th": _ncbi_variant("0th January 2026", "260100"),
    "day-00th": _ncbi_variant("00th January 2026", "260100"),
    "day-32nd": _ncbi_variant("32nd January 2026", "260132"),
    "day-33rd": _ncbi_variant("33rd January 2026", "260133"),
    "day-40th": _ncbi_variant("40th January 2026", "260140"),
    "day-99th": _ncbi_variant("99th January 2026", "260199"),
}


@pytest.mark.parametrize("decl", OUT_OF_RANGE_DAYS.values(), ids=OUT_OF_RANGE_DAYS.keys())
@pytest.mark.parametrize("reader", EFETCH_READERS)
def test_a_day_outside_1_to_31_is_rejected(
    reader: str, decl: str, monkeypatch: pytest.MonkeyPatch, no_parse: list[Any]
) -> None:
    assert ncbi_doctype_end(decl, 0) is None
    _fake, run = EFETCH_READERS[reader](monkeypatch, _efetch_body(decl))
    _assert_refused(_refusal(reader, run), NOT_ALLOWLISTED)
    assert no_parse == []


ENTITY_AFTER_THE_ROOT = {
    "after-root": b'<r><a>x</a></r><!ENTITY x "y">',
    "after-root-lower": b'<r/>\n<!entity x "y">',
    "in-comment": b"<r><!-- <!ENTITY x 'y'> --></r>",
    "in-cdata": b'<r><![CDATA[<!ENTITY x "y">]]></r>',
    "in-pi": b'<r/><?pi <!ENTITY x "y">?>',
    "after-an-ncbi-doctype": NCBI_DECL.encode() + b'<r/><!ENTITY x "y">',
}


@pytest.mark.parametrize("body", ENTITY_AFTER_THE_ROOT.values(), ids=ENTITY_AFTER_THE_ROOT.keys())
@pytest.mark.parametrize("allow", [False, True])
def test_an_entity_declaration_after_the_root_element_is_refused(body: bytes, allow: bool, no_parse: list[Any]) -> None:
    with pytest.raises(UnsafeXMLError):
        safe_fromstring(body, allow_ncbi_dtd=allow)
    for encoding in ("utf-16", "utf-16-le", "utf-16-be"):
        with pytest.raises(UnsafeXMLError):
            safe_fromstring(body.decode().encode(encoding), allow_ncbi_dtd=allow)
    assert no_parse == []


@pytest.mark.parametrize("parser", NEWSROOM_PARSERS)
def test_newsroom_parser_refuses_an_entity_declaration_after_the_root(parser: str, no_parse: list[Any]) -> None:
    body = _rss() + b'\n<!ENTITY x "y">'
    with pytest.raises(UnsafeXMLError) as exc:
        NEWSROOM_PARSERS[parser](body)
    _assert_refused(str(exc.value))
    assert no_parse == []


@pytest.mark.parametrize("reader", EFETCH_READERS)
def test_efetch_reader_refuses_an_entity_declaration_after_the_root(
    reader: str, monkeypatch: pytest.MonkeyPatch, no_parse: list[Any]
) -> None:
    _fake, run = EFETCH_READERS[reader](monkeypatch, _efetch_body() + b'<!ENTITY x "y">')
    _assert_refused(_refusal(reader, run))
    assert no_parse == []


def test_an_unknown_dtd_fails_the_pubmed_command_with_a_fixed_message() -> None:
    """The scan is not skipped silently: the process exits non-zero and says only that the DTD is not allowed."""
    body = _efetch_body(NCBI_DECL.replace("dtd.nlm.nih.gov", "dtd.evil.example"))
    code = f"""
import sys
sys.path[:0] = [{str(ROOT)!r}, {str(ROOT / "scripts")!r}]
import fetch_pubmed
fetch_pubmed.load_queries = lambda: {{"mCRC-BRAF-V600E": {{"pubmed_query": "q"}}}}
fetch_pubmed.load_tracked_dois = lambda: {{}}
fetch_pubmed.esearch = lambda *a, **k: ["12345678"]
fetch_pubmed.fetch_with_retry = lambda url, **k: {body!r}
fetch_pubmed.time.sleep = lambda s: None
sys.argv = ["fetch_pubmed.py", "--topic", "mCRC-BRAF-V600E", "--dry-run"]
fetch_pubmed.main()
"""
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG")}
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode != 0
    assert result.stderr.strip().splitlines()[-1] == f"newsroom.xml_guard.UnsafeXMLError: {NOT_ALLOWLISTED}"
    assert not [f for f in ("evil", "Pubmed", "PubMedArticle") if f in result.stderr.splitlines()[-1]]


# --- The guard itself --------------------------------------------------------------------------------------------------

DTD = '<!DOCTYPE r [<!ENTITY a "b">]>'


def test_refusal_is_a_value_error_with_a_fixed_message() -> None:
    with pytest.raises(UnsafeXMLError) as exc:
        reject_dtd(_malicious_rss("laughs"))
    assert isinstance(exc.value, ValueError)
    assert exc.value.args == (REFUSED,)


@pytest.mark.parametrize(
    "prolog",
    [
        "",
        " \n\t\r\n",
        '<?xml version="1.0"?>',
        '<?xml version="1.0" encoding="utf-8"?>\n\n',
        '<?xml version="1.0"?><!-- a comment -->\n',
        '<!-- one --><?xml-stylesheet href="a.xsl"?>\n<!-- two -->',
        "<?pi <!DOCTYPE inside a PI?>",
        "﻿",
    ],
    ids=["none", "space", "xml-decl", "xml-decl-newlines", "comment", "comments-and-pi", "pi-quoting", "bom-char"],
)
@pytest.mark.parametrize(
    "decl",
    [
        DTD,
        '<!doctype r [<!ENTITY a "b">]>',
        "<!DocType r>",
        '<!ENTITY a "b">',
        "<!ELEMENT r ANY>",
        "<!ATTLIST r a CDATA #IMPLIED>",
    ],
    ids=["doctype", "lower-case", "mixed-case", "entity", "element", "attlist"],
)
def test_any_declaration_in_the_prolog_is_refused(prolog: str, decl: str, no_parse: list[Any]) -> None:
    body = f"{prolog}{decl}<r>&a;</r>"
    with pytest.raises(UnsafeXMLError):
        safe_fromstring(body)
    with pytest.raises(UnsafeXMLError):
        safe_fromstring(body.encode())
    assert no_parse == []


@pytest.mark.parametrize(
    "body",
    [
        b"<!-- mentions <!DOCTYPE html> --><r/>",
        b"<r><d><![CDATA[<!DOCTYPE html>]]></d></r>",
        b"<r><d>&lt;!DOCTYPE html&gt;</d></r>",
        b"<r/><!-- <!DOCTYPE after the root --><?pi x?>",
        b'<?xml version="1.0"?><?pi <!DOCTYPE?><r/>',
    ],
    ids=["comment", "cdata", "escaped-text", "after-root", "pi"],
)
def test_text_that_only_mentions_a_doctype_passes(body: bytes) -> None:
    assert ET.tostring(safe_fromstring(body)) == ET.tostring(ET.fromstring(body))


def _encodings(text: str, prefix: str = "") -> dict[str, bytes]:
    return {
        prefix + k: v
        for k, v in {
            "utf-8": text.encode("utf-8"),
            "utf-8-bom": b"\xef\xbb\xbf" + text.encode("utf-8"),
            "utf-16-bom": text.encode("utf-16"),
            "utf-16le-bom": b"\xff\xfe" + text.encode("utf-16-le"),
            "utf-16be-bom": b"\xfe\xff" + text.encode("utf-16-be"),
            "utf-16le": text.encode("utf-16-le"),
            "utf-16be": text.encode("utf-16-be"),
            "utf-16le-leading-space": (" " + text).encode("utf-16-le"),
            "utf-16be-leading-space": (" " + text).encode("utf-16-be"),
            "utf-32-bom": text.encode("utf-32"),
            "utf-32le": text.encode("utf-32-le"),
            "utf-32be": text.encode("utf-32-be"),
        }.items()
    }


LAUGHS = _laughs("r")[0] + "<r>&lol9;</r>"
ENCODED_LAUGHS = _encodings(LAUGHS) | _encodings('<?xml version="1.0"?>\n<!-- c -->\n' + LAUGHS, "decl-and-comment-")


@pytest.mark.parametrize("body", ENCODED_LAUGHS.values(), ids=ENCODED_LAUGHS.keys())
def test_billion_laughs_is_refused_in_every_encoding(body: bytes, no_parse: list[Any]) -> None:
    with pytest.raises(UnsafeXMLError):
        safe_fromstring(body)
    assert no_parse == []


ORDINARY = (
    '<rss version="2.0"><channel><item><title><![CDATA[<!DOCTYPE html>]]> colorectal</title></item></channel></rss>'
)
ENCODED_ORDINARY = _encodings(ORDINARY) | _encodings("<!-- c -->\n" + ORDINARY, "comment-")


@pytest.mark.parametrize("body", ENCODED_ORDINARY.values(), ids=ENCODED_ORDINARY.keys())
def test_ordinary_documents_parse_as_before_in_every_encoding(body: bytes) -> None:
    """Whatever expat made of a document without a DTD, it still makes: the same tree, or the same parse error."""
    try:
        expected = ET.tostring(ET.fromstring(body))
    except ET.ParseError:
        with pytest.raises(ET.ParseError):
            safe_fromstring(body)
        return
    assert ET.tostring(safe_fromstring(body)) == expected


def test_utf_8_and_utf_16_feeds_parse() -> None:
    """The encodings feeds actually use parse, not just fail alike."""
    for body in (ENCODED_ORDINARY["utf-8-bom"], ENCODED_ORDINARY["utf-16-bom"]):
        assert safe_fromstring(body).findtext(".//title") == "<!DOCTYPE html> colorectal"


@pytest.mark.parametrize(
    "body",
    [
        b"\xff\xfe" + DTD.encode("utf-16-le") + b"<r/>\x00",  # odd length: not UTF-16
        b"\x00\x00\xfe\xff\xff\xff\xff\xff" + DTD.upper().encode(),  # no such code point
        b"junk before <!entity a 'b'><r/>",
        b"\x4c\x6f\xa7\x94 <!DOCTYPE r><r/>",  # EBCDIC's '<?xm', which no codec here reads
    ],
    ids=["odd-utf-16", "bad-utf-32", "junk-then-entity", "unknown-encoding"],
)
def test_an_unreadable_body_naming_a_declaration_is_refused(body: bytes) -> None:
    with pytest.raises(UnsafeXMLError):
        reject_dtd(body)


@pytest.mark.parametrize(
    "body",
    [
        b"",
        "",
        b"   ",
        b"not xml at all",
        b"\x00\x01\x02\x03",
        b"\xff\xfe\x00",
        b"<r",
        "<?xml version='1.0'?><!-- open",
        b"<?pi",
    ],
    ids=[
        "empty",
        "empty-str",
        "space",
        "text",
        "binary",
        "short-bom",
        "unclosed-root",
        "unclosed-comment",
        "unclosed-pi",
    ],
)
def test_garbage_is_left_to_the_parser(body: bytes | str) -> None:
    reject_dtd(body)
    with pytest.raises(ET.ParseError):
        safe_fromstring(body)


def test_str_input_parses_like_et() -> None:
    text = _rss().decode()
    assert ET.tostring(safe_fromstring(text)) == ET.tostring(ET.fromstring(text))
    with pytest.raises(UnsafeXMLError):
        safe_fromstring("﻿" + DTD + "<r/>")


def test_ncbi_doctype_matches_the_whole_declaration_only() -> None:
    assert ncbi_doctype_end(NCBI_DECL, 0) == len(NCBI_DECL)
    for name, decl in PUBMED_REFUSED.items():
        if name not in ("declaration-after-doctype", "doctype-twice"):
            assert ncbi_doctype_end(decl, 0) != len(decl), name
    reject_dtd(_efetch_body(), allow_ncbi_dtd=True)
    with pytest.raises(UnsafeXMLError):
        reject_dtd(_efetch_body())


def test_the_guard_runs_before_et_and_hands_it_the_body_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []
    monkeypatch.setattr(xml_guard.ET, "fromstring", lambda data: seen.append(data) or "tree")
    assert safe_fromstring(b"<r/>") == "tree"
    assert seen == [b"<r/>"]


# --- Every place that runs the guard can import it ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cwd", "path", "imports"),
    [
        # python worker/run.py: cwd and sys.path are scripts/, as for main.py.
        ("scripts", "scripts", "import fetch_pubmed, agent_tools"),
        # python -m newsroom.pipeline from /app: the repository root is on sys.path.
        (".", ".", "import newsroom.sources"),
    ],
    ids=["worker-scripts", "newsroom-module"],
)
def test_the_guard_imports_where_the_worker_runs(cwd: str, path: str, imports: str) -> None:
    code = (
        f"import sys; sys.path.insert(0, {str(ROOT / path)!r}); {imports}; "
        "from newsroom.xml_guard import safe_fromstring; print(safe_fromstring.__module__)"
    )
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG")}
    result = subprocess.run(
        [sys.executable, "-I", "-B", "-c", code], cwd=ROOT / cwd, env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "newsroom.xml_guard"
