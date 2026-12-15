"""The #556 NICHE-2 revision 3 data migration (one claim, 大腸癌 to 結腸癌) against the real database.

Each test opens one transaction on the test database, seeds what it needs, runs the migration file exactly as it is
on disk and rolls everything back at the end. Runs that must RAISE run inside a savepoint that is rolled back, so a
test can still compare the tables afterwards. "Nothing changed" means every row of every table the migration could
touch is identical afterwards, ctid included. The rev1/rev2 texts come from the frozen #547 fixture; every claim is
synthetic.

Needs GUTHUB_TEST_DATABASE_URL; skips without it unless GUTHUB_REQUIRE_DB=1.
"""

import dataclasses
import json
import os
import re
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

MIGRATION = Path(__file__).resolve().parents[3] / "supabase/migrations/20261216040000_news_event_niche2_claims_rev3.sql"

FROZEN = json.loads((Path(__file__).parent / "fixtures/niche2_547_revisions.json").read_text(encoding="utf-8"))
EVENT: str = FROZEN["event_id"]
REV1: dict[str, str] = FROZEN["rev1"]
REV2: dict[str, str] = FROZEN["rev2"]
CORRECTION: str = FROZEN["correction_note"]
CANCERNETWORK: str = FROZEN["cancernetwork_url"]
LANCET = "https://doi.org/10.1016/S0140-6736(26)01602-8"
FIELDS = ("headline", "what_happened", "why_it_matters", "clinical_relevance", "evidence_limitations")
CONTROL_EVENT = "2026-12-14-test556ctrl"
LABEL = "migration:#556"
LABEL_547 = "migration:#547"
TERM = "大腸癌"
NEW_TERM = "結腸癌"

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

type Conn = psycopg.Connection[Any]
type Snapshot = dict[str, set[tuple[str, str]]]


@dataclasses.dataclass(frozen=True)
class Claim:
    key: str
    text: str
    quote: str
    at: str
    id: str | None = None
    verified: bool = True


# Synthetic claims. T is the target, F the FOxTROT comparison that stays (#563), A and B have no term.
T_TEXT = "NICHE-2 試驗中 dMMR 大腸癌病人術前用藥後全數達 R0 切除"
F_TEXT = "NICHE-2 作者引述 FOxTROT 試驗中 dMMR 大腸癌病人對術前化療的病理反應率為 7%"
A_TEXT = "3 年無病存活率為 100%（局部晚期結腸癌）"
B_TEXT = "大腸直腸外科團隊可參考病理反應率 98%"
# F and B share created_at; F is inserted first but B's id sorts first, so heap order is not the copy order.
F_ID = "f0000000-0000-4000-8000-000000000556"
B_ID = "0b000000-0000-4000-8000-000000000556"


def default_claims() -> list[Claim]:
    """rev2 claims in insertion (heap) order; the copy order (created_at, id) is T, B, F, A."""
    return [
        Claim("A", A_TEXT, "3-year DFS was 100%", "2026-12-14 01:03+00"),
        Claim("T", T_TEXT, "all patients had an R0 resection", "2026-12-14 01:01+00"),
        Claim("F", F_TEXT, "a 7% pathologic response in FOxTROT", "2026-12-14 01:02+00", id=F_ID),
        Claim("B", B_TEXT, "pathologic response in 98%", "2026-12-14 01:02+00", id=B_ID, verified=False),
    ]


def with_claim(key: str, **changes: Any) -> list[Claim]:
    return [dataclasses.replace(c, **changes) if c.key == key else c for c in default_claims()]


def without_claim(key: str) -> list[Claim]:
    return [c for c in default_claims() if c.key != key]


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


def apply(conn: Conn) -> None:
    conn.execute(MIGRATION.read_bytes())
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


