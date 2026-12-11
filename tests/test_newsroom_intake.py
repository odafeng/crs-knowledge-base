"""Unit and DB integration tests for N1 #286: Newsroom core schema, RLS isolation, and ChatGPT intake adapter."""

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "scripts", ROOT / "worker"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import content_requests as cr  # noqa: E402
from newsroom.intake import (  # noqa: E402
    MAX_PAYLOAD_BYTES,
    IntakeValidationError,
    ingest_batch,
    parse_intake_body,
)

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
# Every dated fixture below is from late Nov/early Dec 2026; ingest_batch ages items against this run time (#462).
NOW = datetime(2026, 12, 9, 3, 0, tzinfo=UTC)

LIVE_ISSUE_280_BODY = """\
PoC test issue from ChatGPT News Radar.

```json
{
  "schema_version": "1.0",
  "producer": "chatgpt-news-radar",
  "batch_id": "guthub-poc-2026-11-27",
  "test_mode": true,
  "publish_allowed": false,
  "items": []
}
```
"""

SYNTHETIC_V11_BODY = """\
Synthetic non-empty v1.1 batch.

```json
{
  "schema_version": "1.1",
  "taxonomy_version": "1.0",
  "producer": "chatgpt-news-radar",
  "batch_id": "guthub-synth-2026-11-28",
  "test_mode": false,
  "publish_allowed": true,
  "items": [
    {
      "external_id": "fda-2026-crc-01",
      "title": "FDA grants approval for novel BRAF regimen in mCRC",
      "canonical_url": "https://www.fda.gov/drugs/example-mcrc-2026",
      "event_type": "regulatory",
      "published_at": "2026-11-28",
      "event_date": "2026-11-28",
      "primary_domain_hint": "colorectal-oncology",
      "secondary_domain_hints": ["surgical-intelligence"]
    }
  ]
}
```
"""


def test_parses_live_issue_280_v10_as_isolated_test() -> None:
    batch = parse_intake_body(LIVE_ISSUE_280_BODY)
    assert batch.schema_version == "1.0"
    assert batch.producer == "chatgpt-news-radar"
    assert batch.batch_id == "guthub-poc-2026-11-27"
    assert batch.test_mode is True
    assert batch.publish_allowed is False
    assert batch.is_isolated_test is True
    assert batch.items == ()
    assert len(batch.payload_hash) == 64


def test_parses_synthetic_non_empty_v11_batch() -> None:
    batch = parse_intake_body(SYNTHETIC_V11_BODY)
    assert batch.schema_version == "1.1"
    assert batch.taxonomy_version == "1.0"
    assert batch.is_isolated_test is False
    assert len(batch.items) == 1
    item = batch.items[0]
    assert item["canonical_url"] == "https://www.fda.gov/drugs/example-mcrc-2026"
    assert item["primary_domain_hint"] == "colorectal-oncology"
    assert item["secondary_domain_hints"] == ["surgical-intelligence"]


def test_fail_closed_when_test_mode_or_publish_allowed_blocks_ingestion() -> None:
    for test_mode, publish_allowed, expected_isolated in (
        (True, True, True),
        (False, False, True),
        (True, False, True),
        (False, True, False),
    ):
        body = f"""```json
{
            json.dumps(
                {
                    "schema_version": "1.0",
                    "producer": "chatgpt-news-radar",
                    "batch_id": "b1",
                    "test_mode": test_mode,
                    "publish_allowed": publish_allowed,
                    "items": [],
                }
            )
        }
```"""
        assert parse_intake_body(body).is_isolated_test is expected_isolated


