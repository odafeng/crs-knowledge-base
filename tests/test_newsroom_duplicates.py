"""Pre-publish duplicate check for Newsroom events (ADR-0049): the pure rules, then the check inside a pipeline run
against the test database (skipped without GUTHUB_TEST_DATABASE_URL unless GUTHUB_REQUIRE_DB=1)."""

import json
import os
import re
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
from newsroom.duplicates import (
    AMBIGUOUS_DUPLICATE,
    DUPLICATE_DRUG_EVENT_TYPE,
    DUPLICATE_STORY_KEY,
    RecentEvent,
    candidate_story_key,
    drug_names,
    find_duplicate,
)
from newsroom.pipeline import event_id_for, run
from newsroom.publisher import NewsroomFlags
from newsroom.story import story_key

ROOT = Path(__file__).resolve().parent.parent


def ev(eid: str, key: str | None, category: str = "regulatory", *texts: str) -> RecentEvent:
    return RecentEvent(id=eid, story_key=key, category=category, texts=texts)


def test_drug_names_reads_codes_and_inn_stems_but_not_ordinary_words() -> None:
    assert drug_names("FDA Grants Fast Track to ARR-217 plus cetuximab") == {"arr-217", "cetuximab"}
    assert drug_names("Zanzalintinib 快速審查", "Fruquintinib results") == {"zanzalintinib", "fruquintinib"}
    assert drug_names("Porustobart plus muzastotug") == {"porustobart", "muzastotug"}
    assert drug_names("Society concept statement on accepted surgical standards") == frozenset()


def test_same_story_key_is_a_duplicate_even_when_the_titles_differ() -> None:
    recent = [ev("e1", "drug:arr-217|fast-track", "regulatory", "ARR-217 獲快速審查")]
    hit = find_duplicate("drug:arr-217|fast-track", "regulatory", ("A different headline",), recent)
    assert hit is not None and hit.reason == DUPLICATE_STORY_KEY and hit.event_ids == ("e1",)
    assert hit.reason_text() == "duplicate_story_key: event e1"


def test_two_different_keys_are_two_stories() -> None:
    recent = [ev("e1", "drug:arr-217|fast-track", "regulatory", "ARR-217 Fast Track")]
    assert find_duplicate("drug:arr-217|approval", "regulatory", ("ARR-217 approved",), recent) is None


def test_a_missing_key_falls_back_to_same_drug_and_category() -> None:
    recent = [ev("e1", None, "regulatory", "FDA 授予 zanzalintinib 快速審查", "FDA grants zanzalintinib Fast Track")]
    hit = find_duplicate(None, "regulatory", ("Zanzalintinib receives Fast Track designation in mCRC",), recent)
    assert hit is not None and hit.reason == DUPLICATE_DRUG_EVENT_TYPE and hit.event_ids == ("e1",)
    # The key is missing on the event side only: the fallback still applies.
    keyed = find_duplicate("drug:x|y", "regulatory", ("Zanzalintinib receives Fast Track designation",), recent)
    assert keyed is not None and keyed.reason == DUPLICATE_DRUG_EVENT_TYPE


def test_same_drug_in_another_category_is_not_a_duplicate() -> None:
    recent = [ev("e1", None, "trial", "Fruquintinib phase 3 enrols first patient")]
    assert find_duplicate(None, "regulatory", ("FDA approves fruquintinib label update",), recent) is None


def test_ambiguous_matches_are_held_for_review_not_published() -> None:
    # A partial drug overlap.
    partial = [ev("e1", None, "regulatory", "Cetuximab plus encorafenib label")]
    hit = find_duplicate(None, "regulatory", ("Cetuximab label update",), partial)
    assert hit is not None and hit.reason == AMBIGUOUS_DUPLICATE and hit.event_ids == ("e1",)
    # Two events about the same drug.
    two = [ev("e2", None, "regulatory", "Fruquintinib news"), ev("e1", None, "regulatory", "Fruquintinib label")]
    hit = find_duplicate(None, "regulatory", ("Fruquintinib label",), two)
    assert hit is not None and hit.reason == AMBIGUOUS_DUPLICATE and hit.event_ids == ("e1", "e2")
    # No drug named, but the headline matches a source title.
    titled = [ev("e1", None, "guideline", "ASCRS updates guideline on rectal cancer surveillance intervals")]
    hit = find_duplicate(
        None, "guideline", ("ASCRS updates guideline on rectal cancer surveillance intervals",), titled
    )
    assert hit is not None and hit.reason == AMBIGUOUS_DUPLICATE