def assert_raises_and_changes_nothing(conn: Conn, message: str) -> None:
    """The migration RAISEs with `message` and, once its savepoint is rolled back, no row anywhere changed."""
    before = snapshot(conn)
    conn.execute("savepoint m556")
    with pytest.raises(psycopg.errors.RaiseException, match=message):
        apply(conn)
    conn.execute("rollback to savepoint m556")
    assert changes(before, snapshot(conn)) == {}


def insert_revision(
    conn: Conn, event_id: str, number: int, text: dict[str, str], created_by: str, correction: str | None
) -> str:
    row = conn.execute(
        "insert into app.news_revisions (event_id, revision_number, headline, what_happened, why_it_matters,"
        " clinical_relevance, evidence_limitations, correction_note, model_name, created_by, created_at)"
        " values (%s, %s, %s, %s, %s, %s, %s, %s, 'test-model', %s, '2026-12-14 01:00+00'::timestamptz + %s::interval)"
        " returning id",
        (event_id, number, *(text[f] for f in FIELDS), correction, created_by, f"{number} hours"),
    ).fetchone()
    assert row is not None
    return str(row[0])


def insert_claims(conn: Conn, revision_id: str, claims: list[Claim], *, fixed_ids: bool) -> None:
    for c in claims:
        conn.execute(
            "insert into app.news_claims (id, revision_id, claim_text, evidence_quote, source_url, verified, created_at)"
            " values (coalesce(%s::uuid, gen_random_uuid()), %s, %s, %s, %s, %s, %s)",
            (c.id if fixed_ids else None, revision_id, c.text, c.quote, CANCERNETWORK, c.verified, c.at),
        )


def seed(
    conn: Conn,
    event_id: str = EVENT,
    *,
    claims: list[Claim] | None = None,
    rev2_text: dict[str, str] | None = None,
    rev1_by: str = "newsroom-pipeline",
    rev2_by: str = LABEL_547,
    current: int | None = 2,
    evidence: str = "peer_reviewed",
) -> dict[str, str]:
    """The event as #547 left it in prod: rev1, rev2 (current), claims on both, two sources, a display title."""
    conn.execute(
        "insert into app.news_events (id, dedup_key, category, geography, evidence_status, risk_tier, status,"
        " review_status, published_at, first_published_at, display_title, story_key, created_at, updated_at)"
        " values (%s, %s, 'trial', 'global', %s, 'low', 'published', 'revised', '2026-12-14',"
        " '2026-12-14 01:00+00', 'NICHE-2 長期追蹤全數存活', %s, '2026-12-14 01:00+00', '2026-12-14 02:00+00')",
        (event_id, f"test-556:{event_id}", evidence, f"test-556-story:{event_id}"),
    )
    ids = {
        "rev1": insert_revision(conn, event_id, 1, REV1, rev1_by, None),
        "rev2": insert_revision(conn, event_id, 2, rev2_text or REV2, rev2_by, CORRECTION),
    }
    main = event_id == EVENT
    insert_claims(conn, ids["rev1"], default_claims(), fixed_ids=False)
    insert_claims(conn, ids["rev2"], default_claims() if claims is None else claims, fixed_ids=main)
    for url, publisher, kind, published in (
        (CANCERNETWORK, "www.cancernetwork.com", "primary", "2026-12-12"),
        (LANCET, "The Lancet", "related", None),
    ):
        conn.execute(
            "insert into app.news_event_sources (event_id, url, title, publisher, source_kind, published_at,"
            " fetched_at) values (%s, %s, 'NICHE-2', %s, %s, %s, '2026-12-14 01:00+00')",
            (event_id, url, publisher, kind, published),
        )
    if current is not None:
        conn.execute(
            "update app.news_events set current_revision_id = %s where id = %s", (ids[f"rev{current}"], event_id)
        )
    return ids


def claim_rows(conn: Conn, revision_id: str) -> list[dict[str, Any]]:
    return (
        conn.cursor(row_factory=dict_row)
        .execute(
            "select ctid::text, * from app.news_claims where revision_id = %s order by created_at, id", (revision_id,)
        )
        .fetchall()
    )


