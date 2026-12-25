"""A news headline's segments as plain text, for scripts/ and push/ (#550).

The same rule as guthub_api.headline.plain_headline (#547), kept as a copy because the worker image has scripts/ but not
apps/api. contracts/plain-headline-cases.json holds the cases every implementation must pass.
"""

from collections.abc import Iterable


def _ascii_alnum(char: str) -> bool:
    """One ASCII letter or digit, [A-Za-z0-9]; fullwidth, accented and CJK characters do not count."""
    return "0" <= char <= "9" or "A" <= char <= "Z" or "a" <= char <= "z"


def needs_space(before: str, after: str) -> bool:
    """Whether `before` ends with an ASCII letter or digit and `after` starts with one."""
    return bool(before and after) and _ascii_alnum(before[-1]) and _ascii_alnum(after[0])


def plain_headline(segments: Iterable[str | None]) -> str:
    """Joins the segments in order, skipping None and empty ones, with one space only where needs_space() says so.
    Nothing is trimmed or collapsed, so a Chinese headline reads exactly as a plain join."""
    text = ""
    for segment in segments:
        if segment:
            text += f" {segment}" if needs_space(text, segment) else segment
    return text
