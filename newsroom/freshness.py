"""How old, or how far ahead, a candidate's date may be: one rule for the direct sources and the inbox.

ADR-0052 (#460, #475) set it for collect_direct; #462 applies the same rule to the inbox's ingest_batch and adds the
future-date limit to both. It lives here, not in pipeline.py, because intake.py cannot import pipeline.py (pipeline
imports intake).
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from newsroom.sources import CandidateEvent

# An item published more than this many days before the run's UTC date never becomes a candidate (#460, ADR-0052):
# a feed or a radar batch that brings a weeks-old item must not put it on the home page as news.
CANDIDATE_MAX_AGE_DAYS = 14
# An item dated more than this many days after the run's UTC date is a bad date, not news from the future (#462).
# Two days covers a source a day ahead of UTC and an item stamped for the next morning.
CANDIDATE_MAX_FUTURE_DAYS = 2
# HTML list pages that never carry a date; they rely on their baseline instead. Only a missing date is excused:
# a dated item from these sources older than CANDIDATE_MAX_AGE_DAYS is still skipped (ADR-0052). The match is
# exact: no case folding or trimming, and the inbox's empty source id is never on it (#462).
UNDATED_ALLOWED_SOURCES = frozenset({"ascrs-escp", "eras-esge"})
# The reasons an item is skipped, in the order they are counted in a run summary.
SKIP_REASONS = ("stale", "undated", "future")

_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")

logger = logging.getLogger("newsroom.pipeline")


def require_aware(now: datetime) -> datetime:
    """A run time without a zone could be read as UTC or as Taipei and move every age by a day, so refuse it."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    return now


def read_date(value: str | None) -> date | None:
    """The date in a value that is exactly YYYY-MM-DD and a real day; None for anything else.

    "2026-12-09abc" or "2026-12-09T10:00" is unreadable, not 2026-12-09."""
    if not isinstance(value, str) or not _ISO_DATE_RE.fullmatch(value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def candidate_age_days(ev: CandidateEvent, now: datetime) -> int | None:
    """Whole days from the event's published_at to now's UTC date; None when it has no readable date. Negative when
    the date is ahead.

    published_at is the calendar day in the source's own offset (#455), so it is read as a date and never shifted."""
    published = read_date(ev.published_at)
    if published is None:
        return None
    return (require_aware(now).astimezone(UTC).date() - published).days


def takes_effect_soon(ev: CandidateEvent, now: datetime) -> bool:
    """Its effective date is no more than CANDIDATE_MAX_AGE_DAYS past, or still ahead (#475): a regulatory change
    is news on the day it takes effect, however long ago it was announced."""
    effective = read_date(ev.effective_date)
    if effective is None:
        return False
    return (require_aware(now).astimezone(UTC).date() - effective).days <= CANDIDATE_MAX_AGE_DAYS


def skip_reason(ev: CandidateEvent, now: datetime) -> str | None:
    """Why the event may not become a candidate ("future", "undated" or "stale"), or None to keep it.

    A published_at more than CANDIDATE_MAX_FUTURE_DAYS ahead is skipped even when the effective date is near: the
    date is wrong, so nothing else about the item's timing can be trusted."""
    age = candidate_age_days(ev, now)
    if age is not None and -age > CANDIDATE_MAX_FUTURE_DAYS:
        return "future"
    if takes_effect_soon(ev, now):
        return None
    if age is None:
        return None if ev.source_id in UNDATED_ALLOWED_SOURCES else "undated"
    if age > CANDIDATE_MAX_AGE_DAYS:
        return "stale"
    return None


def log_skip(source_id: str, reason: str, ev: CandidateEvent, now: datetime) -> None:
    """One info line per skipped item: the source id and the reason, with the age (or the days ahead) when it has a
    date. Never the title, URL or description. The inbox's source id is empty and logs as "inbox"."""
    label = source_id or "inbox"
    age = candidate_age_days(ev, now)
    if age is None:
        logger.info("newsroom candidate skipped: source=%s %s", label, reason)
    elif reason == "future":
        logger.info("newsroom candidate skipped: source=%s future days_ahead=%d", label, -age)
    else:
        logger.info("newsroom candidate skipped: source=%s %s age_days=%d", label, reason, age)
