"""Tests for journal feed fetcher (PubMed-backed)."""

from unittest.mock import patch

import pytest

from fetch_rss import AllFeedsFailedError, _assign_topic, _extract_doi, _journal_query, _matches_topic, fetch_rss


class TestExtractDoi:
    def test_extracts_from_url(self):
        assert _extract_doi("https://doi.org/10.1056/NEJMoa1234567") == "10.1056/NEJMoa1234567"

    def test_extracts_from_text(self):
        text = "Published online: doi: 10.1038/s41591-024-03443-3. Available at..."
        assert _extract_doi(text) == "10.1038/s41591-024-03443-3"

    def test_returns_empty_for_no_doi(self):
        assert _extract_doi("No DOI here") == ""
        assert _extract_doi("") == ""
        assert _extract_doi(None) == ""


class TestMatchesTopic:
    def test_matches_case_insensitive(self):
        entry = {"title": "New BRAF V600E Trial Results", "abstract": ""}
        assert _matches_topic(entry, ["BRAF"]) is True

    def test_no_match(self):
        entry = {"title": "Lung Cancer Update", "abstract": "NSCLC treatment"}
        assert _matches_topic(entry, ["colorectal", "BRAF"]) is False

    def test_matches_in_abstract(self):
        entry = {"title": "New Trial", "abstract": "encorafenib in colorectal cancer"}
        assert _matches_topic(entry, ["colorectal"]) is True


class TestJournalQuery:
    def test_scopes_to_journal_and_colorectal(self):
        q = _journal_query("N Engl J Med")
        assert '"N Engl J Med"[Journal]' in q
        assert "colorectal" in q.lower()

    def test_specialty_journal_is_queried_whole(self):
        # Anorectal papers in a colorectal specialty journal seldom say colorectal/colon/rectal (ADR-0035).
        assert _journal_query("Colorectal Dis", whole_journal=True) == '"Colorectal Dis"[Journal]'

    @patch("fetch_rss.efetch", return_value=[])
    @patch("fetch_rss.esearch", return_value=[])
    @patch("fetch_rss.load_tracked_dois", return_value={})
    @patch("fetch_rss.load_queries")
    def test_only_specialty_feeds_drop_the_colorectal_filter(self, mock_queries, _tracked, mock_esearch, _efetch):
        mock_queries.return_value = {
            "mCRC-BRAF-V600E": {"rss_filter_terms": ["BRAF"]},
            "rss_feeds": [
                {"name": "NEJM", "pubmed_journal": "N Engl J Med"},
                {"name": "Colorectal Disease", "pubmed_journal": "Colorectal Dis", "specialty": True},
            ],
        }
        fetch_rss()
        queries = [c.args[0] for c in mock_esearch.call_args_list]
        assert queries[0] == _journal_query("N Engl J Med")
        assert queries[1] == '"Colorectal Dis"[Journal]'


class TestAssignTopic:
    def test_assigns_first_matching_topic(self):
        topics_config = {
            "mCRC-BRAF-V600E": {"rss_filter_terms": ["BRAF", "encorafenib"]},
            "mCRC-KRAS-G12C": {"rss_filter_terms": ["sotorasib"]},
        }
        art = {"title": "encorafenib in colorectal cancer", "abstract": ""}
        assert _assign_topic(art, topics_config) == "mCRC-BRAF-V600E"

    def test_returns_empty_when_no_match(self):
        topics_config = {"mCRC-BRAF-V600E": {"rss_filter_terms": ["BRAF"]}}
        art = {"title": "Pancreatic cancer trial", "abstract": ""}
        assert _assign_topic(art, topics_config) == ""


def _queries():
    return {
        "mCRC-BRAF-V600E": {"rss_filter_terms": ["BRAF", "colorectal"]},
        "rss_feeds": [{"name": "NEJM", "pubmed_journal": "N Engl J Med"}],
    }


class TestFetchRss:
    @patch("fetch_rss.efetch", return_value=[])
    @patch("fetch_rss.esearch", return_value=[])
    @patch("fetch_rss.load_tracked_dois", return_value={})
    @patch("fetch_rss.load_queries")
    def test_returns_empty_when_no_articles(self, mock_queries, mock_tracked, mock_esearch, mock_efetch):
        mock_queries.return_value = _queries()
        assert fetch_rss() == []

    @patch("fetch_rss.efetch")
    @patch("fetch_rss.esearch", return_value=["1", "2"])
    @patch("fetch_rss.load_tracked_dois", return_value={})
    @patch("fetch_rss.load_queries")
    def test_filters_and_assigns_topic(self, mock_queries, mock_tracked, mock_esearch, mock_efetch):
        mock_queries.return_value = _queries()
        mock_efetch.return_value = [
            {"pmid": "1", "doi": "10.1056/test1", "title": "BRAF V600E colorectal cancer", "abstract": ""},
            {"pmid": "2", "doi": "10.1056/test2", "title": "Lung cancer immunotherapy", "abstract": ""},
        ]
        results = fetch_rss()
        assert len(results) == 1
        assert results[0]["doi"] == "10.1056/test1"
        assert results[0]["topic"] == "mCRC-BRAF-V600E"
        assert results[0]["source"] == "journal"

    @patch("fetch_rss.efetch")
    @patch("fetch_rss.esearch", return_value=["1"])
    @patch("fetch_rss.load_tracked_dois", return_value={"10.1056/test1": {"topic": "x"}})
    @patch("fetch_rss.load_queries")
    def test_skips_tracked_dois(self, mock_queries, mock_tracked, mock_esearch, mock_efetch):
        mock_queries.return_value = _queries()
        mock_efetch.return_value = [
            {"pmid": "1", "doi": "10.1056/test1", "title": "BRAF colorectal", "abstract": ""},
        ]
        assert fetch_rss() == []

    @patch("fetch_rss.esearch", side_effect=OSError("network down"))
    @patch("fetch_rss.load_tracked_dois", return_value={})
    @patch("fetch_rss.load_queries")
    def test_raises_when_all_feeds_fail(self, mock_queries, mock_tracked, mock_esearch):
        mock_queries.return_value = _queries()
        with pytest.raises(AllFeedsFailedError):
            fetch_rss()

    @patch("fetch_rss.efetch", return_value=[])
    @patch("fetch_rss.esearch")
    @patch("fetch_rss.load_tracked_dois", return_value={})
    @patch("fetch_rss.load_queries")
    def test_partial_failure_does_not_raise(self, mock_queries, mock_tracked, mock_esearch, mock_efetch):
        mock_queries.return_value = {
            "mCRC-BRAF-V600E": {"rss_filter_terms": ["BRAF"]},
            "rss_feeds": [
                {"name": "NEJM", "pubmed_journal": "N Engl J Med"},
                {"name": "JCO", "pubmed_journal": "J Clin Oncol"},
            ],
        }
        # First feed errors, second succeeds (empty) — should NOT raise.
        mock_esearch.side_effect = [OSError("boom"), []]
        assert fetch_rss() == []


