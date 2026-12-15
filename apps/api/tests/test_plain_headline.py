"""A news headline's segments as plain text (#547), without a database.

The cases come from contracts/plain-headline-cases.json, which the web tests and the SQL test read too.
"""

import json
from datetime import date
from pathlib import Path
from typing import Any, cast

import pytest

from guthub_api import daily
from guthub_api.announce import payload
from guthub_api.headline import plain_headline
from guthub_api.line import _titles_for_paths  # pyright: ignore[reportPrivateUsage]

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
ADAGE = ["ADAGE：", "年長者輔助化療加 oxaliplatin", "grade 3-5 毒性 58.4%"]
ADAGE_TEXT = "ADAGE：年長者輔助化療加 oxaliplatin grade 3-5 毒性 58.4%"
CHINESE = ["年長者：", "輔助化療", "毒性較高"]


def test_the_shared_fixture_has_every_required_case() -> None:
    names = [case["name"] for case in CASES]
    assert set(names) >= REQUIRED, sorted(REQUIRED - set(names))
    assert len(names) == len(set(names))


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_plain_headline_matches_the_shared_cases(case: dict[str, Any]) -> None:
    assert plain_headline(case["segments"]) == case["expected"]


def test_plain_headline_accepts_a_generator() -> None:
    assert plain_headline(segment for segment in ["oxaliplatin", None, "grade 3-5"]) == "oxaliplatin grade 3-5"
    assert plain_headline(iter([])) == ""


class FakeCursor:
    """Answers each execute with the next prepared result, in order."""

    def __init__(self, results: list[list[dict[str, Any]]]) -> None:
        self.results = results
        self.queries: list[str] = []

    def execute(self, query: str, params: Any = None) -> "FakeCursor":
        self.queries.append(query)
        return self

    def fetchall(self) -> list[dict[str, Any]]:
        return self.results.pop(0)


class FakeConn:
    def __init__(self, *results: list[dict[str, Any]]) -> None:
        self.cur = FakeCursor(list(results))

    def cursor(self, row_factory: Any = None) -> FakeCursor:
        return self.cur


@pytest.mark.parametrize(("segments", "title"), [(ADAGE, ADAGE_TEXT), (CHINESE, "".join(CHINESE))])
def test_push_notification_title(segments: list[str], title: str) -> None:
    body = json.loads(payload("adage", segments, "摘要"))
    assert body["title"] == title


def test_push_notification_title_keeps_latin_segments_apart() -> None:
    assert "oxaliplatin grade 3-5" in json.loads(payload("adage", ADAGE, "摘要"))["title"]


def news_row(segments: list[str]) -> dict[str, Any]:
    return {
        "id": "adage",
        "headline": segments,
        "dek": "摘要",
        "body": [],
        "bottom_line": "結論",
        "display_title": None,
        "journal": "JCO",
        "day": date(2031, 3, 1),
    }


@pytest.mark.parametrize(("segments", "title"), [(ADAGE, ADAGE_TEXT), (CHINESE, "".join(CHINESE))])
def test_daily_news_candidate_title(segments: list[str], title: str) -> None:
    conn = FakeConn([], [news_row(segments)], [])  # events, news, papers
    [candidate] = daily.collect(cast("Any", conn), date(2031, 3, 1))
    assert candidate.kind == "news" and candidate.path == "/news/adage/"
    assert candidate.title == title


@pytest.mark.parametrize(("segments", "title"), [(ADAGE, ADAGE_TEXT), (CHINESE, "".join(CHINESE))])
def test_line_already_sent_news_title(segments: list[str], title: str) -> None:
    conn = FakeConn([{"headline": segments}])
    assert _titles_for_paths(conn, {"/news/adage/"}) == [title]
    assert "from app.public_news " in conn.cur.queries[0]


def test_line_already_sent_title_that_is_not_a_list_is_kept_as_text() -> None:
    conn = FakeConn([{"headline": "舊格式標題"}])
    assert _titles_for_paths(conn, {"/news/old/"}) == ["舊格式標題"]