def test_rejects_duplicate_keys_multiple_blocks_oversize_and_bad_versions() -> None:
    dup_key = '```json\n{"schema_version":"1.0","producer":"p","batch_id":"b","test_mode":false,"test_mode":true,"publish_allowed":false,"items":[]}\n```'
    with pytest.raises(IntakeValidationError, match="duplicate JSON key"):
        parse_intake_body(dup_key)

    two_blocks = "```json\n{}\n```\n\n```json\n{}\n```"
    with pytest.raises(IntakeValidationError, match="exactly 1 required"):
        parse_intake_body(two_blocks)

    with pytest.raises(IntakeValidationError, match="no fenced"):
        parse_intake_body("plain text without json")

    huge = '```json\n{"schema_version":"1.0","pad":"' + ("a" * (MAX_PAYLOAD_BYTES + 100)) + '"}\n```'
    with pytest.raises(IntakeValidationError, match="exceeds"):
        parse_intake_body(huge)

    bad_tax = SYNTHETIC_V11_BODY.replace('"taxonomy_version": "1.0"', '"taxonomy_version": "9.9"')
    with pytest.raises(IntakeValidationError, match="unsupported taxonomy_version"):
        parse_intake_body(bad_tax)


def test_content_requests_ignores_news_candidate_and_chatgpt_source_issues() -> None:
    issues = [
        {
            "number": 280,
            "title": "ChatGPT News Radar PoC",
            "body": LIVE_ISSUE_280_BODY,
            "user": {"login": "odafeng"},
            "labels": [{"name": "accepted"}, {"name": "news-candidate"}],
        },
        {
            "number": 281,
            "title": "ChatGPT News Radar Batch",
            "body": SYNTHETIC_V11_BODY,
            "user": {"login": "odafeng"},
            "labels": [{"name": "accepted"}, {"name": "source:chatgpt"}],
        },
        {
            "number": 282,
            "title": "[撤下] something",
            "body": "",
            "user": {"login": "github-actions[bot]"},
            "labels": [{"name": "unpublish-request"}, {"name": "news-candidate"}],
        },
        {
            "number": 283,
            "title": "Real Paper Watch accept",
            "body": "<!-- paper-data\n{}\n-->",
            "user": {"login": "odafeng"},
            "labels": [{"name": "accepted"}],
        },
    ]
    accepts, unpublishes = cr.pending(issues, owner="odafeng")
    assert [i["number"] for i in accepts] == [283]
    assert unpublishes == []


