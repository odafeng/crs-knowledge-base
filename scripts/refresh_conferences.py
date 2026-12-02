"""Keep the 研討會 page's dates current (H16 #372).

Once a month, every meeting whose edition has ended, whose next dates are not announced, or whose entry was last
checked more than CHECK_AGAIN_DAYS ago is looked up again: Claude searches the web and reads the society's own pages,
then a second call turns its findings into one record. A record is accepted only when its source is a page the
search actually returned or read, both its links stay on the society's own site (the domains already in the entry),
its dates are well formed, and the meeting has not ended. Anything else leaves the entry as it was, except that an
ended edition becomes "not announced" rather than staying on the page. A page read during the search could carry
injected text, so a link to a new site is never published by itself: it is listed in NEW_SITES for the workflow to
raise as an issue, and a person adds the new domain.

The site reads apps/web/src/lib/conferences.json from GitHub, so the workflow's commit reaches it within the hour.

Usage:
  python scripts/refresh_conferences.py            # refresh what is due and write the file
  python scripts/refresh_conferences.py --dry-run  # print what would change
"""

import json
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

FILE = Path(__file__).resolve().parent.parent / "apps/web/src/lib/conferences.json"
MODEL = "claude-fable-5-2"  # config.CLASSIFY_MODEL; not imported so this runs with only the anthropic package
CHECK_AGAIN_DAYS = 90
MAX_SPAN_DAYS = 14  # a longer "meeting" is a misread calendar
MAX_CONTINUATIONS = 6
NEW_SITES = Path("new-conference-sites.md")
# Suffixes under which a society's domain takes three labels (www.acpgbi.org.uk -> acpgbi.org.uk).
TWO_LEVEL_SUFFIXES = {"org.uk", "co.uk", "ac.uk", "or.kr", "co.kr", "com.au", "org.au", "or.jp", "co.jp", "org.tw"}

RESEARCH = (
    "Today is {today}. Find the next edition of this medical meeting that has not ended yet:\n"
    "{name} ({society}). Its site: {url}\n\n"
    "Use only what the society's or congress's own website (or its official press release) states. Aggregator and "
    "travel sites do not count. If the dates of the next edition are not officially announced, say so. Never infer "
    "dates from earlier years. Finish with: the official start and end dates, the city and country, the page you "
    "read them on, and the official meeting page."
)

SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["announced", "start", "end", "place", "url", "source"],
    "properties": {
        "announced": {"type": "boolean"},
        "start": {"type": ["string", "null"], "description": "YYYY-MM-DD"},
        "end": {"type": ["string", "null"], "description": "YYYY-MM-DD"},
        "place": {
            "type": ["string", "null"],
            "description": "Country and city in Traditional Chinese as used in Taiwan, e.g. 美國・芝加哥",
        },
        "url": {"type": ["string", "null"], "description": "official meeting page"},
        "source": {"type": ["string", "null"], "description": "the exact page the dates were read on"},
    },
}


def due(entry: dict[str, Any], today: date) -> bool:
    if not entry["start"] or not entry["end"] or entry["end"] < today.isoformat():
        return True
    return date.fromisoformat(entry["checked"]) <= today - timedelta(days=CHECK_AGAIN_DAYS)


def _urls(value: Any) -> set[str]:
    """Every URL in the server tools' results: the pages the search returned or the fetch read."""
    found: set[str] = set()
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "url" and isinstance(item, str):
                found.add(item)
            else:
                found |= _urls(item)
    elif isinstance(value, list):
        for item in value:
            found |= _urls(item)
    return found


def _same_page(a: str, b: str) -> bool:
    def norm(u: str) -> str:
        return u.split("#")[0].rstrip("/").replace("://www.", "://").lower()

    return norm(a) == norm(b)


def site(url: str) -> str:
    """The registrable domain of a URL: sages2027.org, esmo.org, acpgbi.org.uk."""
    labels = (urlparse(url).hostname or "").lower().split(".")
    keep = 3 if ".".join(labels[-2:]) in TWO_LEVEL_SUFFIXES else 2
    return ".".join(labels[-keep:])


