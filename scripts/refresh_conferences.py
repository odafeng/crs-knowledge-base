"""Keep the 研討會 page's dates current (H16 #372).

Once a month, every meeting whose edition has ended, whose next dates are not announced, or whose entry was last
checked more than CHECK_AGAIN_DAYS ago is looked up again: Claude searches the web and reads the society's own pages,
then a second call turns its findings into one record. A record is accepted only when its source is a page the
search actually returned or read, both its links are plain https URLs on a host the entry already uses (or a subdomain
of one),
its dates are well formed, and the meeting has not ended. Anything else leaves the entry as it was, except that an
ended edition becomes "not announced" rather than staying on the page. A page read during the search could carry
injected text, so a link to a new site is never published by itself: it is listed in NEW_SITES for the workflow to
raise as an issue, and a person adds the new host.

The site reads apps/web/src/lib/conferences.json from GitHub, so the workflow's commit reaches it within the hour.

Usage:
  python scripts/refresh_conferences.py            # refresh what is due and write the file
  python scripts/refresh_conferences.py --dry-run  # print what would change
"""

import json
import re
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
_HOST = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_UNSAFE = re.compile(r"[\s\x00-\x1f\x7f\\@]")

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


def clean(url: Any) -> str | None:
    """A plain https URL rebuilt from its parts, or None. No credentials, port, backslash, @, space or control
    character, so the host compared below is the host a browser would open."""
    if not isinstance(url, str) or _UNSAFE.search(url):
        return None
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or port is not None or parsed.username or parsed.password:
        return None
    if not _HOST.match(host) or parsed.netloc.lower() != host:
        return None
    return f"https://{host}{parsed.path or '/'}" + (f"?{parsed.query}" if parsed.query else "")


def host(url: str) -> str:
    """The host of a URL already in the file, without a leading www."""
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def on_known_host(url: str, hosts: set[str]) -> bool:
    """The URL's host is one the entry already uses, or a subdomain of one. Fails closed on anything else."""
    candidate = host(url)
    return any(candidate == known or candidate.endswith("." + known) for known in hosts)


def accept(found: dict[str, Any], seen: set[str], today: date, hosts: set[str]) -> str | None:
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
        if clean(found[key]) is None:
            return f"{key} is not a plain https URL"
    if not any(_same_page(found["source"], url) for url in seen):
        return "source is not a page the search returned or read"
    for key in ("url", "source"):
        if not on_known_host(found[key], hosts):
            return f"new site: {clean(found[key])}"
    if found["place"] is not None and (not found["place"].strip() or _CONTROL.search(found["place"])):
        return "empty place or control characters in it"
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
    problem = accept(found, seen, today, {host(entry["url"]), host(entry["source"])})
    if problem is None:
        return entry | {
            "start": found["start"],
            "end": found["end"],
            "place": found["place"],
            "url": clean(found["url"]),
            "source": clean(found["source"]),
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