def content(rows: list[dict[str, Any]]) -> list[tuple[str, str, str, bool]]:
    return sorted((r["claim_text"], r["evidence_quote"], r["source_url"], r["verified"]) for r in rows)


def assert_rev3(conn: Conn, ids: dict[str, str], target_text: str) -> None:
    """rev3 is current and its claims are rev2's with only `target_text` changed, 大腸癌 to 結腸癌."""
    cur = conn.cursor(row_factory=dict_row)
    rev2 = cur.execute("select * from app.news_revisions where id = %s", (ids["rev2"],)).fetchone()
    rev3 = cur.execute(
        "select * from app.news_revisions where event_id = %s and revision_number = 3", (EVENT,)
    ).fetchone()
    assert rev2 is not None and rev3 is not None
    event = cur.execute("select * from app.news_events where id = %s", (EVENT,)).fetchone()
    assert event is not None
    assert event["current_revision_id"] == rev3["id"]

    old = claim_rows(conn, ids["rev2"])
    new = claim_rows(conn, str(rev3["id"]))
    assert len(new) == len(old)
    expected = [
        (
            r["claim_text"].replace(TERM, NEW_TERM) if r["claim_text"] == target_text else r["claim_text"],
            r["evidence_quote"],
            r["source_url"],
            r["verified"],
        )
        for r in old
    ]
    assert content(new) == sorted(expected)
    assert [r["claim_text"] for r in new if TERM in r["claim_text"]] == [
        r["claim_text"] for r in old if TERM in r["claim_text"] and r["claim_text"] != target_text
    ]
    assert sorted(r["evidence_quote"] for r in new) == sorted(r["evidence_quote"] for r in old)


# --- no-op -----------------------------------------------------------------------------------------------------------


def test_is_a_no_op_on_an_empty_database(db: Conn) -> None:
    db.execute("truncate app.papers, app.news, app.news_events, app.publish_events cascade")
    before = snapshot(db)
    apply(db)
    apply(db)
    assert changes(before, snapshot(db)) == {}


def test_is_a_no_op_when_the_event_is_missing(db: Conn) -> None:
    seed(db, CONTROL_EVENT)  # the same content under another id is not this event
    notices: list[str] = []
    db.add_notice_handler(lambda d: notices.append(d.message_primary or ""))
    before = snapshot(db)
    apply(db)
    assert changes(before, snapshot(db)) == {}
    assert any("does not exist" in n for n in notices)


# --- the happy path --------------------------------------------------------------------------------------------------


