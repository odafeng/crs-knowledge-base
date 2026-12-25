"""The #550 migration (app.news_search_text joins headline segments as the page shows them) against the real database.

Each test opens one transaction on the test database as its owner, puts the old function back, runs the migration file
exactly as it is on disk and rolls everything back at the end, so the database is left as it was, whether or not it has
the migration already. Needs GUTHUB_TEST_DATABASE_URL; skips without it unless GUTHUB_REQUIRE_DB=1.
"""

import json
import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)

ROOT = Path(__file__).resolve().parents[3]
MIGRATION = ROOT / "supabase/migrations/20261226010000_news_search_text_plain_headline.sql"
ORIGINAL = ROOT / "supabase/migrations/20261124010000_search_trgm.sql"
CASES: list[dict[str, Any]] = json.loads((ROOT / "contracts/plain-headline-cases.json").read_text(encoding="utf-8"))[
    "cases"
]
STORIES: list[dict[str, Any]] = json.loads((ROOT / "data/news.json").read_text(encoding="utf-8"))
PAPER = "search-text-550"
ADAGE = ["ADAGE：", "年長者輔助化療加 oxaliplatin", "grade 3-5 毒性 58.4%"]
EC = ["歐洲真實世界彙整：", "後線 EC", "mOS 9.0 個月"]
CHINESE = ["年長者：", "輔助化療", "毒性較高"]
SPACED = ["一線 EC + mFOLFOX6 ", "mOS 達 30.3 個月"]  # as news_writer stores it since #587

type Conn = psycopg.Connection[Any]


@pytest.fixture
def db() -> Iterator[Conn]:
    """The function as 20261124010000 created it, in one transaction that is always rolled back."""
    assert DB_URL
    old = re.search(
        r"create or replace function app\.news_search_text\(.*?\$\$;", ORIGINAL.read_text(encoding="utf-8"), re.S
    )
    assert old
    conn = psycopg.connect(DB_URL)
    try:
        conn.execute(old.group().encode())
        conn.execute(
            "insert into app.topics (key, slug, label, title) values ('mCRC-MSI-H', 'msi-h', 'MSI-H', 'MSI-H mCRC')"
            " on conflict do nothing"
        )
        conn.execute(
            "insert into app.papers (id, slug, topic_key, year, journal, study_type, regimen, endpoint, result,"
            " bottom_line, source, reviewed_at, detail_html) values (%s, %s, 'mCRC-MSI-H', 2026, 'JCO', 'Phase 3 RCT',"
            " 'CAPOX', 'DFS', 'HR 0.9', '結論', 'abstract', '2034-03-01', '')",
            (PAPER, PAPER),
        )
        yield conn
    finally:
        conn.rollback()
        conn.close()


def apply(conn: Conn) -> None:
    conn.execute(MIGRATION.read_bytes())


def add_story(conn: Conn, news_id: str, headline: list[Any], dek: str = "摘要", body: Any = ()) -> None:
    conn.execute(
        "insert into app.news (id, paper_id, published_at, headline, dek, key, body, review_status)"
        " values (%s, %s, '2034-03-01', %s, %s, '{}', %s, 'accepted')",
        (news_id, PAPER, Jsonb(headline), dek, Jsonb(list(body))),
    )


def stored(conn: Conn) -> dict[str, tuple[str, str]]:
    """Each story's search_text and its row version (a written row moves, so its ctid changes)."""
    rows = conn.execute("select id, search_text, ctid::text from app.news").fetchall()
    return {news_id: (text, version) for news_id, text, version in rows}


def found(conn: Conn, query: str) -> set[str]:
    """This module's stories whose search_text matches one plain query, by the condition /search uses (content.py)."""
    rows = conn.execute(
        "select id from app.public_news where search_text like any(%s) and paper_id = %s",
        (["%" + query.lower() + "%"], PAPER),
    ).fetchall()
    return {row[0] for row in rows}


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_the_function_matches_the_shared_cases(db: Conn, case: dict[str, Any]) -> None:
    apply(db)
    row = db.execute(
        "select app.news_search_text(%s, null, '[]'), lower(%s)", (Jsonb(case["segments"]), case["expected"])
    ).fetchone()
    assert row and row[0] == row[1]  # lower() is the database's: whether it folds "Ａ" depends on the locale