SIRIUS = RecentEvent(
    id="sirius",
    story_key=None,
    category="trial",
    texts=(
        "SIRIUS 第二期隨機試驗：ctDNA 陽性之根治性切除後大腸直腸癌，擬評估 S-531011 單用或併用 pembrolizumab",
        "S-531011 Alone or in Combination With Pembrolizumab in Patients With Circulating Tumor DNA-Positive Colorectal"
        " Cancer After Curative Surgery",
    ),
    ncts=frozenset({"NCT07975266"}),
)
STELLAR = RecentEvent(
    id="stellar",
    story_key="nct:NCT07750158|trial",
    category="trial",
    texts=(
        "Zanzalintinib Alone or in Combination With Pembrolizumab and Berahyaluronidase Alfa in Participants With"
        " Colorectal Cancer With Molecular Residual Disease",
    ),
    ncts=frozenset({"NCT07750158"}),
)
PORUSTOBART = (
    "Harbour BioMed's Partner, Solstice Oncology, Doses First Patient in Phase 2 Trial of Porustobart in Combination with"
    " Pembrolizumab for Neoadjuvant Treatment of MSS Colon Cancer",
)


def test_two_trials_that_share_only_pembrolizumab_are_two_stories() -> None:
    # The two false holds of 2026-12-19 and 2026-12-22.
    assert find_duplicate(STELLAR.story_key, "trial", STELLAR.texts, [SIRIUS], STELLAR.ncts) is None
    assert find_duplicate(None, "trial", PORUSTOBART, [SIRIUS, STELLAR], frozenset({"NCT07808151"})) is None
    # Without a number, by the drug each one has to itself; SIRIUS names no recognised drug but pembrolizumab, so it holds.
    assert find_duplicate(None, "trial", PORUSTOBART, [STELLAR]) is None
    assert find_duplicate(None, "trial", PORUSTOBART, [SIRIUS]) is not None


def test_the_same_trial_or_drug_is_still_held() -> None:
    same = find_duplicate(None, "trial", PORUSTOBART, [STELLAR], STELLAR.ncts)
    assert same is not None and same.reason == AMBIGUOUS_DUPLICATE
    titles = [
        ev("e1", None, "trial", "Zanzalintinib and pembrolizumab in MSS colorectal cancer meets primary endpoint")
    ]
    near = ("Zanzalintinib and pembrolizumab in MSS colorectal cancer meets primary endpoint, regorafenib control",)
    assert find_duplicate(None, "trial", near, titles) is not None
    # Another trial's number does not excuse a regulatory story: one approval can name two trials.
    approval = RecentEvent("e1", None, "regulatory", ("FDA approves zanzalintinib",), frozenset({"NCT00000001"}))
    hit = find_duplicate(None, "regulatory", ("Zanzalintinib approved",), [approval], frozenset({"NCT00000002"}))
    assert hit is not None and hit.reason == DUPLICATE_DRUG_EVENT_TYPE
    # The shared drug is the one being tested, so naming different comparators does not make two stories.
    results = [ev("e1", None, "trial", "Fruquintinib beats bevacizumab in mCRC")]
    assert find_duplicate(None, "trial", ("Fruquintinib versus cetuximab results",), results) is not None


def test_a_new_story_passes() -> None:
    recent = [ev("e1", None, "regulatory", "Fruquintinib label")]
    assert find_duplicate(None, "regulatory", ("ESCP consensus on anal fistula surgery",), recent) is None
    assert find_duplicate(None, "regulatory", ("anything",), []) is None


def test_candidate_story_key_prefers_the_stored_key_and_computes_one_otherwise() -> None:
    assert candidate_story_key({"raw_metadata": {"story_key": "nct:NCT01234567|results"}}) == "nct:NCT01234567|results"
    computed = candidate_story_key(
        {
            "title": "FDA Grants Fast Track Designation to ARR-217 in R/R mCRC",
            "canonical_url": "https://www.onclive.com/view/arr-217",
            "event_type": "regulatory",
            "raw_metadata": {},
        }
    )
    assert computed == "drug:arr-217|fast-track"
    assert candidate_story_key({"title": "ARR-217", "raw_metadata": {}}) is None