def test_writes_revision_3_changes_only_the_niche2_claim_and_touches_nothing_else(db: Conn) -> None:
    ids = seed(db)
    seed(db, CONTROL_EVENT, current=2)  # identical content under another id: must not move
    cur = db.cursor(row_factory=dict_row)
    event_before = cur.execute("select * from app.news_events where id = %s", (EVENT,)).fetchone()
    revs_before = cur.execute(
        "select ctid::text, * from app.news_revisions where id in (%s, %s) order by revision_number",
        (ids["rev1"], ids["rev2"]),
    ).fetchall()
    rev1_claims = claim_rows(db, ids["rev1"])
    rev2_claims = claim_rows(db, ids["rev2"])
    actions_before = count(db, "select count(*) from app.news_review_actions")
    before = snapshot(db)

    apply(db)

    diff = changes(before, snapshot(db))
    assert set(diff) == {"news_events", "news_revisions", "news_claims", "news_review_actions"}
    assert [r["id"] for r in diff["news_events"][0]] == [EVENT]
    assert [r["id"] for r in diff["news_events"][1]] == [EVENT]
    assert all(not removed for removed, _ in (diff[t] for t in diff if t != "news_events"))
    assert [r["event_id"] for r in diff["news_revisions"][1]] == [EVENT]
    assert [r["event_id"] for r in diff["news_review_actions"][1]] == [EVENT]

    rev3 = cur.execute(
        "select * from app.news_revisions where event_id = %s and revision_number = 3", (EVENT,)
    ).fetchone()
    assert rev3 is not None
    assert count(db, "select count(*) from app.news_revisions where event_id = %s", (EVENT,)) == 3
    for field in FIELDS:
        assert rev3[field] == REV2[field], field
    assert rev3["correction_note"] == CORRECTION
    assert rev3["model_name"] == "test-model"
    assert rev3["created_by"] == LABEL
    assert {r["revision_id"] for r in diff["news_claims"][1]} == {str(rev3["id"])}

    event = cur.execute("select * from app.news_events where id = %s", (EVENT,)).fetchone()
    assert event is not None and event_before is not None
    assert event["current_revision_id"] == rev3["id"]
    assert event["review_status"] == "revised"
    assert event["display_title"] is None
    assert event["evidence_status"] == "peer_reviewed"
    assert event["updated_at"] > event_before["updated_at"]
    moved = {"current_revision_id", "display_title", "updated_at"}
    assert {k: v for k, v in event.items() if k not in moved} == {
        k: v for k, v in event_before.items() if k not in moved
    }

    audit = diff["news_review_actions"][1]
    assert count(db, "select count(*) from app.news_review_actions") == actions_before + 1
    assert len(audit) == 1
    assert audit[0]["action"] == "revise"
    assert audit[0]["actor_label"] == LABEL
    assert audit[0]["actor_id"] is None
    assert audit[0]["revision_id"] == str(rev3["id"])
    assert "#556" in audit[0]["reason"]

    new = claim_rows(db, str(rev3["id"]))
    assert len(new) == len(rev2_claims) == 4
    by_text = {r["claim_text"]: r for r in new}
    t_old = next(r for r in rev2_claims if r["claim_text"] == T_TEXT)
    t_new = by_text[T_TEXT.replace(TERM, NEW_TERM)]
    assert t_new["claim_text"] == "NICHE-2 試驗中 dMMR 結腸癌病人術前用藥後全數達 R0 切除"
    assert (t_new["evidence_quote"], t_new["source_url"], t_new["verified"]) == (
        t_old["evidence_quote"],
        t_old["source_url"],
        t_old["verified"],
    )
    for key_text in (F_TEXT, A_TEXT, B_TEXT):
        old = next(r for r in rev2_claims if r["claim_text"] == key_text)
        copied = by_text[key_text]
        assert copied["claim_text"].encode() == old["claim_text"].encode()
        assert (copied["evidence_quote"], copied["source_url"], copied["verified"]) == (
            old["evidence_quote"],
            old["source_url"],
            old["verified"],
        )
    assert [r["claim_text"] for r in new if TERM in r["claim_text"]] == [F_TEXT]
    assert sorted(r["evidence_quote"] for r in new) == sorted(r["evidence_quote"] for r in rev2_claims)
    assert by_text[B_TEXT]["verified"] is False
    assert_rev3(db, ids, T_TEXT)

    # rev1, rev2 and their claims are untouched, ctid included.
    assert (
        cur.execute(
            "select ctid::text, * from app.news_revisions where id in (%s, %s) order by revision_number",
            (ids["rev1"], ids["rev2"]),
        ).fetchall()
        == revs_before
    )
    assert claim_rows(db, ids["rev1"]) == rev1_claims
    assert claim_rows(db, ids["rev2"]) == rev2_claims


def test_a_second_run_is_a_no_op(db: Conn) -> None:
    seed(db)
    apply(db)
    notices: list[str] = []
    db.add_notice_handler(lambda d: notices.append(d.message_primary or ""))
    again = snapshot(db)
    apply(db)
    assert changes(again, snapshot(db)) == {}
    assert any("already current" in n for n in notices)