def test_dek_and_body_are_joined_as_before(db: Conn) -> None:
    args = (Jsonb(["ADAGE：", "毒性"]), "Dek", Jsonb([{"text": "One"}, {"heading": "無內文"}, {"text": "TWO"}]))
    before = db.execute("select app.news_search_text(%s, %s, %s)", args).fetchone()
    apply(db)
    assert db.execute("select app.news_search_text(%s, %s, %s)", args).fetchone() == before
    assert before == ("adage：毒性 dek one two",)


def test_the_backfill_rewrites_only_the_stories_whose_text_changes(db: Conn) -> None:
    add_story(db, f"{PAPER}-adage", ADAGE)
    add_story(db, f"{PAPER}-ec", EC)
    add_story(db, f"{PAPER}-zh", CHINESE)
    add_story(db, f"{PAPER}-spaced", SPACED)
    for story in STORIES:
        add_story(db, f"{PAPER}-data-{story['id']}", story["headline"], story["dek"], story["body"])
    # The function was replaced after other rows were stored; bring every row to the old text first.
    db.execute("update app.news set search_text = app.news_search_text(headline, dek, body)")
    before = stored(db)
    assert "oxaliplatingrade 3-5" in before[f"{PAPER}-adage"][0] and "ecmos 9.0" in before[f"{PAPER}-ec"][0]

    apply(db)
    after = stored(db)
    changed = {news_id for news_id in after if after[news_id] != before[news_id]}
    assert {news_id for news_id in changed if news_id.startswith(PAPER)} == {f"{PAPER}-adage", f"{PAPER}-ec"}
    assert all(after[news_id][0] != before[news_id][0] for news_id in changed)
    assert "oxaliplatin grade 3-5" in after[f"{PAPER}-adage"][0] and "ec mos 9.0" in after[f"{PAPER}-ec"][0]

    apply(db)
    assert stored(db) == after  # a second run writes nothing


def test_search_finds_the_title_as_shown_and_nothing_else_changes(db: Conn) -> None:
    """What the change does to matching. Only a query that crosses a Latin boundary gives another answer."""
    adage, ec = f"{PAPER}-adage", f"{PAPER}-ec"
    add_story(db, adage, ADAGE)
    add_story(db, ec, EC)
    add_story(db, f"{PAPER}-zh", CHINESE)
    shown = "ADAGE：年長者輔助化療加 oxaliplatin grade 3-5 毒性 58.4%"
    gained = {"oxaliplatin grade 3-5": {adage}, shown: {adage}, "EC mOS": {ec}}
    lost = {"oxaliplatingrade": {adage}, "ecmos": {ec}, "cmo": {ec}}
    same = {
        "oxaliplatin": {adage},
        "grade 3-5": {adage},
        "mOS 9.0": {ec},
        "後線 EC": {ec},
        "年長者：輔助化療": {f"{PAPER}-zh"},
    }

    assert {q: found(db, q) for q in gained} == {q: set() for q in gained}
    assert {q: found(db, q) for q in lost} == lost
    assert {q: found(db, q) for q in same} == same
    apply(db)
    assert {q: found(db, q) for q in gained} == gained
    assert {q: found(db, q) for q in lost} == {q: set() for q in lost}
    assert {q: found(db, q) for q in same} == same


def test_the_trigger_uses_the_new_rule_for_new_and_edited_stories(db: Conn) -> None:
    apply(db)
    add_story(db, f"{PAPER}-new", ADAGE)
    assert "oxaliplatin grade 3-5" in stored(db)[f"{PAPER}-new"][0]
    db.execute("update app.news set headline = %s where id = %s", (Jsonb(EC), f"{PAPER}-new"))
    assert stored(db)[f"{PAPER}-new"][0] == "歐洲真實世界彙整：後線 ec mos 9.0 個月 摘要"
