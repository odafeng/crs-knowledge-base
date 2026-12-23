"""Pre-publish duplicate check for Newsroom events (ADR-0049).

Collection already folds the same story from two outlets into one candidate (newsroom.story), but only when the two
arrive close enough to be compared, and only when a story key or a near-identical title ties them. Two events about
one drug were still published on the same day. This is the last check before an event row is written: a candidate
whose story already has an event in the last STORY_GUARD_DAYS is held instead of drafted into a second event.

- Same story_key on both sides: a duplicate.
- A story_key missing on either side: the same drug and the same category is a duplicate; a partial drug overlap,
  several matching events, or a near-identical title is ambiguous. Every match is held, never published.
- Two trials with different NCT numbers are two stories (ADR-0061). A drug shared by two trial stories does not count
  when each names a drug the other does not and all they share is a common partner drug such as pembrolizumab.
- Hidden events (hidden_at set) still count, so a duplicate that was hidden is not published again.

Reasons name event ids only, never titles or URLs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from newsroom.sources import CandidateEvent
from newsroom.story import event_story_key, extract_drug_codes, titles_similar

STORY_GUARD_DAYS = 14

DUPLICATE_STORY_KEY = "duplicate_story_key"
DUPLICATE_DRUG_EVENT_TYPE = "duplicate_drug_event_type"
AMBIGUOUS_DUPLICATE = "ambiguous_duplicate"

# International nonproprietary name stems common in colorectal oncology and GI: fruquintinib, cetuximab,
# oxaliplatin, irinotecan, fluorouracil. -tug, -bart and -mig are the antibody stems WHO uses since 2021 (porustobart).
# Brand names are not recognised.
_INN_RE = re.compile(
    r"\b([a-z]{3,}(?:mab|tug|bart|mig|nib|ciclib|parib|lisib|degib|zomib|platin|taxel|tecan|rubicin|citabine|uracil|vedotin))\b",
    re.IGNORECASE,
)

# Drugs that many unrelated trials are built on: sharing one of these says nothing about which trial it is.
PARTNER_DRUGS = frozenset(
    {
        "pembrolizumab",
        "nivolumab",
        "ipilimumab",
        "atezolizumab",
        "durvalumab",
        "bevacizumab",
        "cetuximab",
        "panitumumab",
        "oxaliplatin",
        "irinotecan",
        "fluorouracil",
        "capecitabine",
    }
)
_NCT_RE = re.compile(r"NCT\d{8}", re.IGNORECASE)


def nct_ids(*texts: str | None) -> frozenset[str]:
    return frozenset(m.group(0).upper() for text in texts for m in _NCT_RE.finditer(text or ""))


def drug_names(*texts: str) -> frozenset[str]:
    """Drug codes (ARR-217) and INN-stem generic names in the texts, lower-cased."""
    blob = " ".join(t for t in texts if t)
    codes = {code.lower() for code in extract_drug_codes(blob)}
    return frozenset(codes | {m.group(1).lower() for m in _INN_RE.finditer(blob)})


@dataclass(frozen=True)
class RecentEvent:
    """An event row from the guard window, hidden or not."""

    id: str
    story_key: str | None
    category: str
    texts: tuple[str, ...]  # headline and every source title
    ncts: frozenset[str] = frozenset()  # of its key, headline, text and source URLs


@dataclass(frozen=True)
class DuplicateHit:
    reason: str
    event_ids: tuple[str, ...]

    def reason_text(self) -> str:
        return f"{self.reason}: event {', '.join(self.event_ids)}"


def _share_only_partner_drugs(drugs: frozenset[str], theirs: frozenset[str]) -> bool:
    return bool(drugs - theirs and theirs - drugs) and (drugs & theirs) <= PARTNER_DRUGS


def find_duplicate(
    story_key: str | None,
    category: str,
    texts: tuple[str, ...],
    recent: list[RecentEvent],
    ncts: frozenset[str] = frozenset(),
) -> DuplicateHit | None:
    """The recent event(s) this candidate repeats, or None when it is a new story."""
    keyed = [e.id for e in recent if story_key and e.story_key == story_key]
    if keyed:
        return DuplicateHit(DUPLICATE_STORY_KEY, tuple(keyed))

    drugs = drug_names(*texts)
    exact: list[str] = []
    loose: list[str] = []
    for e in recent:
        if story_key and e.story_key:
            continue  # two different keys are two different stories
        theirs = drug_names(*e.texts)
        both_trials = category == e.category == "trial"
        if both_trials and ncts and e.ncts and ncts.isdisjoint(e.ncts):
            continue  # two registered trials are two different stories
        if drugs and theirs and e.category == category:
            if drugs == theirs:
                exact.append(e.id)
                continue
            by_chance = both_trials and not ncts & e.ncts and _share_only_partner_drugs(drugs, theirs)
            if drugs & theirs and not by_chance:
                loose.append(e.id)
                continue
        if any(titles_similar(mine, other) for mine in texts for other in e.texts):
            loose.append(e.id)
    if len(exact) == 1 and not loose:
        return DuplicateHit(DUPLICATE_DRUG_EVENT_TYPE, tuple(exact))
    if exact or loose:
        return DuplicateHit(AMBIGUOUS_DUPLICATE, tuple(sorted({*exact, *loose})))
    return None


def candidate_story_key(candidate: dict[str, Any]) -> str | None:
    """The key the candidate was collected under, or the one its title and metadata give now."""
    meta = candidate.get("raw_metadata") or {}
    if meta.get("story_key"):
        return str(meta["story_key"])
    if not candidate.get("canonical_url"):
        return None
    return event_story_key(
        CandidateEvent(
            source_id=str(meta.get("source_id") or ""),
            title=str(candidate.get("title") or ""),
            canonical_url=str(candidate.get("canonical_url") or ""),
            event_type=str(candidate.get("event_type") or "clinical"),
            milestone_stage=str(meta.get("milestone_stage") or "announcement"),
            dedup_key=str(candidate.get("dedup_key") or ""),
            published_at=_iso(candidate.get("published_at")),
            raw_metadata=dict(meta),
        )
    )


def _iso(value: Any) -> str | None:
    return value.isoformat() if isinstance(value, date) else (str(value) if value else None)


def load_recent_events(conn: Any, today: date) -> list[RecentEvent]:
    """Events drafted, queued or published in the window, including hidden ones; withdrawn ones are not."""
    since = today - timedelta(days=STORY_GUARD_DAYS)
    rows = conn.execute(
        "select e.id, e.story_key, e.category, r.headline,"
        " array_agg(s.title) filter (where s.title is not null) as titles, r.what_happened,"
        " array_agg(s.url) filter (where s.url is not null) as urls"
        " from app.news_events e"
        " left join app.news_revisions r on r.id = e.current_revision_id"
        " left join app.news_event_sources s on s.event_id = e.id"
        " where e.status in ('draft', 'pending_review', 'published') and e.withdrawn_at is null"
        " and greatest(e.published_at, (e.first_published_at at time zone 'Asia/Taipei')::date,"
        " (e.created_at at time zone 'Asia/Taipei')::date) >= %s"
        " group by e.id, r.headline, r.what_happened order by e.id",
        (since,),
    ).fetchall()
    return [
        RecentEvent(
            id=row[0],
            story_key=row[1],
            category=row[2],
            texts=tuple(t for t in (row[3], *(row[4] or ())) if t),
            ncts=nct_ids(row[1], row[3], row[5], *(row[4] or ()), *(row[6] or ())),
        )
        for row in rows
    ]


def check_before_publish(
    conn: Any, candidate: dict[str, Any], category: str, today: date, draft: dict[str, Any]
) -> DuplicateHit | None:
    """The draft is asked for its NCT number only: a press release often gives it in the text and not in the title."""
    meta = candidate.get("raw_metadata") or {}
    texts = tuple(str(t) for t in (candidate.get("title"), meta.get("summary")) if t)
    key = candidate_story_key(candidate)
    ncts = nct_ids(
        key, str(candidate.get("canonical_url") or ""), *texts, draft.get("headline"), draft.get("what_happened")
    )
    return find_duplicate(key, category, texts, load_recent_events(conn, today), ncts)
