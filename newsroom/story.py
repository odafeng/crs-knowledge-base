"""Story-level identity for Newsroom candidates: the same event from two outlets is one story.

A Fast Track reported by OncLive and Targeted Oncology, or a company press release and the trade write-up,
must become one candidate. Identifiers (DOI, NCT number, FDA application, drug/program code) are preferred;
similar titles in a short window are the fallback. The most authoritative source stays canonical; the others
are kept as related URLs and recorded on the published event.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date
from typing import Any
from urllib.parse import urlparse

from newsroom.sources import EVIDENCE_BY_TYPE, CandidateEvent, canonicalize_url

STORY_WINDOW_DAYS = 7
TITLE_JACCARD = 0.62

# ARR-217, STC-1010, GRT-C901, IM-1340. Not COVID-19, IL-6, HLA-A, HER2-low.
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
_FDA_APP_RE = re.compile(r"\b((?:s?BLA|NDA|IND|PMA)[- ]?[A-Z]?\d{4,8})\b", re.IGNORECASE)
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
        "into",
        "after",
        "plus",
        "vs",
        "versus",
        "fda",
        "ema",
        "tfda",
        "us",
        "u",
        "s",
        "grants",
        "grant",
        "granted",
        "receives",
        "received",
        "receive",
        "announces",
        "announce",
        "announced",
        "designation",
        "designated",
        "designations",
        "update",
        "updates",
        "new",
        "news",
        "press",
        "release",
        "onclive",
        "cancernetwork",
        "targetedonc",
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
    (re.compile(r"\bboxed warning|safety communication|\brecall\b|\bclinical hold\b", re.IGNORECASE), "safety"),
    (re.compile(r"\bcorrecti|\berrat|\bretract", re.IGNORECASE), "correction"),
    (re.compile(r"\bfirst patient|enrol+ed|\brecruit", re.IGNORECASE), "recruitment"),
    (re.compile(r"\bapprov", re.IGNORECASE), "approval"),
    (re.compile(r"\bresults?\b|overall survival|primary (?:end ?point|outcome)", re.IGNORECASE), "results"),
)

# Lower is more authoritative. official regulator / journal / company PR > trade press > aggregator.
_SOURCE_AUTHORITY: dict[str, int] = {
    "journals-online-first": 0,
    "fda-oncology": 1,
    "tw-nhi-tfda": 1,
    "clinicaltrials-gov": 2,
    "ascrs-escp": 3,
    "tw-crs-society": 3,
    "eras-esge": 3,
    "prnewswire-health": 4,
    "onclive": 5,
    "cancernetwork": 5,
    "targetedonc": 5,
}
_DOMAIN_AUTHORITY: dict[str, int] = {
    "doi.org": 0,
    "nature.com": 0,
    "nejm.org": 0,
    "thelancet.com": 0,
    "ascopubs.org": 0,
    "jamanetwork.com": 0,
    "annals.org": 0,
    "fda.gov": 1,
    "ema.europa.eu": 1,
    "cde.org.tw": 1,
    "fda.gov.tw": 1,
    "nhi.gov.tw": 1,
    "clinicaltrials.gov": 2,
    "prnewswire.com": 4,
    "globenewswire.com": 4,
    "businesswire.com": 4,
    "onclive.com": 5,
    "cancernetwork.com": 5,
    "targetedonc.com": 5,
}


def extract_drug_codes(*texts: str) -> tuple[str, ...]:
    found: list[str] = []
    seen: set[str] = set()
    for text in texts:
        for match in _DRUG_CODE_RE.finditer(text or ""):
            code = match.group(1).upper()
            prefix = code.split("-", 1)[0]
            if prefix in _DRUG_CODE_BLOCKLIST or code in seen:
                continue
            seen.add(code)
            found.append(code)
    return tuple(found)


def extract_story_ids(*texts: str) -> dict[str, Any]:
    blob = " ".join(t for t in texts if t)
    doi_m = _DOI_RE.search(blob)
    nct_m = _NCT_RE.search(blob)
    app_m = _FDA_APP_RE.search(blob)
    doi = doi_m.group(1).rstrip(".,;)").lower() if doi_m else None
    return {
        "doi": doi,
        "nct": nct_m.group(1).upper() if nct_m else None,
        "fda_app": re.sub(r"\s+", "", app_m.group(1).upper()) if app_m else None,
        "drug_codes": extract_drug_codes(blob),
    }


def story_class(title: str, *, event_type: str = "", milestone_stage: str = "") -> str:
    """The kind of happening, so a Fast Track and a later approval of the same drug stay distinct."""
    # A stored milestone still yields to a more specific designation named in the title.
    if milestone_stage in {"correction", "recruitment", "results", "publication", "approval", "safety"}:
        for pattern, name in _ACTIONS:
            if name in {
                "fast-track",
                "breakthrough",
                "orphan",
                "priority-review",
                "accelerated-approval",
            } and pattern.search(title):
                return name
        return milestone_stage
    for pattern, name in _ACTIONS:
        if pattern.search(title):
            return name
    if milestone_stage and milestone_stage != "announcement":
        return milestone_stage
    return (event_type or "announcement").lower()


def story_key(
    title: str,
    *extra: str,
    event_type: str = "",
    milestone_stage: str = "announcement",
    doi: str | None = None,
    nct_id: str | None = None,
) -> str | None:
    """A stable story identity, or None when only a weak title remains."""
    ids = extract_story_ids(title, *extra)
    if doi:
        ids["doi"] = doi.strip().lower()
    if nct_id:
        ids["nct"] = nct_id.strip().upper()
    cls = story_class(title, event_type=event_type, milestone_stage=milestone_stage)
    if ids["doi"]:
        # A paper and the trade write-up that cites it are one story; only a correction stays separate.
        doi_cls = "correction" if cls == "correction" else "publication"
        return f"doi:{ids['doi']}|{doi_cls}"
    if ids["nct"]:
        return f"nct:{ids['nct']}|{cls}"
    if ids["fda_app"]:
        return f"app:{ids['fda_app']}|{cls}"
    codes = ids["drug_codes"]
    if len(codes) == 1:
        return f"drug:{codes[0].lower()}|{cls}"
    if len(codes) > 1:
        return f"drug:{'+'.join(c.lower() for c in sorted(codes))}|{cls}"
    return None


def event_story_key(ev: CandidateEvent) -> str | None:
    meta = ev.raw_metadata or {}
    extra = " ".join(str(meta[k]) for k in ("summary", "doi", "nctId", "nct_id", "external_id") if meta.get(k))
    return story_key(
        ev.title,
        extra,
        ev.canonical_url,
        event_type=ev.event_type,
        milestone_stage=ev.milestone_stage,
        doi=str(meta["doi"]) if meta.get("doi") else None,
        nct_id=str(meta.get("nctId") or meta.get("nct_id") or "") or None,
    )


def authority_rank(source_id: str | None, url: str) -> int:
    if source_id and source_id in _SOURCE_AUTHORITY:
        return _SOURCE_AUTHORITY[source_id]
    host = (urlparse(url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    if host in _DOMAIN_AUTHORITY:
        return _DOMAIN_AUTHORITY[host]
    # A company or society domain not listed above still beats a generic aggregator.
    return 6 if host else 7


def _tokens(title: str) -> set[str]:
    return {t.lower() for t in _TOKEN_RE.findall(title or "") if t.lower() not in _TITLE_STOP and len(t) > 1}


def titles_similar(a: str, b: str) -> bool:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return False
    # Different named drugs are different stories even when the rest of the headline matches.
    codes_a, codes_b = set(extract_drug_codes(a)), set(extract_drug_codes(b))
    if codes_a and codes_b and codes_a.isdisjoint(codes_b):
        return False
    # A named program in only one title must still be mentioned in the other, or this is a different story.
    if codes_a and not codes_b and not codes_a <= {t.upper() for t in _TOKEN_RE.findall(b)}:
        return False
    if codes_b and not codes_a and not codes_b <= {t.upper() for t in _TOKEN_RE.findall(a)}:
        return False
    inter = len(ta & tb)
    union = len(ta | tb)
    return (inter / union) >= TITLE_JACCARD


def _parse_day(value: str | date | None) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def within_window(a: str | date | None, b: str | date | None, days: int = STORY_WINDOW_DAYS) -> bool:
    da, db = _parse_day(a), _parse_day(b)
    if da is None or db is None:
        return True
    return abs((da - db).days) <= days


def same_story(
    title_a: str,
    title_b: str,
    *,
    extra_a: str = "",
    extra_b: str = "",
    event_type_a: str = "",
    event_type_b: str = "",
    milestone_a: str = "announcement",
    milestone_b: str = "announcement",
    published_a: str | date | None = None,
    published_b: str | date | None = None,
    doi_a: str | None = None,
    doi_b: str | None = None,
    nct_a: str | None = None,
    nct_b: str | None = None,
) -> bool:
    key_a = story_key(title_a, extra_a, event_type=event_type_a, milestone_stage=milestone_a, doi=doi_a, nct_id=nct_a)
    key_b = story_key(title_b, extra_b, event_type=event_type_b, milestone_stage=milestone_b, doi=doi_b, nct_id=nct_b)
    if key_a and key_b:
        return key_a == key_b and within_window(published_a, published_b)
    if not within_window(published_a, published_b):
        return False
    return titles_similar(title_a, title_b)


def _winner(events: list[CandidateEvent]) -> CandidateEvent:
    def sort_key(ev: CandidateEvent) -> tuple[int, str, str]:
        pub = ev.published_at or "9999-99-99"
        return (authority_rank(ev.source_id, ev.canonical_url), pub, ev.canonical_url)

    return sorted(events, key=sort_key)[0]


def _related_urls(ev: CandidateEvent) -> list[str]:
    meta = ev.raw_metadata or {}
    found: list[str] = []
    raw = meta.get("related_urls") or meta.get("relatedUrls") or []
    if isinstance(raw, list):
        found.extend(str(u) for u in raw)
    return found


def merge_group(members: list[CandidateEvent]) -> CandidateEvent:
    """Keep the most authoritative member and list every other URL on it."""
    keep = _winner(members)
    urls: list[str] = []
    seen = {canonicalize_url(keep.canonical_url)}
    for ev in members:
        for url in (ev.canonical_url, *_related_urls(ev)):
            canon = canonicalize_url(url)
            if canon.startswith("https://") and canon not in seen:
                seen.add(canon)
                urls.append(canon)
    meta = {
        **keep.raw_metadata,
        "story_key": event_story_key(keep) or keep.raw_metadata.get("story_key"),
        "related_urls": urls,
        "merged_from": [
            {"source_id": ev.source_id, "url": ev.canonical_url, "title": ev.title}
            for ev in members
            if canonicalize_url(ev.canonical_url) != canonicalize_url(keep.canonical_url)
        ],
    }
    return replace(keep, raw_metadata=meta)


def merge_story_events(events: list[CandidateEvent] | tuple[CandidateEvent, ...]) -> list[CandidateEvent]:
    """Collapse a batch of newly collected events into one item per story, preserving order of winners."""
    pending = list(events)
    if len(pending) <= 1:
        if pending:
            key = event_story_key(pending[0])
            if key:
                pending[0] = replace(pending[0], raw_metadata={**pending[0].raw_metadata, "story_key": key})
        return pending

    keyed: dict[str, list[CandidateEvent]] = {}
    unkeyed: list[CandidateEvent] = []
    for ev in pending:
        key = event_story_key(ev)
        ev = replace(ev, raw_metadata={**ev.raw_metadata, "story_key": key} if key else ev.raw_metadata)
        if key:
            keyed.setdefault(key, []).append(ev)
        else:
            unkeyed.append(ev)

    used_unkeyed: set[int] = set()
    # Attach unkeyed items whose title matches a keyed group.
    for ev in list(unkeyed):
        for _key, members in keyed.items():
            if any(
                same_story(
                    ev.title,
                    m.title,
                    extra_a=" ".join(str((ev.raw_metadata or {}).get(k) or "") for k in ("summary", "doi")),
                    extra_b=" ".join(str((m.raw_metadata or {}).get(k) or "") for k in ("summary", "doi")),
                    event_type_a=ev.event_type,
                    event_type_b=m.event_type,
                    milestone_a=ev.milestone_stage,
                    milestone_b=m.milestone_stage,
                    published_a=ev.published_at,
                    published_b=m.published_at,
                )
                for m in members
            ):
                members.append(ev)
                used_unkeyed.add(id(ev))
                break
    unkeyed = [ev for ev in unkeyed if id(ev) not in used_unkeyed]

    clusters: list[list[CandidateEvent]] = list(keyed.values())
    for ev in unkeyed:
        placed = False
        for cluster in clusters:
            if any(
                same_story(
                    ev.title,
                    m.title,
                    event_type_a=ev.event_type,
                    event_type_b=m.event_type,
                    milestone_a=ev.milestone_stage,
                    milestone_b=m.milestone_stage,
                    published_a=ev.published_at,
                    published_b=m.published_at,
                )
                for m in cluster
            ):
                cluster.append(ev)
                placed = True
                break
        if not placed:
            clusters.append([ev])

    # Preserve first-seen order of each cluster's earliest member.
    first_index = {canonicalize_url(ev.canonical_url): i for i, ev in enumerate(pending)}
    clusters.sort(key=lambda c: min(first_index.get(canonicalize_url(ev.canonical_url), 10_000) for ev in c))
    return [merge_group(c) for c in clusters]


@dataclass
class ExistingStory:
    """A candidate or published event already in the database, used to attach a newly seen outlet."""

    story_key: str | None
    title: str
    canonical_url: str
    event_type: str = ""
    milestone_stage: str = "announcement"
    published_at: str | None = None
    status: str | None = None  # candidate status, or 'published' / 'draft' for events
    event_id: str | None = None
    candidate_dedup_key: str | None = None
    source_id: str | None = None
    extra: str = ""
    urls: tuple[str, ...] = ()


def match_existing(ev: CandidateEvent, existing: list[ExistingStory]) -> ExistingStory | None:
    key = event_story_key(ev)
    ev_url = canonicalize_url(ev.canonical_url)
    ev_related = {canonicalize_url(u) for u in _related_urls(ev)} | {ev_url}
    for row in existing:
        row_urls = {canonicalize_url(u) for u in (row.urls or ())} | {canonicalize_url(row.canonical_url)}
        if ev_related & row_urls:
            return row
        if key and row.story_key and key == row.story_key and within_window(ev.published_at, row.published_at):
            return row
        if same_story(
            ev.title,
            row.title,
            extra_a=" ".join(str((ev.raw_metadata or {}).get(k) or "") for k in ("summary", "doi", "nctId")),
            extra_b=row.extra,
            event_type_a=ev.event_type,
            event_type_b=row.event_type,
            milestone_a=ev.milestone_stage,
            milestone_b=row.milestone_stage,
            published_a=ev.published_at,
            published_b=row.published_at,
        ):
            return row
    return None


# --- Database attach -------------------------------------------------------------------------------


def _story_urls(meta: Any) -> list[str]:
    if not isinstance(meta, dict):
        return []
    raw = meta.get("related_urls") or []
    return [str(u) for u in raw if isinstance(u, str) and u.startswith("https://")]


def load_existing_stories(conn: Any, today: date) -> list[ExistingStory]:
    """Recent candidates and events, so a new outlet can be attached instead of drafted again."""
    from psycopg.rows import dict_row

    since = today.fromordinal(today.toordinal() - 14)
    out: list[ExistingStory] = []
    with conn.cursor(row_factory=dict_row) as cur:
        for row in cur.execute(
            "select dedup_key, source_id, canonical_url, title, event_type, published_at, status, raw_metadata,"
            " story_key from app.news_candidates"
            " where status not in ('rejected') and (published_at is null or published_at >= %s"
            " or created_at >= %s::date - 14)",
            (since, today),
        ):
            meta = row["raw_metadata"] or {}
            urls = (row["canonical_url"], *_story_urls(meta))
            out.append(
                ExistingStory(
                    story_key=row["story_key"]
                    or (meta.get("story_key") if isinstance(meta.get("story_key"), str) else None),
                    title=row["title"],
                    canonical_url=row["canonical_url"],
                    event_type=row["event_type"] or "",
                    milestone_stage=str(meta.get("milestone_stage") or "announcement"),
                    published_at=row["published_at"].isoformat() if row["published_at"] else None,
                    status=row["status"],
                    candidate_dedup_key=row["dedup_key"],
                    source_id=row["source_id"],
                    extra=" ".join(str(meta[k]) for k in ("summary", "doi", "nctId") if meta.get(k)),
                    urls=tuple(urls),
                )
            )
        for row in cur.execute(
            "select e.id, e.dedup_key, e.category, e.published_at, e.status, e.story_key, r.headline,"
            " array_agg(s.url) filter (where s.url is not null) as urls"
            " from app.news_events e"
            " left join app.news_revisions r on r.id = e.current_revision_id"
            " left join app.news_event_sources s on s.event_id = e.id"
            " where e.status in ('draft', 'pending_review', 'published') and e.withdrawn_at is null"
            " and (e.published_at >= %s or e.first_published_at >= %s::date - 14 or e.created_at >= %s::date - 14)"
            " group by e.id, r.headline",
            (since, today, today),
        ):
            urls = tuple(row["urls"] or [])
            out.append(
                ExistingStory(
                    story_key=row["story_key"],
                    title=row["headline"] or "",
                    canonical_url=urls[0] if urls else f"https://guthub.tw/news/events/{row['id']}/",
                    event_type=row["category"] or "",
                    published_at=row["published_at"].isoformat() if row["published_at"] else None,
                    status=row["status"],
                    event_id=row["id"],
                    extra=row["headline"] or "",
                    urls=urls,
                )
            )
    return out


def _attach_urls(conn: Any, existing: ExistingStory, ev: CandidateEvent) -> None:
    """Record extra outlet URLs on the event or on a still-new candidate; never draft a second copy."""
    from urllib.parse import urlparse

    from psycopg.types.json import Jsonb

    urls = [ev.canonical_url, *_story_urls(ev.raw_metadata)]
    if existing.event_id:
        for url in urls:
            host = urlparse(url).hostname or "unknown"
            conn.execute(
                "insert into app.news_event_sources (event_id, source_id, url, title, publisher, source_kind,"
                " published_at) values (%s, %s, %s, %s, %s, 'related', %s)"
                " on conflict (event_id, url) do nothing",
                (existing.event_id, ev.source_id, url, ev.title[:500], host, ev.published_at),
            )
    if existing.candidate_dedup_key:
        row = conn.execute(
            "select raw_metadata, source_id, canonical_url, status from app.news_candidates where dedup_key = %s",
            (existing.candidate_dedup_key,),
        ).fetchone()
        if not row:
            return
        meta = dict(row[0] or {})
        related = list(
            dict.fromkeys([*(_story_urls(meta)), *[u for u in urls if canonicalize_url(u) != canonicalize_url(row[2])]])
        )
        meta["related_urls"] = related
        incoming_key = event_story_key(ev)
        if incoming_key:
            meta["story_key"] = meta.get("story_key") or incoming_key
        # The better source has its own text: do not make it wait for the old one's retry (ADR-0059).
        if row[3] == "new" and authority_rank(ev.source_id, ev.canonical_url) < authority_rank(row[1], row[2]):
            ev_meta = {
                **ev.raw_metadata,
                **{k: v for k, v in meta.items() if k != "source_retry"},
                "related_urls": list(dict.fromkeys([*related, row[2]])),
                "geography": ev.geography,
                "evidence_status": ev.raw_metadata.get("evidence_status")
                or meta.get("evidence_status")
                or EVIDENCE_BY_TYPE.get(ev.event_type, "press_release"),
                "source_id": ev.source_id,
                "milestone_stage": ev.milestone_stage,
                "story_key": incoming_key or meta.get("story_key"),
            }
            conn.execute(
                "update app.news_candidates set source_id = %s, canonical_url = %s, title = %s, event_type = %s,"
                " published_at = coalesce(%s, published_at), raw_metadata = %s, story_key = coalesce(%s, story_key),"
                " updated_at = now() where dedup_key = %s and status = 'new'",
                (
                    ev.source_id,
                    ev.canonical_url,
                    ev.title[:500],
                    ev.event_type,
                    ev.published_at,
                    Jsonb(ev_meta),
                    incoming_key,
                    existing.candidate_dedup_key,
                ),
            )
        else:
            conn.execute(
                "update app.news_candidates set raw_metadata = %s, story_key = coalesce(%s, story_key),"
                " updated_at = now() where dedup_key = %s",
                (Jsonb(meta), incoming_key, existing.candidate_dedup_key),
            )
