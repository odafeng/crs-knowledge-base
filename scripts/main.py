"""Main entry point: orchestrate Layer 1 → 2 → 3 pipeline."""

import argparse
import json
import os
import sys
from collections.abc import Callable, Sequence
from datetime import date, datetime

from anthropic import Anthropic

from classify import (
    MAX_REPAIR_ATTEMPTS,
    MAX_REPAIR_OUTAGES,
    RepairUnavailableError,
    can_repair,
    classify_all,
    repair_paper,
)
from commentary import CommentaryProposal, kb_papers, split_commentary, triage_commentary
from config import (
    ANTHROPIC_API_KEY,
    RELEVANCE_THRESHOLD,
    is_conference_season,
    load_kb_data,
    load_tracked_abstracts,
    load_tracked_dois,
    repair_retries,
    save_tracked_abstracts,
    save_tracked_dois,
    set_repair_retries,
    tracking_key,
)
from congress_abstracts import CongressAbstractError, load_congress_paper
from content_store import (
    DATABASE_ENV,
    check_run_lock,
    content_session,
    paper_watch_key,
    paper_watch_lock,
    require_writer_ready,
)
from create_issues import create_issues
from digest import accepted_digests, finish, picked, resubmit_command, skip_label
from fetch_pubmed import efetch, fetch_backfill, fetch_pubmed, resolve_dois
from fetch_rss import AllFeedsFailedError, fetch_rss
from news_writer import write_news_for_new
from notify_line import notify_papers
from paper_summary import run as run_summaries
from paper_summary import summarize_new
from provenance import abstract_status, evaluate_commentary_gate, evaluate_paper_gate
from publish import AUTO_PUBLISH_TOPICS, KB, PublishError, publish_commentary, publish_paper
from revalidate_site import revalidate_site
from usage import USAGE


def deduplicate_candidates(candidates):
    """Remove duplicates across sources (prefer PubMed > RSS) while unioning cross-specialty domains."""
    seen = {}
    source_priority = {"pubmed": 0, "pubmed_supplement": 0, "rss": 1, "journal": 1}

    def _collect_domains(item: dict) -> list[str]:
        found: list[str] = []
        if item.get("primary_domain"):
            found.append(item["primary_domain"])
        for sec in item.get("secondary_domains") or []:
            if sec and sec not in found:
                found.append(sec)
        return found

    for c in candidates:
        key = c.get("doi") or c.get("pmid") or c.get("title", "")
        if not key:
            continue
        priority = source_priority.get(c.get("source", ""), 2)
        if key not in seen:
            seen[key] = c
            continue
        existing = seen[key]
        existing_priority = source_priority.get(existing.get("source", ""), 2)
        winner, loser = (c, existing) if priority < existing_priority else (existing, c)
        merged_domains = _collect_domains(winner)
        for d in _collect_domains(loser):
            if d not in merged_domains:
                merged_domains.append(d)
        if merged_domains:
            winner = dict(winner)
            winner["primary_domain"] = merged_domains[0]
            winner["secondary_domains"] = merged_domains[1:]
        seen[key] = winner

    return list(seen.values())


def triage_all_commentary(commentary: list[dict], dry_run: bool) -> list[tuple[dict, CommentaryProposal | None]]:
    """Lightweight triage for editorials/letters/comments/news (no full agent)."""
    if not commentary:
        return []
    if dry_run or not ANTHROPIC_API_KEY:
        print(f"[Commentary] Skipping triage of {len(commentary)} commentary item(s) (dry run or no API key)")
        return []
    client = Anthropic(api_key=ANTHROPIC_API_KEY)
    kb = kb_papers(load_kb_data())
    results = []
    for c in commentary:
        print(f"[Commentary] {c.get('title', '')[:70]}")
        proposal = triage_commentary(client, c, kb, resolve_dois)
        target = proposal.target_id if proposal else None
        print(f"  → {target or 'no KB trial (tracked only)'}")
        results.append((c, proposal))
    return results


class PublishedEarlierError(Exception):
    """The paper is already in the KB: an earlier run published it, then failed before recording it as tracked."""


def _refuse_if_published(paper: dict, kb: KB) -> None:
    doi = (paper.get("doi") or "").lower()
    if not doi:
        return
    for block in kb.load().values():
        for p in block.get("papers", []):
            if (p.get("doi") or "").lower() == doi:
                raise PublishedEarlierError(f"{p['id']} already has DOI {paper['doi']}")


