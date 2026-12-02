"""The synonym table has one canonical copy; the API and the website read copies of it (H13 #364)."""

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CANONICAL = ROOT / "contracts/search-terms.json"


def test_api_and_web_copies_match_the_canonical_table() -> None:
    canonical = json.loads(CANONICAL.read_text(encoding="utf-8"))
    for copy in ("apps/api/src/guthub_api/search_terms.json", "apps/web/src/lib/search-terms.json"):
        assert json.loads((ROOT / copy).read_text(encoding="utf-8")) == canonical, f"copy {CANONICAL.name} to {copy}"


def test_group_members_are_written_folded_and_lowercase() -> None:
    table = json.loads(CANONICAL.read_text(encoding="utf-8"))
    for group in table["groups"]:
        for term in group:
            assert term == term.lower().strip(), term
            assert not any(variant in term for variant in table["variants"]), term
