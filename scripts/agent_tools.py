"""Tools available to each topic-specific AI agent.

Each agent can autonomously decide to:
1. Search PubMed for related/citing papers
2. Fetch full paper details by PMID
3. Look up existing papers in the knowledge base
4. Fetch a web page (DOI, conference abstract, etc.)
"""

import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

from config import (
    NCBI_API_KEY,
    PUBMED_FETCH_URL,
    PUBMED_SEARCH_URL,
    RELEVANCE_THRESHOLD,
    load_tracked_dois,
    tracked_papers,
)
from fetch_pubmed import article_title
from net import fetch_json, fetch_with_retry

# The DTD guard (#530) lives in newsroom/, at the repository root, as publish.py's newsroom import does.
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from newsroom.xml_guard import UnsafeXMLError, safe_fromstring  # noqa: E402

# ---------------------------------------------------------------------------
# Tool definitions (JSON schema for Claude API)
# ---------------------------------------------------------------------------

AGENT_TOOLS = [
    {
        "name": "search_pubmed",
        "description": (
            "Search PubMed for papers matching a query. Use this to find related papers, "
            "check if a trial has follow-up publications, or find citing articles. "
            "Returns titles, PMIDs, DOIs, and abstracts."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "PubMed search query. Supports MeSH terms, boolean operators, field tags like [AU], [TI], [PMID].",
                },
                "max_results": {
                    "type": "integer",
                    "description": "Maximum number of results to return (default 5, max 10).",
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "fetch_paper_details",
        "description": (
            "Fetch full metadata and abstract for a paper by PMID. "
            "Use this when you need the complete abstract text to assess a paper's methodology and results."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "pmid": {
                    "type": "string",
                    "description": "PubMed ID (numeric string).",
                },
            },
            "required": ["pmid"],
        },
    },
    {
        "name": "lookup_existing_papers",
        "description": (
            "Look up what papers are already tracked in the Seminar Hegemon knowledge base. "
            "Use this to check if a paper or its predecessor is already in the KB, "
            "and to understand the relations between existing papers."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "topic": {
                    "type": "string",
                    "description": "Topic to look up. Options: mCRC-BRAF-V600E, mCRC-KRAS-G12C, mCRC-MSI-H, mCRC-HER2, mCRC-RAS-wt, generic-CRS, robotic-surgery",
                },
            },
            "required": ["topic"],
        },
    },
    {
        "name": "web_fetch",
        "description": (
            "Fetch the text content of a web page. Use this to read a DOI landing page, "
            "conference abstract page, or journal article page for additional context."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "description": "URL to fetch.",
                },
            },
            "required": ["url"],
        },
    },
    {
        "name": "query_guidelines",
        "description": (
            "Search PubMed for the latest ASCO/ESMO/NCCN clinical guideline articles. "
            "Use this to check what the current guideline recommendation is for a specific "
            "biomarker, treatment line, or clinical scenario. This helps you determine whether "
            "a new paper changes the standard of care. "
            "Example questions: "
            "'What is the ASCO guideline for first-line BRAF V600E mCRC treatment?', "
            "'Does NCCN recommend immunotherapy for MSI-H mCRC in the neoadjuvant setting?'"
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "question": {
                    "type": "string",
                    "description": "A clinical guideline question in English. Be specific about the biomarker, disease stage, and treatment line.",
                },
            },
            "required": ["question"],
        },
    },
]

# ---------------------------------------------------------------------------
# Tool implementations
# ---------------------------------------------------------------------------


_TOOL_DISPATCH = {
    "search_pubmed": lambda inp: _tool_search_pubmed(inp),
    "fetch_paper_details": lambda inp: _tool_fetch_paper_details(inp),
    "lookup_existing_papers": lambda inp: _tool_lookup_existing(inp),
    "web_fetch": lambda inp: _tool_web_fetch(inp),
    "query_guidelines": lambda inp: _tool_query_guidelines(inp),
}


def execute_tool(tool_name: str, tool_input: dict) -> str:
    """Execute a tool and return the result string.

    Network errors and known exceptions → error JSON for the agent.
    Programming errors (KeyError, TypeError, etc.) → re-raised for debugging.
    """
    handler = _TOOL_DISPATCH.get(tool_name)
    if not handler:
        return json.dumps({"error": f"Unknown tool: {tool_name}"})

    try:
        return handler(tool_input)
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as e:
        # Network errors — agent can decide to retry or use a different tool
        return json.dumps({"error": f"Network error in {tool_name}: {e}"})
    except (json.JSONDecodeError, ET.ParseError, UnsafeXMLError) as e:
        # Parse errors — data was fetched but malformed, or declared a DTD (#530; the message is fixed, no body)
        return json.dumps({"error": f"Parse error in {tool_name}: {e}"})