def publish_or_hold(
    classified: list[dict],
    today: str,
    dry_run: bool,
    *,
    max_repairs: int = MAX_REPAIR_ATTEMPTS,
    backfill: bool = False,
    on_settled: Callable[[dict], None] | None = None,
) -> tuple[list[dict], list[dict]]:
    """Publish papers that pass the provenance gate, auto-repairing fixable failures up to max_repairs (ADR-0029).
    backfill marks them as filling a thin specialty, not new (K19).

    A paper an earlier run already published (#570) is in neither list: it is not published or announced again, and
    the run still records it as tracked.

    Neither is a paper whose repair API call failed for a transient reason (#578): it is marked "repair_retry", left
    untracked so the next run tries it again, and held once that has happened in MAX_REPAIR_OUTAGES runs. A paper whose
    classification API call failed that way (#581, "classify_outage") goes the same way, with the same count.

    on_settled is called with each paper once its "publish_status" is set, after its publish has committed, so the
    caller can save progress (#574). A paper whose publish raises never gets there."""
    published, held = [], []
    writer_ready = False  # checked once, right before the run's first publish (#579)
    client: Anthropic | None = None
    retries: dict[str, int] | None = None  # read from the tracked state on the first outage
    for paper in classified:
        reasons: list[str] = []
        ok = False
        earlier: str | None = None
        unclassified = bool(paper.get("classify_outage"))  # nothing to gate or repair (#581)
        outage = unclassified
        for attempt in range(0 if unclassified else max_repairs + 1):
            reasons = evaluate_paper_gate(paper, AUTO_PUBLISH_TOPICS).reasons
            if not reasons and not dry_run:
                if not writer_ready:
                    # A writer in the wrong mode fails the run here, before anything is published, instead of failing
                    # every paper with a PublishError that holds it for good (#579).
                    require_writer_ready()
                    writer_ready = True
                try:
                    target = paper.get("doi") or f"pmid:{paper.get('pmid')}"
                    with content_session("publish_paper", target, key=paper_watch_key(target)) as session:
                        if session.done is None:
                            _refuse_if_published(paper, session.kb or KB())
                            entry = publish_paper(paper, "auto", today, **session.kb_args, backfill=backfill)
                            session.record(f"publish {entry['id']} ({entry['file']})")
                            paper["kb_id"] = entry["id"]
                    earlier = session.done
                    print(f"  [Publish] {session.done or session.summary}")
                    ok = True
                    break
                except PublishedEarlierError as e:
                    earlier = str(e)
                    break
                except PublishError as e:
                    reasons = e.reasons
            elif not reasons:
                ok = True
                break

            if attempt >= max_repairs or dry_run or not ANTHROPIC_API_KEY or not can_repair(paper, AUTO_PUBLISH_TOPICS):
                break

            if client is None:
                client = Anthropic(api_key=ANTHROPIC_API_KEY)
            title = paper.get("title", "")[:60]
            print(f"  [Repair] Attempt {attempt + 1}/{max_repairs} for {title}: {'; '.join(reasons)}")
            try:
                repaired = repair_paper(client, paper, reasons)
            except RepairUnavailableError:
                outage = True  # one outage per run: try again next run, not again now
                break
            if not repaired:
                break
            score = paper.get("ai_score")
            if isinstance(score, int) and score < RELEVANCE_THRESHOLD:
                reasons = [f"AI 重修後調降評分至 {score}/5（低於門檻 {RELEVANCE_THRESHOLD}）"]
                break

        if outage:
            if retries is None:
                retries = repair_retries(load_tracked_dois())
            paper["repair_outages"] = retries.get(tracking_key(paper) or "", 0) + 1
        if earlier is not None:
            print(f"  [Publish] Published by an earlier run, not announced again: {earlier}")
            paper["publish_status"] = "published_earlier"
        elif ok:
            paper["publish_status"] = "auto"
            published.append(paper)
        elif outage and paper["repair_outages"] < MAX_REPAIR_OUTAGES:
            title = paper.get("title", "")[:60]
            step = "Classify" if unclassified else "Repair"
            print(f"  [{step}] Retry next run ({paper['repair_outages']}/{MAX_REPAIR_OUTAGES}): {title}")
            paper["publish_status"] = "repair_retry"
        else:
            if unclassified:  # held and tracked as a parse failure is (#581)
                paper["ai_parse_failed"] = True
                reasons = evaluate_paper_gate(paper, AUTO_PUBLISH_TOPICS).reasons
                reasons.append(f"AI 分類 API 連續 {MAX_REPAIR_OUTAGES} 次執行都暫時失敗")
            elif outage:
                reasons = [*reasons, f"自動修正 API 連續 {MAX_REPAIR_OUTAGES} 次執行都暫時失敗"]
            paper["gate_reasons"] = reasons
            paper["publish_status"] = "held"
            held.append(paper)
        if on_settled is not None:
            on_settled(paper)
    return published, held


