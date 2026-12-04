"""Story identity for the LINE digest, kept aligned with newsroom.story.

The API image does not ship the Newsroom package, so the same rules live here: two published
events about one happening (ARR-217 Fast Track on two outlets, for example) are one pick.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from guthub_api.daily import Candidate

_DRUG_CODE_RE = re.compile(r"\b([A-Z]{2,6}-[A-Z]?\d{3,5}[A-Z]?)\b", re.IGNORECASE)
_DRUG_CODE_BLOCKLIST = frozenset(
    {
        "COVID",
        "HLA",
        "IL",
        "TNF",
        "CD",
        "PD",
        "CTLA",
        "HER",
        "KRAS",
        "NRAS",
        "BRAF",
        "EGFR",
        "VEGF",
        "MSI",
        "TNM",
        "ECOG",
        "WHO",
        "ICD",
        "UICC",
        "AJCC",
        "GRADE",
        "PHASE",
        "COVID19",
    }
)
_NCT_RE = re.compile(r"\b(NCT\d{8})\b", re.IGNORECASE)
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s<>\"']+)", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)?", re.IGNORECASE)
_TITLE_STOP = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "of",
        "for",
        "to",
        "in",
        "on",
        "at",
        "by",
        "with",
        "from",
        "fda",
        "ema",
        "tfda",
        "us",
        "grants",
        "granted",
        "receives",
        "received",
        "announces",
        "announced",
        "designation",
        "designated",
        "update",
        "new",
        "press",
        "release",
        "phase",
        "study",
        "trial",
    }
)
_ACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"快速審查|加速審查"), "fast-track"),
    (re.compile(r"突破性治療"), "breakthrough"),
    (re.compile(r"孤兒藥"), "orphan"),
    (re.compile(r"優先審查"), "priority-review"),
    (re.compile(r"\bfast\s*track\b", re.IGNORECASE), "fast-track"),
    (re.compile(r"\bbreakthrough(?:\s+therapy)?\b", re.IGNORECASE), "breakthrough"),
    (re.compile(r"\borphan(?:\s+drug)?\b", re.IGNORECASE), "orphan"),
    (re.compile(r"\bpriority review\b", re.IGNORECASE), "priority-review"),
    (re.compile(r"\baccelerated approval\b", re.IGNORECASE), "accelerated-approval"),
    (re.compile(r"\bboxed warning|safety communication|\brecall\b", re.IGNORECASE), "safety"),
    (re.compile(r"\bcorrecti|\berrat|\bretract", re.IGNORECASE), "correction"),
    (re.compile(r"\bfirst patient|enrol+ed|\brecruit", re.IGNORECASE), "recruitment"),
    (re.compile(r"\bapprov", re.IGNORECASE), "approval"),
    (re.compile(r"\bresults?\b|overall survival", re.IGNORECASE), "results"),
)
TITLE_JACCARD = 0.62


def _codes(text: str) -> set[str]:
    out: set[str] = set()
    for match in _DRUG_CODE_RE.finditer(text or ""):
        code = match.group(1).upper()
        if code.split("-", 1)[0] not in _DRUG_CODE_BLOCKLIST:
            out.add(code)
    return out


def _story_class(title: str) -> str:
    for pattern, name in _ACTIONS:
        if pattern.search(title or ""):
            return name
    return "announcement"


def story_key(title: str) -> str | None:
    blob = title or ""
    doi = _DOI_RE.search(blob)
    if doi:
        cls = "correction" if _story_class(blob) == "correction" else "publication"
        return f"doi:{doi.group(1).rstrip('.,;)').lower()}|{cls}"
    nct = _NCT_RE.search(blob)
    if nct:
        return f"nct:{nct.group(1).upper()}|{_story_class(blob)}"
    codes = sorted(_codes(blob))
    if codes:
        return f"drug:{'+'.join(c.lower() for c in codes)}|{_story_class(blob)}"
    return None


def _tokens(title: str) -> set[str]:
    return {t.lower() for t in _TOKEN_RE.findall(title or "") if t.lower() not in _TITLE_STOP and len(t) > 1}


def titles_similar(a: str, b: str) -> bool:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False
    ca, cb = _codes(a), _codes(b)
    if ca and cb and ca.isdisjoint(cb):
        return False
    return (len(ta & tb) / len(ta | tb)) >= TITLE_JACCARD


def same_story(title_a: str, title_b: str) -> bool:
    """True only when both headlines share a strong identifier (drug code, DOI, or NCT).

    Weak title similarity is too loose for the digest: conference-season papers with short
    titles like "Drug 0" and "Drug 1" would otherwise collapse into one item."""
    ka, kb = story_key(title_a), story_key(title_b)
    return bool(ka and kb and ka == kb)


def collapse_same_story(picks: list[Candidate], already_titles: list[str] | None = None) -> list[Candidate]:
    """Keep the first (already ranked) item for each story; drop later outlets and already-pushed stories."""
    kept: list[Candidate] = []
    seen_titles = list(already_titles or [])
    for pick in picks:
        if any(same_story(pick.title, title) for title in seen_titles):
            continue
        kept.append(pick)
        seen_titles.append(pick.title)
    return kept
