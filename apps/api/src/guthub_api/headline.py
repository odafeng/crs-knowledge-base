"""A news headline's segments as plain text (#547).

The site's h1 breaks between segments with <wbr/>; plain text (push titles, the LINE digest, search hits) instead gets
one space where two Latin words or numbers would otherwise run together ("oxaliplatin" + "grade 3-5"). The same rule
runs on the web (apps/web/src/lib/plain-headline.ts) and in the search SQL (content.py PLAIN_HEADLINE_SQL);
contracts/plain-headline-cases.json holds the cases all three must pass.
"""

from collections.abc import Iterable


def _ascii_alnum(char: str) -> bool:
    """One ASCII letter or digit, [A-Za-z0-9]. Not str.isalnum: fullwidth, accented and CJK characters do not count."""
    return "0" <= char <= "9" or "A" <= char <= "Z" or "a" <= char <= "z"


def plain_headline(segments: Iterable[str | None]) -> str:
    """Joins the segments in order, skipping None and empty ones, with one space only between an ASCII letter or digit
    and another. Nothing is trimmed or collapsed, so a Chinese headline reads exactly as a plain join."""
    text = ""
    for segment in segments:
        if not segment:
            continue
        if text and _ascii_alnum(text[-1]) and _ascii_alnum(segment[0]):
            text += " "
        text += segment
    return text