def _repair_retry_count(papers: list[dict]) -> int:
    """Papers left untracked this run because the repair (#578) or classification (#581) API was briefly unavailable."""
    return sum(p.get("publish_status") == "repair_retry" for p in papers)


def _repair_gave_up_count(held: list[dict]) -> int:
    """Held papers whose repair (#578) or classification (#581) API was briefly unavailable in MAX_REPAIR_OUTAGES runs."""
    return sum(p.get("repair_outages", 0) >= MAX_REPAIR_OUTAGES for p in held)


def publish_or_hold_commentary(
    triaged: list[tuple[dict, CommentaryProposal | None]], today: str, dry_run: bool
) -> list[CommentaryProposal]:
    """Publish commentary PubMed itself links to a KB trial; return the rest for review."""
    auto, held = [], []
    for paper, proposal in triaged:
        if not proposal or not proposal.target_id:
            continue
        gate = evaluate_commentary_gate(proposal, paper.get("abstract", ""))
        (auto if gate.passed else held).append(proposal)
    if auto and not dry_run:
        require_writer_ready()  # as for papers (#579): fail the run, do not send the commentary to review
        try:
            items = [(p.target_id, p.to_entry(today)) for p in auto]
            with content_session("publish_commentary", ",".join(sorted({t for t, _ in items}))) as session:
                if session.done is None:
                    changed = publish_commentary(items, "auto", today, **session.kb_args)
                    session.record(f"commentary on {', '.join(changed) or 'nothing new'}")
            print(f"  [Publish] {session.done or session.summary}")
            revalidate_site()
        except PublishError as e:
            print(f"  [WARN] Commentary publish failed, sending to review: {e}", file=sys.stderr)
            held += auto
    return held


def _is_settled(paper: dict) -> bool:
    """Whether this run is done with a paper: its publish or hold is decided, or it scored under the threshold."""
    if paper.get("publish_status"):
        return paper["publish_status"] != "repair_retry"
    if paper.get("ai_parse_failed") or paper.get("classify_outage"):
        return False  # publish_or_hold decides
    score = paper.get("ai_score")
    return score is not None and score < RELEVANCE_THRESHOLD


def save_progress(
    papers: list[dict], today: str, triaged: Sequence[tuple[dict, CommentaryProposal | None]] = ()
) -> None:
    """Track what the run has finished with so far, so a re-run after an interruption does not classify it again (#574).

    Papers not settled yet are left out: one waiting for its publish must not be tracked before it, and an outage
    (#578, #581) is counted by update_tracking at the end of the run only. Never called in a dry run.

    A failed write (a lost run lock included) is only a warning: the papers already published still get their summary,
    news and notification, and update_tracking writes everything again at the end, failing the run if it cannot."""
    settled = [p for p in papers if _is_settled(p)]
    accepted = [(c, proposal) for c, proposal in triaged if proposal is not None]
    if not settled and not accepted:
        return
    try:
        _write_tracking(settled, accepted, today)
    except Exception as e:  # the type only: a database error can quote the host and user
        print(f"  [WARN] Progress not saved, the end of the run tries again ({type(e).__name__})", file=sys.stderr)


def update_tracking(research: list[dict], triaged: list[tuple[dict, CommentaryProposal | None]], today: str) -> None:
    """The run's last tracking write: every processed candidate, whatever save_progress has saved already (#574)."""
    _write_tracking(research, triaged, today)
    print("\n[Pipeline] Updated tracking files.")


