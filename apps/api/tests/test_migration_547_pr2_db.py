"""The two #547 data migrations against the real database: the NICHE-2 revision 2 and the ADAGE specialty row.

Each test opens one transaction on the test database, seeds what it needs, runs the migration files exactly as they
are on disk and rolls everything back at the end, so nothing is left behind. A migration counts as having changed
nothing when every row of every table it could touch is identical afterwards, ctid included, so even an update that
writes the same values back is caught. The rev1/rev2 texts come from a frozen fixture, not from the migration, so a
typo in the migration fails here.

Needs GUTHUB_TEST_DATABASE_URL; skips without it unless GUTHUB_REQUIRE_DB=1.
"""

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any, LiteralString

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import dict_row

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)

MIGRATIONS = Path(__file__).resolve().parents[3] / "supabase/migrations"
NICHE2 = MIGRATIONS / "20261216010000_news_event_niche2_colon_rev2.sql"
ADAGE = MIGRATIONS / "20261216010100_paper_domain_adage_adjuvant.sql"

FROZEN = json.loads((Path(__file__).parent / "fixtures/niche2_547_revisions.json").read_text(encoding="utf-8"))
EVENT: str = FROZEN["event_id"]
REV1: dict[str, str] = FROZEN["rev1"]
REV2: dict[str, str] = FROZEN["rev2"]
CORRECTION: str = FROZEN["correction_note"]
CANCERNETWORK: str = FROZEN["cancernetwork_url"]
FIELDS = ("headline", "what_happened", "why_it_matters", "clinical_relevance", "evidence_limitations")
LANCET = "https://doi.org/10.1016/S0140-6736(26)01602-8"
CONTROL_EVENT = "2026-12-14-test547ctrl"
LABEL = "migration:#547"

ADAGE_NEWS = "aparicio-digliverdis-2026-adagetolerance"
ADAGE_PAPER = "test-547-adage"

# Every table either migration writes, every table publisher.py revise writes, and what announce/daily/LINE record.
TABLES = (
    "news_events",
    "news_revisions",
    "news_claims",
    "news_event_sources",
    "news_review_actions",
    "news_event_domains",
    "news_event_push_announcements",
    "publish_events",
    "papers",
    "paper_domains",
    "news",
    "push_announcements",
    "line_broadcasts",
    "line_broadcast_items",
)
# The tables the two migrations insert into or update.
WRITTEN = (
    "news_events",
    "news_revisions",
    "news_claims",
    "news_event_sources",
    "news_review_actions",
    "paper_domains",
)

type Conn = psycopg.Connection[Any]
type Snapshot = dict[str, set[tuple[str, str]]]


@pytest.fixture
def db() -> Iterator[Conn]:
    """One transaction on the test database that is always rolled back."""
    assert DB_URL
    conn = psycopg.connect(DB_URL)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


def apply(conn: Conn, *files: Path) -> None:
    for file in files:
        conn.execute(file.read_bytes())
    # current_revision_id is checked at commit; these tests never commit, so check it now.
    conn.execute("set constraints app.news_events_current_revision_fkey immediate")
    conn.execute("set constraints app.news_events_current_revision_fkey deferred")


def snapshot(conn: Conn) -> Snapshot:
    out: Snapshot = {}
    for table in TABLES:
        query = sql.SQL("select ctid::text, to_jsonb(t)::text from app.{} t").format(sql.Identifier(table))
        out[table] = {(ctid, row) for ctid, row in conn.execute(query).fetchall()}
    return out