@pytest.mark.skipif(not DB_URL and os.environ.get("GUTHUB_REQUIRE_DB") != "1", reason="no test database")
def test_newsroom_db_isolation_idempotency_conflict_and_rls() -> None:
    if not DB_URL:
        pytest.fail("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    import psycopg
    from psycopg import errors

    with psycopg.connect(DB_URL) as conn, conn.transaction(force_rollback=True):
        # 1. Live #280 test_mode=true batch is isolated and creates 0 candidates.
        poc_batch = parse_intake_body(LIVE_ISSUE_280_BODY)
        res_poc = ingest_batch(conn, poc_batch, source_repo="odafeng/guthub-news-inbox", source_issue_number=1, now=NOW)
        assert res_poc["outcome"] == "isolated_test"
        assert res_poc["candidates_inserted"] == 0
        count = conn.execute("select count(*) from app.news_candidates").fetchone()
        assert count is not None and count[0] == 0

        # 2. Non-empty v1.1 batch ingests once, re-ingest is idempotent no-op, edited hash isolates conflict.
        v11 = parse_intake_body(SYNTHETIC_V11_BODY)
        first = ingest_batch(conn, v11, source_repo="odafeng/guthub-news-inbox", source_issue_number=2, now=NOW)
        assert first["outcome"] == "ingested"
        assert first["candidates_inserted"] == 1

        again = ingest_batch(conn, v11, source_repo="odafeng/guthub-news-inbox", source_issue_number=2, now=NOW)
        assert again["outcome"] == "duplicate_noop"
        assert again["candidates_inserted"] == 0

        edited = parse_intake_body(SYNTHETIC_V11_BODY.replace("novel BRAF regimen", "edited title"))
        conflict = ingest_batch(conn, edited, source_repo="odafeng/guthub-news-inbox", source_issue_number=2, now=NOW)
        assert conflict["outcome"] == "conflict"
        assert conflict["candidates_inserted"] == 0

        # 3. Draft vs published visibility + single-primary domain constraint.
        conn.execute(
            "insert into app.news_events"
            " (id, dedup_key, category, geography, evidence_status, risk_tier, status, published_at) values"
            " ('draft-evt', 'dk-draft', 'regulatory', 'us', 'approved', 'high', 'draft', '2026-11-28'),"
            " ('pub-evt', 'dk-pub', 'regulatory', 'taiwan', 'approved', 'low', 'published', '2026-11-28')"
        )
        rev_draft = conn.execute(
            "insert into app.news_revisions"
            " (event_id, revision_number, headline, what_happened, why_it_matters, clinical_relevance,"
            "  evidence_limitations, created_by) values"
            " ('draft-evt', 1, 'Draft headline', 'w', 'y', 'c', 'l', 'test') returning id"
        ).fetchone()
        rev_pub = conn.execute(
            "insert into app.news_revisions"
            " (event_id, revision_number, headline, what_happened, why_it_matters, clinical_relevance,"
            "  evidence_limitations, created_by) values"
            " ('pub-evt', 1, 'Published headline', 'w', 'y', 'c', 'l', 'test') returning id"
        ).fetchone()
        assert rev_draft and rev_pub
        conn.execute("update app.news_events set current_revision_id = %s where id = 'draft-evt'", (rev_draft[0],))
        conn.execute("update app.news_events set current_revision_id = %s where id = 'pub-evt'", (rev_pub[0],))
        conn.execute(
            "insert into app.news_event_domains (event_id, domain_slug, is_primary, taxonomy_version) values"
            " ('pub-evt', 'colorectal-oncology', true, '1.0'),"
            " ('pub-evt', 'surgical-intelligence', false, '1.0')"
        )
        with conn.transaction(force_rollback=True), pytest.raises(errors.UniqueViolation):
            conn.execute(
                "insert into app.news_event_domains (event_id, domain_slug, is_primary, taxonomy_version) values"
                " ('pub-evt', 'endoscopy', true, '1.0')"
            )

        # 4. Role isolation matrix: guthub_api can ONLY read public views and gets permission denied on internal tables.
        with conn.transaction(force_rollback=True):
            conn.execute("set local role guthub_api")
            pub_rows = conn.execute(
                "select id, primary_domain, secondary_domains from app.public_news_events"
            ).fetchall()
            assert pub_rows == [("pub-evt", "colorectal-oncology", ["surgical-intelligence"])]
            conn.execute("select * from app.public_news_source_health").fetchall()

            for forbidden in (
                "news_events",
                "news_revisions",
                "news_ingest_batches",
                "news_candidates",
                "news_claims",
                "news_review_actions",
                "news_runs",
            ):
                with conn.transaction(force_rollback=True), pytest.raises(errors.InsufficientPrivilege):
                    conn.execute(f"select * from app.{forbidden}").fetchall()


# --- News Radar's current submission format (docs/newsroom/news-radar-prompt.md, 2026-12-04) --------------------------

GLOBENEWSWIRE_URL = (
    "https://www.globenewswire.com/news-release/2026/12/07/3201784/0/en/"
    "Example-Therapeutics-Receives-FDA-Fast-Track-Designation-for-EXT-217-an-Investigational-RNAi-Therapeutic-for-"
    "the-Treatment-of-Patients-with-KRAS-G12C-Mutated-Metastatic-Colorectal-Cancer-Previously-Treated-with-"
    "Fluoropyrimidine-Oxaliplatin-and-Irinotecan-Based-Chemotherapy.html"
)
RADAR_ITEMS = [
    {
        "title": "Example Therapeutics Receives FDA Fast Track Designation for EXT-217 in KRAS G12C mCRC",
        "canonical_url": GLOBENEWSWIRE_URL,
        "event_type": "regulatory",
        "evidence_status": "press_release",
        "geography": "us",
        "published_at": "2026-12-07",
        "external_id": "globenewswire-3201784",
        "primary_domain_hint": "colorectal-oncology",
        "secondary_domain_hints": [],
    },
    {
        "title": "Total neoadjuvant therapy versus chemoradiotherapy for locally advanced rectal cancer",
        "canonical_url": "https://www.thelancet.com/journals/lanonc/article/PIIS1470-2045(26)00999-1/fulltext",
        "event_type": "trial",
        "evidence_status": "peer_reviewed",
        "geography": "global",
        "published_at": "2026-12-06",
        "external_id": "10.1016/S1470-2045(26)00999-1",
        "primary_domain_hint": "colorectal-oncology",
        "secondary_domain_hints": ["minimally-invasive-surgery"],
    },
    {
        "title": "健保署公告大腸直腸癌標靶藥物給付規定修正",
        "canonical_url": "https://www.nhi.gov.tw/ch/cp-12345-abcde-1.html",
        "event_type": "regulatory",
        "evidence_status": "approved",
        "geography": "taiwan",
        "published_at": "2026-12-05",
        "primary_domain_hint": None,
        "secondary_domain_hints": [],
    },
]


def radar_body(items: list[dict[str, object]], batch_id: str = "guthub-radar-2026-12-08-0700") -> str:
    """An issue body the way the scheduled ChatGPT task writes it: a Chinese sentence, then one json block."""
    payload = {
        "schema_version": "1.1",
        "taxonomy_version": "1.0",
        "producer": "chatgpt-news-radar",
        "batch_id": batch_id,
        "test_mode": False,
        "publish_allowed": True,
        "items": items,
    }
    head = (
        f"本批次搜尋過去 72 小時大腸直腸相關事件，共 {len(items)} 則。"
        "關鍵字：colorectal cancer FDA fast track、mCRC phase 1、大腸直腸癌 核准。"
    )
    return f"{head}\n\n```json\n{json.dumps(payload, ensure_ascii=False, indent=2)}\n```\n"


def test_news_radar_empty_batch_is_accepted_and_not_isolated() -> None:
    batch = parse_intake_body(radar_body([]))
    assert batch.producer == "chatgpt-news-radar"
    assert batch.batch_id == "guthub-radar-2026-12-08-0700"
    assert batch.test_mode is False and batch.publish_allowed is True
    assert batch.is_isolated_test is False
    assert batch.items == ()


@pytest.mark.parametrize("count", [1, 2, 3])
def test_news_radar_batches_of_one_to_three_items_are_accepted_as_sent(count: int) -> None:
    batch = parse_intake_body(radar_body(RADAR_ITEMS[:count]))
    assert batch.is_isolated_test is False
    assert [item["canonical_url"] for item in batch.items] == [i["canonical_url"] for i in RADAR_ITEMS[:count]]
    first = batch.items[0]
    assert len(first["canonical_url"]) > 300 and first["canonical_url"] == GLOBENEWSWIRE_URL
    assert first["external_id"] == "globenewswire-3201784"
    # Extra item keys reach the gate through raw_metadata: a Fast Track stays a press release.
    assert first["raw_metadata"]["evidence_status"] == "press_release"
    assert first["raw_metadata"]["geography"] == "us"
    assert len({item["dedup_key"] for item in batch.items}) == count


def test_news_radar_batch_with_windows_line_endings_is_accepted() -> None:
    batch = parse_intake_body(radar_body(RADAR_ITEMS[:1]).replace("\n", "\r\n"))
    assert len(batch.items) == 1


def test_the_author_allowlist_and_label_are_unchanged() -> None:
    from newsroom.pipeline import INBOX_LABEL, TRUSTED_AUTHORS, intake

    from taxonomy_registry import load_registry

    assert frozenset({"OWNER", "MEMBER", "COLLABORATOR"}) == TRUSTED_AUTHORS
    assert INBOX_LABEL == "news-candidate"

    class NoDatabase:
        def execute(self, *args: object) -> None:
            raise AssertionError("an untrusted issue must never reach the database")

    issues = [
        {"number": n, "body": radar_body(RADAR_ITEMS), "author_association": association}
        for n, association in enumerate(("NONE", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", None), start=1)
    ]
    out = intake(NoDatabase(), issues, "o/inbox", load_registry())
    assert out["issues_untrusted"] == 4 and out["candidates_inserted"] == 0 and out["issues_new"] == 0


@pytest.mark.skipif(not DB_URL and os.environ.get("GUTHUB_REQUIRE_DB") != "1", reason="no test database")
def test_news_radar_batches_are_ingested_with_their_counts() -> None:
    if not DB_URL:
        pytest.fail("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    import psycopg

    with psycopg.connect(DB_URL) as conn, conn.transaction(force_rollback=True):
        empty = ingest_batch(conn, parse_intake_body(radar_body([], batch_id="guthub-radar-2026-12-08-0700")), now=NOW)
        assert empty["outcome"] == "ingested"
        assert (empty["candidates_inserted"], empty["items"], empty["items_known"]) == (0, 0, 0)

        full = ingest_batch(
            conn, parse_intake_body(radar_body(RADAR_ITEMS, batch_id="guthub-radar-2026-12-08-1200")), now=NOW
        )
        assert full["outcome"] == "ingested"
        assert (full["candidates_inserted"], full["items"], full["items_known"]) == (3, 3, 0)
        urls = {row[0] for row in conn.execute("select canonical_url from app.news_candidates").fetchall()}
        assert GLOBENEWSWIRE_URL in urls

        # The next delivery repeats one item under a new batch id: known, not inserted again.
        again = ingest_batch(
            conn, parse_intake_body(radar_body(RADAR_ITEMS[:1], batch_id="guthub-radar-2026-12-08-1800")), now=NOW
        )
        assert (again["candidates_inserted"], again["items"], again["items_known"]) == (0, 1, 1)


@pytest.mark.skipif(not DB_URL and os.environ.get("GUTHUB_REQUIRE_DB") != "1", reason="no test database")
def test_the_inbox_leaves_out_undated_stale_and_future_items() -> None:
    """#462: the inbox gets collect_direct's age rule. Its source id is empty, so no undated item is excused."""
    if not DB_URL:
        pytest.fail("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    import psycopg

    fresh, *_ = RADAR_ITEMS
    stale = {**RADAR_ITEMS[1], "published_at": "2026-11-20"}  # 19 days before NOW
    future = {**RADAR_ITEMS[2], "published_at": "2026-12-20"}  # 11 days after NOW
    undated = {key: value for key, value in RADAR_ITEMS[1].items() if key != "published_at"}
    undated["canonical_url"] = "https://www.thelancet.com/journals/lanonc/article/undated/fulltext"
    undated["external_id"] = "undated-462"
    # ADR-0054, A: a near effective_date excuses nothing in the inbox, with or without a published date.
    old_effective_today = {
        **RADAR_ITEMS[2],
        "published_at": "2026-10-18",  # 52 days before NOW
        "effective_date": "2026-12-09",
        "canonical_url": "https://www.nhi.gov.tw/ch/cp-12345-old-effective.html",
        "external_id": "old-effective-462",
    }
    undated_effective_today = {key: value for key, value in RADAR_ITEMS[2].items() if key != "published_at"}
    undated_effective_today.update(
        effective_date="2026-12-09",
        canonical_url="https://www.nhi.gov.tw/ch/cp-12345-undated-effective.html",
        external_id="undated-effective-462",
    )
    items = [fresh, stale, future, undated, old_effective_today, undated_effective_today]
    with psycopg.connect(DB_URL) as conn, conn.transaction(force_rollback=True):
        out = ingest_batch(conn, parse_intake_body(radar_body(items, batch_id="guthub-radar-462")), now=NOW)
        assert out["outcome"] == "ingested"
        assert (out["candidates_inserted"], out["items"], out["items_known"]) == (1, 1, 0)
        assert (out["stale"], out["undated"], out["future"]) == (2, 2, 1)
        urls = [row[0] for row in conn.execute("select canonical_url from app.news_candidates").fetchall()]
        assert urls == [GLOBENEWSWIRE_URL]
        # The batch row still records everything that was delivered.
        count = conn.execute(
            "select item_count from app.news_ingest_batches where batch_id = 'guthub-radar-462'"
        ).fetchone()
        assert count == (6,)
