"""The #630 data migration (drop 首次 from the cmda paper's takeaway) against the real database.

Each test opens one transaction on the test database as its owner, seeds what it needs, runs the migration file exactly
as it is on disk and rolls everything back at the end. Needs GUTHUB_TEST_DATABASE_URL; skips without it unless
GUTHUB_REQUIRE_DB=1.
"""

import json
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)

MIGRATION = Path(__file__).resolve().parents[3] / "supabase/migrations/20261230020000_paper_cmda_takeaway_no_first.sql"
SLUG = "cmda-2026-mixed-constipation-consensus"
OLD = "中國首次針對混合型便秘，以 GRADE 訂出診斷與手術治療共識（2026 年版）"
NEW = "中國以 GRADE 訂出混合型便秘的診斷與手術治療共識（2026 年版）"
OTHER_KEYS = {"title": "混合型便秘共識", "meaning": "細節須讀全文"}

type Conn = psycopg.Connection[Any]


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


def seed(conn: Conn, slug: str, takeaway: str) -> None:
    conn.execute(
        "insert into app.topics (key, slug, label, title) values ('pelvic-floor-630', 'pelvic-floor-630', 'x', 'x')"
        " on conflict do nothing"
    )
    conn.execute(
        "insert into app.papers (id, slug, topic_key, year, journal, study_type, regimen, endpoint, result, bottom_line,"
        " source, reviewed_at, detail_html, summary) values (%s, %s, 'pelvic-floor-630', 2026, 'J', 'Consensus', 'x',"
        " 'x', 'x', 'x', 'abstract', '2026-12-20', '<p>x</p>', %s)",
        (f"test630-{slug}", slug, json.dumps({**OTHER_KEYS, "takeaway": takeaway})),
    )


def summary(conn: Conn, slug: str) -> dict[str, Any]:
    row = conn.execute("select summary from app.papers where slug = %s", (slug,)).fetchone()
    assert row is not None
    return row[0]


def test_old_takeaway_loses_first_and_other_keys_stay(db: Conn) -> None:
    if db.execute("select 1 from app.papers where slug = %s", (SLUG,)).fetchone():
        pytest.skip("the database already has the real cmda paper")
    seed(db, SLUG, OLD)
    apply(db)
    assert summary(db, SLUG) == {**OTHER_KEYS, "takeaway": NEW}
    assert "首次" not in summary(db, SLUG)["takeaway"]
    apply(db)  # a second run changes nothing
    assert summary(db, SLUG) == {**OTHER_KEYS, "takeaway": NEW}


def test_only_the_exact_old_text_on_that_slug_changes(db: Conn) -> None:
    if db.execute("select 1 from app.papers where slug = %s", (SLUG,)).fetchone():
        pytest.skip("the database already has the real cmda paper")
    seed(db, SLUG, OLD + "。")  # already edited by hand: left alone
    seed(db, "other-paper-630", OLD)  # same text on another paper: left alone
    apply(db)
    assert summary(db, SLUG)["takeaway"] == OLD + "。"
    assert summary(db, "other-paper-630")["takeaway"] == OLD


def test_no_cmda_paper_is_a_no_op(db: Conn) -> None:
    if db.execute("select 1 from app.papers where slug = %s", (SLUG,)).fetchone():
        pytest.skip("the database already has the real cmda paper")
    before = db.execute("select count(*), md5(string_agg(id || coalesce(summary::text, ''), ',' order by id))"
                        " from app.papers").fetchone()  # fmt: skip
    apply(db)
    after = db.execute("select count(*), md5(string_agg(id || coalesce(summary::text, ''), ',' order by id))"
                       " from app.papers").fetchone()  # fmt: skip
    assert before == after