def _write_tracking(
    research: list[dict], triaged: Sequence[tuple[dict, CommentaryProposal | None]], today: str
) -> None:
    """Record every processed candidate so it is not fetched and classified again.

    Low-score papers are recorded too (with their score); previously only score ≥4
    and parse failures were, so the rest were re-classified on every run in the
    search window. Unclassified papers (no API key) are not recorded.

    A paper whose repair API was briefly unavailable (#578) is not recorded either; its outage count is saved in the
    same write instead, and cleared once the paper is recorded. So is one whose classification API was (#581).
    """
    tracked_dois = load_tracked_dois()
    tracked_abstracts = load_tracked_abstracts()
    retries = repair_retries(tracked_dois)

    def record(c: dict, extra: dict) -> None:
        entry = {"topic": c.get("topic", ""), "added": today, **extra}
        if c.get("pmid"):
            entry["pmid"] = c["pmid"]
        # Keyed by DOI, or by PMID for the papers PubMed lists without one; those were
        # never recorded before and were re-classified on every run.
        key = tracking_key(c)
        if key:
            tracked_dois[key] = entry
            retries.pop(key, None)
        if c.get("abstract_id"):
            tracked_abstracts[c["abstract_id"]] = entry

    for c in research:
        if c.get("publish_status") == "repair_retry":
            key = tracking_key(c)
            if key:
                retries[key] = c["repair_outages"]
            continue
        if c.get("ai_score") is not None or c.get("ai_parse_failed"):
            record(c, {"score": c.get("ai_score")})
    for c, proposal in triaged:
        if proposal is None:
            # The model declined; leave it untracked so the next run retries it.
            print(f"  [Commentary] Not tracked (declined, will retry): {c.get('title', '')[:60]}")
            continue
        record(c, {"kind": "commentary", "target": proposal.target_id})

    check_run_lock()  # a run that lost its lock must not record papers an overlapping run may be handling (#570)
    set_repair_retries(tracked_dois, retries)  # saved with the tracked papers, in the same write (#578)
    save_tracked_dois(tracked_dois)
    save_tracked_abstracts(tracked_abstracts)


# Every paper _classified_for_review has left without an issue in this run (#581), as {"flag", "id", "topic"}: the
# review flag, the PMID or DOI it takes, and the topic. Each run clears it where it starts; review_picks counts what
# one digest adds to it, so review_requested keeps its return value.
_REVIEW_OUTAGES: list[dict] = []


def _classified_for_review(papers: list[dict], flag: str, announce: bool = True) -> list[dict]:
    """The papers a maintainer's review request can open an issue for.

    One the classification API could not reach (#581) gets no issue: it is not a parse failure, and update_tracking
    leaves its tracking as it was, so asking again classifies it again. How many were skipped is printed when any
    were, with the flag (`--review` or `--review-doi`) that sends them again, unless `announce` is False: a digest
    prints its own count once it knows whether it will be read again."""
    skipped = [p for p in papers if p.get("classify_outage")]
    key = "pmid" if flag == "--review" else "doi"
    _REVIEW_OUTAGES.extend({"flag": flag, "id": p[key], "topic": p["topic"]} for p in skipped)
    for p in skipped:
        print(f"[Review] AI classification API unavailable, no issue opened; ask again: {p.get('title', '')[:60]}")
    if skipped and announce:
        print(f"[Review] skipped (transient API failure), resubmit with {flag}: {len(skipped)}")
    return [p for p in papers if not p.get("classify_outage")]


@paper_watch_lock()  # one run at a time, through its tracking write (#570)
def review_requested(pmids: list[str], topic: str, dry_run: bool = False, in_digest: bool = False) -> int:
    """Classify papers the maintainer names and open a review issue for each, whatever the score (#214).

    The scan never revisits a tracked paper, so this is the way back for one whose review
    issue failed to open, or one that scored under the threshold but belongs on the site.
    Nothing is published without review. Returns how many review issues were opened.
    `in_digest`: called by review_picks for one topic of a digest, which keeps the run's outages and reports them.
    """
    if not in_digest:
        _REVIEW_OUTAGES.clear()
    papers = efetch(pmids)
    missing = set(pmids) - {p["pmid"] for p in papers}
    if missing:
        print(f"[Review] Not found on PubMed: {', '.join(sorted(missing))}", file=sys.stderr)
    for p in papers:
        p.update(topic=topic, source="pubmed", maintainer_requested=True)
        p["abstract_status"] = abstract_status(p.get("abstract", ""))

    classify_all(papers, dry_run=dry_run)  # fills in each paper's score and entry in place
    for p in papers:
        score = p.get("ai_score")
        p["gate_reasons"] = [
            f"維護者指定送審（AI 評分 {score if score is not None else '—'}/5）",
            *evaluate_paper_gate(p, AUTO_PUBLISH_TOPICS).reasons,
        ]
    opened = create_issues(_classified_for_review(papers, "--review", announce=not in_digest), dry_run=dry_run)
    if not dry_run:
        # A paper whose issue did not open keeps its tracking as it was (#574)
        update_tracking([p for p in papers if not p.get("issue_failed")], [], date.today().isoformat())
    USAGE.report()
    return opened


