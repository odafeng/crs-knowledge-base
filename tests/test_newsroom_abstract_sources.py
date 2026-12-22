"""Abstracts from open sources when the publisher refuses the pipeline, and the daily retry (ADR-0059)."""

import json
import os
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import newsroom.pipeline as pipeline
import pytest
from newsroom.abstract_sources import FetchedText, SourcePendingError, doi_from_url, fetch_doi_source, find_abstract
from newsroom.editorial import build_draft_prompt, source_plain_text, verify_candidate_source
from newsroom.publisher import NewsroomFlags
from newsroom.sources import WAYBACK_LATEST, FetchResult, UpstreamHTTPError, parse_crossref_works

from taxonomy_registry import load_registry

DOI = "10.1001/jamaoncol.2026.5377"
URL = f"https://doi.org/{DOI}"
LONG = "Of 889 patients, 63.2% met the activity target at 3 years (HR 0.72, p<0.05) in those aged >65 years. " * 3
TODAY = date(2026, 12, 22)

# The 11 Annals of Oncology items rejected on 2026-12-21, with their titles shortened.
ESMO_ASIA_TITLES = [
    "186P Postoperative intraperitoneal raltitrexed after cytoreductive surgery: A phase Ib colorectal cancer study",
    "188P Metastasectomy, hepatic resection margin status, and survival in metastatic colorectal cancer: A Taiwanese multicenter cohort",
    "191eP Mitochondria-targeted therapy with sodium nucleinate in metastatic CRC: A randomized trial",
    "192P Sintilimab plus bevacizumab and CapeOx in RAS-mutant colorectal cancer: Biomarker analyses of the BBCAPX-II study",
    "193eP Precemtabart tocentecan in Chinese patients with metastatic colorectal cancer: Results from a study",
    "208eP Survival outcomes of signet ring cell carcinoma in colorectal cancer: A SEER database analysis",
    "214eP Unsupervised meta-clustering reveals distinct colorectal cancer phenotypes in a Malaysian cohort",
    "215eP Development of a prognostic nomogram in locally advanced colorectal cancer: A cohort study",
    "230eP Hispanic ethnicity and disparity in early-onset colorectal cancer: A SEER analysis",
    "231eP Relationship of tumour sidedness with survival in colon cancer: A retrospective cohort",
    "236eP Gap between recommended systemic therapy and the formulary for metastatic colorectal cancer: An analysis",
]


def _crossref(abstract: str | None, doi: str = DOI) -> bytes:
    work: dict[str, Any] = {"DOI": doi.upper(), "title": ["Predictors of <i>Adherence</i>"]}
    if abstract is not None:
        work["abstract"] = abstract
    return json.dumps({"message": work}).encode()


def _europepmc(*records: dict[str, Any]) -> bytes:
    return json.dumps({"hitCount": len(records), "resultList": {"result": list(records)}}).encode()


def _web(crossref: Any = 404, europepmc: Any = _europepmc(), publisher: Any = 403, archive: Any = 404):
    """Answers by host: bytes is a body, an int a status, an exception is raised. Records the hosts asked."""
    asked: list[str] = []

    def fetch(url: str) -> FetchResult:
        if url.startswith(WAYBACK_LATEST):
            name, answer = "archive", archive
        elif url.startswith("https://api.crossref.org/"):
            name, answer = "crossref", crossref
        elif url.startswith("https://www.ebi.ac.uk/"):
            name, answer = "europepmc", europepmc
        else:
            name, answer = "publisher", publisher
        asked.append(name)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, int):
            raise UpstreamHTTPError(answer, url)
        return FetchResult(url=url, status=200, body=answer)

    return fetch, asked


@pytest.mark.parametrize(
    ("url", "doi"),
    [
        ("https://doi.org/10.1016/j.annonc.2026.10.426", "10.1016/j.annonc.2026.10.426"),
        ("https://doi.org/10.1200/JCO.2025.43.4_suppl.157", "10.1200/jco.2025.43.4_suppl.157"),
        (
            "https://academic.oup.com/oncolo/advance-article/doi/10.1093/oncolo/oyag477/9200263",
            "10.1093/oncolo/oyag477",
        ),
        ("https://www.nejm.org/doi/full/10.1056/NEJMoa9999999?query=x", "10.1056/nejmoa9999999"),
        ("https://doi.org/", None),
        ("https://www.fda.gov/x", None),
        ("https://unknown.example/doi/10.1056/NEJMoa9999999", None),
    ],
)
def test_the_doi_is_read_from_resolver_and_known_publisher_urls(url: str, doi: str | None) -> None:
    assert doi_from_url(url) == doi


