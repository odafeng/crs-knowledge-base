"""DOI review for congress abstracts: Crossref metadata, maintainer text, provenance against that text."""

import re
from pathlib import Path
from unittest.mock import patch

import pytest

from congress_abstracts import CongressAbstractError, load_congress_paper, read_abstract
from create_issues import format_issue_body
from provenance import evaluate_paper_gate, numbers_not_in_abstract
from publish import render_doc_page
from topic_agents import build_paper_prompt

ROOT = Path(__file__).resolve().parent.parent
DOI = "10.1016/j.annonc.2026.08.1044"
ABSTRACT = "Patients received panitumumab. The response rate was 40%. Median OS was 20.1 months."
PENDING = (
    "10.1016/j.annonc.2026.08.1044",
    "10.1016/j.annonc.2026.08.1066",
    "10.1016/j.annonc.2026.08.1165",
    "10.1016/j.annonc.2025.10.058",
)

CROSSREF = {
    "DOI": DOI,
    "type": "journal-article",
    "title": ["857P Real-world outcomes of anti-EGFR sequencing"],
    "author": [
        {"family": "Hsu", "given": "H-C"},
        {"family": "Chang", "given": "P.H."},
        {"family": "Huang", "given": "W-K"},
        {"family": "Hsieh", "given": "J"},
    ],
    "container-title": ["Annals of Oncology"],
    "short-container-title": ["Ann Oncol"],
    "issued": {"date-parts": [[2026, 12]]},
    "volume": "37",
    "page": "S716",
    # A publisher abstract must not become the text the gate checks.
    "abstract": "<jats:p>The response rate was 99%.</jats:p>",
}


def _write(
    directory: Path, body: str = ABSTRACT, header: str = "# https://doi.org/10.1016/j.annonc.2026.08.1044\n"
) -> None:
    (directory / "10.1016_j.annonc.2026.08.1044.txt").write_text(header + "\n" + body, encoding="utf-8")


def _load(directory: Path) -> dict:
    with patch("congress_abstracts.fetch_crossref", return_value=CROSSREF) as fetch:
        paper = load_congress_paper(DOI, directory)
    fetch.assert_called_once_with(DOI)
    return paper


def test_comment_header_is_not_part_of_the_abstract(tmp_path):
    _write(tmp_path, header="# n=999 copied from a slide, ignore\n")
    text = read_abstract(DOI, tmp_path)
    assert text == ABSTRACT
    assert "999" not in text


def test_metadata_comes_from_crossref_and_the_abstract_comes_from_the_file(tmp_path):
    _write(tmp_path)
    paper = _load(tmp_path)
    assert paper["source"] == "conference_abstract"
    assert paper["publication_types"] == ["Congress abstract"]
    assert paper["crossref_type"] == "journal-article"
    assert paper["journal"] == "Ann Oncol"
    assert paper["year"] == "2026"
    assert paper["pages"] == "S716"
    assert paper["authors"].startswith("Hsu H-C, Chang P.H., Huang W-K")
    assert paper["authors"].endswith("et al.")
    assert paper["title"].startswith("857P")
    assert "99" not in paper["abstract"]
    assert "40%" in paper["abstract"]
    assert paper["pmid"] == ""
    assert paper["link"] == f"https://doi.org/{DOI}"