def _tool_search_pubmed(input_data):
    query = input_data["query"]
    max_results = min(input_data.get("max_results", 5), 10)

    params = {
        "db": "pubmed",
        "term": query,
        "retmax": max_results,
        "retmode": "json",
    }
    if NCBI_API_KEY:
        params["api_key"] = NCBI_API_KEY

    url = f"{PUBMED_SEARCH_URL}?{urllib.parse.urlencode(params)}"
    data = fetch_json(url)

    pmids = data.get("esearchresult", {}).get("idlist", [])
    if not pmids:
        return json.dumps({"results": [], "count": 0})

    time.sleep(0.5)  # PubMed rate limiting (3 req/s without key)

    fetch_params = {"db": "pubmed", "id": ",".join(pmids), "retmode": "xml"}
    if NCBI_API_KEY:
        fetch_params["api_key"] = NCBI_API_KEY
    fetch_url = f"{PUBMED_FETCH_URL}?{urllib.parse.urlencode(fetch_params)}"
    xml_data = fetch_with_retry(fetch_url)

    root = safe_fromstring(xml_data, allow_ncbi_dtd=True)
    results = []
    for article in root.findall(".//PubmedArticle"):
        results.append(_parse_article_brief(article))

    return json.dumps({"results": results, "count": len(results)}, ensure_ascii=False)


def _tool_fetch_paper_details(input_data):
    pmid = input_data["pmid"]
    params = {"db": "pubmed", "id": pmid, "retmode": "xml"}
    if NCBI_API_KEY:
        params["api_key"] = NCBI_API_KEY

    url = f"{PUBMED_FETCH_URL}?{urllib.parse.urlencode(params)}"
    xml_data = fetch_with_retry(url)

    root = safe_fromstring(xml_data, allow_ncbi_dtd=True)
    article = root.find(".//PubmedArticle")
    if not article:
        return json.dumps({"error": f"PMID {pmid} not found"})

    return json.dumps(_parse_article_full(article), ensure_ascii=False)


def _tool_lookup_existing(input_data):
    topic = input_data.get("topic", "")
    tracked = tracked_papers(load_tracked_dois())  # not the reserved repair-retry entry (#578)

    # This topic's papers that reached the KB or a review issue. Low-score papers and
    # commentary are tracked too (so they are not re-processed) but are not "existing papers".
    topic_papers = {
        key: info
        for key, info in tracked.items()
        if info.get("topic") == topic
        and info.get("kind") != "commentary"
        and (info.get("score") is None or info["score"] >= RELEVANCE_THRESHOLD)
    }

    # Also get the JS paper objects from topic_agents
    from topic_agents import _current_kb_context

    papers_js, _ = _current_kb_context()
    js_context = papers_js.get(topic, "")

    return json.dumps(
        {
            "tracked_dois": topic_papers,
            "tracked_count": len(topic_papers),
            "existing_papers_js": js_context[:3000],  # Truncate if very long
        },
        ensure_ascii=False,
    )


def _tool_web_fetch(input_data):
    """Fetch and extract article text from a URL.

    Extraction priority: trafilatura (best) → readability-lxml → error.
    No regex HTML stripping — either the extractor works or we tell the agent.
    """
    url = input_data["url"]

    raw_html = None
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
                "Accept": "text/html,application/xhtml+xml",
            },
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw_html = resp.read().decode("utf-8", errors="replace")
    except Exception as e:
        return json.dumps({"error": f"Failed to fetch {url}: {e}"})

    # 1. Try trafilatura (best quality, handles boilerplate removal)
    try:
        import trafilatura

        text = trafilatura.extract(raw_html, include_comments=False, include_tables=True)
        if text and len(text) > 50:
            title = trafilatura.extract_metadata(raw_html)
            title_str = title.title if title and title.title else ""
            return json.dumps(
                {
                    "title": title_str,
                    "text": text[:4000],
                    "extractor": "trafilatura",
                },
                ensure_ascii=False,
            )
    except ImportError:
        pass

    # 2. Fallback: readability-lxml
    try:
        from readability import Document

        doc = Document(raw_html)
        title = doc.title()
        content = doc.summary()
        text = re.sub(r"<[^>]+>", " ", content)
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) > 50:
            return json.dumps(
                {
                    "title": title,
                    "text": text[:4000],
                    "extractor": "readability",
                },
                ensure_ascii=False,
            )
    except ImportError:
        pass

    # 3. Both extractors failed or returned empty — tell the agent honestly
    return json.dumps(
        {
            "warning": "Could not extract meaningful content from this URL. "
            "The page is likely JS-rendered (SPA) or behind authentication. "
            "Use fetch_paper_details with PMID instead, or search_pubmed for the paper title.",
            "url": url,
            "raw_length": len(raw_html) if raw_html else 0,
        }
    )