def test_claims_are_copied_in_rev2_order(db: Conn) -> None:
    """rev3 claims are inserted in (created_at, id) order of rev2, not heap order, with every copied column."""
    ids = seed(db)
    db.execute("create temp table test556_log (seq serial primary key, revision_id uuid, claim_text text)")
    db.execute(
        "create function pg_temp.test556_log() returns trigger language plpgsql as $f$"
        " begin insert into pg_temp.test556_log (revision_id, claim_text) values (new.revision_id, new.claim_text);"
        " return null; end $f$"
    )
    db.execute(
        "create trigger test556_log after insert on app.news_claims for each row execute function pg_temp.test556_log()"
    )
    apply(db)
    logged = db.execute("select claim_text from pg_temp.test556_log order by seq").fetchall()
    assert [r[0] for r in logged] == [T_TEXT.replace(TERM, NEW_TERM), B_TEXT, F_TEXT, A_TEXT]
    assert [r["claim_text"] for r in claim_rows(db, ids["rev2"])] == [T_TEXT, B_TEXT, F_TEXT, A_TEXT]


# --- the target pattern ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "NICHE-2 試驗中 dMMR 大腸癌病人全數達 R0 切除",
        "niche 2 試驗中 dMMR 大腸癌病人全數達 R0 切除",
        "NICHE2 試驗中 dmmr 大腸癌病人全數達 R0 切除",
        "Niche-2：DMMR 大腸癌病人全數達 R0 切除",
        "dMMR 大腸癌病人全數達 R0 切除，見 NICHE-2",
    ],
)
def test_the_target_is_selected_in_every_spelling_of_niche2(db: Conn, text: str) -> None:
    ids = seed(db, claims=with_claim("T", text=text))
    apply(db)
    assert_rev3(db, ids, text)


@pytest.mark.parametrize(
    "text",
    [
        "作者引述 ATOMIC 試驗中 dMMR 大腸癌病人接受 FOLFOX 加 atezolizumab 的結果",
        "FOxTROT 試驗中 dMMR 大腸癌病人對術前化療的病理反應率為 7%",
    ],
)
def test_the_other_term_claim_may_name_atomic_or_only_foxtrot_and_stays(db: Conn, text: str) -> None:
    ids = seed(db, claims=with_claim("F", text=text))
    apply(db)
    assert_rev3(db, ids, T_TEXT)


# --- every other state RAISEs and changes nothing --------------------------------------------------------------------


def test_raises_when_the_current_revision_is_revision_1(db: Conn) -> None:
    seed(db, current=1)
    assert_raises_and_changes_nothing(db, "precondition 1 failed")


def test_raises_when_the_current_revision_is_revision_1_labelled_547(db: Conn) -> None:
    seed(db, current=1, rev1_by=LABEL_547)
    assert_raises_and_changes_nothing(db, "precondition 1 failed")


def test_raises_when_there_is_no_current_revision(db: Conn) -> None:
    seed(db, current=None)
    assert_raises_and_changes_nothing(db, "precondition 1 failed")


def test_raises_when_rev2_was_not_written_by_547(db: Conn) -> None:
    seed(db, rev2_by="admin")
    assert_raises_and_changes_nothing(db, "precondition 1 failed")


def test_raises_when_someone_else_already_wrote_a_current_revision_3(db: Conn) -> None:
    seed(db)
    rev3 = insert_revision(db, EVENT, 3, REV2, "admin", None)
    db.execute("update app.news_events set current_revision_id = %s where id = %s", (rev3, EVENT))
    assert_raises_and_changes_nothing(db, "precondition 1 failed")


def test_raises_when_a_revision_above_2_exists(db: Conn) -> None:
    seed(db)
    insert_revision(db, EVENT, 4, REV2, "admin", None)
    assert_raises_and_changes_nothing(db, "precondition 2 failed")


def test_raises_when_the_evidence_status_is_not_peer_reviewed(db: Conn) -> None:
    seed(db, evidence="press_release")
    assert_raises_and_changes_nothing(db, "precondition 3 failed")