@paper_watch_lock()  # one run at a time, through its tracking write (#570)
def review_dois(dois: list[str], topic: str, dry_run: bool = False) -> int:
    """Classify congress abstracts the maintainer names and open a held review issue for each.

    Same gate as ``review_requested``: classification and provenance both run, and nothing is
    published. The abstract checked by the gate is the file under data/congress-abstracts/,
    not a publisher page. Every candidate is marked as a conference abstract.
    """
    _REVIEW_OUTAGES.clear()
    papers = []
    for doi in dois:
        paper = load_congress_paper(doi)
        paper.update(topic=topic, maintainer_requested=True)
        paper["abstract_status"] = abstract_status(paper.get("abstract", ""))
        papers.append(paper)

    classify_all(papers, dry_run=dry_run)  # fills in each paper's score and entry in place
    for paper in papers:
        score = paper.get("ai_score")
        paper["gate_reasons"] = [
            f"會議摘要（非同儕審查全文），維護者指定送審（AI 評分 {score if score is not None else '—'}/5）",
            *evaluate_paper_gate(paper, AUTO_PUBLISH_TOPICS).reasons,
        ]
    opened = create_issues(_classified_for_review(papers, "--review-doi"), dry_run=dry_run)
    if not dry_run:
        # A paper whose issue did not open keeps its tracking as it was (#574)
        update_tracking([p for p in papers if not p.get("issue_failed")], [], date.today().isoformat())
    USAGE.report()
    return opened


def review_picks(dry_run: bool = False, outages: list[dict] | None = None) -> bool:
    """Send the papers ticked on accepted digest issues to review (#218). Returns False if anything failed.

    A digest that fails keeps its label, so the next run tries it again. Picks of a finished digest that the
    classification API could not reach (#581) are listed in its closing comment and added to `outages`, for the
    run summary; a failed digest's are not, since the next run sends them again.
    """
    _REVIEW_OUTAGES.clear()
    digests = accepted_digests()
    if digests is None:
        print("[Digest] Could not list digest issues", file=sys.stderr)
        return False
    ok = True
    for issue in digests:
        picks = picked(issue["body"] or "")
        sent = sum(len(pmids) for pmids in picks.values())
        print(f"[Digest] #{issue['number']}: {sent} paper(s) ticked")
        start = len(_REVIEW_OUTAGES)
        try:
            opened = sum(
                review_requested(pmids, topic, dry_run=dry_run, in_digest=True) for topic, pmids in picks.items()
            )
        except Exception as e:  # one digest's failure should not stop the scan or the other digests
            print(f"[Digest] #{issue['number']} failed, will retry next run: {e}", file=sys.stderr)
            if len(_REVIEW_OUTAGES) > start:
                print(
                    f"[Review] skipped (transient API failure) in failed digest: {len(_REVIEW_OUTAGES) - start};"
                    " digest will be resent automatically next round, no manual action needed"
                )
            ok = False
            continue
        skipped = _REVIEW_OUTAGES[start:]
        if skipped:
            print(f"[Review] skipped (transient API failure), resubmit with --review: {len(skipped)}")
        if outages is not None:
            outages.extend(skipped)
        if not dry_run:
            finish(issue["number"], sent, opened, skipped)
    return ok


def _print_review_outages(skipped: Sequence[dict]) -> None:
    """Digest picks the classification API could not reach this run (#581), printed with every way the run ends,
    each with the command that sends it to review again."""
    if skipped:
        print(f"[Pipeline] {len(skipped)} skipped (transient API failure), no issue opened, rerun --review")
    for skip in skipped:
        print(f"  [Resubmit] {skip_label(skip)} ({skip['topic']}): {resubmit_command(skip)}")