def test_a_page_the_publisher_serves_is_used_as_it_is() -> None:
    fetch, asked = _web(publisher=b"<p>Full page</p>")
    assert fetch_doi_source(URL, DOI, fetch=fetch) == FetchedText(b"<p>Full page</p>", "publisher")
    assert asked == ["publisher"]


def test_a_refused_page_is_replaced_by_the_abstract_the_publisher_deposited() -> None:
    markup = f"<jats:title>Abstract</jats:title><jats:p>{LONG.replace('<', '&lt;').replace('>', '&gt;')}</jats:p>"
    fetch, asked = _web(crossref=_crossref(markup))
    got = fetch_doi_source(URL, DOI, fetch=fetch)
    assert got.origin == "crossref" and got.abstract_only
    assert asked == ["publisher", "crossref"]
    text = source_plain_text(got)
    # What the number gate reads: title and abstract, no markup, and "p<0.05 ... >65" intact.
    assert text.startswith("Predictors of Adherence Abstract Of 889 patients")
    assert "(HR 0.72, p<0.05) in those aged >65 years" in text


def test_europe_pmc_is_asked_when_crossref_has_no_abstract() -> None:
    record = {"doi": DOI, "title": "Predictors", "abstractText": f"<h4>Results</h4>{LONG}"}
    fetch, asked = _web(crossref=_crossref(None), europepmc=_europepmc(record))
    got = fetch_doi_source(URL, DOI, fetch=fetch)
    assert got.origin == "europepmc" and "p<0.05) in those aged >65" in source_plain_text(got)
    assert asked == ["publisher", "crossref", "europepmc"]


def test_an_abstract_of_another_doi_or_a_stub_is_never_used() -> None:
    other = {"doi": "10.1001/other", "title": "Other", "abstractText": LONG}
    fetch, _ = _web(crossref=_crossref("<jats:p>See the article.</jats:p>"), europepmc=_europepmc(other))
    assert find_abstract(DOI, fetch=fetch) == (None, {"crossref": "no abstract", "europepmc": "no abstract"})
    fetch, _ = _web(crossref=_crossref(LONG, doi="10.1001/other"))
    assert find_abstract(DOI, fetch=fetch)[0] is None


def test_one_source_failing_does_not_stop_the_next() -> None:
    record = {"doi": DOI, "title": "Predictors", "abstractText": LONG}
    fetch, _ = _web(crossref=OSError("upstream HTTP 503"), europepmc=_europepmc(record))
    found, answers = find_abstract(DOI, fetch=fetch)
    assert found is not None and found.origin == "europepmc"
    assert answers == {"crossref": "upstream HTTP 503", "europepmc": "abstract"}


@pytest.mark.parametrize("refusal", [401, 403, OSError("timed out")])
def test_no_text_anywhere_is_pending_and_names_every_source(refusal: Any) -> None:
    fetch, asked = _web(crossref=_crossref(None), publisher=refusal)
    with pytest.raises(SourcePendingError, match=r"crossref: no abstract, europepmc: no abstract.*no archived copy"):
        fetch_doi_source(URL, DOI, fetch=fetch)
    assert asked == ["publisher", "crossref", "europepmc", "archive"]


def test_a_missing_page_is_still_an_error_and_not_pending() -> None:
    fetch, asked = _web(publisher=404)
    with pytest.raises(UpstreamHTTPError, match="HTTP 404"):
        fetch_doi_source(URL, DOI, fetch=fetch)
    assert asked == ["publisher"]


def test_only_doi_candidates_take_the_new_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "fetch_doi_source", lambda url, doi: FetchedText(doi.encode(), "crossref"))
    monkeypatch.setattr(pipeline, "fetch_primary_source", lambda url: b"page")
    assert pipeline.default_fetcher(URL) == FetchedText(DOI.encode(), "crossref")
    assert pipeline.default_fetcher("https://www.fda.gov/x") == b"page"


def test_a_draft_from_an_abstract_is_told_so() -> None:
    check = verify_candidate_source({"canonical_url": URL}, fetcher=lambda _u: FetchedText(LONG.encode(), "crossref"))
    assert check.ok and check.abstract_only
    registry = load_registry()
    assert "僅依摘要撰寫" in build_draft_prompt({"abstract_only": True}, LONG, registry)
    full = build_draft_prompt({}, LONG, registry)
    assert "僅依摘要撰寫" not in full and "原始來源全文" in full


@pytest.mark.parametrize("title", ESMO_ASIA_TITLES)
def test_esmo_supplement_abstracts_are_labelled_conference(title: str) -> None:
    work = {"DOI": "10.1016/j.annonc.2026.10.426", "title": [title], "container-title": ["Annals of Oncology"]}
    (event,) = parse_crossref_works(json.dumps({"message": {"items": [work]}}).encode())
    assert event.raw_metadata["evidence_status"] == "conference"