def accept(found: dict[str, Any], seen: set[str], today: date, sites: set[str]) -> str | None:
    """Why a found record cannot be used, or None when it can."""
    if not found["announced"]:
        return "not announced"
    try:
        start, end = date.fromisoformat(found["start"]), date.fromisoformat(found["end"])
    except (TypeError, ValueError):
        return "dates not in YYYY-MM-DD"
    if end < start or (end - start).days > MAX_SPAN_DAYS:
        return "dates out of order or too far apart"
    if end < today:
        return "already ended"
    for key in ("url", "source"):
        if not isinstance(found[key], str) or not found[key].startswith("https://"):
            return f"{key} is not an https URL"
    if not any(_same_page(found["source"], url) for url in seen):
        return "source is not a page the search returned or read"
    for key in ("url", "source"):
        if site(found[key]) not in sites:
            return f"new site: {found[key]}"
    if found["place"] is not None and not found["place"].strip():
        return "empty place"
    return None


def research(client: Any, entry: dict[str, Any], today: date) -> tuple[str, set[str]]:
    prompt = RESEARCH.format(today=today.isoformat(), **entry)
    messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
    tools = [
        {"type": "web_search_20260209", "name": "web_search", "max_uses": 8},
        {"type": "web_fetch_20260209", "name": "web_fetch", "max_uses": 8},
    ]
    seen: set[str] = set()
    for _ in range(MAX_CONTINUATIONS):
        response = client.messages.create(
            model=MODEL, max_tokens=16000, thinking={"type": "adaptive"}, tools=tools, messages=messages
        )
        seen |= _urls([block.model_dump() for block in response.content if block.type.endswith("_tool_result")])
        if response.stop_reason != "pause_turn":
            break
        messages.append({"role": "assistant", "content": response.content})
    else:
        raise RuntimeError("research did not finish")
    if response.stop_reason != "end_turn":
        raise RuntimeError(f"research stopped: {response.stop_reason}")
    return "\n".join(b.text for b in response.content if b.type == "text"), seen


def extract(client: Any, entry: dict[str, Any], findings: str) -> dict[str, Any]:
    response = client.messages.create(
        model=MODEL,
        max_tokens=2000,
        output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[
            {
                "role": "user",
                "content": f"Findings about the next {entry['name']}:\n<findings>\n{findings}\n</findings>\n\n"
                "Turn them into the record. Use only what the findings state; announced is false unless they give "
                "officially announced start and end dates.",
            }
        ],
    )
    if response.stop_reason != "end_turn":
        raise RuntimeError(f"extract stopped: {response.stop_reason}")
    return json.loads(next(b.text for b in response.content if b.type == "text"))


def refresh(entry: dict[str, Any], client: Any, today: date) -> dict[str, Any]:
    ended = not entry["start"] or entry["end"] < today.isoformat()
    try:
        findings, seen = research(client, entry, today)
        found = extract(client, entry, findings)
    except Exception as error:  # one meeting's failure must not stop the others
        print(f"  {entry['key']}: lookup failed ({error}); left as it was")
        return entry
    problem = accept(found, seen, today, {site(entry["url"]), site(entry["source"])})
    if problem is None:
        return entry | {
            "start": found["start"],
            "end": found["end"],
            "place": found["place"],
            "url": found["url"],
            "source": found["source"],
            "checked": today.isoformat(),
        }
    print(f"  {entry['key']}: {problem}")
    if problem.startswith("new site:"):
        with NEW_SITES.open("a") as out:
            out.write(
                f"- {entry['name']}: {problem.removeprefix('new site: ')}"
                f" ({found['start']} – {found['end']}, {found['place']}；來源 {found['source']})\n"
            )
    if ended:  # an edition that is over must not stay listed with its old dates
        return entry | {"start": None, "end": None, "place": None, "checked": today.isoformat()}
    return entry


def main() -> None:
    from anthropic import Anthropic

    dry_run = "--dry-run" in sys.argv
    today = date.today()
    data = json.loads(FILE.read_text())
    client = Anthropic()
    updated = []
    for entry in data["conferences"]:
        if due(entry, today):
            print(f"Checking {entry['name']}")
            new = refresh(entry, client, today)
            if new != entry:
                print(f"  {entry['start']}..{entry['end']} -> {new['start']}..{new['end']} {new['place']}")
            updated.append(new)
        else:
            updated.append(entry)
    if dry_run:
        return
    FILE.write_text(json.dumps(data | {"conferences": updated}, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
