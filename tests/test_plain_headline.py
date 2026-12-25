"""A news headline's segments as plain text in scripts/ and push/ (#550).

Every place that joins the segments runs over contracts/plain-headline-cases.json, and is compared with the API's
plain_headline, which the web tests share the same cases with, so all of them show the title the page shows.
"""

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest
from push.send import payload

import display_title
import search_index
from paper_summary import numbers
from plain_headline import plain_headline

ROOT = Path(__file__).resolve().parents[1]
CASES: list[dict[str, Any]] = json.loads((ROOT / "contracts/plain-headline-cases.json").read_text(encoding="utf-8"))[
    "cases"
]
each_case = pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])


def _api_plain_headline() -> Any:
    """guthub_api.headline.plain_headline, loaded from its file: guthub_api is not installed here."""
    spec = importlib.util.spec_from_file_location("api_headline", ROOT / "apps/api/src/guthub_api/headline.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.plain_headline


api_plain_headline = _api_plain_headline()


def _story(segments: list[str | None]) -> dict[str, Any]:
    return {"id": "s1", "headline": segments, "dek": "摘要", "body": [{"text": "內文"}], "key": {}}


@each_case
def test_plain_headline_matches_the_shared_cases_and_the_api(case: dict[str, Any]) -> None:
    assert plain_headline(case["segments"]) == case["expected"] == api_plain_headline(case["segments"])


def test_plain_headline_accepts_a_generator() -> None:
    assert plain_headline(segment for segment in ["oxaliplatin", None, "grade 3-5"]) == "oxaliplatin grade 3-5"


@each_case
def test_the_push_title_is_the_page_title(case: dict[str, Any]) -> None:
    assert json.loads(payload(_story(case["segments"]))) == {
        "title": case["expected"],
        "body": "摘要",
        "url": "news/s1/",
        "tag": "s1",
    }


@each_case
def test_the_search_index_title_and_passage_use_the_page_title(case: dict[str, Any]) -> None:
    (item,) = search_index.items([], [_story(case["segments"])], [])
    assert item.title == case["expected"]
    assert item.text == f"{case['expected']}\n摘要\n內文"


def test_the_search_index_re_embeds_only_headlines_with_a_latin_boundary() -> None:
    """A passage is sent to Voyage again when its digest changes: a title that reads the same keeps its digest."""

    def digests(segments: list[str | None]) -> tuple[str, str]:
        joined = "".join(segment or "" for segment in segments)
        now, before = search_index.items([], [_story(segments), _story([joined])], [])
        return now.digest, before.digest

    for case in CASES:
        now, before = digests(case["segments"])
        assert (now == before) == (case["expected"] == "".join(s or "" for s in case["segments"])), case["name"]


@each_case
def test_the_display_title_input_and_fallback_use_the_page_title(case: dict[str, Any]) -> None:
    story = _story(case["segments"])
    assert display_title.original_title("news", story) == case["expected"]
    item, sources = display_title.news_text(story)
    assert item == f"headline: {case['expected']}\ndek: 摘要\n內文"
    assert sources.startswith(item)


def test_digits_on_either_side_of_a_boundary_are_two_numbers_in_the_display_title_source() -> None:
    """Run together they allowed a number the page never shows (1234) and refused the two it does."""
    _, sources = display_title.news_text(_story(["ORR 12", "34 例"]))
    assert numbers(sources) == {"12", "34"}
    assert display_title.problems("反應率 1234", sources) == ["numbers not in the source: 1234"]
    assert display_title.problems("反應率 12", sources) == []