@pytest.mark.parametrize(
    ("doi", "title", "journal", "status"),
    [
        ("10.1016/j.annonc.2026.11.001", "Phase III trial of X in colorectal cancer", "Annals of Oncology", "peer_reviewed"),
        ("10.1016/j.annonc.2026.11.002", "5-year outcomes of a colorectal cancer trial", "Annals of Oncology", "peer_reviewed"),
        ("10.1200/jco.2025.43.4_suppl.157", "Colorectal liver metastases: a trial", "Journal of Clinical Oncology", "conference"),
        ("10.1200/jco-26-00001", "A colorectal cancer trial", "Journal of Clinical Oncology", "peer_reviewed"),
    ],
)  # fmt: skip
def test_papers_keep_the_peer_reviewed_label(doi: str, title: str, journal: str, status: str) -> None:
    work = {"DOI": doi, "title": [title], "container-title": [journal]}
    (event,) = parse_crossref_works(json.dumps({"message": {"items": [work]}}).encode())
    assert event.raw_metadata["evidence_status"] == status


# --- Retry, against the database ---------------------------------------------------------------------------------------

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")


@pytest.fixture
def conn() -> Iterator[Any]:
    if not DB_URL:
        if os.environ.get("GUTHUB_REQUIRE_DB"):
            pytest.fail("GUTHUB_TEST_DATABASE_URL is required")
        pytest.skip("GUTHUB_TEST_DATABASE_URL not set")
    import psycopg

    with psycopg.connect(DB_URL, autocommit=True) as connection, connection.transaction(force_rollback=True):
        yield connection


def _candidate(conn: Any) -> None:
    conn.execute(
        "insert into app.news_candidates (dedup_key, canonical_url, title, event_type, published_at, raw_metadata)"
        " values ('evt:pending', %s, 'Exercise after colon cancer: a trial', 'trial', %s,"
        ' \'{"evidence_status": "peer_reviewed"}\')',
        (URL, TODAY),
    )


def _row(conn: Any) -> tuple[Any, ...]:
    return conn.execute(
        "select status, rejection_reason, gate_route, raw_metadata from app.news_candidates"
        " where dedup_key = 'evt:pending'"
    ).fetchone()


def _run(conn: Any, today: date, fetcher: Any, calls: list[str] | None = None) -> dict[str, Any]:
    def caller(prompt: str, schema: dict[str, Any]) -> tuple[dict[str, Any], float]:
        if calls is not None:
            calls.append(prompt)
        return {}, 0.0

    return pipeline.run(
        conn,
        flags=NewsroomFlags(collect_enabled=True, draft_enabled=True),
        today=today,
        poll=lambda: [],
        repo="o/inbox",
        fetcher=fetcher,
        model_caller=lambda: (caller, "test-model"),
        now=datetime(today.year, today.month, today.day, 1, tzinfo=UTC),
    )


def test_a_pending_candidate_is_tried_once_a_day_and_rejected_after_the_limit(conn: Any) -> None:
    tries: list[str] = []

    def pending(url: str) -> bytes:
        tries.append(url)
        raise SourcePendingError("HTTP 403; no open abstract")

    _candidate(conn)
    out = _run(conn, TODAY, pending)
    assert out["draft"]["counts"] == {"source_pending": 1} and out["draft"]["rejections"] == []
    assert out["summary"]["draft"]["source_pending"] == 1 and out["summary"]["draft"]["rejected"] == 0
    status, reason, route, meta = _row(conn)
    assert (status, reason, route) == ("new", None, None)
    assert meta["evidence_status"] == "peer_reviewed"
    assert meta["source_retry"]["first"] == meta["source_retry"]["last"] == "2026-12-22"

    _run(conn, TODAY, pending)  # the day's later runs leave it alone
    assert len(tries) == 1
    _run(conn, TODAY + timedelta(days=1), pending)
    assert len(tries) == 2 and _row(conn)[3]["source_retry"]["attempts"] == 2

    out = _run(conn, TODAY + timedelta(days=pipeline.SOURCE_RETRY_DAYS), pending)
    assert out["draft"]["counts"] == {"rejected": 1}
    status, reason, route, _ = _row(conn)
    assert (status, route) == ("rejected", "editorial_reject") and "no open abstract" in reason


def test_an_abstract_that_appears_later_is_drafted_and_its_source_recorded(conn: Any) -> None:
    def pending(url: str) -> bytes:
        raise SourcePendingError("HTTP 403; no open abstract")

    _candidate(conn)
    _run(conn, TODAY, pending)
    calls: list[str] = []
    _run(conn, TODAY + timedelta(days=2), lambda url: FetchedText(LONG.encode(), "europepmc"), calls)
    assert len(calls) == 1 and "僅依摘要撰寫" in calls[0]
    assert _row(conn)[3]["text_origin"] == "europepmc"