@pytest.mark.parametrize("field", FIELDS)
def test_raises_when_one_character_of_rev2_differs(db: Conn, field: str) -> None:
    text = dict(REV2)
    text[field] = text[field][:-1] + ("。" if not text[field].endswith("。") else "．")
    seed(db, rev2_text=text)
    assert_raises_and_changes_nothing(db, f"precondition 4 failed: rev2 {field} differs")


def test_raises_with_three_term_claims(db: Conn) -> None:
    extra = Claim("X", "大腸癌篩檢建議維持不變", "screening advice unchanged", "2026-12-14 01:04+00")
    seed(db, claims=[*default_claims(), extra])
    assert_raises_and_changes_nothing(db, "precondition 5 failed")


def test_raises_with_one_term_claim(db: Conn) -> None:
    seed(db, claims=without_claim("F"))
    assert_raises_and_changes_nothing(db, "precondition 5 failed")


def test_raises_when_a_non_target_claim_has_the_term_only_in_evidence_quote(db: Conn) -> None:
    quoted = Claim("Q", "病理完全反應率為 68%", "大腸癌 pCR 68%", "2026-12-14 01:05+00")
    seed(db, claims=[*default_claims(), quoted])
    assert_raises_and_changes_nothing(db, "precondition 6 failed")


def test_raises_when_the_target_has_the_term_twice(db: Conn) -> None:
    seed(db, claims=with_claim("T", text="NICHE-2 試驗中 dMMR 大腸癌病人（第 2 或 3 期大腸癌）全數達 R0 切除"))
    assert_raises_and_changes_nothing(db, "precondition 7 failed")


def test_raises_when_a_term_claim_also_has_adenocarcinoma(db: Conn) -> None:
    seed(db, claims=with_claim("F", text=F_TEXT + "（大腸腺癌）"))
    assert_raises_and_changes_nothing(db, "precondition 8 failed")


@pytest.mark.parametrize(
    "text",
    [
        "NICHE-2 試驗中大腸癌病人術前用藥後全數達 R0 切除",  # no dMMR
        "NICHE-20 試驗中 dMMR 大腸癌病人術前用藥後全數達 R0 切除",  # NICHE-20 is not NICHE-2
        "FOxTROT 試驗中 dMMR 大腸癌病人的復發率",  # FOxTROT only, never the target
        "NICHE-2 與 ATOMIC 試驗中 dMMR 大腸癌病人的比較",  # names another trial
    ],
)
def test_raises_when_no_claim_matches_the_target(db: Conn, text: str) -> None:
    seed(db, claims=with_claim("T", text=text))
    assert_raises_and_changes_nothing(db, "precondition 9 failed: 0 rev2 claims")


def test_raises_when_two_claims_match_the_target(db: Conn) -> None:
    seed(db, claims=with_claim("F", text="NICHE-2 試驗中 dMMR 大腸癌病人病理反應率 98%"))
    assert_raises_and_changes_nothing(db, "precondition 9 failed: 2 rev2 claims")


def test_raises_when_the_other_term_claim_names_no_comparison_trial(db: Conn) -> None:
    seed(db, claims=with_claim("F", text="dMMR 大腸癌病人的長期復發率仍需更長追蹤"))
    assert_raises_and_changes_nothing(db, "precondition 10 failed")


# --- a failure after the inserts rolls the whole block back ----------------------------------------------------------