def _tool_query_guidelines(input_data):
    """Search PubMed for guideline/consensus articles on the given topic."""
    question = input_data["question"]

    guideline_query = f"({question}) AND (guideline[PT] OR consensus[TI] OR recommendation[TI] OR NCCN[TI] OR ASCO[TI])"
    try:
        pubmed_result = _tool_search_pubmed({"query": guideline_query, "max_results": 5})
        parsed = json.loads(pubmed_result)
        if parsed.get("results"):
            return json.dumps(
                {
                    "source": "pubmed_guideline_search",
                    "results": parsed["results"],
                },
                ensure_ascii=False,
            )
    except Exception:
        pass

    return json.dumps(
        {
            "error": "No guideline articles found on PubMed for this query.",
            "fallback": "Use your built-in domain knowledge to assess guideline relevance.",
        }
    )


# ---------------------------------------------------------------------------
# XML parsing helpers
# ---------------------------------------------------------------------------


def _parse_article_brief(article_elem):
    medline = article_elem.find(".//MedlineCitation")
    art = medline.find(".//Article")
    pmid = medline.findtext(".//PMID", "")
    title = article_title(art)
    journal = art.findtext(".//Journal/ISOAbbreviation", "")
    year = art.findtext(".//Journal/JournalIssue/PubDate/Year", "")

    doi = ""
    for id_elem in article_elem.findall(".//PubmedData/ArticleIdList/ArticleId"):
        if id_elem.get("IdType") == "doi":
            doi = id_elem.text or ""
            break

    # Brief abstract (first 300 chars)
    abstract_parts = []
    for abs_text in art.findall(".//Abstract/AbstractText"):
        abstract_parts.append("".join(abs_text.itertext()))
    abstract = " ".join(abstract_parts)[:300]

    return {
        "pmid": pmid,
        "doi": doi,
        "title": title,
        "journal": journal,
        "year": year,
        "abstract_preview": abstract,
    }


def _parse_article_full(article_elem):
    medline = article_elem.find(".//MedlineCitation")
    art = medline.find(".//Article")
    pmid = medline.findtext(".//PMID", "")
    title = article_title(art)
    journal = art.findtext(".//Journal/ISOAbbreviation", "")
    year = art.findtext(".//Journal/JournalIssue/PubDate/Year", "")

    # Full abstract
    abstract_parts = []
    for abs_text in art.findall(".//Abstract/AbstractText"):
        label = abs_text.get("Label", "")
        text = "".join(abs_text.itertext())
        if label:
            abstract_parts.append(f"{label}: {text}")
        else:
            abstract_parts.append(text)
    abstract = "\n".join(abstract_parts)

    # Authors
    authors = []
    for author in art.findall(".//AuthorList/Author"):
        last = author.findtext("LastName", "")
        initials = author.findtext("Initials", "")
        if last:
            authors.append(f"{last} {initials}".strip())

    # DOI
    doi = ""
    for id_elem in article_elem.findall(".//PubmedData/ArticleIdList/ArticleId"):
        if id_elem.get("IdType") == "doi":
            doi = id_elem.text or ""
            break

    # MeSH terms
    mesh_terms = []
    for mesh in medline.findall(".//MeshHeadingList/MeshHeading/DescriptorName"):
        mesh_terms.append(mesh.text or "")

    return {
        "pmid": pmid,
        "doi": doi,
        "title": title,
        "authors": ", ".join(authors),
        "journal": journal,
        "year": year,
        "abstract": abstract,
        "mesh_terms": mesh_terms[:10],
    }