def test_provenance_rejects_a_number_the_abstract_file_does_not_contain(tmp_path):
    _write(tmp_path)
    paper = _load(tmp_path)
    assert numbers_not_in_abstract("ORR 99%", paper["abstract"]) == ["99"]
    assert numbers_not_in_abstract("response 40%; OS 20.1", paper["abstract"]) == []

    paper.update(
        topic="mCRC-RAS-wt",
        abstract_status="full",
        ai_suggested_js={
            "id": "hsu-2026",
            "studyType": "Post-hoc analysis",
            "n": None,
            "regimen": "panitumumab",
            "endpoint": "ORR",
            "result": "ORR 99%",
            "bottomLine": "ORR 99%",
        },
        ai_bottom_line="ORR 99%",
        ai_evidence=[{"claim": "ORR 99%", "source": "abstract", "quote": "response rate was 99%", "url": None}],
    )
    reasons = evaluate_paper_gate(paper, {"mCRC-RAS-wt"}).reasons
    assert any("99" in reason for reason in reasons)

    paper["ai_suggested_js"] = {
        "id": "hsu-2026",
        "studyType": "Post-hoc analysis",
        "n": None,
        "regimen": "panitumumab",
        "endpoint": "ORR",
        "result": "Median OS was 20.1 months.",
        "bottomLine": "The response rate was 40%.",
    }
    paper["ai_bottom_line"] = "The response rate was 40%."
    paper["ai_evidence"] = [
        {"claim": "40%", "source": "abstract", "quote": "The response rate was 40%.", "url": None},
        {"claim": "20.1 months", "source": "abstract", "quote": "Median OS was 20.1 months.", "url": None},
    ]
    assert evaluate_paper_gate(paper, {"mCRC-RAS-wt"}).passed


def test_missing_file_fails_before_crossref(tmp_path):
    with (
        patch("congress_abstracts.fetch_crossref") as fetch,
        pytest.raises(CongressAbstractError, match="沒有摘要檔"),
    ):
        load_congress_paper(DOI, tmp_path)
    fetch.assert_not_called()


def test_a_doi_that_escapes_the_directory_is_refused(tmp_path):
    with pytest.raises(CongressAbstractError):
        load_congress_paper("10.1016/../../etc/passwd", tmp_path)


def test_the_classifier_and_the_issue_call_it_a_conference_abstract():
    paper = {"source": "conference_abstract", "title": "857P", "abstract": ABSTRACT, "gate_reasons": ["held"]}
    assert "不是同儕審查全文" in build_paper_prompt(paper)
    assert "不是同儕審查全文" not in build_paper_prompt({"source": "pubmed", "title": "A trial"})
    body = format_issue_body(paper)
    assert "CONFERENCE ABSTRACT（會議摘要，非同儕審查全文）" in body
    assert "不是同儕審查全文" in body


def test_the_published_page_matches_the_handwritten_esmo_note():
    paper = {
        "source": "conference_abstract",
        "title": "857P Real-world outcomes",
        "abstract": ABSTRACT,
        "pmid": "",
        "ai_analysis": "摘要整理",
        "ai_evidence": [],
    }
    entry = {
        "id": "hsu-2026",
        "year": 2026,
        "journal": "Ann Oncol",
        "studyType": "Post-hoc analysis",
        "n": None,
        "regimen": "panitumumab",
        "endpoint": "ORR",
        "result": "Median OS was 20.1 months.",
        "bottomLine": "The response rate was 40%.",
        "doi": DOI,
        "review": {"status": "accepted", "publishedAt": "2026-12-02"},
    }
    page = render_doc_page(paper, entry)
    assert "No peer-reviewed journal full text is available." in page
    assert "會議摘要" in page
    assert "PubMed 摘要" not in page
    assert "不是同儕審查全文" in page
    assert "fulltext" not in page

    pubmed = render_doc_page({**paper, "source": "pubmed"}, entry)
    assert "PubMed 摘要" in pubmed
    assert "No peer-reviewed journal full text" not in pubmed


def test_worker_image_copies_the_abstract_directory():
    dockerfile = (ROOT / "worker/Dockerfile").read_text(encoding="utf-8")
    ignore = (ROOT / "worker/Dockerfile.dockerignore").read_text(encoding="utf-8")
    assert "COPY data/congress-abstracts ./data/congress-abstracts" in dockerfile
    assert "!data/congress-abstracts" in ignore


def test_pending_annals_abstracts_are_listed_until_the_text_is_in_the_repo():
    todo = (ROOT / "data/congress-abstracts/TODO.md").read_text(encoding="utf-8")
    found = re.findall(r"10\.\d{4,9}/[-._;()a-z0-9]+", todo)
    assert list(dict.fromkeys(found)) == list(PENDING)
    for doi in PENDING:
        name = doi.replace("/", "_") + ".txt"
        assert not (ROOT / "data/congress-abstracts" / name).exists()