@paper_watch_lock()  # one run at a time, from reading the tracked state to writing it (#570)
def run_pipeline(topic=None, dry_run=False, daily_mode=False, bootstrap=False, reldate=None, review_outages=()):
    """Run the full paper-watch pipeline.

    Sources: PubMed (primary) + RSS feeds (supplementary).
    During conference season: also searches JCO/AnnOncol/DCR meeting abstract supplements.

    bootstrap: if True, use a 730-day PubMed window to seed a new topic.
    reldate: a one-off wider PubMed window in days, to catch papers an earlier query missed.
    review_outages: digest picks review_picks left without an issue before this scan, listed with the summary.
    """
    # In daily mode (conference cron), check if we're in conference season
    if daily_mode:
        in_season, conf_name = is_conference_season()
        if not in_season:
            print("[Pipeline] Not in conference season. Skipping daily scan.")
            _print_review_outages(review_outages)
            return False
        print(f"[Pipeline] Conference season active: {conf_name}")

    reldate = reldate or (730 if bootstrap else None)

    print(f"[Pipeline] Starting paper-watch — {datetime.now().isoformat()}")
    print(f"  Topic filter: {topic or 'all'}")
    print(f"  Dry run: {dry_run}")
    if reldate:
        print(f"  PubMed window: {reldate} days")
    print()

    # Layer 1: Fetch from PubMed + RSS
    candidates = []

    pubmed_kwargs = {"topic": topic, "dry_run": False}
    if reldate:
        pubmed_kwargs["reldate"] = reldate
    pubmed_results = fetch_pubmed(**pubmed_kwargs)
    candidates.extend(pubmed_results)
    print()

    # Journal feeds (via PubMed). A total outage is reported at the end so the
    # workflow turns red, but we still process the PubMed papers we already have.
    journal_outage = False
    try:
        rss_results = fetch_rss(topic=topic, dry_run=False)
        candidates.extend(rss_results)
    except AllFeedsFailedError as e:
        print(f"[Pipeline] ERROR: {e}", file=sys.stderr)
        journal_outage = True
    print()

    # Deduplicate
    candidates = deduplicate_candidates(candidates)
    print(f"[Pipeline] Total unique candidates: {len(candidates)}")

    if not candidates:
        print("[Pipeline] No new papers found. Done.")
        _print_review_outages(review_outages)
        return journal_outage

    today_str = date.today().isoformat()
    for c in candidates:
        c["abstract_status"] = abstract_status(c.get("abstract", ""))
    research, commentary = split_commentary(candidates)
    print(f"[Pipeline] {len(research)} research, {len(commentary)} commentary")

    # Commentary: lightweight triage. Items PubMed links to a KB trial pass the gate
    # and auto-publish; unverified items are skipped without opening review issues (ADR-0029).
    triaged = triage_all_commentary(commentary, dry_run)
    held_commentary = publish_or_hold_commentary(triaged, today_str, dry_run)
    if held_commentary:
        print(f"[Commentary] Skipped {len(held_commentary)} unverified commentary item(s) (auto-review mode)")
    if not dry_run:
        save_progress([], today_str, triaged)
    on_paper = None if dry_run else lambda paper: save_progress([paper], today_str)

    # Layer 2: AI classification with topic-specific sub-agents
    print()
    classified = classify_all(research, dry_run=dry_run, on_result=on_paper)
    print(f"[Pipeline] Papers passing relevance threshold: {len(classified)}")
    near_miss = [p for p in research if p.get("ai_score") == RELEVANCE_THRESHOLD - 1]
    if near_miss:
        print(f"[Pipeline] Skipped {len(near_miss)} score-{RELEVANCE_THRESHOLD - 1} paper(s) (no digest issue)")

    if classified:
        # Layer 3: papers passing the provenance gate (including up to 2 AI self-repair
        # passes) publish automatically; anything still unpublishable is logged and skipped (ADR-0029).
        published, held = publish_or_hold(classified, today_str, dry_run, on_settled=on_paper)
        earlier = sum(p.get("publish_status") == "published_earlier" for p in classified)
        print(
            f"\n[Pipeline] {len(published)} published, {len(held)} skipped after auto-review,"
            f" {earlier} published earlier, {_repair_retry_count(classified)} transient API failure, retry next run,"
            f" {_repair_gave_up_count(held)} held after {MAX_REPAIR_OUTAGES} transient API failures"
        )
        _print_review_outages(review_outages)
        for skipped in held:
            reasons = "; ".join(skipped.get("gate_reasons") or [])
            print(f"  [Skip] {skipped.get('title', '')[:80]} — {reasons}")
        if not dry_run and published:  # summary (I2 #191), auto news (K2 #252), and cache purge (K3 #253)
            summarize_new([p["kb_id"] for p in published if p.get("kb_id")])
            write_news_for_new(published, today=today_str)
            revalidate_site()

        # LINE notification for published high-relevance papers
        if published:
            print()
            notify_papers(published, dry_run=dry_run)
    else:
        print("[Pipeline] No high-relevance papers.")
        _print_review_outages(review_outages)

    if not dry_run:
        update_tracking(research, triaged, today_str)

    USAGE.report()

    print(f"\n[Pipeline] Done — {datetime.now().isoformat()}")
    return journal_outage


