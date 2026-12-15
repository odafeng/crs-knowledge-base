"""The search query's news title SQL (content.plain_headline_sql, #547) against the real database.

Runs the exact fragment the search query uses over every case in contracts/plain-headline-cases.json, and checks it
gives what guthub_api.headline.plain_headline gives. Needs GUTHUB_TEST_DATABASE_URL; skips without it unless
GUTHUB_REQUIRE_DB=1.
"""

import json
import os
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from guthub_api.content import SEARCH_QUERY, plain_headline_sql
from guthub_api.headline import plain_headline

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)

ROOT = Path(__file__).resolve().parents[3]
CASES: list[dict[str, Any]] = json.loads((ROOT / "contracts/plain-headline-cases.json").read_text(encoding="utf-8"))[
    "cases"
]
REQUIRED = {
    "adage", "latin-latin", "cjk-cjk", "cjk-latin", "latin-cjk", "digit-letter", "digit-digit", "letter-digit",
    "trailing-space", "leading-space", "trailing-newline", "paren-no-space", "percent-no-space",
    "punctuation-no-space", "hyphen-end-no-space", "fullwidth-digit", "accented", "empty-segment-skipped",
    "null-segment-skipped", "all-empty", "all-null-or-empty", "single", "three-latin", "empty-between-cjk",
    "inner-space-segment",
}  # fmt: skip
FRAGMENT = plain_headline_sql("%(headline)s::jsonb")


@pytest.fixture(scope="module")
def conn() -> Any:
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as connection:
        yield connection


def test_the_shared_fixture_has_every_required_case() -> None:
    names = [case["name"] for case in CASES]
    assert set(names) >= REQUIRED, sorted(REQUIRED - set(names))
    assert len(names) == len(set(names))


def test_the_search_query_uses_this_fragment_for_the_news_title() -> None:
    assert plain_headline_sql("n.headline") + " as title" in SEARCH_QUERY


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_sql_matches_the_shared_cases_and_python(conn: Any, case: dict[str, Any]) -> None:
    row = conn.execute("select " + FRAGMENT, {"headline": Jsonb(case["segments"])}).fetchone()
    assert row is not None
    assert row[0] == case["expected"]
    assert row[0] == plain_headline(case["segments"])
