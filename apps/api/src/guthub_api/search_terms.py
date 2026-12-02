"""Synonyms and variant characters for search (H13 #364).

search_terms.json is a copy of contracts/search-terms.json, which the website's search box uses too. Variant
characters are folded to the form the site's text uses (廔 → 瘻); a query equal to a group member also matches the
rest of its group (肛門瘻管 → 肛瘻, 肛周瘻管, anal fistula).
"""

import json
from pathlib import Path

_TABLE = json.loads(Path(__file__).with_name("search_terms.json").read_text(encoding="utf-8"))
VARIANTS: dict[str, str] = _TABLE["variants"]
GROUPS: list[list[str]] = _TABLE["groups"]


def fold(text: str) -> str:
    out = text.lower()
    for variant, canonical in VARIANTS.items():
        out = out.replace(variant, canonical)
    return out


def alternatives(query: str) -> list[str]:
    """The folded query and, when it is a group member, the rest of its group (the query first)."""
    folded = " ".join(fold(query).split())
    group = next((g for g in GROUPS if folded in g), None)
    return [folded] + [t for t in group if t != folded] if group else [folded]


def semantic_query(query: str) -> str:
    """The text to embed: the folded query, with its synonyms in brackets so the model sees the common names."""
    first, *rest = alternatives(query)
    return f"{first}（{'、'.join(rest)}）" if rest else first