BACKFILL_BATCH = 10


@paper_watch_lock()  # one run at a time, from reading the tracked state to writing it (#570)
def run_backfill(topic: str, add: int, since_year: int, max_candidates: int, dry_run: bool = False) -> int:
    """Fill a thin specialty with up to `add` older papers (K19, ADR-0041). Same classifier, threshold and gate as the
    daily scan, but candidates are guidelines, trials and meta-analyses from since_year on, and what passes is
    published as backfill: no news story, no LINE message, never in the daily pick, feeds or new-papers lists.
    Candidates are classified BACKFILL_BATCH at a time and the run stops once `add` are published, so the cost
    follows the papers it needs, not the size of the search. Returns how many it published."""
    today_str = date.today().isoformat()
    print(f"[Backfill] {topic}: up to {add} paper(s) from {since_year}, at most {max_candidates} candidate(s)")
    candidates = fetch_backfill(topic, since_year, max_candidates, until=date.today().strftime("%Y/%m/%d"))
    for c in candidates:
        c["abstract_status"] = abstract_status(c.get("abstract", ""))
    research, _commentary = split_commentary(candidates)  # commentary needs a KB trial to hang on; not backfill
    published: list[dict] = []
    earlier = retry = gave_up = 0
    seen: list[dict] = []
    on_paper = None if dry_run else lambda paper: save_progress([paper], today_str)
    for start in range(0, len(research), BACKFILL_BATCH):
        if len(published) >= add:
            break
        batch = research[start : start + BACKFILL_BATCH]
        seen += batch
        classified = classify_all(batch, dry_run=dry_run, on_result=on_paper)
        room = add - len(published)
        # A paper the API could not classify (#581) takes no room; it is counted and retried next run
        unclassified = [p for p in classified if p.get("classify_outage")]
        scored = [p for p in classified if not p.get("classify_outage")]
        ranked = sorted(scored, key=lambda p: -(p.get("ai_score") or 0))[:room] + unclassified
        done, held = publish_or_hold(ranked, today_str, dry_run, backfill=True, on_settled=on_paper)
        published += done
        earlier += sum(p.get("publish_status") == "published_earlier" for p in ranked)
        retry += _repair_retry_count(ranked)
        gave_up += _repair_gave_up_count(held)
        for skipped in held:
            print(f"  [Skip] {skipped.get('title', '')[:80]} — {'; '.join(skipped.get('gate_reasons') or [])}")
    print(
        f"[Backfill] {topic}: {len(published)} published, {earlier} published earlier,"
        f" {retry} transient API failure, retry next run,"
        f" {gave_up} held after {MAX_REPAIR_OUTAGES} transient API failures, from {len(seen)} classified"
    )
    if not dry_run:
        if published:
            summarize_new([p["kb_id"] for p in published if p.get("kb_id")])
            fill_domains()
            revalidate_site()
        update_tracking(seen, [], today_str)
    USAGE.report()
    return len(published)


def summarize_missing(dry_run: bool = False) -> int:
    """Write the Chinese summary of every paper with a DOI that has none (I6 #469).

    Papers published from an accepted review issue went through the content-requests job, which did not summarise
    them until #469, so the site listed them with their English title and result. paper_summary's number check
    still decides what is kept; what it refuses is reported, not retried."""
    url = os.environ.get(DATABASE_ENV)
    if not url or not ANTHROPIC_API_KEY:
        print(f"[Summary] {DATABASE_ENV} and ANTHROPIC_API_KEY are required", file=sys.stderr)
        return 1
    report = run_summaries(url, dry_run=dry_run)
    print(json.dumps({"job": "summarize-missing", **report}, ensure_ascii=False))
    if report["written"] and not dry_run:
        from display_title import fill_new  # imports paper_summary, so not at the top

        fill_new("paper", report["written"])
        revalidate_site()
    return 0