def test_the_dedupe_migrations_never_delete_or_drop_data() -> None:
    files = sorted((ROOT / "supabase/migrations").glob("20261208040[0-3]00_*.sql"))
    assert len(files) == 4
    for path in files:
        code = re.sub(r"--[^\n]*", "", path.read_text(encoding="utf-8")).lower()
        assert not re.search(r"\b(delete|drop|truncate)\b", code), path.name


# --- Database path: the check inside the pipeline run ----------------------------------------------------------------

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
needs_db = pytest.mark.skipif(not DB_URL and os.environ.get("GUTHUB_REQUIRE_DB") != "1", reason="no test database")
TODAY = date(2026, 11, 29)
NOW = datetime(2026, 11, 29, 1, 0, tzinfo=UTC)
TRIAL_URL = "https://journals.example.org/periqxa-2026"
SOURCE = (
    "<html><body><h1>PERIQxA trial</h1><p>In this multicentre randomised double-blind trial after perianal abscess "
    "drainage, anal fistula developed in 12% of patients given amoxicillin/clavulanic acid and in 14% of patients "
    "given placebo. The difference was not statistically significant.</p></body></html>"
)
DRAFT: dict[str, Any] = {
    "headline": "PERIQxA 試驗：膿瘍引流後使用抗生素未顯著降低瘻管",
    "what_happened": "多中心隨機雙盲試驗中，瘻管發生率為 12% 與 14%，差異未達統計顯著。",
    "why_it_matters": "肛門膿瘍引流後是否常規給抗生素，一直沒有定論，這項試驗提供了直接證據。",
    "clinical_relevance": "目前資料不支持引流後常規給予 amoxicillin/clavulanic acid 預防瘻管。",
    "evidence_limitations": "僅為早期結果，追蹤時間有限。",
    "primary_domain": "anorectal-diseases",
    "secondary_domains": [],
    "classification_confidence": "high",
    "claims": [
        {
            "claim_text": "瘻管發生率兩組相近",
            "evidence_quote": "anal fistula developed in 12% of patients given amoxicillin/clavulanic acid",
            "source_url": TRIAL_URL,
        }
    ],
}
PUBLISH = NewsroomFlags(collect_enabled=True, draft_enabled=True, auto_publish_enabled=True)


