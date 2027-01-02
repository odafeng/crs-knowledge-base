"""Read API against the real knowledge base (B5 #62).

A session fixture imports data/*.json with the B4 importer (committing to the test database), then the app connects
as the guthub_api role only. Responses are validated against contracts/openapi.yaml. Needs GUTHUB_TEST_DATABASE_URL;
skips without it unless GUTHUB_REQUIRE_DB=1.
"""

import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from datetime import timedelta
from html import unescape
from pathlib import Path
from typing import Any
from urllib.parse import quote

import psycopg
import pytest
import yaml
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from psycopg.types.json import Jsonb

from guthub_api import search_terms
from guthub_api.content import TOPIC_ORDER, clean
from guthub_api.main import API_PREFIX, create_app
from guthub_api.settings import Settings
from guthub_api.taxonomy import DOMAIN_ORDER

ROOT = Path(__file__).resolve().parents[3]
SPEC = yaml.safe_load((ROOT / "contracts/openapi.yaml").read_text())
RAW = json.loads((ROOT / "data/papers.json").read_text(encoding="utf-8"))
NEWS = json.loads((ROOT / "data/news.json").read_text(encoding="utf-8"))
RAW_PAPERS = {p["id"]: p for block in RAW.values() for p in block.get("papers", [])}

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)

# Same database, but the session runs as guthub_api: the API must work with exactly the grants B3 gives it.
API_URL = f"{DB_URL}{'&' if '?' in DB_URL else '?'}options={quote('-c role=guthub_api')}"


def schema(name: str) -> Draft202012Validator:
    return Draft202012Validator({"$ref": f"#/components/schemas/{name}", "components": SPEC["components"]})