def fill_domains() -> None:
    """Give the new papers their specialty domains now, instead of at the next deploy (ADR-0030)."""
    import os

    import psycopg

    from taxonomy_backfill import DATABASE_ENV, fill_missing
    from taxonomy_registry import load_registry

    url = os.environ.get(DATABASE_ENV)
    if not url:
        return
    try:
        with psycopg.connect(url) as conn:
            print(f"[Backfill] domains: {fill_missing(conn, load_registry())}")
    except Exception as e:  # the papers are published either way; the next deploy fills what this missed
        print(f"[Backfill] WARN: domains not filled: {e}", file=sys.stderr)


def build_parser() -> argparse.ArgumentParser:
    """The command line; digest.resubmit_command writes commands for it (#581)."""
    parser = argparse.ArgumentParser(
        description="Seminar Hegemon Paper Watch Pipeline",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py --dry-run                            # Full pipeline, print only
  python main.py --topic mCRC-BRAF-V600E              # Single topic
  python main.py --daily                              # Conference-season aware daily scan
  python main.py --bootstrap --topic generic-CRS      # Seed new topic with 2-year history
  python main.py --reldate 60 --topic generic-CRS     # One-off catch-up over the last 60 days
  python main.py --review 42811047 --topic generic-CRS  # Send a tracked paper to review again
  python main.py --review-doi 10.1016/j.annonc.2026.08.1044 --topic mCRC-RAS-wt  # Congress abstract
  python main.py --backfill 12 --topic endoscopy       # Fill a thin specialty with up to 12 older papers
  python main.py --summarize-missing                   # Chinese summaries for papers that have none
        """,
    )
    parser.add_argument("--topic", help="Single topic to process (default: all)")
    parser.add_argument("--dry-run", action="store_true", help="Don't create issues or update tracking")
    parser.add_argument("--daily", action="store_true", help="Daily mode: only run during conference season")
    parser.add_argument("--bootstrap", action="store_true", help="Seed a new topic with 2-year PubMed history")
    parser.add_argument("--reldate", type=int, help="PubMed window in days for a one-off catch-up scan")
    parser.add_argument(
        "--review", nargs="+", metavar="PMID", help="Classify these papers and open a review issue for each"
    )
    parser.add_argument(
        "--review-doi",
        nargs="+",
        metavar="DOI",
        help="Classify congress abstracts (Crossref metadata + data/congress-abstracts file) and open a review issue",
    )
    parser.add_argument(
        "--backfill", type=int, metavar="N", help="Publish up to N older papers in --topic as backfill (not news)"
    )
    parser.add_argument("--since", type=int, help="--backfill: earliest publication year (default: 5 years back)")
    parser.add_argument("--max-candidates", type=int, help="--backfill: most candidates to classify (default: 4 x N)")
    parser.add_argument(
        "--summarize-missing",
        action="store_true",
        help="Write the Chinese summary of every paper with a DOI that has none, then stop",
    )
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()

    if args.summarize_missing:
        sys.exit(summarize_missing(dry_run=args.dry_run))

    if args.backfill:
        if not args.topic:
            parser.error("--backfill needs --topic")
        since = args.since or date.today().year - 5
        run_backfill(args.topic, args.backfill, since, args.max_candidates or 4 * args.backfill, dry_run=args.dry_run)
        return

    if args.review and args.review_doi:
        parser.error("pass either --review or --review-doi")
    if args.review_doi:
        if not args.topic:
            parser.error("--review-doi needs --topic")
        try:
            review_dois(args.review_doi, args.topic, dry_run=args.dry_run)
        except CongressAbstractError as exc:
            print(f"[Review] {exc}", file=sys.stderr)
            sys.exit(1)
        return

    if args.review:
        if not args.topic:
            parser.error("--review needs --topic")
        review_requested(args.review, args.topic, dry_run=args.dry_run)
        return

    # Before the scan, which returns early outside conference season on --daily days
    review_outages: list[dict] = []
    picks_ok = review_picks(dry_run=args.dry_run, outages=review_outages)
    journal_outage = run_pipeline(
        topic=args.topic,
        dry_run=args.dry_run,
        daily_mode=args.daily,
        bootstrap=args.bootstrap,
        reldate=args.reldate,
        review_outages=review_outages,
    )

    # Fail loudly if every journal feed errored — never silently green again.
    if journal_outage:
        print("[Pipeline] Exiting non-zero: all journal feeds failed.", file=sys.stderr)
    if not picks_ok:
        print("[Pipeline] Exiting non-zero: a digest's picks were not sent to review.", file=sys.stderr)
    if journal_outage or not picks_ok:
        sys.exit(1)


if __name__ == "__main__":
    main()