def changes(before: Snapshot, after: Snapshot) -> dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
    """Per table, the rows that went away and the rows that appeared (an updated row is both)."""
    out: dict[str, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {}
    for table in TABLES:
        removed = sorted(before[table] - after[table])
        added = sorted(after[table] - before[table])
        if removed or added:
            out[table] = ([json.loads(r) for _, r in removed], [json.loads(r) for _, r in added])
    return out


def count(conn: Conn, query: LiteralString | sql.Composed, params: tuple[Any, ...] = ()) -> int:
    row = conn.execute(query, params).fetchone()
    assert row is not None
    return int(row[0])


def assert_empty_and_unchanged(conn: Conn, *files: Path) -> None:
    """On a database whose content tables are empty the files write nothing and raise nothing."""
    conn.execute("truncate app.papers, app.news, app.news_events, app.publish_events cascade")
    before = snapshot(conn)
    apply(conn, *files)
    apply(conn, *files)
    assert changes(before, snapshot(conn)) == {}
    for table in WRITTEN:
        assert count(conn, sql.SQL("select count(*) from app.{}").format(sql.Identifier(table))) == 0, table


# --- NICHE-2 ---------------------------------------------------------------------------------------------------------


def seed_event(
    conn: Conn,
    event_id: str = EVENT,
    *,
    text: dict[str, str] | None = None,
    evidence: str = "press_release",
    point_at_rev1: bool = True,
) -> str:
    """A published event as the pipeline leaves it: revision 1, two claims, the CancerNetwork source."""
    rev = text or REV1
    conn.execute(
        "insert into app.news_events (id, dedup_key, category, geography, evidence_status, risk_tier, status,"
        " review_status, published_at, first_published_at, display_title, story_key, created_at, updated_at)"
        " values (%s, %s, 'trial', 'global', %s, 'low', 'published', 'auto', '2026-12-14',"
        " '2026-12-14 01:00+00', 'NICHE-2 長期追蹤全數存活', %s, '2026-12-14 01:00+00', '2026-12-14 01:00+00')",
        (event_id, f"test-547:{event_id}", evidence, f"test-547-story:{event_id}"),
    )
    row = conn.execute(
        "insert into app.news_revisions (event_id, revision_number, headline, what_happened, why_it_matters,"
        " clinical_relevance, evidence_limitations, model_name, created_by, created_at)"
        " values (%s, 1, %s, %s, %s, %s, %s, 'test-model', 'newsroom-pipeline', '2026-12-14 01:00+00') returning id",
        (event_id, *(rev[f] for f in FIELDS)),
    ).fetchone()
    assert row is not None
    rev1_id = str(row[0])
    if point_at_rev1:
        conn.execute("update app.news_events set current_revision_id = %s where id = %s", (rev1_id, event_id))
    for minute, (claim, quote) in enumerate(
        (("3 年 DFS 100%", "3-year DFS was 100%"), ("病理反應率 98%", "pathologic response in 98%")), start=1
    ):
        conn.execute(
            "insert into app.news_claims (revision_id, claim_text, evidence_quote, source_url, verified, created_at)"
            " values (%s, %s, %s, %s, true, %s)",
            (rev1_id, claim, quote, CANCERNETWORK, f"2026-12-14 01:0{minute}+00"),
        )
    conn.execute(
        "insert into app.news_event_sources (event_id, url, title, publisher, source_kind, published_at, fetched_at)"
        " values (%s, %s, 'Neoadjuvant Ipi/Nivo Yields Long-Term Survival', 'www.cancernetwork.com', 'primary',"
        " '2026-12-12', '2026-12-14 01:00+00')",
        (event_id, CANCERNETWORK),
    )
    return rev1_id


def add_revision(conn: Conn, event_id: str, number: int, *, current: bool) -> None:
    row = conn.execute(
        "insert into app.news_revisions (event_id, revision_number, headline, what_happened, why_it_matters,"
        " clinical_relevance, evidence_limitations, model_name, created_by)"
        " values (%s, %s, %s, %s, %s, %s, %s, 'test-model', 'admin') returning id",
        (event_id, number, *(REV1[f] for f in FIELDS)),
    ).fetchone()
    assert row is not None
    if current:
        conn.execute("update app.news_events set current_revision_id = %s where id = %s", (row[0], event_id))


def test_niche2_migration_is_a_no_op_on_an_empty_database(db: Conn) -> None:
    assert_empty_and_unchanged(db, NICHE2)


def test_niche2_migration_is_a_no_op_on_the_ci_database(db: Conn) -> None:
    assert count(db, "select count(*) from app.news_events where id = %s", (EVENT,)) == 0
    before = snapshot(db)
    apply(db, NICHE2)
    apply(db, NICHE2)
    assert changes(before, snapshot(db)) == {}


def test_niche2_migration_writes_revision_2_and_touches_nothing_else(db: Conn) -> None:
    rev1_id = seed_event(db)
    seed_event(db, CONTROL_EVENT)  # identical text under another id: must not move
    cur = db.cursor(row_factory=dict_row)
    event_before = cur.execute("select * from app.news_events where id = %s", (EVENT,)).fetchone()
    rev1_before = cur.execute("select ctid::text, * from app.news_revisions where id = %s", (rev1_id,)).fetchone()
    claims_rev1 = cur.execute(
        "select ctid::text, * from app.news_claims where revision_id = %s order by created_at", (rev1_id,)
    ).fetchall()
    before = snapshot(db)

    apply(db, NICHE2)

    diff = changes(before, snapshot(db))
    assert set(diff) == {"news_events", "news_revisions", "news_claims", "news_event_sources", "news_review_actions"}
    # Only this event's row is rewritten; every added row belongs to it or to its new revision.
    assert [r["id"] for r in diff["news_events"][0]] == [EVENT]
    assert [r["id"] for r in diff["news_events"][1]] == [EVENT]
    assert all(not removed for removed, _ in (diff[t] for t in diff if t != "news_events"))
    assert [r["event_id"] for r in diff["news_revisions"][1]] == [EVENT]
    assert [r["event_id"] for r in diff["news_event_sources"][1]] == [EVENT]
    assert [r["event_id"] for r in diff["news_review_actions"][1]] == [EVENT]

    rev2 = cur.execute(
        "select * from app.news_revisions where event_id = %s and revision_number = 2", (EVENT,)
    ).fetchone()
    assert rev2 is not None
    for field in FIELDS:
        assert rev2[field] == REV2[field], field
    assert rev2["correction_note"] == CORRECTION
    assert rev2["model_name"] == "test-model"
    assert rev2["created_by"] == LABEL
    assert {str(r["revision_id"]) for r in diff["news_claims"][1]} == {str(rev2["id"])}

    event = cur.execute("select * from app.news_events where id = %s", (EVENT,)).fetchone()
    assert event is not None and event_before is not None
    assert event["current_revision_id"] == rev2["id"]
    assert event["evidence_status"] == "peer_reviewed"
    assert event["review_status"] == "revised"
    assert event["display_title"] is None
    assert event["updated_at"] > event_before["updated_at"]
    unchanged = {"current_revision_id", "evidence_status", "review_status", "display_title", "updated_at"}
    assert {k: v for k, v in event.items() if k not in unchanged} == {
        k: v for k, v in event_before.items() if k not in unchanged
    }

    assert cur.execute("select ctid::text, * from app.news_revisions where id = %s", (rev1_id,)).fetchone() == (
        rev1_before
    )
    assert (
        cur.execute(
            "select ctid::text, * from app.news_claims where revision_id = %s order by created_at", (rev1_id,)
        ).fetchall()
        == claims_rev1
    )
    copied = cur.execute(
        "select claim_text, evidence_quote, source_url, verified from app.news_claims where revision_id = %s",
        (rev2["id"],),
    ).fetchall()
    assert len(copied) == 2
    assert sorted(copied, key=lambda c: c["claim_text"]) == sorted(
        ({k: c[k] for k in ("claim_text", "evidence_quote", "source_url", "verified")} for c in claims_rev1),
        key=lambda c: c["claim_text"],
    )

    sources = cur.execute(
        "select url, title, publisher, source_kind, published_at from app.news_event_sources where event_id = %s"
        " order by url",
        (EVENT,),
    ).fetchall()
    assert [s["url"] for s in sources] == [LANCET, CANCERNETWORK]
    assert sources[0] == {
        "url": LANCET,
        "title": "NICHE-2 試驗長期結果（The Lancet，DOI 10.1016/S0140-6736(26)01602-8）",
        "publisher": "The Lancet",
        "source_kind": "related",
        "published_at": None,
    }
    assert sources[1]["publisher"] == "www.cancernetwork.com" and sources[1]["source_kind"] == "primary"

    audit = diff["news_review_actions"][1]
    assert len(audit) == 1
    assert audit[0]["action"] == "revise"
    assert audit[0]["actor_label"] == LABEL
    assert audit[0]["actor_id"] is None
    assert audit[0]["revision_id"] == str(rev2["id"])

    again = snapshot(db)
    apply(db, NICHE2)
    assert changes(again, snapshot(db)) == {}


@pytest.mark.parametrize("field", FIELDS)
def test_niche2_migration_skips_when_one_character_of_rev1_differs(db: Conn, field: str) -> None:
    text = dict(REV1)
    text[field] = text[field][:-1] + ("。" if not text[field].endswith("。") else "．")
    seed_event(db, text=text)
    before = snapshot(db)
    apply(db, NICHE2)
    assert changes(before, snapshot(db)) == {}


def test_niche2_migration_skips_when_the_current_revision_is_not_revision_1(db: Conn) -> None:
    seed_event(db, point_at_rev1=False)
    before = snapshot(db)
    apply(db, NICHE2)
    assert changes(before, snapshot(db)) == {}


def test_niche2_migration_skips_when_the_event_was_already_revised(db: Conn) -> None:
    seed_event(db)
    add_revision(db, EVENT, 2, current=True)
    before = snapshot(db)
    apply(db, NICHE2)
    assert changes(before, snapshot(db)) == {}


def test_niche2_migration_skips_when_a_revision_2_already_exists(db: Conn) -> None:
    seed_event(db)
    add_revision(db, EVENT, 2, current=False)
    before = snapshot(db)
    apply(db, NICHE2)
    assert changes(before, snapshot(db)) == {}


def test_niche2_migration_skips_when_the_evidence_status_is_not_press_release(db: Conn) -> None:
    seed_event(db, evidence="peer_reviewed")
    before = snapshot(db)
    apply(db, NICHE2)
    assert changes(before, snapshot(db)) == {}


def test_niche2_migration_skips_when_the_event_is_missing(db: Conn) -> None:
    seed_event(db, CONTROL_EVENT)  # the same text under another id is not this event
    before = snapshot(db)
    apply(db, NICHE2)
    assert changes(before, snapshot(db)) == {}


# --- ADAGE -----------------------------------------------------------------------------------------------------------


def seed_paper(conn: Conn, paper_id: str, topic: str = "generic-CRS") -> None:
    conn.execute(
        "insert into app.papers (id, slug, topic_key, year, journal, study_type, regimen, endpoint, result,"
        " bottom_line, source, reviewed_at, detail_html) values (%s, %s, %s, 2026, 'JCO', 'Phase 3 RCT',"
        " 'Adjuvant chemotherapy', 'DFS', 'HR 0.9', '結論', 'abstract', '2026-12-01', '<p>x</p>')",
        (paper_id, paper_id, topic),
    )


def seed_news(conn: Conn, news_id: str, paper_id: str) -> None:
    conn.execute(
        "insert into app.news (id, paper_id, published_at, headline, dek, key, body, review_status)"
        " values (%s, %s, '2026-12-01', '[\"ADAGE\"]', 'dek', '{}', '[]', 'auto')",
        (news_id, paper_id),
    )


def seed_domain(conn: Conn, paper_id: str, domain: str = "endoscopy", *, primary: bool = True) -> None:
    conn.execute(
        "insert into app.paper_domains (paper_id, domain_slug, is_primary, taxonomy_version, assigned_by)"
        " values (%s, %s, %s, '1.0', 'test')",
        (paper_id, domain, primary),
    )


NO_DOMAIN: LiteralString = (
    "select count(*) from app.papers p where not exists (select 1 from app.paper_domains d where d.paper_id = p.id)"
)


def test_adage_migration_is_a_no_op_on_an_empty_database(db: Conn) -> None:
    assert_empty_and_unchanged(db, ADAGE)


def test_both_migrations_together_are_a_no_op_on_an_empty_database(db: Conn) -> None:
    assert_empty_and_unchanged(db, NICHE2, ADAGE)


def test_adage_migration_is_a_no_op_on_the_ci_database(db: Conn) -> None:
    assert count(db, "select count(*) from app.news where id = %s", (ADAGE_NEWS,)) == 0
    before = snapshot(db)
    apply(db, ADAGE)
    apply(db, ADAGE)
    assert changes(before, snapshot(db)) == {}


def test_both_migrations_together_are_a_no_op_on_the_ci_database(db: Conn) -> None:
    before = snapshot(db)
    apply(db, NICHE2, ADAGE)
    apply(db, NICHE2, ADAGE)
    assert changes(before, snapshot(db)) == {}


def test_adage_migration_adds_exactly_one_primary_row(db: Conn) -> None:
    seed_paper(db, ADAGE_PAPER)
    seed_news(db, ADAGE_NEWS, ADAGE_PAPER)
    seed_paper(db, "test-547-bare")  # generic-CRS, no domain row, no ADAGE story: stays bare
    seed_paper(db, "test-547-tagged")
    seed_domain(db, "test-547-tagged")
    seed_news(db, "test-547-other-story", "test-547-bare")
    total = count(db, "select count(*) from app.paper_domains")
    bare = count(db, NO_DOMAIN)
    before = snapshot(db)

    apply(db, ADAGE)

    diff = changes(before, snapshot(db))
    assert list(diff) == ["paper_domains"]
    removed, added = diff["paper_domains"]
    assert removed == []
    assert len(added) == 1
    row = {k: v for k, v in added[0].items() if k != "assigned_at"}
    assert row == {
        "paper_id": ADAGE_PAPER,
        "domain_slug": "colorectal-oncology",
        "is_primary": True,
        "subtopic_id": "colorectal-ctdna-adjuvant",
        "tags": ["adjuvant-therapy"],
        "taxonomy_version": "1.0",
        "assigned_by": LABEL,
    }
    assert count(db, "select count(*) from app.paper_domains") == total + 1
    assert count(db, NO_DOMAIN) == bare - 1
    assert count(db, "select count(*) from app.papers where id = %s and topic_key = 'generic-CRS'", (ADAGE_PAPER,)) == 1

    again = snapshot(db)
    apply(db, ADAGE)
    assert changes(again, snapshot(db)) == {}


@pytest.mark.parametrize("domain", ["colorectal-oncology", "endoscopy"])
def test_adage_migration_skips_a_paper_that_already_has_a_domain_row(db: Conn, domain: str) -> None:
    seed_paper(db, ADAGE_PAPER)
    seed_news(db, ADAGE_NEWS, ADAGE_PAPER)
    seed_domain(db, ADAGE_PAPER, domain, primary=False)
    before = snapshot(db)
    apply(db, ADAGE)
    assert changes(before, snapshot(db)) == {}


def test_adage_migration_skips_a_paper_whose_topic_is_not_generic(db: Conn) -> None:
    seed_paper(db, ADAGE_PAPER, "mCRC-MSI-H")
    seed_news(db, ADAGE_NEWS, ADAGE_PAPER)
    before = snapshot(db)
    apply(db, ADAGE)
    assert changes(before, snapshot(db)) == {}


def test_adage_migration_skips_when_the_news_story_is_missing(db: Conn) -> None:
    seed_paper(db, ADAGE_PAPER)
    before = snapshot(db)
    apply(db, ADAGE)
    assert changes(before, snapshot(db)) == {}