class TestJournalRouting:
    """Journal-feed papers are judged by the topic their own terms point to."""

    @pytest.fixture
    def topics(self):
        from config import load_queries

        queries = load_queries()  # the production configuration, in its real order
        return {k: v for k, v in queries.items() if k not in ("rss_feeds", "conference_seasons")}

    @pytest.mark.parametrize(
        ("title", "expected"),
        [
            # Used to go to BRAF: "colorectal" matched the first topic listed.
            ("Pembrolizumab in MSI-H colorectal cancer: 5-year follow-up", "mCRC-MSI-H"),
            ("Sotorasib plus panitumumab in KRAS G12C colorectal cancer", "mCRC-KRAS-G12C"),
            ("Encorafenib in BRAF V600E colorectal cancer", "mCRC-BRAF-V600E"),
            ("Robotic TME versus laparoscopic surgery for rectal cancer", "robotic-surgery"),
            ("Intracorporeal versus extracorporeal anastomosis in laparoscopic right colectomy", "robotic-surgery"),
            (
                "Transanal total mesorectal excision versus laparoscopic TME for rectal cancer (COLOR III)",
                "robotic-surgery",
            ),
            (
                "Indocyanine green fluorescence angiography to prevent anastomotic leak in rectal surgery",
                "robotic-surgery",
            ),
            # Explicit generic-CRS oncology terms (no longer blind catch-all fallback, T4 #285).
            ("Adjuvant chemotherapy duration in stage III colorectal cancer", "generic-CRS"),
            # "treatment" contains "tme"; it must not read as the robotic term TME.
            ("Total neoadjuvant treatment for rectal cancer", "generic-CRS"),
            # Unmatched general colorectal paper returns '' rather than being dumped into generic-CRS.
            ("Economic burden of screening outreach in community clinics", ""),
        ],
    )
    def test_assignment(self, topics, title, expected):
        assert _assign_topic({"title": title, "abstract": ""}, topics) == expected

    def test_more_specific_matches_win(self, topics):
        art = {"title": "Encorafenib for BRAF V600E colorectal cancer that is also dMMR", "abstract": ""}
        assert _assign_topic(art, topics) == "mCRC-BRAF-V600E"  # 2 BRAF terms vs 1 MSI-H term

    @patch("fetch_rss.efetch")
    @patch("fetch_rss.esearch", return_value=["1", "2"])
    @patch("fetch_rss.load_tracked_dois", return_value={})
    @patch("fetch_rss.load_queries")
    def test_topic_filter_keeps_only_that_topic(self, mock_queries, _tracked, _esearch, mock_efetch, topics):
        mock_queries.return_value = {**topics, "rss_feeds": [{"name": "JCO", "pubmed_journal": "J Clin Oncol"}]}
        mock_efetch.return_value = [
            {"pmid": "1", "doi": "10.1/her2", "title": "Tucatinib in HER2 colorectal cancer", "abstract": ""},
            {"pmid": "2", "doi": "10.1/braf", "title": "Encorafenib in BRAF colorectal cancer", "abstract": ""},
        ]
        results = fetch_rss(topic="mCRC-HER2")
        assert {r["doi"] for r in results} == {"10.1/her2"}
        assert all(r["topic"] == "mCRC-HER2" for r in results)

    def test_journal_list_and_generic_query_cover_major_crc_and_surgical_venues(self):
        from config import load_queries

        queries = load_queries()
        journals = {f["pubmed_journal"] for f in queries["rss_feeds"]}
        for expected in ("Lancet", "Lancet Gastroenterol Hepatol", "JAMA Surg", "Dis Colon Rectum"):
            assert expected in journals
        specialty = {f["pubmed_journal"] for f in queries["rss_feeds"] if f.get("specialty")}
        assert specialty == {"Dis Colon Rectum", "Colorectal Dis", "Int J Colorectal Dis", "Tech Coloproctol"}

        generic_q = queries["generic-CRS"]["pubmed_query"].lower()
        assert "total neoadjuvant" in generic_q
        assert "ctdna-guided" in generic_q
        assert "adjuvant chemotherapy" in generic_q
        assert "zanzalintinib" in generic_q

        surgery_q = queries["robotic-surgery"]["pubmed_query"].lower()
        assert "laparoscopic" in surgery_q
        assert "tatme" in surgery_q
        assert "anastomotic leak" in surgery_q
        assert "complete mesocolic excision" in surgery_q
