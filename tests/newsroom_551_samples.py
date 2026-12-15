"""The #551 samples: shortened copies of real general-oncology feeds and a Crossref listing, none of whose items is about
colorectal cancer, and the one colorectal item the tests inject into each.

The fixtures under fixtures/newsroom-551/ keep every item of the real responses with its title, link and category; only
long descriptions and abstracts were cut. golden-parsed.json holds what main's parsers returned for each fixture and
for each fixture with the injected item, before #551 touched them, field by field.
"""

import json
from dataclasses import fields
from pathlib import Path
from typing import Any

from newsroom.sources import CandidateEvent, Tally, parse_crossref_works, parse_oncology_news_feed

SAMPLES = Path(__file__).resolve().parent / "fixtures/newsroom-551"
GOLDEN = SAMPLES / "golden-parsed.json"
RSS_HOSTS = {
    "onclive": "www.onclive.com",
    "targetedonc": "www.targetedonc.com",
    "prnewswire-health": "www.prnewswire.com",
}
CROSSREF = "journals-online-first"
FEEDS = (*RSS_HOSTS, CROSSREF)

INJECTED_TITLE = "FDA Grants Fast Track Designation to ARR-551 in Metastatic Colorectal Cancer"
INJECTED_WORK: dict[str, Any] = {
    "DOI": "10.1000/injected-colorectal-551",
    "title": ["Randomized phase 3 trial of adjuvant chemotherapy duration in stage III colon cancer"],
    "abstract": "<jats:p>An item the #551 tests add to a real listing.</jats:p>",
    "container-title": ["Journal of Clinical Oncology"],
    "created": {"date-time": "2026-12-15T00:00:00Z"},
    "URL": "https://doi.org/10.1000/injected-colorectal-551",
}


def sample(feed: str) -> bytes:
    return (SAMPLES / f"{feed}.{'json' if feed == CROSSREF else 'xml'}").read_bytes()


def inject_crc(feed: str, body: bytes) -> bytes:
    """The feed with one colorectal item added after its last one; the same bytes every time."""
    if feed == CROSSREF:
        data = json.loads(body)
        data["message"]["items"].append(INJECTED_WORK)
        return json.dumps(data, ensure_ascii=False).encode()
    item = (
        f"<item><title>{INJECTED_TITLE}</title><link>https://{RSS_HOSTS[feed]}/view/injected-colorectal-551</link>"
        "<description>An item the #551 tests add to a real feed.</description>"
        "<pubDate>Tue, 15 Dec 2026 08:00:00 GMT</pubDate></item>"
    ).encode()
    end = body.rindex(b"</channel>")
    return body[:end] + item + body[end:]


def parse(feed: str, body: bytes, tally: Tally | None = None) -> list[CandidateEvent]:
    """The parser collect_sources uses for the feed."""
    if feed == CROSSREF:
        return parse_crossref_works(body, source_id=feed, tally=tally)
    return parse_oncology_news_feed(body, source_id=feed, evidence_status="press_release", tally=tally)


def as_fields(events: list[CandidateEvent]) -> list[list[list[Any]]]:
    """Every field of every event, in order, as JSON reads it back (a tuple becomes a list)."""
    return json.loads(json.dumps([[[f.name, getattr(ev, f.name)] for f in fields(ev)] for ev in events]))