def text(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    assert DB_URL
    subprocess.run(
        [sys.executable, "import_content.py", "--database-url", DB_URL], cwd=ROOT, check=True, capture_output=True
    )
    app = create_app(Settings(environment="test", database_url=API_URL))  # pyright: ignore[reportArgumentType]
    with TestClient(app) as test_client:
        yield test_client


def get(client: TestClient, path: str, **params: Any) -> Any:
    response = client.get(f"{API_PREFIX}{path}", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def all_pages(client: TestClient, path: str, **params: Any) -> list[dict[str, Any]]:
    items, cursor = [], None
    while True:
        page = get(client, path, **params, **({"cursor": cursor} if cursor else {}))
        items += page["items"]
        cursor = page["nextCursor"]
        if cursor is None:
            return items


# --- health --------------------------------------------------------------------------------------------------------


def test_health_checks_the_database(client: TestClient) -> None:
    assert get(client, "/health") == {"status": "ok"}


# --- papers --------------------------------------------------------------------------------------------------------


def test_every_paper_matches_the_contract_and_the_source(client: TestClient) -> None:
    papers = all_pages(client, "/papers", limit=7)
    assert len(papers) == len(RAW_PAPERS)
    assert len({p["id"] for p in papers}) == len(papers)  # pages neither overlap nor skip
    validator = schema("Paper")
    for paper in papers:
        validator.validate(paper)
        raw = RAW_PAPERS[paper["id"]]
        for key in ("year", "journal", "studyType", "regimen", "endpoint", "result", "bottomLine", "source"):
            assert paper[key] == raw[key], (paper["id"], key)
        assert paper["n"] == raw.get("n")
        assert sorted(map(json.dumps, paper["relations"])) == sorted(map(json.dumps, raw.get("relations", [])))
        assert len(paper["commentary"]) == len(raw.get("commentary", []))


def test_paper_detail_keeps_the_evidence_text(client: TestClient) -> None:
    with_detail = [pid for pid, raw in RAW_PAPERS.items() if raw.get("file")]
    for paper_id in with_detail:
        paper = get(client, f"/papers/{paper_id}")
        assert paper["detailHtml"]
        assert "style=" not in paper["detailHtml"]
        assert "target=" not in paper["detailHtml"]
    # Write layer sanitizes HTML once on ingest (K6 #256): stored DB HTML already matches the allowlist.
    assert DB_URL
    with psycopg.connect(DB_URL) as conn:
        for (html,) in conn.execute("select detail_html from app.papers where detail_html <> ''"):
            assert html == clean(html)
            assert text(clean(html)) == text(html)


def test_topic_filter_and_ordering(client: TestClient) -> None:
    papers = all_pages(client, "/papers", topic="mCRC-MSI-H", limit=100)
    expected = {pid for pid, raw in RAW_PAPERS.items() if pid in {p["id"] for p in RAW["mCRC-MSI-H"]["papers"]}}
    assert {p["id"] for p in papers} == expected
    assert [list_date(p) for p in papers] == sorted(map(list_date, papers), reverse=True)


def list_date(paper: dict[str, Any]) -> str:
    """The date a list shows for a paper (contract Paper.addedAt): review.publishedAt, else addedAt, else reviewedAt."""
    return (paper.get("review") or {}).get("publishedAt") or paper.get("addedAt") or paper["reviewedAt"]


def test_paper_list_is_newest_first_not_alphabetical(client: TestClient) -> None:
    # #630: the default list put the newest paper wherever its year and id landed it, not on the first page.
    for detail in ("true", "false"):
        papers = all_pages(client, "/papers", includeDetail=detail, limit=7)
        assert len(papers) == len(RAW_PAPERS)
        assert len({p["id"] for p in papers}) == len(papers)  # the id tie-break keeps pages from overlapping
        # ISO dates sort as text. Ties are broken by id in the database's collation, so only dates are compared here.
        assert [list_date(p) for p in papers] == sorted(map(list_date, papers), reverse=True), detail
    first = get(client, "/papers", limit=1)["items"][0]
    assert list_date(first) == max(map(list_date, papers))


def test_paper_list_q_filters_by_search_text(client: TestClient) -> None:
    # #630: ?q= was accepted and ignored; it now keeps only papers whose search text matches, like /search does.
    everything = all_pages(client, "/papers", includeDetail="false", limit=100)
    # The id is part of search_text; one with "_" also shows the underscore is matched literally, not as a wildcard.
    target = next((p for p in everything if "_" in p["id"]), everything[0])
    term = target["id"]
    hits = all_pages(client, "/papers", q=term, includeDetail="false", limit=100)
    assert target["id"] in {p["id"] for p in hits}
    assert 0 < len(hits) <= len(everything)
    for paper in hits:
        schema("Paper").validate(paper)
    assert all_pages(client, "/papers", q="zzqq-no-such-paper-zzqq", limit=100) == []
    # LIKE wildcards are literal: a bare "%_" matches nothing instead of everything.
    assert all_pages(client, "/papers", q="%_", limit=100) == []
    # Combined with topic, both filters apply.
    by_topic = all_pages(client, "/papers", q=term, topic=target["topic"], limit=100)
    assert {p["id"] for p in by_topic} <= {p["id"] for p in hits}
    assert all(p["topic"] == target["topic"] for p in by_topic)
    for bad in ("x", "  ", "a" * 201):
        assert client.get(f"{API_PREFIX}/papers", params={"q": bad}).status_code == 422, bad


def test_paper_detail_accepts_id_or_slug(client: TestClient) -> None:
    # #630: /papers/{slug} returned 404 whenever the slug differed from the id (BEACON_2019 vs beacon-2019).
    differing = [(pid, pid.lower().replace("_", "-")) for pid in RAW_PAPERS if pid.lower().replace("_", "-") != pid]
    assert differing, "the fixture needs a paper whose slug differs from its id"
    for pid, slug in differing:
        by_id = get(client, f"/papers/{pid}")
        by_slug = get(client, f"/papers/{slug}")
        assert by_id["id"] == by_slug["id"] == pid
        assert by_slug["slug"] == slug
        assert by_slug == by_id
    assert client.get(f"{API_PREFIX}/papers/no-such-paper-630").status_code == 404


def test_both_paper_lists_carry_the_backfill_mark(client: TestClient) -> None:
    # K19: the site builds every "new" list from the slim list; without the mark there, a backfilled paper looked new.
    target = next(iter(RAW_PAPERS))
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute("update app.papers set backfill = true where id = %s", (target,))
    try:
        for detail in ("false", "true"):
            listed = all_pages(client, "/papers", includeDetail=detail, limit=100)
            marked = {p["id"] for p in listed if p.get("backfill")}
            assert marked == {target}, detail
            for paper in listed:
                schema("Paper").validate(paper)
    finally:
        with psycopg.connect(DB_URL, autocommit=True) as conn:
            conn.execute("update app.papers set backfill = false where id = %s", (target,))


def test_slim_paper_list_omits_detail_html_and_by_slug_returns_full_paper(client: TestClient) -> None:
    slim = all_pages(client, "/papers", includeDetail="false", limit=100)
    assert len(slim) == len(RAW_PAPERS)
    validator = schema("Paper")
    for paper in slim:
        validator.validate(paper)
        assert paper["detailHtml"] == ""

    with_detail = next(pid for pid, raw in RAW_PAPERS.items() if raw.get("file"))
    slug = with_detail.lower().replace("_", "-")
    full = get(client, f"/papers/by-slug/{slug}")
    validator.validate(full)
    assert full["id"] == with_detail
    assert full["detailHtml"]
    assert client.get(f"{API_PREFIX}/papers/by-slug/no-such-slug").status_code == 404
    assert client.get(f"{API_PREFIX}/papers/by-slug/INVALID_SLUG").status_code == 422


# --- news ----------------------------------------------------------------------------------------------------------


def test_news_matches_contract_and_source(client: TestClient) -> None:
    stories = all_pages(client, "/news", limit=3)
    assert len(stories) == len(NEWS)
    raw = {n["id"]: n for n in NEWS}
    for story in stories:
        schema("News").validate(story)
        assert story["headline"] == raw[story["id"]]["headline"]
        assert story["review"]["status"] == raw[story["id"]]["review"]["status"]  # AI-unreviewed flag survives
    assert get(client, f"/news/{NEWS[0]['id']}")["id"] == NEWS[0]["id"]


# --- news events (N6 #291, ADR-0031) -------------------------------------------------------------------------------


def test_news_events_expose_only_published_items_and_filter_by_domain_and_search(client: TestClient) -> None:
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        pub_id = "n6-test-pub-event"
        draft_id = "n6-test-draft-event"
        withdrawn_id = "n6-test-withdrawn-event"
        src_id = "n6-test-src"
        try:
            conn.execute(
                "insert into app.news_source_registry"
                " (id, name, source_type, base_url, terms_reviewed_at, trust_tier, enabled, last_error_at, last_error)"
                " values (%s, 'Test Delayed Source', 'regulatory', 'https://example.org', '2026-11-01', 'tier1', true, now(), 'timeout')"
                " on conflict (id) do update set enabled = true, last_error_at = now(), last_success_at = null",
                (src_id,),
            )
            for eid, status, is_withdrawn, headline in (
                (pub_id, "published", False, "TFDA 核准大腸直腸癌新標靶適應症"),
                (draft_id, "draft", False, "未發布草稿秘密事件"),
                (withdrawn_id, "withdrawn", True, "已撤回事件"),
            ):
                conn.execute(
                    "insert into app.news_events"
                    " (id, dedup_key, category, geography, evidence_status, risk_tier, status, review_status,"
                    "  event_date, published_at, effective_date, withdrawn_at)"
                    " values (%s, %s, 'regulatory', 'taiwan', 'approved', 'low', %s, 'reviewed',"
                    "  '2026-11-26', '2026-11-27', '2026-12-01', case when %s then now() else null end)",
                    (eid, f"dedup-{eid}", status, is_withdrawn),
                )
                rev_id = conn.execute(
                    "insert into app.news_revisions"
                    " (event_id, revision_number, headline, what_happened, why_it_matters,"
                    "  clinical_relevance, evidence_limitations, created_by)"
                    " values (%s, 1, %s, 'TFDA 正式公告新適應症', '擴大一線治療選擇',"
                    "  '適用轉移性大腸直腸癌病患', '需確認生物標記檢測', 'test') returning id",
                    (eid, headline),
                ).fetchone()
                assert rev_id is not None
                conn.execute("update app.news_events set current_revision_id = %s where id = %s", (rev_id[0], eid))
                conn.execute(
                    "insert into app.news_event_domains (event_id, domain_slug, is_primary, taxonomy_version)"
                    " values (%s, 'colorectal-oncology', true, '1.0'), (%s, 'endoscopy', false, '1.0')",
                    (eid, eid),
                )
                conn.execute(
                    "insert into app.news_event_sources (event_id, url, title, publisher, source_kind, published_at)"
                    " values (%s, %s, 'TFDA 公告', 'TFDA', 'regulatory', '2026-11-26')",
                    (eid, f"https://www.fda.gov.tw/{eid}"),
                )

            page = get(client, "/news-events", domain="colorectal-oncology")
            schema("NewsEventPage").validate(page)
            returned_ids = {item["id"] for item in page["items"]}
            assert pub_id in returned_ids
            assert draft_id not in returned_ids
            assert withdrawn_id not in returned_ids
            assert any(s["id"] == src_id and s["degraded"] is True for s in page["degradedSources"])

            # Secondary domain filter also finds the published event.
            sec_page = get(client, "/news-events", domain="endoscopy", category="regulatory", geography="taiwan")
            assert any(item["id"] == pub_id for item in sec_page["items"])

            detail = get(client, f"/news-events/{pub_id}")
            schema("NewsEvent").validate(detail)
            assert detail["primaryDomain"] == "colorectal-oncology"
            assert detail["secondaryDomains"] == ["endoscopy"]
            assert detail["effectiveDate"] == "2026-12-01"

            # Draft and withdrawn events must return 404.
            assert client.get(f"{API_PREFIX}/news-events/{draft_id}").status_code == 404
            assert client.get(f"{API_PREFIX}/news-events/{withdrawn_id}").status_code == 404

            # Search finds published event (including by secondary domain) and never leaks draft/withdrawn.
            search_hits = all_pages(client, "/search", q="TFDA 核准大腸直腸癌")
            assert any(
                h["kind"] == "news_event" and h["id"] == pub_id and h["path"] == f"/news/events/{pub_id}/"
                for h in search_hits
            )
            assert all(h["id"] != draft_id for h in all_pages(client, "/search", q="未發布草稿秘密事件"))
            assert all(h["id"] != withdrawn_id for h in all_pages(client, "/search", q="已撤回事件"))
        finally:
            conn.execute("delete from app.news_events where id = any(%s)", ([pub_id, draft_id, withdrawn_id],))
            conn.execute("delete from app.news_source_registry where id = %s", (src_id,))


# --- topics --------------------------------------------------------------------------------------------------------


def test_topics_follow_contract_order_with_counts(client: TestClient) -> None:
    topics = all_pages(client, "/topics")
    assert tuple(t["key"] for t in topics) == TOPIC_ORDER
    assert tuple(SPEC["components"]["schemas"]["TopicKey"]["enum"]) == TOPIC_ORDER
    for topic in topics:
        schema("Topic").validate(topic)
        assert topic["paperCount"] == len(RAW[topic["key"]].get("papers", []))


def test_topic_detail_sanitizes_card_html(client: TestClient) -> None:
    topic = get(client, "/topics/mCRC-BRAF-V600E")
    raw_cards = RAW["mCRC-BRAF-V600E"]["standard_of_care"]["cards"]
    assert [c["title"] for c in topic["standardOfCare"]] == [c["title"] for c in raw_cards]
    assert topic["standardOfCare"][0]["regulatory"] == raw_cards[0]["regulatory"]
    robotic = get(client, "/topics/robotic-surgery")["roboticSections"]
    for section in robotic:
        for item in section["timeline"]:
            assert "<script" not in item["finding"]
        assert all("target=" not in card["body"] for card in section["cards"])


def test_empty_topic_has_zero_papers(client: TestClient) -> None:
    assert get(client, "/topics/robotic-surgery")["paperCount"] == 0
    assert get(client, "/papers", topic="robotic-surgery") == {"items": [], "nextCursor": None}


# --- domains (T1 #282, ADR-0030) -----------------------------------------------------------------------------------


def test_domains_follow_registry_order_and_filter_multi_domain_papers(client: TestClient) -> None:
    domains = all_pages(client, "/domains")
    assert tuple(d["slug"] for d in domains) == DOMAIN_ORDER
    assert tuple(SPEC["components"]["schemas"]["DomainSlug"]["enum"]) == DOMAIN_ORDER
    for domain in domains:
        schema("Domain").validate(domain)

    oncology = get(client, "/domains/colorectal-oncology")
    schema("Domain").validate(oncology)
    assert any(s["legacyTopicKey"] == "mCRC-BRAF-V600E" for s in oncology["subtopics"])

    target = next(iter(RAW_PAPERS))
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute(
            "insert into app.paper_domains"
            " (paper_id, domain_slug, is_primary, subtopic_id, taxonomy_version, assigned_by) values"
            " (%s, 'colorectal-oncology', true, 'mcrc-braf-v600e', '1.0', 'test'),"
            " (%s, 'surgical-intelligence', false, 'surgical-risk-prediction', '1.0', 'test')"
            " on conflict do nothing",
            (target, target),
        )
        try:
            paper = get(client, f"/papers/{target}")
            schema("Paper").validate(paper)
            assert paper["primaryDomain"] == "colorectal-oncology"
            assert paper["secondaryDomains"] == ["surgical-intelligence"]
            assert paper["subtopics"] == ["mcrc-braf-v600e", "surgical-risk-prediction"]

            for slug in ("colorectal-oncology", "surgical-intelligence"):
                listed = all_pages(client, "/papers", domain=slug, limit=100)
                assert [p["id"] for p in listed if p["id"] == target] == [target]
                assert get(client, f"/domains/{slug}")["paperCount"] >= 1
        finally:
            conn.execute("delete from app.paper_domains where paper_id = %s and assigned_by = 'test'", (target,))


# --- search --------------------------------------------------------------------------------------------------------


def test_search_finds_papers_and_news_with_site_paths(client: TestClient) -> None:
    paper = next(iter(RAW_PAPERS.values()))
    hits = all_pages(client, "/search", q=paper["id"])
    for hit in hits:
        schema("SearchHit").validate(hit)
    match = next(h for h in hits if h["kind"] == "paper" and h["id"] == paper["id"])
    assert match["path"] == f"/papers/{paper['id'].lower().replace('_', '-')}/"
    assert match["title"] == f"{unescape(paper['regimen'])}（{unescape(paper['journal'])} {paper['year']}）"

    story = NEWS[0]
    word = story["dek"][:4]
    news_hits = [h for h in all_pages(client, "/search", q=word) if h["kind"] == "news"]
    assert {"kind": "news", "id": story["id"], "path": f"/news/{story['id']}/"}.items() <= next(
        h for h in news_hits if h["id"] == story["id"]
    ).items()

    domain_hits = all_pages(client, "/search", q="大腸直腸腫瘤")
    assert any(h["kind"] == "paper" and h["id"] == paper["id"] for h in domain_hits)
    en_hits = all_pages(client, "/search", q="Colorectal Oncology")
    assert any(h["kind"] == "paper" and h["id"] == paper["id"] for h in en_hits)


def test_search_matches_a_synonym_of_the_query(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """H13: a query in a synonym group finds text that holds any member of the group."""
    paper = next(iter(RAW_PAPERS.values()))
    monkeypatch.setattr(search_terms, "GROUPS", [[paper["id"].lower(), "zz 同義詞"]])
    hits = all_pages(client, "/search", q="ZZ  同義詞")
    assert any(h["kind"] == "paper" and h["id"] == paper["id"] for h in hits)


def test_search_treats_wildcards_literally(client: TestClient) -> None:
    assert get(client, "/search", q="%%")["items"] == []
    assert get(client, "/search", q="__")["items"] == []


def test_search_uses_pg_trgm_indexes(client: TestClient) -> None:
    """K7 #257: verify the planner uses the partial GIN pg_trgm indexes on app.public_papers and app.public_news."""
    assert DB_URL
    with psycopg.connect(API_URL) as conn, conn.transaction():
        conn.execute("set local enable_seqscan = off")
        paper_plan = "\n".join(
            row[0] for row in conn.execute("explain select id from app.public_papers where search_text like '%beacon%'")
        )
        news_plan = "\n".join(
            row[0] for row in conn.execute("explain select id from app.public_news where search_text like '%niche%'")
        )
    assert "papers_search_text_trgm_idx" in paper_plan, paper_plan
    assert "news_search_text_trgm_idx" in news_plan, news_plan


def test_search_news_title_keeps_latin_headline_segments_apart(client: TestClient) -> None:
    """#547, #550: a hit's title and its matching put one space between Latin segments; a Chinese title is unchanged."""
    assert DB_URL
    pid, adage, chinese = "plain-headline-547", "plain-headline-547-adage", "plain-headline-547-zh"
    token = "zqplainheadline"
    segments = {
        adage: ["ADAGE：", "年長者輔助化療加 oxaliplatin", "grade 3-5 毒性 58.4%"],
        chinese: ["年長者：", "輔助化療", "毒性較高"],
    }
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        try:
            topic = conn.execute("select key from app.topics order by key limit 1").fetchone()
            assert topic is not None
            conn.execute(
                "insert into app.papers (id, slug, topic_key, year, journal, study_type, regimen, endpoint, result,"
                " bottom_line, source, reviewed_at, detail_html) values (%s, %s, %s, 2026, 'JCO', 'Phase 3 RCT',"
                " 'CAPOX', 'DFS', 'HR 0.9', '結論', 'abstract', '2034-03-01', '')",
                (pid, pid, topic[0]),
            )
            for news_id, headline in segments.items():
                conn.execute(
                    "insert into app.news (id, paper_id, published_at, headline, dek, key, body, review_status)"
                    " values (%s, %s, '2034-03-01', %s, %s, '{}', '[]', 'accepted')",
                    (news_id, pid, Jsonb(headline), f"{token} 摘要"),
                )
            hits = all_pages(client, "/search", q=token)
            for hit in hits:
                schema("SearchHit").validate(hit)
            titles = {h["id"]: h["title"] for h in hits if h["kind"] == "news"}
            assert {h["id"] for h in hits} == {adage, chinese}
            assert titles[adage] == "ADAGE：年長者輔助化療加 oxaliplatin grade 3-5 毒性 58.4%"
            assert "oxaliplatin grade 3-5" in titles[adage]
            assert titles[chinese] == "".join(segments[chinese])
            # search_text joins the segments by the same rule (#550): the title as shown matches, the run-together one not.
            assert adage in {h["id"] for h in all_pages(client, "/search", q="oxaliplatin grade 3-5")}
            assert adage not in {h["id"] for h in all_pages(client, "/search", q="oxaliplatingrade 3-5")}
        finally:
            conn.execute("delete from app.news where paper_id = %s", (pid,))
            conn.execute("delete from app.papers where id = %s", (pid,))


# --- withdrawn content ---------------------------------------------------------------------------------------------


def test_withdrawn_paper_disappears_everywhere(client: TestClient) -> None:
    target = next(
        pid
        for pid, raw in RAW_PAPERS.items()
        if any(r["targetId"] == pid for other in RAW_PAPERS.values() for r in other.get("relations", []))
    )
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute("update app.papers set withdrawn_at = now() where id = %s", (target,))
        try:
            assert client.get(f"{API_PREFIX}/papers/{target}").status_code == 404
            assert client.get(f"{API_PREFIX}/papers/by-slug/{target.lower().replace('_', '-')}").status_code == 404
            papers = all_pages(client, "/papers", limit=100)
            assert target not in {p["id"] for p in papers}
            assert all(r["targetId"] != target for p in papers for r in p["relations"])
            assert all(h["id"] != target for h in all_pages(client, "/search", q=target))
        finally:
            conn.execute("update app.papers set withdrawn_at = null where id = %s", (target,))


def test_a_paper_summary_is_returned_as_written(client: TestClient) -> None:
    """I1 #190: the at-a-glance summary is plain data from papers.summary, checked against the contract."""
    target = next(iter(RAW_PAPERS))
    summary = {
        "title": "標題", "takeaway": "一句話", "question": "問題", "population": "病人", "comparison": "比較",
        "findings": ["結果"], "meaning": "意義", "limits": ["限制"], "model": "claude-fable-5-2",
        "writtenAt": "2026-11-19", "reviewedAt": None,
    }  # fmt: skip
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        conn.execute("update app.papers set summary = %s where id = %s", (Jsonb(summary), target))
        try:
            paper = get(client, f"/papers/{target}")
            schema("Paper").validate(paper)
            assert paper["summary"] == summary
        finally:
            conn.execute("update app.papers set summary = null where id = %s", (target,))
    assert "summary" not in get(client, f"/papers/{target}")


def test_a_specialty_domain_paper_matches_the_contract(client: TestClient) -> None:
    """T5 #310: a paper filed under a specialty domain topic is served, contract-valid, and leaves /topics alone."""
    target = next(iter(RAW_PAPERS))
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        row = conn.execute("select topic_key from app.papers where id = %s", (target,)).fetchone()
        assert row is not None
        original = row[0]
        conn.execute("update app.papers set topic_key = 'endoscopy' where id = %s", (target,))
        try:
            paper = get(client, f"/papers/{target}")
            schema("Paper").validate(paper)
            assert paper["topic"] == "endoscopy"
            listed = next(p for p in all_pages(client, "/papers", limit=100) if p["id"] == target)
            assert listed["topic"] == "endoscopy"
            assert [t["key"] for t in get(client, "/topics")["items"]] == list(TOPIC_ORDER)
        finally:
            conn.execute("update app.papers set topic_key = %s where id = %s", (original, target))


# --- errors --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "status", "code"),
    [
        ("/papers/does-not-exist", 404, "not_found"),
        ("/news/does-not-exist", 404, "not_found"),
        ("/news-events/does-not-exist", 404, "not_found"),
        ("/news-events/INVALID_ID", 422, "validation_error"),
        ("/news-events?domain=not-a-domain", 422, "validation_error"),
        ("/news-events?category=not-a-category", 422, "validation_error"),
        ("/topics/not-a-topic", 422, "validation_error"),
        ("/papers?topic=not-a-topic", 422, "validation_error"),
        ("/domains/not-a-domain", 422, "validation_error"),
        ("/papers?domain=not-a-domain", 422, "validation_error"),
        ("/papers?limit=0", 422, "validation_error"),
        ("/papers?limit=101", 422, "validation_error"),
        ("/papers?cursor=not-base64!", 422, "validation_error"),
        ("/papers?cursor=eyJvIjogLTF9", 422, "validation_error"),  # {"o": -1}
        ("/search?q=a", 422, "validation_error"),
        ("/search?q=%20%20a%20", 422, "validation_error"),
    ],
)
def test_bad_requests_use_the_error_contract(client: TestClient, path: str, status: int, code: str) -> None:
    response = client.get(f"{API_PREFIX}{path}")
    assert response.status_code == status, response.text
    schema("Error").validate(response.json())
    assert response.json()["error"]["code"] == code


def test_database_outage_returns_503_without_details() -> None:
    app = create_app(Settings(environment="test", database_url="postgresql://guthub_api@127.0.0.1:1/none"))  # pyright: ignore[reportArgumentType]
    with TestClient(app) as test_client:
        for path in ("/health", "/papers"):
            response = test_client.get(f"{API_PREFIX}{path}")
            assert response.status_code == 503
            schema("Error").validate(response.json())
            assert response.json()["error"]["code"] == "unavailable"
            assert "127.0.0.1" not in response.text


# --- daily pick (G2 #113) ---------------------------------------------------------------------------------------------


def test_daily_pick_takes_the_days_story_with_its_papers_bottom_line(client: TestClient) -> None:
    from guthub_api.daily import collect

    assert DB_URL
    with psycopg.connect(DB_URL) as conn:
        news = conn.execute(
            "select id, paper_id, published_at from app.public_news order by published_at desc limit 1"
        ).fetchone()
        assert news is not None
        news_id, paper_id, day = news
        row = conn.execute(
            "select n.dek, p.bottom_line from app.news n join app.papers p on p.id = n.paper_id where n.id = %s",
            (news_id,),
        ).fetchone()
        assert row is not None
        expected_conclusion = (row[0] or "").strip() or row[1]
        kinds = {c.kind for c in collect(conn, day)}
    assert "news" in kinds

    response = client.get(f"{API_PREFIX}/daily-pick", params={"date": day.isoformat()})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "public, max-age=300"
    body = response.json()
    schema("DailyPick").validate(body)
    pick = body["pick"]
    assert pick["kind"] == "news" and pick["date"] == day.isoformat()
    assert pick["url"].startswith("/news/") and pick["conclusion"] == expected_conclusion
    # A legacy story carries its paper's journal; no display title is stored by the importer.
    assert pick["display_title"] is None and pick["journal"] == RAW_PAPERS[paper_id]["journal"]


def test_daily_pick_is_empty_on_a_day_without_new_content(client: TestClient) -> None:
    response = client.get(f"{API_PREFIX}/daily-pick", params={"date": "2001-01-01"})
    assert response.status_code == 200
    assert response.json() == {"date": "2001-01-01", "pick": None}
    assert client.get(f"{API_PREFIX}/daily-pick", params={"date": "yesterday"}).status_code == 422


def test_daily_pick_can_fall_back_to_the_latest_day_with_one(client: TestClient) -> None:
    assert DB_URL
    with psycopg.connect(DB_URL) as conn:
        latest = conn.execute("select max(published_at) from app.public_news").fetchone()
    assert latest is not None and latest[0] is not None
    later = (latest[0] + timedelta(days=400)).isoformat()
    body = client.get(f"{API_PREFIX}/daily-pick", params={"date": later, "recent": "true"}).json()
    schema("DailyPick").validate(body)
    assert body["date"] == later
    assert body["pick"] is not None and body["pick"]["date"] <= later
    # Without recent, the same day has nothing; and nothing earlier than the first entry exists either way.
    assert client.get(f"{API_PREFIX}/daily-pick", params={"date": later}).json()["pick"] is None
    first = client.get(f"{API_PREFIX}/daily-pick", params={"date": "2001-01-01", "recent": "true"}).json()
    assert first["pick"] is None


def test_daily_views_list_a_newsroom_event_on_the_day_guthub_first_published_it(client: TestClient) -> None:
    # Newsroom stamps published_at with the source's date; events that went up on 12/5 and 12/6 carried 12/3-12/4,
    # so both daily views showed nothing for the days they were actually published.
    assert DB_URL
    eid = "first-published-day"
    source_day, first_day, later = "2033-03-01", "2033-03-04", "2033-03-06"
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        try:
            conn.execute(
                "insert into app.news_events (id, dedup_key, category, geography, evidence_status, risk_tier, status,"
                " published_at, first_published_at) values (%s, %s, 'clinical', 'global', 'peer_reviewed', 'low',"
                " 'published', %s, %s)",
                # 23:30 UTC on 03-03 is 07:30 on 03-04 in Taipei: the UTC date would be a day early too.
                (eid, f"dedup-{eid}", source_day, "2033-03-03T23:30:00+00:00"),
            )
            rev = conn.execute(
                "insert into app.news_revisions (event_id, revision_number, headline, what_happened, why_it_matters,"
                " clinical_relevance, evidence_limitations, created_by)"
                " values (%s, 1, '新試驗結果', '試驗達到主要終點', '可能改變治療', '仍待確認', '單一試驗', 'test')"
                " returning id",
                (eid,),
            ).fetchone()
            assert rev is not None
            conn.execute("update app.news_events set current_revision_id = %s where id = %s", (rev[0], eid))

            brief = get(client, "/daily-brief", date=first_day)
            schema("DailyBrief").validate(brief)
            assert [e["id"] for e in brief["events"]] == [eid]
            assert brief["events"][0]["publishedAt"] == source_day  # the payload keeps the source's date
            assert get(client, "/daily-brief", date=source_day)["events"] == []

            pick = get(client, "/daily-pick", date=first_day)
            schema("DailyPick").validate(pick)
            assert pick["pick"]["url"] == f"/news/events/{eid}/" and pick["pick"]["date"] == first_day
            assert get(client, "/daily-pick", date=source_day)["pick"] is None

            recent = get(client, "/daily-pick", date=later, recent="true")
            schema("DailyPick").validate(recent)
            assert recent["date"] == later
            assert recent["pick"]["url"] == f"/news/events/{eid}/" and recent["pick"]["date"] == first_day
        finally:
            conn.execute("delete from app.news_events where id = %s", (eid,))


# The headline of 2026-12-08 (ADR-0051): a journal article whose own title takes seven lines on a phone.
HEADLINE_REGIMEN = (
    "First-line chemotherapy + panitumumab (n=76) vs cetuximab (n=80) vs bevacizumab (n=85), RAS-wt mCRC, 2016-2024"
)
HEADLINE_CONCLUSION = (
    "回溯性 241 位 RAS-wt mCRC：一線 panitumumab 組 ORR 69.7%、轉化手術率 34.2% 最高；"
    "僅肝轉移者轉化手術率 50.0% vs bevacizumab 19.4%，但 PFS、OS 三組相近"
)
HEADLINE_DISPLAY = "RAS 野生型肝轉移：panitumumab 轉化手術率最高"


def test_daily_pick_keeps_the_title_and_adds_the_stored_display_title_and_journal(client: TestClient) -> None:
    assert DB_URL
    pid, day = "display-title-headline", "2034-02-08"
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        try:
            topic = conn.execute("select key from app.topics order by key limit 1").fetchone()
            assert topic is not None
            conn.execute(
                "insert into app.papers (id, slug, topic_key, year, journal, study_type, regimen, endpoint, result,"
                " bottom_line, source, reviewed_at, added_at, detail_html) values (%s, %s, %s, 2026, 'Oncol Res',"
                " 'Retrospective', %s, 'ORR', 'ORR 69.7%%', %s, 'abstract', %s, %s, '')",
                (pid, pid, topic[0], HEADLINE_REGIMEN, HEADLINE_CONCLUSION, day, day),
            )
            # Nothing stored: display_title is null and the original title is unchanged, so the page is never blank.
            body = get(client, "/daily-pick", date=day)
            schema("DailyPick").validate(body)
            pick = body["pick"]
            assert pick["title"] == f"{HEADLINE_REGIMEN}（Oncol Res 2026）"
            assert pick["display_title"] is None and pick["journal"] == "Oncol Res"
            assert pick["conclusion"] == HEADLINE_CONCLUSION and pick["kind"] == "paper"

            conn.execute("update app.papers set display_title = %s where id = %s", (HEADLINE_DISPLAY, pid))
            stored = get(client, "/daily-pick", date=day)
            schema("DailyPick").validate(stored)
            assert stored["pick"]["display_title"] == HEADLINE_DISPLAY
            assert stored["pick"]["title"] == pick["title"] and stored["pick"]["journal"] == "Oncol Res"
        finally:
            conn.execute("delete from app.papers where id = %s", (pid,))


def test_daily_pick_gives_a_newsroom_event_its_display_title_and_first_source_publisher(client: TestClient) -> None:
    assert DB_URL
    eid, day = "display-title-event", "2034-02-09"
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        try:
            conn.execute(
                "insert into app.news_events (id, dedup_key, category, geography, evidence_status, risk_tier, status,"
                " published_at, first_published_at, display_title) values (%s, %s, 'regulatory', 'taiwan',"
                " 'approved', 'low', 'published', %s, %s, '健保：新藥給付擴及一線')",
                (eid, f"dedup-{eid}", day, f"{day}T02:00:00+00:00"),
            )
            rev = conn.execute(
                "insert into app.news_revisions (event_id, revision_number, headline, what_happened, why_it_matters,"
                " clinical_relevance, evidence_limitations, created_by)"
                " values (%s, 1, '健保署公告新藥給付擴大', '給付範圍擴及一線', '影響用藥', '依公告', '單一公告', 'test')"
                " returning id",
                (eid,),
            ).fetchone()
            assert rev is not None
            conn.execute("update app.news_events set current_revision_id = %s where id = %s", (rev[0], eid))
            conn.execute(
                "insert into app.news_event_sources (event_id, url, title, publisher, source_kind, published_at)"
                " values (%s, 'https://www.nhi.gov.tw/x', '公告', 'www.nhi.gov.tw', 'primary', %s)",
                (eid, day),
            )
            body = get(client, "/daily-pick", date=day)
            schema("DailyPick").validate(body)
            assert body["pick"]["kind"] == "regulatory" and body["pick"]["title"] == "健保署公告新藥給付擴大"
            assert body["pick"]["display_title"] == "健保：新藥給付擴及一線"
            assert body["pick"]["journal"] == "www.nhi.gov.tw"
        finally:
            conn.execute("delete from app.news_events where id = %s", (eid,))


# --- daily brief (N7 #292, ADR-0031) -------------------------------------------------------------------------------


def test_daily_brief_returns_published_events_only_and_empty_on_quiet_days(client: TestClient) -> None:
    quiet = client.get(f"{API_PREFIX}/daily-brief", params={"date": "2001-01-01"})
    assert quiet.status_code == 200
    assert quiet.headers["cache-control"] == "public, max-age=300"
    quiet_body = quiet.json()
    schema("DailyBrief").validate(quiet_body)
    assert quiet_body["date"] == "2001-01-01"
    assert quiet_body["events"] == [] and quiet_body["news"] == [] and quiet_body["papers"] == []

    assert DB_URL
    pub_id = "n7-brief-pub"
    draft_id = "n7-brief-draft"
    day = "2032-04-12"
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        try:
            for eid, status in ((pub_id, "published"), (draft_id, "draft")):
                conn.execute(
                    "insert into app.news_events"
                    " (id, dedup_key, category, geography, evidence_status, risk_tier, status, review_status, published_at)"
                    " values (%s, %s, 'regulatory', 'taiwan', 'approved', 'low', %s, 'reviewed', %s)",
                    (eid, f"dedup-{eid}", status, day),
                )
                rev = conn.execute(
                    "insert into app.news_revisions"
                    " (event_id, revision_number, headline, what_happened, why_it_matters,"
                    "  clinical_relevance, evidence_limitations, created_by)"
                    " values (%s, 1, '健保擴大給付', '健保署公告擴大適應症', '減輕病患負擔',"
                    "  '適用一線治療', '需事前審查', 'test') returning id",
                    (eid,),
                ).fetchone()
                assert rev is not None
                conn.execute("update app.news_events set current_revision_id = %s where id = %s", (rev[0], eid))

            resp = client.get(f"{API_PREFIX}/daily-brief", params={"date": day})
            assert resp.status_code == 200
            body = resp.json()
            schema("DailyBrief").validate(body)
            assert [e["id"] for e in body["events"]] == [pub_id]
        finally:
            conn.execute("delete from app.news_events where id = any(%s)", ([pub_id, draft_id],))


def test_hidden_news_events_leave_every_public_read(client: TestClient) -> None:
    """ADR-0049: a hidden event is still published in the table but absent from the list (and so the web list,
    sitemap, feeds and search.json built from it), its page, search, the daily brief and the daily pick."""
    assert DB_URL
    shown_id, hidden_id = "n48-shown-event", "n48-hidden-event"
    shown_day, hidden_day = "2033-05-01", "2033-05-03"
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        try:
            for eid, day, hidden in ((shown_id, shown_day, False), (hidden_id, hidden_day, True)):
                conn.execute(
                    "insert into app.news_events (id, dedup_key, category, geography, evidence_status, risk_tier,"
                    " status, review_status, published_at, hidden_at)"
                    " values (%s, %s, 'regulatory', 'taiwan', 'approved', 'low', 'published', 'auto', %s,"
                    " case when %s then now() end)",
                    (eid, f"dedup-{eid}", day, hidden),
                )
                rev = conn.execute(
                    "insert into app.news_revisions (event_id, revision_number, headline, what_happened,"
                    " why_it_matters, clinical_relevance, evidence_limitations, created_by)"
                    " values (%s, 1, %s, '重複事件測試', '測試', '測試', '測試', 'test') returning id",
                    (eid, f"隱藏測試事件 {eid}"),
                ).fetchone()
                assert rev is not None
                conn.execute("update app.news_events set current_revision_id = %s where id = %s", (rev[0], eid))

            listed = {e["id"] for e in all_pages(client, "/news-events", limit=50)}
            assert shown_id in listed and hidden_id not in listed
            assert client.get(f"{API_PREFIX}/news-events/{shown_id}").status_code == 200
            assert client.get(f"{API_PREFIX}/news-events/{hidden_id}").status_code == 404
            assert all(h["id"] != hidden_id for h in all_pages(client, "/search", q=f"隱藏測試事件 {hidden_id}"))

            assert get(client, "/daily-brief", date=hidden_day)["events"] == []
            assert [e["id"] for e in get(client, "/daily-brief", date=shown_day)["events"]] == [shown_id]
            assert get(client, "/daily-pick", date=hidden_day)["pick"] is None
            # The latest day with something public is the shown event's, not the later hidden one's.
            recent = get(client, "/daily-pick", date="2033-05-04", recent="true")["pick"]
            assert recent["date"] == shown_day and recent["url"] == f"/news/events/{shown_id}/"
        finally:
            conn.execute("delete from app.news_events where id = any(%s)", ([shown_id, hidden_id],))


def test_a_held_duplicate_event_stays_out_of_every_public_read(client: TestClient) -> None:
    """ADR-0049: the duplicate check writes the event it held as pending_review, so a maintainer can see it in
    /admin/news-events. app.public_news_events is published-only, so it reaches no public endpoint."""
    assert DB_URL
    shown_id, held_id = "n48b-shown-event", "n48b-held-event"
    day = "2034-07-02"
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        try:
            for eid, status, reason in (
                (shown_id, "published", None),
                (held_id, "pending_review", "ambiguous_duplicate"),
            ):
                conn.execute(
                    "insert into app.news_events (id, dedup_key, category, geography, evidence_status, risk_tier,"
                    " status, review_status, published_at, hold_reason)"
                    " values (%s, %s, 'regulatory', 'taiwan', 'approved', 'low', %s, 'auto', %s, %s)",
                    (eid, f"dedup-{eid}", status, day, reason),
                )
                rev = conn.execute(
                    "insert into app.news_revisions (event_id, revision_number, headline, what_happened,"
                    " why_it_matters, clinical_relevance, evidence_limitations, created_by)"
                    " values (%s, 1, %s, '重複事件測試', '測試', '測試', '測試', 'test') returning id",
                    (eid, f"待看測試事件 {eid}"),
                ).fetchone()
                assert rev is not None
                conn.execute("update app.news_events set current_revision_id = %s where id = %s", (rev[0], eid))

            listed = {e["id"] for e in all_pages(client, "/news-events", limit=50)}
            assert shown_id in listed and held_id not in listed
            assert client.get(f"{API_PREFIX}/news-events/{held_id}").status_code == 404
            assert all(h["id"] != held_id for h in all_pages(client, "/search", q=f"待看測試事件 {held_id}"))
            assert [e["id"] for e in get(client, "/daily-brief", date=day)["events"]] == [shown_id]
            pick = get(client, "/daily-pick", date=day)["pick"]
            assert pick is not None and pick["url"] == f"/news/events/{shown_id}/"
        finally:
            conn.execute("delete from app.news_events where id = any(%s)", ([shown_id, held_id],))
