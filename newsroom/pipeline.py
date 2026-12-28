"""Newsroom pipeline job: inbox and direct-source intake -> source re-fetch and draft -> event gate -> event rows ->
auto-publish (N1 #286, N15 #345).

Runs as the Cloud Run job `newsroom-pipeline` (python -m newsroom.pipeline), a little after each ChatGPT News Radar
delivery. Every stage sits behind its own flag (ADR-0031), all off by default:

- NEWSROOM_COLLECT_ENABLED: read the inbox repo and ingest its batches (read only; issues are never edited), then poll
  the direct sources in newsroom.sources. What a source lists the first time it is polled is kept as its baseline
  and never drafted, so old pages do not flood the queue; only what appears after that becomes a candidate.
- NEWSROOM_DRAFT_ENABLED: re-fetch each new candidate's primary URL, draft with the paid model (capped by
  editorial.BudgetGuard), run the event gate and store the event.
- NEWSROOM_AUTO_PUBLISH_ENABLED: publish events that pass the gate. Off, they stay as drafts (ADR-0034 kill switch).

No person approves anything (ADR-0034). A candidate the gate rejects or holds is recorded with its reasons and never
becomes public.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sys
import urllib.parse
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from content_store import NEWSROOM_PIPELINE_LOCK, try_run_lock  # noqa: E402
from display_title import SCHEMA as DISPLAY_TITLE_SCHEMA  # noqa: E402
from display_title import event_text, generate  # noqa: E402
from display_title import store as store_display_title  # noqa: E402
from newsroom.abstract_sources import FetchedText, doi_from_url, fetch_doi_source  # noqa: E402
from newsroom.duplicates import DuplicateHit, candidate_story_key, check_before_publish  # noqa: E402
from newsroom.editorial import (  # noqa: E402
    MAX_DAILY_CANDIDATES,
    MAX_DAILY_DRAFTS,
    BudgetGuard,
    Fetcher,
    ModelCaller,
    anthropic_draft_caller,
    run_editorial_batch,
    source_plain_text,
)
from newsroom.event_gate import EventContext, evaluate_event_gate  # noqa: E402
from newsroom.freshness import (  # noqa: E402, F401  (the constants and candidate_age_days are re-exported)
    CANDIDATE_MAX_AGE_DAYS,
    CANDIDATE_MAX_FUTURE_DAYS,
    SKIP_REASONS,
    UNDATED_ALLOWED_SOURCES,
    candidate_age_days,
    log_skip,
    require_aware,
    skip_reason,
)
from newsroom.intake import IntakeValidationError, ingest_batch, parse_intake_body, poll_inbox_issues  # noqa: E402
from newsroom.publisher import NewsroomFlags, apply_review_action  # noqa: E402
from newsroom.sources import (  # noqa: E402
    DROP_REASONS,
    EVIDENCE_BY_TYPE,
    FRESH_DAYS,
    FRESH_ON_FIRST_POLL,
    CandidateEvent,
    SourceHealth,
    canonicalize_url,
    collect_sources,
    fetch_primary_source,
    sync_source_registry,
)
from newsroom.story import (  # noqa: E402
    ExistingStory,
    _attach_urls,
    _story_urls,
    event_story_key,
    load_existing_stories,
    match_existing,
    merge_story_events,
)
from newsroom.trial_conclusion import (  # noqa: E402
    NO_CONCLUSION,
    TrialLookup,
    add_taiwan_sites,
    fetch_trial,
    study_url,
)
from taxonomy_registry import TaxonomyRegistry, load_registry  # noqa: E402

DATABASE_ENV = "GUTHUB_CONTENT_DATABASE_URL"
INBOX_REPO_ENV = "NEWSROOM_INBOX_REPO"
INBOX_TOKEN_ENV = "NEWSROOM_INBOX_TOKEN"
INBOX_LABEL = "news-candidate"
# The inbox is private, but only people with write access may feed the pipeline, whoever else can open issues there.
TRUSTED_AUTHORS = frozenset({"OWNER", "MEMBER", "COLLABORATOR"})
ACTOR = "newsroom-gate"
TAIPEI = ZoneInfo("Asia/Taipei")
GEOGRAPHIES = frozenset({"taiwan", "us", "eu", "global"})
EVIDENCE_STATUSES = frozenset(
    {"approved", "guideline", "peer_reviewed", "conference", "preprint", "registry", "press_release"}
)

type Collector = Callable[[], tuple[list[CandidateEvent], list[SourceHealth]]]
# A paper whose publisher refuses us and whose abstract no open source has yet is tried once a Taipei day for this long,
# then rejected (ADR-0059). As long as a candidate may be old (CANDIDATE_MAX_AGE_DAYS): later it is no longer news.
SOURCE_RETRY_DAYS = 14
BASELINE_REASON = "baseline: listed before the source was first polled"
# CANDIDATE_MAX_AGE_DAYS, CANDIDATE_MAX_FUTURE_DAYS, UNDATED_ALLOWED_SOURCES and candidate_age_days live in
# newsroom.freshness, shared with the inbox (ADR-0052, #462), and are re-exported by the import above.

logger = logging.getLogger(__name__)


def intake(
    conn: Any, issues: list[dict[str, Any]], repo: str, registry: TaxonomyRegistry, now: datetime | None = None
) -> dict[str, Any]:
    """Ingest every inbox issue; a malformed one is counted and skipped, never fatal.

    Inbox issues are never closed, so every run sees the old ones again as duplicate no-ops. Only a batch new to
    this run counts toward issues_new, issues_with_items, items, items_known and the skip counts (ADR-0048, #462).
    """
    now = require_aware(now or datetime.now(UTC))
    outcomes: dict[str, int] = {}
    invalid: list[str] = []
    inserted = 0
    untrusted = rejected = new_issues = with_items = items = known = 0
    skipped = dict.fromkeys(SKIP_REASONS, 0)
    for issue in issues:
        if issue.get("author_association") not in TRUSTED_AUTHORS:
            invalid.append(f"#{issue.get('number')}: untrusted author ({issue.get('author_association')})")
            untrusted += 1
            continue
        try:
            batch = parse_intake_body(str(issue.get("body") or ""), registry)
        except IntakeValidationError as exc:
            invalid.append(f"#{issue.get('number')}: {exc}")
            rejected += 1
            continue
        result = ingest_batch(
            conn,
            batch,
            source_repo=repo,
            source_issue_number=issue.get("number"),
            source_author=(issue.get("user") or {}).get("login"),
            now=now,
        )
        outcomes[result["outcome"]] = outcomes.get(result["outcome"], 0) + 1
        inserted += result["candidates_inserted"]
        if result["outcome"] != "duplicate_noop":
            new_issues += 1
            with_items += 1 if batch.items else 0
            items += result["items"]
            known += result["items_known"]
            for reason in SKIP_REASONS:
                skipped[reason] += result[reason]
    return {
        "issues": len(issues),
        "outcomes": outcomes,
        "candidates_inserted": inserted,
        "invalid": invalid,
        "issues_untrusted": untrusted,
        "issues_invalid": rejected,
        "issues_new": new_issues,
        "issues_with_items": with_items,
        "items": items,
        "items_known": known,
        "items_stale": skipped["stale"],
        "items_undated": skipped["undated"],
        "items_future": skipped["future"],
    }


def _fresh_on_first_poll(ev: CandidateEvent, today: date) -> bool:
    """A source added for its timeliness keeps what it published in the last few days on its first poll."""
    if ev.source_id not in FRESH_ON_FIRST_POLL or not ev.published_at:
        return False
    try:
        published = date.fromisoformat(ev.published_at[:10])
    except ValueError:
        return False
    return 0 <= (today - published).days <= FRESH_DAYS


def drop_old_candidates(
    events: list[CandidateEvent], now: datetime
) -> tuple[list[CandidateEvent], dict[str, dict[str, int]]]:
    """Keep events at most CANDIDATE_MAX_AGE_DAYS old, and dated ones that take effect within that window or up to
    EFFECTIVE_DATE_MAX_AHEAD_DAYS ahead (ADR-0054); skip
    older ones, undated ones outside UNDATED_ALLOWED_SOURCES and ones dated more than CANDIDATE_MAX_FUTURE_DAYS
    ahead (newsroom.freshness). Returns the kept events and, per source, how many were skipped for each reason.

    The log line names only the source and the age, never a title or URL."""
    kept: list[CandidateEvent] = []
    skipped: dict[str, dict[str, int]] = {}
    counter_keys = (*SKIP_REASONS, "undated_allowed")
    for ev in events:
        reason = skip_reason(ev, now, allow_effective_date_exception=True)
        if reason is None:
            kept.append(ev)
            if ev.source_id in UNDATED_ALLOWED_SOURCES and candidate_age_days(ev, now) is None:
                counts = skipped.setdefault(ev.source_id, dict.fromkeys(counter_keys, 0))
                counts["undated_allowed"] += 1
            continue
        log_skip(ev.source_id, reason, ev, now)
        counts = skipped.setdefault(ev.source_id, dict.fromkeys(counter_keys, 0))
        counts[reason] += 1
    return kept, skipped


def _source_stats(
    ok: bool = True, items: int = 0, raw: int = 0, dropped: dict[str, int] | None = None
) -> dict[str, Any]:
    """`items` is what the source's parser kept after its filters; `raw` what the response held before them (#452),
    never below `items`, so a collector that does not count raw items reports its kept ones. `dropped` is the raw
    items each filter dropped, by reason (#551), only for a parser that counts them."""
    stats: dict[str, Any] = {
        "ok": ok, "items": items, "raw": max(raw, items),
        "new": 0, "baseline": 0, "known": 0, "stale": 0, "undated": 0, "undated_allowed": 0, "future": 0,
    }  # fmt: skip
    if dropped is not None:
        stats["dropped"] = dict(dropped)
    return stats


def collect_direct(
    conn: Any, collect: Collector, today: date | None = None, now: datetime | None = None
) -> dict[str, Any]:
    """Insert new direct-source events as candidates beside the inbox ones and record each source's health."""
    from psycopg.types.json import Jsonb

    today = today or datetime.now(TAIPEI).date()
    now = require_aware(now or datetime.now(UTC))

    sync_source_registry(conn)
    events, health = collect()
    # Before merging: a merged story keeps its most authoritative member, which may be the old one, and dropping it
    # afterwards would drop the fresh outlet with it.
    events, skipped = drop_old_candidates(events, now)
    # A source with an earlier successful poll has its baseline; one that listed nothing then still counts, so a
    # first FDA colorectal approval after an empty first poll is news, not baseline.
    polled_before = {
        row[0] for row in conn.execute("select id from app.news_source_registry where last_success_at is not null")
    }
    # The inbox stores URLs as the producer wrote them, so compare canonical forms to catch the same page twice.
    # Related URLs of a merged story are also already seen, as are sources already hanging on a published event.
    # A trial dropped for having no conclusion is not: its registry page keeps its URL when the results are posted
    # (ADR-0060). The same page with nothing new still stops at its dedup key.
    known = {
        canonicalize_url(row[0])
        for row in conn.execute(
            "with seen as (select canonical_url, raw_metadata from app.news_candidates"
            " where not starts_with(coalesce(rejection_reason, ''), %s))"
            " select canonical_url from seen"
            " union select jsonb_array_elements_text(raw_metadata->'related_urls') from seen"
            " where raw_metadata ? 'related_urls'"
            " union select url from app.news_event_sources",
            (NO_CONCLUSION,),
        )
    }
    existing = load_existing_stories(conn, today)
    events = merge_story_events(events)
    per_source: dict[str, dict[str, Any]] = {
        h.source_id: _source_stats(h.ok, h.items_collected, h.items_raw, h.items_dropped) for h in health
    }
    for sid, counts in skipped.items():
        per_source.setdefault(sid, _source_stats()).update(counts)
    for h in health:
        if h.last_error:
            per_source[h.source_id]["error"] = h.last_error
        if h.error_kind:
            per_source[h.source_id]["error_kind"] = h.error_kind
        conn.execute(
            "update app.news_source_registry set last_success_at = coalesce(%s, last_success_at), last_error = %s,"
            " last_error_at = coalesce(%s, last_error_at), updated_at = now() where id = %s",
            (h.last_success_at, h.last_error, h.last_error_at, h.source_id),
        )
    for ev in events:
        stats = per_source.setdefault(ev.source_id, _source_stats())
        ev_urls = [canonicalize_url(ev.canonical_url), *[canonicalize_url(u) for u in _story_urls(ev.raw_metadata)]]
        if any(u in known for u in ev_urls):
            hit = match_existing(ev, existing)
            if hit:
                _attach_urls(conn, hit, ev)
            stats["known"] += 1
            known.update(ev_urls)
            continue
        hit = match_existing(ev, existing)
        if hit:
            _attach_urls(conn, hit, ev)
            stats["known"] += 1
            known.update(ev_urls)
            continue
        baseline = ev.source_id not in polled_before and not _fresh_on_first_poll(ev, today)
        story = event_story_key(ev)
        meta = {
            **ev.raw_metadata,
            "geography": ev.geography,
            # Trade news about an FDA designation is still a press_release, not an approval; a parser that knows
            # its evidence says so, and only then does the event type decide.
            "evidence_status": ev.raw_metadata.get("evidence_status")
            or EVIDENCE_BY_TYPE.get(ev.event_type, "press_release"),
            "source_id": ev.source_id,
            "milestone_stage": ev.milestone_stage,
            "story_key": story,
        }
        cur = conn.execute(
            "insert into app.news_candidates (source_id, external_id, dedup_key, canonical_url, title, event_type,"
            " published_at, event_date, effective_date, primary_domain_hint, secondary_domain_hints, raw_metadata,"
            " status, rejection_reason, story_key) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
            " on conflict (dedup_key) do nothing",
            (
                ev.source_id,
                ev.external_id,
                ev.dedup_key,
                ev.canonical_url,
                ev.title[:500],
                ev.event_type,
                ev.published_at,
                ev.event_date,
                ev.effective_date,
                ev.primary_domain_hint,
                list(ev.secondary_domain_hints),
                Jsonb(meta),
                "rejected" if baseline else "new",
                BASELINE_REASON if baseline else None,
                story,
            ),
        )
        known.update(ev_urls)
        if cur.rowcount:
            stats["baseline" if baseline else "new"] += 1
            if not baseline:
                existing.append(
                    ExistingStory(
                        story_key=story,
                        title=ev.title,
                        canonical_url=ev.canonical_url,
                        event_type=ev.event_type,
                        milestone_stage=ev.milestone_stage,
                        published_at=ev.published_at,
                        status="new",
                        candidate_dedup_key=ev.dedup_key,
                        source_id=ev.source_id,
                        extra=" ".join(str((ev.raw_metadata or {}).get(k) or "") for k in ("summary", "doi", "nctId")),
                        urls=tuple(ev_urls),
                    )
                )
        else:
            stats["known"] += 1
    return {
        "sources": per_source,
        "candidates_inserted": sum(s["new"] for s in per_source.values()),
        "failed": sorted(sid for sid, s in per_source.items() if not s["ok"]),
    }


def budget_for_today(conn: Any, today: date) -> BudgetGuard:
    """Seed the caps with what earlier runs this month and today already spent."""
    month_start = today.replace(day=1)
    row = conn.execute(
        "select coalesce(sum(estimated_cost_usd), 0),"
        " coalesce(sum(candidates_processed) filter (where (started_at at time zone 'Asia/Taipei')::date = %s), 0),"
        " coalesce(sum(drafts_created) filter (where (started_at at time zone 'Asia/Taipei')::date = %s), 0)"
        " from app.news_runs where stage = 'draft' and (started_at at time zone 'Asia/Taipei')::date >= %s",
        (today, today, month_start),
    ).fetchone()
    spent, candidates, drafts = row if row else (0, 0, 0)
    return BudgetGuard(
        monthly_spent_usd=float(spent),
        daily_candidates_processed=int(candidates),
        max_daily_candidates=MAX_DAILY_CANDIDATES,
        daily_drafts_created=int(drafts),
        max_daily_drafts=MAX_DAILY_DRAFTS,
    )


def _choice(meta: dict[str, Any], key: str, allowed: frozenset[str], default: str) -> str:
    value = str(meta.get(key) or "").strip().lower()
    return value if value in allowed else default


def event_context(candidate: dict[str, Any], verified_text: str, today: date, *, needs_manual: bool) -> EventContext:
    """Build the gate context. Unknown evidence status falls back to press_release, the strictest ceiling."""
    meta = candidate.get("raw_metadata") or {}
    return EventContext(
        category=candidate["event_type"],
        geography=_choice(meta, "geography", GEOGRAPHIES, "global"),
        evidence_status=_choice(meta, "evidence_status", EVIDENCE_STATUSES, "press_release"),
        verified_source_urls=(candidate["canonical_url"],),
        verified_source_text=verified_text,
        today=today,
        event_date=_iso(candidate.get("event_date")),
        published_at=_iso(candidate.get("published_at")),
        effective_date=_iso(candidate.get("effective_date")),
        needs_manual_classification=needs_manual,
        untrusted_inputs=(str(candidate.get("title") or ""), json.dumps(meta, ensure_ascii=False, default=str)),
    )


def _iso(value: Any) -> str | None:
    return value.isoformat() if isinstance(value, date) else (str(value) if value else None)


def event_id_for(candidate: dict[str, Any], today: date) -> str:
    digest = hashlib.sha256(candidate["dedup_key"].encode("utf-8")).hexdigest()[:10]
    return f"{today.isoformat()}-{digest}"


def store_event(
    conn: Any,
    candidate: dict[str, Any],
    draft: dict[str, Any],
    ctx: EventContext,
    risk_tier: str,
    today: date,
    registry: TaxonomyRegistry,
    model_name: str,
    *,
    hold: DuplicateHit | None = None,
) -> str:
    """Insert the event, its first revision, claims, domains and source in one transaction.

    A duplicate (hold set) is stored as `pending_review` with the reason code, so it waits in the admin review
    queue (GET /admin/news-events) and no publish path picks it up; its candidate is `held`, not `drafted`
    (ADR-0049). Everything else is stored as a draft, which the caller may then auto-publish.
    """
    event_id = event_id_for(candidate, today)
    published_at = ctx.published_at or today.isoformat()
    host = urllib.parse.urlparse(candidate["canonical_url"]).hostname or "unknown"
    with conn.transaction(), conn.cursor() as cur:
        cur.execute(
            "insert into app.news_events (id, dedup_key, category, geography, evidence_status, risk_tier, status,"
            " event_date, published_at, effective_date, hold_reason) values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
            " %s)",
            (
                event_id,
                candidate["dedup_key"],
                ctx.category,
                ctx.geography,
                ctx.evidence_status,
                risk_tier,
                "pending_review" if hold else "draft",
                ctx.event_date,
                published_at,
                ctx.effective_date,
                hold.reason if hold else None,
            ),
        )
        row = cur.execute(
            "insert into app.news_revisions (event_id, revision_number, headline, what_happened, why_it_matters,"
            " clinical_relevance, evidence_limitations, model_name, created_by) values (%s, 1, %s, %s, %s, %s, %s, %s, %s)"
            " returning id",
            (
                event_id,
                draft["headline"].strip(),
                draft["what_happened"].strip(),
                draft["why_it_matters"].strip(),
                draft["clinical_relevance"].strip(),
                draft["evidence_limitations"].strip(),
                model_name,
                ACTOR,
            ),
        ).fetchone()
        assert row is not None
        revision_id = row[0]
        cur.execute("update app.news_events set current_revision_id = %s where id = %s", (revision_id, event_id))
        for claim in draft["claims"]:
            # The gate found every quote verbatim in the re-fetched source, so each claim is verified.
            cur.execute(
                "insert into app.news_claims (revision_id, claim_text, evidence_quote, source_url, verified)"
                " values (%s, %s, %s, %s, true)",
                (revision_id, claim["claim_text"], claim["evidence_quote"], claim["source_url"]),
            )
        primary = draft["primary_domain"]
        for slug in [primary, *[s for s in draft.get("secondary_domains") or [] if s != primary]]:
            cur.execute(
                "insert into app.news_event_domains (event_id, domain_slug, is_primary, taxonomy_version)"
                " values (%s, %s, %s, %s)",
                (event_id, slug, slug == primary, registry.version),
            )
        cur.execute(
            "insert into app.news_event_sources (event_id, url, title, publisher, source_kind, published_at)"
            " values (%s, %s, %s, %s, 'primary', %s)",
            (event_id, candidate["canonical_url"], candidate["title"], host, ctx.published_at),
        )
        # The same key the duplicate check compared, so the next candidate of this story is caught by key.
        story = candidate_story_key(candidate)
        if story:
            cur.execute("update app.news_events set story_key = %s where id = %s", (story, event_id))
        for url in _story_urls(candidate.get("raw_metadata")):
            related_host = urllib.parse.urlparse(url).hostname or "unknown"
            cur.execute(
                "insert into app.news_event_sources (event_id, url, title, publisher, source_kind, published_at)"
                " values (%s, %s, %s, %s, 'related', %s) on conflict (event_id, url) do nothing",
                (event_id, url, candidate["title"], related_host, ctx.published_at),
            )
        if hold is not None:
            # Same row the old held-only path wrote, in the same transaction as the event it belongs to. gated_at as in
            # mark_candidate (#552): gate_route is not set here, so only a status that was not held yet moves it.
            cur.execute(
                "update app.news_candidates set status = 'held', rejection_reason = %s, updated_at = now(),"
                " gated_at = case when (status, gate_route) is distinct from ('held', gate_route) then now()"
                " else gated_at end"
                " where dedup_key = %s",
                (hold.reason_text(), candidate["dedup_key"]),
            )
        else:
            cur.execute(
                "update app.news_candidates set status = 'drafted', updated_at = now() where dedup_key = %s",
                (candidate["dedup_key"],),
            )
    return event_id


DISPLAY_TITLE_TOOL: dict[str, Any] = {"name": "submit_display_title", "input_schema": DISPLAY_TITLE_SCHEMA}


def write_display_title(
    conn: Any, title_caller: ModelCaller, event_id: str, draft: dict[str, Any], verified_text: str
) -> tuple[bool, float]:
    """A short headline title for a stored event (ADR-0051), checked against the draft and the re-fetched source text
    before it is stored; when the rewrite is still too long, the draft's headline is stored instead if it fits and passes
    the same check. Returns (stored, cost), the cost of every call including generate()'s one retry. Never raises: the event is stored and published either way, and the
    page falls back to the headline."""
    spent = {"usd": 0.0}

    def call(prompt: str) -> str:
        raw, cost = title_caller(prompt, DISPLAY_TITLE_TOOL)
        spent["usd"] += max(0.0, cost)
        return str(raw.get("display_title") or "")

    quotes = "\n".join(str(c.get("evidence_quote") or "") for c in draft.get("claims") or [])
    item, sources = event_text({**draft, "quotes": quotes}, verified_text)
    title, _ = generate(call, item, sources, original=str(draft.get("headline") or ""))
    if title is None:
        return False, spent["usd"]
    try:
        with conn.transaction():  # a savepoint when the caller holds a transaction, so a refusal cannot abort it
            # The draft is revision 1 (store_event); if the event was revised meanwhile, its title is not written.
            revision = conn.execute(
                "select id from app.news_revisions where event_id = %s and revision_number = 1", (event_id,)
            ).fetchone()
            stored = revision is not None and store_display_title(conn, "event", event_id, title, revision[0])
    except Exception as exc:  # the type only: the message may quote the title or the row
        print(f"display title not stored: {type(exc).__name__}", flush=True)
        stored = False
    return stored, spent["usd"]


def mark_candidate(conn: Any, dedup_key: str, status: str, reason: str | None, route: str | None = None) -> None:
    """Close a candidate. `route` says which check stopped it; only those rows are listed on /admin/newsroom/
    (ADR-0048). A candidate closed for being baseline or not selected has none.

    gated_at (#552) is when it was stopped: set when the new status is held or rejected and (status, gate_route) changes,
    kept otherwise. It is decided in the same UPDATE, where the CASE reads the row's old values."""
    conn.execute(
        "update app.news_candidates set status = %s, rejection_reason = %s, gate_route = %s, updated_at = now(),"
        " gated_at = case when (status, gate_route) is distinct from (%s::text, %s::text)"
        " and %s::text in ('held', 'rejected') then now() else gated_at end"
        " where dedup_key = %s",
        (status, reason, route, status, route, status, dedup_key),
    )


def defer_candidate(conn: Any, cand: dict[str, Any], reason: str | None, today: date) -> bool:
    """Keep a candidate `new` for another try tomorrow, noting the tries in raw_metadata.source_retry. False once it has
    waited SOURCE_RETRY_DAYS: the caller then rejects it."""
    from psycopg.types.json import Jsonb

    retry = (cand.get("raw_metadata") or {}).get("source_retry") or {}
    first = date.fromisoformat(retry["first"]) if retry.get("first") else today
    if (today - first).days >= SOURCE_RETRY_DAYS:
        return False
    note = {
        "first": first.isoformat(),
        "last": today.isoformat(),
        "attempts": int(retry.get("attempts") or 0) + 1,
        "reason": reason,
    }
    conn.execute(
        "update app.news_candidates set raw_metadata = raw_metadata || %s, updated_at = now() where dedup_key = %s",
        (Jsonb({"source_retry": note}), cand["dedup_key"]),
    )
    return True


def record_text_origin(conn: Any, dedup_key: str, origin: str) -> None:
    """Which source the verified text came from, when it was not simply the candidate's own page (ADR-0059)."""
    from psycopg.types.json import Jsonb

    conn.execute(
        "update app.news_candidates set raw_metadata = raw_metadata || %s where dedup_key = %s",
        (Jsonb({"text_origin": origin}), dedup_key),
    )


def load_new_candidates(conn: Any, limit: int, today: date) -> list[dict[str, Any]]:
    """The oldest `new` candidates, without those already tried today and waiting for their source."""
    from psycopg.rows import dict_row

    with conn.cursor(row_factory=dict_row) as cur:
        return list(
            cur.execute(
                "select dedup_key, canonical_url, title, event_type, published_at, event_date, effective_date,"
                " primary_domain_hint, secondary_domain_hints, raw_metadata from app.news_candidates"
                " where status = 'new' and coalesce(raw_metadata->'source_retry'->>'last', '') < %s"
                " order by created_at limit %s",
                (today.isoformat(), limit),
            ).fetchall()
        )


def draft_and_gate(
    conn: Any,
    *,
    today: date,
    fetcher: Fetcher,
    model_caller: ModelCaller,
    model_name: str,
    flags: NewsroomFlags,
    registry: TaxonomyRegistry,
    revalidate_fn: Callable[[], Any] | None = None,
    title_caller: ModelCaller | None = None,
    trial_lookup: TrialLookup | None = None,
) -> dict[str, Any]:
    """Draft new candidates within budget, gate each draft, store passing events and publish them if allowed.
    With `title_caller`, each stored event also gets a checked display title before it is published (ADR-0051).
    With `trial_lookup`, trials without a conclusion are dropped before drafting (ADR-0060)."""
    budget = budget_for_today(conn, today)
    candidates = load_new_candidates(conn, MAX_DAILY_CANDIDATES * 3, today)
    for cand in candidates:
        cand["geography"] = _choice(cand.get("raw_metadata") or {}, "geography", GEOGRAPHIES, "global")
        for key in ("published_at", "event_date", "effective_date"):
            cand[key] = _iso(cand.get(key))
    by_key = {c["dedup_key"]: c for c in candidates}
    fetched: dict[str, bytes | FetchedText] = {}

    def recording_fetcher(url: str) -> bytes | FetchedText:
        # Keep what editorial verified, so the gate checks the draft against the very same text.
        fetched[url] = fetcher(url)
        return fetched[url]

    report = run_editorial_batch(
        candidates,
        today=today,
        fetcher=recording_fetcher,
        model_caller=model_caller,
        budget=budget,
        registry=registry,
        trial_lookup=trial_lookup,
    )
    counts: dict[str, int] = {}
    events: list[dict[str, Any]] = []
    # Which candidate stopped and at which check, kept in the draft stage row (#336). Ids and route codes only: no URL
    # and no reason text, which stay in app.news_candidates.rejection_reason (#523).
    rejections: list[dict[str, str]] = []

    def stop(cand: dict[str, Any], status: str, route: str) -> None:
        rejections.append({"candidate": str(cand["dedup_key"]), "status": status, "route": route})

    cost = 0.0
    for result in report.drafts:
        cost += result.estimated_cost_usd
        cand = by_key.get(result.candidate_key)
        if cand is None:
            continue
        if result.status == "budget_stopped":
            counts["budget_stopped"] = counts.get("budget_stopped", 0) + 1
            continue
        if result.status == "no_conclusion":
            # The owner's rule at work, not a failure: no gate route, so no alert mail and no row on /admin/newsroom/.
            mark_candidate(conn, cand["dedup_key"], "rejected", result.reason)
            counts["no_conclusion"] = counts.get("no_conclusion", 0) + 1
            continue
        text = fetched.get(cand["canonical_url"])
        if isinstance(text, FetchedText) and text.origin != "publisher":
            record_text_origin(conn, cand["dedup_key"], text.origin)
        if result.status == "source_pending" and defer_candidate(conn, cand, result.reason, today):
            counts["source_pending"] = counts.get("source_pending", 0) + 1
            continue
        if result.status in ("rejected", "source_pending") or result.draft is None:
            mark_candidate(conn, cand["dedup_key"], "rejected", result.reason, "editorial_reject")
            counts["rejected"] = counts.get("rejected", 0) + 1
            stop(cand, "rejected", "editorial_reject")
            continue
        if result.status == "held_classification":
            mark_candidate(conn, cand["dedup_key"], "held", result.reason, "classification_hold")
            counts["held_classification"] = counts.get("held_classification", 0) + 1
            stop(cand, "held", "classification_hold")
            continue
        verified_text = source_plain_text(fetched[cand["canonical_url"]])
        ctx = event_context(cand, verified_text, today, needs_manual=False)
        gate = evaluate_event_gate(result.draft, ctx, auto_publish_enabled=flags.auto_publish_enabled)
        if not gate.passed:
            mark_candidate(conn, cand["dedup_key"], "rejected", "; ".join(gate.violations)[:2000], f"gate_{gate.route}")
            counts[f"gate_{gate.route}"] = counts.get(f"gate_{gate.route}", 0) + 1
            stop(cand, f"gate_{gate.route}", f"gate_{gate.route}")
            continue
        draft = result.draft
        if result.taiwan_trial is not None:
            draft = add_taiwan_sites(draft, result.taiwan_trial)
            page = study_url(result.taiwan_trial.nct_id)
            if canonicalize_url(cand["canonical_url"]) != page:
                meta = cand["raw_metadata"] or {}
                cand["raw_metadata"] = {**meta, "related_urls": list(dict.fromkeys([*_story_urls(meta), page]))}
        duplicate = check_before_publish(conn, cand, ctx.category, today, draft)
        if duplicate is not None:
            # Stored for review, never published and never public; the log names ids and the reason code only
            # (ADR-0049). store_event also marks the candidate held, so no later path treats it as drafted.
            held_id = store_event(conn, cand, draft, ctx, gate.risk_tier, today, registry, model_name, hold=duplicate)
            counts["held_duplicate"] = counts.get("held_duplicate", 0) + 1
            rejections.append(
                {
                    "candidate": cand["dedup_key"],
                    "status": "held_duplicate",
                    "reason": duplicate.reason_text(),
                    "event": held_id,
                }
            )
            continue
        event_id = store_event(conn, cand, draft, ctx, gate.risk_tier, today, registry, model_name)
        titled = False
        if title_caller is not None:
            # Before publishing, so the page the publish revalidates already has it.
            titled, title_cost = write_display_title(conn, title_caller, event_id, draft, verified_text)
            cost += title_cost
            if not titled:
                # The event goes on without one and the page shows its headline. Once per event, however many calls
                # it took; the run summary carries the count for the daily check (ADR-0051).
                counts["no_valid_short_title"] = counts.get("no_valid_short_title", 0) + 1
        published = False
        if gate.route == "allow_auto_candidate":
            apply_review_action(
                conn,
                event_id=event_id,
                action="auto_publish",
                actor_label=ACTOR,
                reason=f"passed the event gate ({gate.risk_tier} risk)",
                idempotency_key=f"newsroom-auto-publish:{event_id}",
                flags=flags,
                revalidate_fn=revalidate_fn,
            )
            published = True
        counts["published" if published else "stored_draft"] = (
            counts.get("published" if published else "stored_draft", 0) + 1
        )
        events.append({"id": event_id, "risk_tier": gate.risk_tier, "published": published, "display_title": titled})

    if report.status != "budget_stopped":
        # Verified but not picked by the ranking (not colorectal, or past the per-run caps): close them, so they are
        # not fetched again on every run.
        seen = {d.candidate_key for d in report.drafts}
        for key in by_key.keys() - seen:
            mark_candidate(conn, key, "rejected", "not selected by editorial ranking")
            counts["not_selected"] = counts.get("not_selected", 0) + 1

    return {
        "status": report.status,
        "stopped_reason": report.stopped_reason,
        # Which cap stopped the run and how many drafts the Taipei day has now, earlier runs included: the alert tells
        # the designed daily cap from a budget that ran out (ADR-0048).
        "budget_cap": budget.stopped_cap if report.status == "budget_stopped" else None,
        "drafts_today": budget.daily_drafts_created,
        "candidates": len(candidates),
        "drafted": sum(1 for d in report.drafts if d.draft is not None),
        "counts": counts,
        "events": events,
        "rejections": rejections,
        "estimated_cost_usd": round(cost, 6),
    }


def record_run(
    conn: Any,
    stage: str,
    status: str,
    summary: dict[str, Any],
    *,
    processed: int = 0,
    drafts: int = 0,
    cost: float = 0.0,
    error: str | None = None,
) -> None:
    from psycopg.types.json import Jsonb

    conn.execute(
        "insert into app.news_runs (stage, finished_at, status, candidates_processed, drafts_created,"
        " estimated_cost_usd, summary, error_detail) values (%s, now(), %s, %s, %s, %s, %s, %s)",
        (stage, status, processed, drafts, cost, Jsonb(summary), error),
    )


# PDFs are parsed only from the NHI drug list host: a PDF anywhere else could be built to inflate in the parser.
PDF_HOSTS = frozenset({"info.nhi.gov.tw"})
MAX_PDF_TEXT_CHARS = 200_000


def default_fetcher(url: str) -> bytes | FetchedText:
    doi = doi_from_url(url)
    if doi is not None:
        return fetch_doi_source(url, doi)
    body = fetch_primary_source(url)
    if body.startswith(b"%PDF-") and urllib.parse.urlparse(url).hostname in PDF_HOSTS:
        # NHI rule chapters are PDFs; the draft and the gate both work on their text.
        from nhi_rules import pdf_text

        return pdf_text(body)[:MAX_PDF_TEXT_CHARS].encode("utf-8")
    return body


INTAKE_COUNTS = (
    "issues_untrusted",
    "issues_invalid",
    "issues_new",
    "issues_with_items",
    "items",
    "items_known",
    "items_stale",
    "items_undated",
    "items_future",
    "candidates_inserted",
)


BUDGET_CAPS = frozenset({"monthly", "daily_candidates", "daily_drafts"})

# Each gate_route mark_candidate writes, with the draft count that records it. The summary lists all four, 0 included,
# so their sum is draft.held + draft.rejected and the log tells which check stopped what (#483).
GATE_ROUTE_COUNTS = {
    "editorial_reject": "rejected",
    "classification_hold": "held_classification",
    "gate_hold": "gate_hold",
    "gate_reject": "gate_reject",
}


def _count(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _is_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _dropped(value: Any) -> dict[str, dict[str, int]]:
    """A source's `dropped` summary key (#551): the whitelisted reasons with a count, or no key at all for a source
    whose parser keeps no dropped counts. Anything else in the stats (a reason not listed, a value that is not a
    non-negative int) is left out, so no text can reach the row."""
    if not isinstance(value, dict):
        return {}
    return {"dropped": {r: value[r] for r in DROP_REASONS if r in value and _is_count(value[r])}}


_ERROR_KIND_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")


def _error_kind(s: dict[str, Any]) -> dict[str, str]:
    """A failed source's `error_kind` (#632): a class name or `status_<code>`, kept only when it looks like one."""
    kind = s.get("error_kind")
    if s.get("ok") or not isinstance(kind, str) or not _ERROR_KIND_RE.fullmatch(kind):
        return {}
    return {"error_kind": kind}


def run_summary(out: dict[str, Any], status: str) -> dict[str, Any]:
    """The run's one log line and its app.news_runs 'summary' row (ADR-0048).

    Counts, statuses and source ids only: no title, URL, issue body, author, address or error text, so the line can
    go to the log and the row can be read by the API for the staleness alerts.

    Per source, `raw` is the items the fetched response held before any keyword, stage or host filter and `parsed` the
    ones the parser kept (#452): raw > 0 with parsed 0 means everything was filtered out, raw 0 an empty response.
    `dropped` (#551) is present only for a source whose parser counts its drops: {reason: count} over DROP_REASONS.
    `error_kind` (#632) is present only for a source that failed: its exception class or `status_<code>`, no text."""
    intake_out = _dict(out.get("intake"))
    direct = _dict(out.get("direct"))
    draft = _dict(out.get("draft"))
    sources = {
        str(sid): {
            "fetched": 1 if s.get("ok") else 0,
            "raw": _count(s.get("raw")),
            "parsed": _count(s.get("items")),
            "new": _count(s.get("new")),
            "baseline": _count(s.get("baseline")),
            "known": _count(s.get("known")),
            "stale": _count(s.get("stale")),
            "undated": _count(s.get("undated")),
            "undated_allowed": _count(s.get("undated_allowed")),
            "future": _count(s.get("future")),
            **_dropped(s.get("dropped")),
            **_error_kind(s),
        }
        for sid, s in sorted(_dict(direct.get("sources")).items())
    }
    counts = _dict(draft.get("counts"))
    cap = draft.get("budget_cap")
    if out.get("draft") == "disabled":
        draft_status = "disabled"
    elif draft:
        draft_status = "budget_stopped" if draft.get("status") == "budget_stopped" else "ok"
    else:
        draft_status = "failed" if status == "failed" else "not_run"
    return {
        "job": "newsroom-pipeline",
        "event": "run_summary",
        "today": out.get("today"),
        "status": status,
        "auto_publish": 1 if out.get("auto_publish") is True else 0,
        "intake": {
            "issues_seen": _count(intake_out.get("issues")),
            **{key: _count(intake_out.get(key)) for key in INTAKE_COUNTS},
        },
        "sources": sources,
        "sources_fetched": sum(s["fetched"] for s in sources.values()),
        "sources_with_items": sum(1 for s in sources.values() if s["fetched"] and s["parsed"] > 0),
        "direct_candidates_inserted": _count(direct.get("candidates_inserted")),
        "direct_setup_failed": 1 if direct.get("error") else 0,
        "draft": {
            "status": draft_status,
            "candidates": _count(draft.get("candidates")),
            "drafted": _count(draft.get("drafted")),
            "published": _count(counts.get("published")),
            "stored_draft": _count(counts.get("stored_draft")),
            "held": _count(counts.get("held_classification")) + _count(counts.get("gate_hold")),
            "rejected": _count(counts.get("rejected")) + _count(counts.get("gate_reject")),
            "gate_routes": {route: _count(counts.get(key)) for route, key in GATE_ROUTE_COUNTS.items()},
            # Stored for review by the duplicate check (ADR-0049): no gate route, so in neither held nor rejected (#523).
            "held_duplicate": _count(counts.get("held_duplicate")),
            # Still `new`, waiting for their abstract to appear somewhere open (ADR-0059): neither held nor rejected.
            "source_pending": _count(counts.get("source_pending")),
            # Dropped before drafting: a trial still under way or stopped without a conclusion (ADR-0060). Not a failure,
            # so in neither held nor rejected.
            "no_conclusion": _count(counts.get("no_conclusion")),
            "budget_stopped": _count(counts.get("budget_stopped")),
            "not_selected": _count(counts.get("not_selected")),
            "no_valid_short_title": _count(counts.get("no_valid_short_title")),
            "budget_cap": cap if cap in BUDGET_CAPS else "none",
            "drafts_today": _count(draft.get("drafts_today")),
        },
    }


def _summary_status(out: dict[str, Any]) -> str:
    if out.get("intake") == "disabled":
        return "disabled"
    if _dict(out.get("draft")).get("status") == "budget_stopped":
        return "budget_stopped"
    direct = _dict(out.get("direct"))
    return "partial" if _dict(out.get("intake")).get("invalid") or direct.get("error") or direct.get("failed") else "ok"


def _emit_summary(conn: Any, summary: dict[str, Any]) -> None:
    """Store the summary row and print the log line. Neither may stop the run: a failed insert is noted by the
    exception's type only."""
    try:
        record_run(conn, "summary", summary["status"], summary)
    except Exception as exc:
        summary = {**summary, "summary_row": f"not stored: {type(exc).__name__}"}
    print(json.dumps(summary, ensure_ascii=False, sort_keys=True), flush=True)


def run(
    conn: Any,
    *,
    flags: NewsroomFlags,
    today: date,
    poll: Callable[[], list[dict[str, Any]]],
    repo: str,
    fetcher: Fetcher,
    model_caller: Callable[[], tuple[ModelCaller, str]],
    revalidate_fn: Callable[[], Any] | None = None,
    registry: TaxonomyRegistry | None = None,
    collect: Collector | None = None,
    title_caller: Callable[[], ModelCaller] | None = None,
    now: datetime | None = None,
    trial_lookup: TrialLookup | None = None,
) -> dict[str, Any]:
    """Run every enabled stage, then store and print one numbers-only summary, also when a stage raised."""
    out: dict[str, Any] = {
        "job": "newsroom-pipeline",
        "today": today.isoformat(),
        "auto_publish": flags.auto_publish_enabled,
    }
    try:
        _run(
            conn,
            out,
            flags=flags,
            today=today,
            poll=poll,
            repo=repo,
            fetcher=fetcher,
            model_caller=model_caller,
            revalidate_fn=revalidate_fn,
            registry=registry,
            collect=collect,
            title_caller=title_caller,
            now=now,
            trial_lookup=trial_lookup,
        )
    except BaseException:
        _emit_summary(conn, run_summary(out, "failed"))
        raise
    out["summary"] = run_summary(out, _summary_status(out))
    _emit_summary(conn, out["summary"])
    return out


def _run(
    conn: Any,
    out: dict[str, Any],
    *,
    flags: NewsroomFlags,
    today: date,
    poll: Callable[[], list[dict[str, Any]]],
    repo: str,
    fetcher: Fetcher,
    model_caller: Callable[[], tuple[ModelCaller, str]],
    revalidate_fn: Callable[[], Any] | None,
    registry: TaxonomyRegistry | None,
    collect: Collector | None,
    title_caller: Callable[[], ModelCaller] | None = None,
    now: datetime | None = None,
    trial_lookup: TrialLookup | None = None,
) -> dict[str, Any]:
    reg = registry or load_registry()
    if not flags.collect_enabled:
        record_run(conn, "intake", "disabled", {"reason": "NEWSROOM_COLLECT_ENABLED is off"})
        out["intake"] = "disabled"
        return out
    intake_summary = intake(conn, poll(), repo, reg, now)
    record_run(
        conn,
        "intake",
        "partial" if intake_summary["invalid"] else "ok",
        intake_summary,
        processed=intake_summary["candidates_inserted"],
    )
    out["intake"] = intake_summary
    if collect is not None:
        try:
            direct = collect_direct(conn, collect, today, now)
        except Exception as exc:
            # The inbox path must keep working when the direct sources cannot even be set up.
            direct = {"error": f"{type(exc).__name__}: {exc}"[:500]}
        record_run(
            conn,
            "collect",
            "partial" if direct.get("error") or direct.get("failed") else "ok",
            {"direct_sources": direct},
            processed=int(direct.get("candidates_inserted") or 0),
        )
        out["direct"] = direct
    if not flags.draft_enabled:
        record_run(conn, "draft", "disabled", {"reason": "NEWSROOM_DRAFT_ENABLED is off"})
        out["draft"] = "disabled"
        return out
    caller, model_name = model_caller()
    spent = {"usd": 0.0, "drafts": 0}

    def tallying_caller(prompt: str, schema: dict[str, Any]) -> tuple[dict[str, Any], float]:
        # Count every paid call as it happens, so a run that fails later still charges the budget for it.
        result, cost = caller(prompt, schema)
        spent["usd"] += max(0.0, cost)
        spent["drafts"] += 1
        return result, cost

    titles: ModelCaller | None = None
    if title_caller is not None:
        raw_title_caller = title_caller()

        def charged_title_caller(prompt: str, schema: dict[str, Any]) -> tuple[dict[str, Any], float]:
            # Charged to the budget like a draft, but not a draft: the daily draft cap counts events, not titles.
            result, cost = raw_title_caller(prompt, schema)
            spent["usd"] += max(0.0, cost)
            return result, cost

        titles = charged_title_caller

    try:
        draft_summary = draft_and_gate(
            conn,
            today=today,
            fetcher=fetcher,
            model_caller=tallying_caller,
            model_name=model_name,
            flags=flags,
            registry=reg,
            revalidate_fn=revalidate_fn,
            title_caller=titles,
            trial_lookup=trial_lookup,
        )
    except Exception as exc:
        record_run(
            conn,
            "draft",
            "failed",
            {"spent_before_failure_usd": round(spent["usd"], 6)},
            drafts=spent["drafts"],
            cost=round(spent["usd"], 6),
            error=f"{type(exc).__name__}: {exc}"[:2000],
        )
        raise
    record_run(
        conn,
        "draft",
        "budget_stopped" if draft_summary["status"] == "budget_stopped" else "ok",
        draft_summary,
        # A dropped trial costs nothing, so it does not count toward the day's candidate cap (budget_for_today).
        processed=draft_summary["candidates"] - _count(draft_summary["counts"].get("no_conclusion")),
        drafts=draft_summary["drafted"],
        cost=draft_summary["estimated_cost_usd"],
    )
    out["draft"] = draft_summary
    return out


def main() -> int:
    url = os.environ.get(DATABASE_ENV)
    repo = os.environ.get(INBOX_REPO_ENV, "")
    if not url or "/" not in repo:
        print(f"{DATABASE_ENV} and {INBOX_REPO_ENV} (owner/name) are required", file=sys.stderr)
        return 2
    token = os.environ.get(INBOX_TOKEN_ENV) or None

    def anthropic_caller() -> tuple[ModelCaller, str]:
        from anthropic import Anthropic

        from newsroom.editorial import DEFAULT_DRAFT_MODEL

        return anthropic_draft_caller(Anthropic(), model=DEFAULT_DRAFT_MODEL), DEFAULT_DRAFT_MODEL

    def revalidate() -> None:
        from revalidate_site import revalidate_site

        revalidate_site()

    import psycopg

    # One execution per slot (#571): the lock sits on its own connection, apart from the run's.
    with try_run_lock(url, NEWSROOM_PIPELINE_LOCK) as acquired:
        if acquired is False:
            print(
                json.dumps(
                    {
                        "job": "newsroom-pipeline",
                        "event": "skipped",
                        "reason": "another newsroom-pipeline execution is running",
                    }
                ),
                flush=True,
            )
            return 0
        with psycopg.connect(url, autocommit=True) as conn:
            run(
                conn,
                flags=NewsroomFlags.from_env(),
                today=datetime.now(TAIPEI).date(),
                poll=lambda: poll_inbox_issues(repo, token=token, label=INBOX_LABEL),
                repo=repo,
                fetcher=default_fetcher,
                model_caller=anthropic_caller,
                revalidate_fn=revalidate,
                collect=collect_sources,
                title_caller=lambda: anthropic_caller()[0],
                trial_lookup=fetch_trial,
            )
    # run() printed the one numbers-only summary line. Titles, URLs and gate reasons stay in app.news_runs and on
    # /admin/newsroom/, never in the log (ADR-0048).
    return 0


if __name__ == "__main__":
    sys.exit(main())