def test_a_pointer_moved_after_rev3_was_inserted_fails_the_compare_and_set_and_rolls_everything_back(
    db: Conn,
) -> None:
    """Simulate a concurrent revise: once rev3 and its claims are written the pointer no longer is rev2."""
    ids = seed(db)
    notices: list[str] = []
    db.add_notice_handler(lambda d: notices.append(d.message_primary or ""))
    actions_before = count(db, "select count(*) from app.news_review_actions")
    before = snapshot(db)
    db.execute("savepoint m556")
    db.execute(
        sql.SQL(
            "create function pg_temp.test556_move() returns trigger language plpgsql as $f$ begin"
            " raise notice 'test556: inserted revision %', new.revision_number;"
            " update app.news_events set current_revision_id = {} where id = new.event_id;"
            " return null; end $f$"
        ).format(sql.Literal(ids["rev1"]))
    )
    db.execute(
        "create trigger test556_move after insert on app.news_revisions for each row"
        " when (new.created_by = 'migration:#556') execute function pg_temp.test556_move()"
    )
    with pytest.raises(psycopg.errors.RaiseException, match="compare-and-set failed: 0 event rows"):
        apply(db)
    db.execute("rollback to savepoint m556")
    assert "test556: inserted revision 3" in notices  # the failure came after rev3 was written

    assert changes(before, snapshot(db)) == {}
    assert (
        count(db, "select count(*) from app.news_revisions where event_id = %s and revision_number = 3", (EVENT,)) == 0
    )
    row = db.execute("select current_revision_id::text from app.news_events where id = %s", (EVENT,)).fetchone()
    assert row is not None and row[0] == ids["rev2"]
    assert count(db, "select count(*) from app.news_review_actions") == actions_before
    assert count(db, "select count(*) from app.news_claims where revision_id = %s", (ids["rev2"],)) == 4


def test_a_post_check_failure_rolls_everything_back(db: Conn) -> None:
    """A trigger alters each copied evidence_quote, so the post-check RAISEs after every row was written."""
    ids = seed(db)
    notices: list[str] = []
    db.add_notice_handler(lambda d: notices.append(d.message_primary or ""))
    before = snapshot(db)
    db.execute("savepoint m556")
    db.execute(
        "create function pg_temp.test556_quote() returns trigger language plpgsql as $f$ begin"
        " raise notice 'test556: copied claim'; new.evidence_quote := new.evidence_quote || ' (altered)';"
        " return new; end $f$"
    )
    db.execute(
        "create trigger test556_quote before insert on app.news_claims for each row"
        " execute function pg_temp.test556_quote()"
    )
    with pytest.raises(psycopg.errors.RaiseException, match="post-check failed"):
        apply(db)
    db.execute("rollback to savepoint m556")
    assert notices.count("test556: copied claim") == 4

    assert changes(before, snapshot(db)) == {}
    row = db.execute("select current_revision_id::text from app.news_events where id = %s", (EVENT,)).fetchone()
    assert row is not None and row[0] == ids["rev2"]
    assert count(db, "select count(*) from app.news_review_actions where actor_label = %s", (LABEL,)) == 0


# --- the file itself -------------------------------------------------------------------------------------------------

PATTERNS = (
    "claim_text like '%大腸癌%'",
    "and (length(claim_text) - length(replace(claim_text,'大腸癌',''))) / 3 = 1",
    "and claim_text ~* 'niche[- ]?2([^0-9]|$)'",
    "and not (claim_text ~* '(foxtrot|atomic)')",
    "and claim_text ~* 'dmmr'",
)


def code_lines() -> list[str]:
    lines = [line.strip() for line in MIGRATION.read_text(encoding="utf-8").splitlines()]
    return [line for line in lines if line and not line.startswith("--")]


def test_the_target_predicate_is_written_verbatim() -> None:
    lines = code_lines()
    windows = [
        i
        for i in range(len(lines) - len(PATTERNS) + 1)
        if lines[i].endswith(PATTERNS[0])
        and [line.removesuffix(";") for line in lines[i + 1 : i + len(PATTERNS)]] == list(PATTERNS[1:])
    ]
    assert len(windows) == 1
    for pattern in PATTERNS:
        assert pattern in MIGRATION.read_text(encoding="utf-8")


def test_replace_only_ever_touches_claim_text() -> None:
    args = re.findall(r"replace\(\s*([\w.]+)", "\n".join(code_lines()))
    assert args and all(a.split(".")[-1] == "claim_text" for a in args), args


def test_the_migration_is_one_do_block() -> None:
    body = "\n".join(code_lines())
    assert body.startswith("do $$") and body.endswith("$$;")
    assert body.count("do $$") == 1