def _connect():
    if not DB_URL:
        pytest.fail("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    import psycopg

    return psycopg.connect(DB_URL)


def _run(conn: Any, issues: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    def factory():
        return (lambda prompt, schema: (DRAFT, 0.01)), "test-model"

    return run(
        conn,
        flags=PUBLISH,
        today=TODAY,
        poll=lambda: issues or [],
        repo="o/inbox",
        fetcher=lambda url: SOURCE.encode(),
        model_caller=factory,
        now=NOW,
    )


def _candidate(conn: Any, dedup_key: str, title: str, story: str | None) -> None:
    """A candidate that reached the draft stage without being folded into an earlier one at collection."""
    from psycopg.types.json import Jsonb

    meta = {"evidence_status": "peer_reviewed", **({"story_key": story} if story else {})}
    conn.execute(
        "insert into app.news_candidates (dedup_key, canonical_url, title, event_type, published_at,"
        " primary_domain_hint, raw_metadata, story_key) values (%s, %s, %s, 'trial', '2026-11-28',"
        " 'anorectal-diseases', %s, %s)",
        (dedup_key, TRIAL_URL, title, Jsonb(meta), story),
    )


def _event(
    conn: Any, eid: str, story: str | None, source_title: str, *, hidden: bool = False, status: str = "published"
) -> None:
    conn.execute(
        "insert into app.news_events (id, dedup_key, category, geography, evidence_status, risk_tier, status,"
        " published_at, first_published_at, hidden_at) values (%s, %s, 'trial', 'global', 'peer_reviewed', 'low',"
        " %s, '2026-11-27', case when %s = 'published' then now() end, case when %s then now() end)",
        (eid, f"seed-{eid}", status, status, hidden),
    )
    rev = conn.execute(
        "insert into app.news_revisions (event_id, revision_number, headline, what_happened, why_it_matters,"
        " clinical_relevance, evidence_limitations, created_by) values (%s, 1, 'PERIQxA 舊稿', '舊稿', '舊稿',"
        " '舊稿', '舊稿', 'test') returning id",
        (eid,),
    ).fetchone()
    assert rev is not None
    conn.execute(
        "update app.news_events set current_revision_id = %s, story_key = %s where id = %s", (rev[0], story, eid)
    )
    conn.execute(
        "insert into app.news_event_sources (event_id, url, title, publisher, source_kind)"
        " values (%s, %s, %s, 'example', 'primary')",
        (eid, f"https://news.example.org/{eid}", source_title),
    )


def _held(conn: Any, dedup_key: str) -> tuple[str, str]:
    row = conn.execute(
        "select status, rejection_reason from app.news_candidates where dedup_key = %s", (dedup_key,)
    ).fetchone()
    assert row is not None
    return row[0], row[1]


@needs_db
def test_intake_computes_the_story_key_and_publishing_stores_it_on_the_event() -> None:
    title = "PERIQxA (NCT05123456): antibiotics after perianal abscess drainage"
    item = {
        "external_id": "periqxa-nct",
        "title": title,
        "canonical_url": TRIAL_URL,
        "event_type": "trial",
        "published_at": "2026-11-28",
        "evidence_status": "peer_reviewed",
        "primary_domain_hint": "anorectal-diseases",
    }
    payload = {
        "schema_version": "1.1",
        "taxonomy_version": "1.0",
        "producer": "chatgpt-news-radar",
        "batch_id": "radar-dedupe-1",
        "test_mode": False,
        "publish_allowed": True,
        "items": [item],
    }
    issue = {
        "number": 1,
        "body": f"```json\n{json.dumps(payload)}\n```\n",
        "user": {"login": "radar"},
        "author_association": "OWNER",
    }
    expected = story_key(title, event_type="trial")
    assert expected == "nct:NCT05123456|trial"
    with _connect() as conn, conn.transaction(force_rollback=True):
        out = _run(conn, [issue])
        assert out["draft"]["counts"] == {"published": 1}
        event_id = out["draft"]["events"][0]["id"]
        cand = conn.execute(
            "select story_key, raw_metadata->>'story_key' from app.news_candidates where external_id = 'periqxa-nct'"
        ).fetchone()
        assert cand == (expected, expected)
        stored = conn.execute("select story_key from app.news_events where id = %s", (event_id,)).fetchone()
        assert stored == (expected,)


@needs_db
def test_a_second_candidate_of_the_same_story_in_one_run_is_held_not_published() -> None:
    key = "nct:NCT05123456|trial"
    with _connect() as conn, conn.transaction(force_rollback=True):
        _candidate(conn, "dup-a", "PERIQxA (NCT05123456) results", key)
        _candidate(conn, "dup-b", "NCT05123456 PERIQxA trial write-up", key)
        out = _run(conn)
        assert out["draft"]["counts"] == {"published": 1, "held_duplicate": 1}
        (event,) = out["draft"]["events"]
        (stopped,) = out["draft"]["rejections"]
        assert stopped["status"] == "held_duplicate"
        assert stopped["reason"] == f"duplicate_story_key: event {event['id']}"
        assert "url" not in stopped and "http" not in json.dumps(stopped)
        # Ids and the reason code only, no gate route (#523).
        assert set(stopped) == {"candidate", "status", "reason", "event"}
        # The summary counts it on its own, outside the gate routes and the held / rejected totals (#523).
        draft = out["summary"]["draft"]
        assert draft["held_duplicate"] == 1
        assert draft["gate_routes"] == dict.fromkeys(
            ("editorial_reject", "classification_hold", "gate_hold", "gate_reject"), 0
        )
        assert draft["held"] == draft["rejected"] == 0
        assert _held(conn, stopped["candidate"]) == ("held", stopped["reason"])
        assert conn.execute("select count(*) from app.public_news_events").fetchone() == (1,)
        # The duplicate is kept as pending_review so a human can see it; it was never published.
        assert conn.execute(
            "select status, hold_reason, first_published_at from app.news_events where id = %s", (stopped["event"],)
        ).fetchone() == ("pending_review", "duplicate_story_key", None)


@needs_db
def test_the_duplicate_hold_records_when_the_candidate_was_stopped() -> None:
    """#552: store_event's hold writes gated_at in the same UPDATE; the candidate drafted beside it gets none."""
    key = "nct:NCT05123456|trial"
    with _connect() as conn, conn.transaction(force_rollback=True):
        now = conn.execute("select now()").fetchone()
        _candidate(conn, "dup-gated-a", "PERIQxA (NCT05123456) results", key)
        _candidate(conn, "dup-gated-b", "NCT05123456 PERIQxA trial write-up", key)
        out = _run(conn)
        assert out["draft"]["counts"] == {"published": 1, "held_duplicate": 1}
        (stopped,) = out["draft"]["rejections"]
        published = ({"dup-gated-a", "dup-gated-b"} - {stopped["candidate"]}).pop()
        rows = {
            dedup_key: (status, gated_at)
            for dedup_key, status, gated_at in conn.execute(
                "select dedup_key, status, gated_at from app.news_candidates where dedup_key in (%s, %s)",
                ("dup-gated-a", "dup-gated-b"),
            ).fetchall()
        }
        assert now is not None
        assert rows == {stopped["candidate"]: ("held", now[0]), published: ("drafted", None)}


@needs_db
def test_a_hidden_event_still_blocks_its_duplicate() -> None:
    key = "nct:NCT05123456|trial"
    with _connect() as conn, conn.transaction(force_rollback=True):
        _event(conn, "dedupe-hidden-1", key, "PERIQxA results", hidden=True)
        assert conn.execute("select count(*) from app.public_news_events").fetchone() == (0,)
        _candidate(conn, "dup-c", "PERIQxA (NCT05123456) results", key)
        out = _run(conn)
        assert out["draft"]["counts"] == {"held_duplicate": 1}
        assert _held(conn, "dup-c") == ("held", "duplicate_story_key: event dedupe-hidden-1")
        assert conn.execute("select count(*) from app.public_news_events").fetchone() == (0,)
        held_id = event_id_for({"dedup_key": "dup-c"}, TODAY)
        assert conn.execute("select status, hold_reason from app.news_events where id = %s", (held_id,)).fetchone() == (
            "pending_review",
            "duplicate_story_key",
        )


@needs_db
def test_a_keyless_candidate_is_held_by_drug_and_category_or_as_ambiguous() -> None:
    title = "Infliximab ahead of perianal abscess drainage in PERIQxA"
    assert story_key(title, event_type="trial") is None
    with _connect() as conn, conn.transaction(force_rollback=True):
        _event(conn, "dedupe-infl-1", None, "Infliximab before perianal abscess drainage: PERIQxA")
        _candidate(conn, "dup-d", title, None)
        out = _run(conn)
        assert out["draft"]["counts"] == {"held_duplicate": 1}
        assert _held(conn, "dup-d") == ("held", "duplicate_drug_event_type: event dedupe-infl-1")

        # A second earlier event about the same drug: the match is no longer certain; still held, never published.
        # The event dup-d left behind is pending_review, so the check compares against it too.
        _event(conn, "dedupe-infl-2", None, "Infliximab label change")
        _candidate(conn, "dup-e", title, None)
        out = _run(conn)
        assert out["draft"]["counts"] == {"held_duplicate": 1}
        matched = sorted({"dedupe-infl-1", "dedupe-infl-2", event_id_for({"dedup_key": "dup-d"}, TODAY)})
        assert _held(conn, "dup-e") == ("held", f"ambiguous_duplicate: event {', '.join(matched)}")
        public = conn.execute("select id from app.public_news_events order by id").fetchall()
        assert public == [("dedupe-infl-1",), ("dedupe-infl-2",)]


@needs_db
def test_another_trial_with_the_same_partner_drug_is_published() -> None:
    """The earlier event gives its number in the source URL only (ADR-0061)."""
    with _connect() as conn, conn.transaction(force_rollback=True):
        _event(conn, "dedupe-pembro-1", None, "S-531011 with pembrolizumab after surgery")
        conn.execute(
            "update app.news_event_sources set url = 'https://clinicaltrials.gov/study/NCT07975266'"
            " where event_id = 'dedupe-pembro-1'"
        )
        _candidate(conn, "dup-pembro", "PERIQxA (NCT05123456): pembrolizumab before drainage", None)
        out = _run(conn)
        assert out["draft"]["counts"] == {"published": 1}


@needs_db
def test_a_held_duplicate_is_stored_for_review_and_appears_in_the_admin_queue() -> None:
    """ADR-0049: the duplicate is kept as a pending_review event with its reason code, so the existing admin review
    queue (app.admin_news_review_queue, read by GET /admin/news-events) shows it. It is not public."""
    key = "nct:NCT05123456|trial"
    with _connect() as conn, conn.transaction(force_rollback=True):
        _event(conn, "dedupe-queue-1", key, "PERIQxA results")
        _candidate(conn, "dup-f", "PERIQxA (NCT05123456) results", key)
        out = _run(conn)
        assert out["draft"]["counts"] == {"held_duplicate": 1}
        (stopped,) = out["draft"]["rejections"]
        held_id = stopped["event"]
        assert held_id == event_id_for({"dedup_key": "dup-f"}, TODAY)
        assert conn.execute(
            "select status, hold_reason, story_key, review_status from app.news_events where id = %s", (held_id,)
        ).fetchone() == ("pending_review", "duplicate_story_key", key, "auto")
        # The whole event is there, not a stub: a revision, its verified claims, a domain and the source.
        assert conn.execute(
            "select r.headline from app.news_events e join app.news_revisions r on r.id = e.current_revision_id"
            " where e.id = %s",
            (held_id,),
        ).fetchone() == (DRAFT["headline"],)
        assert conn.execute(
            "select count(*) from app.news_event_sources where event_id = %s", (held_id,)
        ).fetchone() == (1,)
        # Visible to an admin through the view, and only there.
        assert conn.execute(
            "select status, hold_reason, headline from app.admin_news_review_queue where id = %s", (held_id,)
        ).fetchone() == ("pending_review", "duplicate_story_key", DRAFT["headline"])
        assert conn.execute("select id from app.public_news_events order by id").fetchall() == [("dedupe-queue-1",)]
        # The candidate is held with the reason text, never counted as drafted or published.
        assert _held(conn, "dup-f") == ("held", "duplicate_story_key: event dedupe-queue-1")


@needs_db
def test_a_pending_review_duplicate_blocks_a_later_candidate_of_the_same_story() -> None:
    key = "nct:NCT05123456|trial"
    with _connect() as conn, conn.transaction(force_rollback=True):
        _event(conn, "dedupe-pending-1", key, "PERIQxA results", status="pending_review")
        assert conn.execute("select count(*) from app.public_news_events").fetchone() == (0,)
        _candidate(conn, "dup-g", "PERIQxA (NCT05123456) results", key)
        out = _run(conn)
        assert out["draft"]["counts"] == {"held_duplicate": 1}
        assert _held(conn, "dup-g") == ("held", "duplicate_story_key: event dedupe-pending-1")
        # Auto-publish was on for this run and still nothing went public.
        assert conn.execute("select count(*) from app.public_news_events").fetchone() == (0,)
        assert conn.execute("select count(*) from app.news_events where status = 'pending_review'").fetchone() == (2,)


@needs_db
def test_the_hold_reason_column_takes_reason_codes_only() -> None:
    """The reason text names event ids; only the bare code may reach the column (migration 20261208040300)."""
    import psycopg

    with _connect() as conn, conn.transaction(force_rollback=True):
        _event(conn, "dedupe-code-1", None, "PERIQxA results")
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(
                "update app.news_events set hold_reason = %s where id = %s",
                ("duplicate_story_key: event dedupe-code-1", "dedupe-code-1"),
            )


def test_the_adr_keeps_rows_stored_before_the_change_as_they_are() -> None:
    """Quincy's I-1 from the #529 review: ADR-0049 must keep saying the rejections of earlier rows are not rewritten."""
    adr = (
        Path(__file__).resolve().parent.parent / "docs/adr/0049-newsroom-pre-publish-duplicate-check-and-soft-hide.md"
    ).read_text(encoding="utf-8")
    text = " ".join(adr.split())
    assert "Rows stored before the change are left as they are." in text
