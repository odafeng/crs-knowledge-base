"""Editorial source verification, ranking, structured Traditional Chinese draft writer, and budget caps (N3 #288, ADR-0031).

Security & isolation invariants:
- Every external candidate (including ChatGPT News Radar intake) MUST have its primary URL re-fetched
  by our backend before drafting; external summaries are never trusted as factual evidence.
- Draft writer runs with zero DB-write, GitHub, or notification privileges (pure LLM/schema stage).
- Domain classification is validated strictly against contracts/taxonomy.json (Central Topic Registry):
  unknown domain hints or low-confidence cross-domain items route to manual classification hold instead
  of falling back to generic-CRS or inventing slugs.
- Hard caps: MONTHLY_BUDGET_USD = 20.0 (USD 15-20), MAX_DAILY_CANDIDATES = 10, MAX_DAILY_DRAFTS = 3.
- Leaves legacy scripts/news_writer.py 100% untouched.
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from html import unescape
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from config import CLASSIFY_MODEL, FALLBACK_BETA  # noqa: E402
from newsroom.abstract_sources import FetchedText, SourcePendingError  # noqa: E402
from newsroom.trial_conclusion import (  # noqa: E402
    NO_CONCLUSION,
    TrialLookup,
    TrialRecord,
    announces_ongoing_trial,
    find_nct,
    no_conclusion_reason,
    registry_nct,
)
from taxonomy_registry import TaxonomyError, TaxonomyRegistry, load_registry  # noqa: E402
from usage import PRICES  # noqa: E402

MONTHLY_BUDGET_USD = 20.0
MAX_DAILY_CANDIDATES = 10
MAX_DAILY_DRAFTS = 3
MIN_VERIFIED_TEXT_CHARS = 80
# The same model as Paper Watch, so both move together (#332).
DEFAULT_DRAFT_MODEL = CLASSIFY_MODEL
DRAFT_EFFORT = "medium"  # as for Paper Watch news stories (scripts/news_writer.py)
# Structured outputs reject these keywords; validate_draft_schema checks what matters in code.
_UNSUPPORTED_SCHEMA_KEYS = frozenset({"minLength", "maxLength", "minItems", "maxItems", "pattern"})

_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_STYLE_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_CRC_RE = re.compile(
    r"\b(colorectal|colon|rectal|anal|mcrc|crc|tme|tatme|cme|eras|esd|emr|eftr|lars|ibd|crohn|diverticulitis|hemorrhoid|fistula)\b"
    r"|大腸|直腸|結腸|肛門|內視鏡|造口|吻合|骨盆底",
    re.IGNORECASE,
)

DRAFT_TOOL_SCHEMA: dict[str, Any] = {
    "name": "submit_event_brief",
    "description": "Submit a structured Traditional Chinese Newsroom event brief with claim-evidence mapping.",
    "input_schema": {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "headline",
            "what_happened",
            "why_it_matters",
            "clinical_relevance",
            "evidence_limitations",
            "primary_domain",
            "secondary_domains",
            "classification_confidence",
            "trial_news",
            "claims",
        ],
        "properties": {
            "headline": {"type": "string", "minLength": 6, "maxLength": 120},
            "what_happened": {"type": "string", "minLength": 20},
            "why_it_matters": {"type": "string", "minLength": 20},
            "clinical_relevance": {"type": "string", "minLength": 20},
            "evidence_limitations": {"type": "string", "minLength": 10},
            "primary_domain": {"type": "string"},
            "secondary_domains": {"type": "array", "items": {"type": "string"}},
            "classification_confidence": {"type": "string", "enum": ["high", "medium", "low"]},
            # Read only for a candidate whose trial the registry did not already settle (ADR-0060).
            "trial_news": {
                "type": "string",
                "enum": ["none", "ongoing", "stopped_without_conclusion"],
                "description": (
                    "ongoing：這則消息只是試驗規劃、獲准開始（IND／CTA）、登錄、啟動、收案、首位受試者給藥或收案完成，沒有任何結果。"
                    "stopped_without_conclusion：這則消息只是試驗提前終止或暫停，沒有結果，原因也不是無效或安全性。"
                    "none：其他所有情況，包括有任何研究結果，或監管機關對藥物的核准、認定、受理或給付決定。"
                ),
            },
            "claims": {
                "type": "array",
                "minItems": 1,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["claim_text", "evidence_quote", "source_url"],
                    "properties": {
                        "claim_text": {"type": "string", "minLength": 5},
                        "evidence_quote": {"type": "string", "minLength": 5},
                        "source_url": {"type": "string", "pattern": "^https://"},
                    },
                },
            },
        },
    },
}


@dataclass(frozen=True)
class EditorialWeights:
    crs_relevance: float = 3.0
    clinical_importance: float = 3.0
    recency: float = 2.0
    taiwan_relevance: float = 2.5
    source_quality: float = 2.0


@dataclass(frozen=True)
class VerifiedSource:
    ok: bool
    canonical_url: str
    verified_text: str = ""
    rejection_reason: str | None = None
    pending: bool = False  # nothing to verify against yet; try again later (ADR-0059)
    abstract_only: bool = False


@dataclass(frozen=True)
class DraftResult:
    ok: bool
    candidate_key: str
    status: str  # drafted | held_classification | rejected | no_conclusion | source_pending | budget_stopped
    draft: dict[str, Any] | None = None
    estimated_cost_usd: float = 0.0
    reason: str | None = None
    taiwan_trial: TrialRecord | None = None  # an unfinished trial kept because it recruits in Taiwan (ADR-0060)


@dataclass
class BudgetGuard:
    monthly_spent_usd: float = 0.0
    monthly_cap_usd: float = MONTHLY_BUDGET_USD
    daily_candidates_processed: int = 0
    max_daily_candidates: int = MAX_DAILY_CANDIDATES
    daily_drafts_created: int = 0
    max_daily_drafts: int = MAX_DAILY_DRAFTS
    stopped_reason: str | None = None
    # Which cap stopped the batch, from a fixed set, for the run summary the alerts read (ADR-0048).
    stopped_cap: str | None = None  # monthly | daily_candidates | daily_drafts

    def can_process_candidate(self) -> bool:
        if self.monthly_spent_usd >= self.monthly_cap_usd:
            self.stopped_cap = "monthly"
            self.stopped_reason = (
                f"monthly budget cap reached (${self.monthly_spent_usd:.2f} >= ${self.monthly_cap_usd:.2f})"
            )
            return False
        if self.daily_candidates_processed >= self.max_daily_candidates:
            self.stopped_cap = "daily_candidates"
            self.stopped_reason = (
                f"daily candidate cap reached ({self.daily_candidates_processed}/{self.max_daily_candidates})"
            )
            return False
        return True

    def can_draft(self) -> bool:
        if not self.can_process_candidate():
            return False
        if self.daily_drafts_created >= self.max_daily_drafts:
            self.stopped_cap = "daily_drafts"
            self.stopped_reason = f"daily draft cap reached ({self.daily_drafts_created}/{self.max_daily_drafts})"
            return False
        return True

    def record_candidate(self) -> None:
        self.daily_candidates_processed += 1

    def record_draft(self, cost_usd: float) -> None:
        self.daily_drafts_created += 1
        self.monthly_spent_usd += max(0.0, cost_usd)


@dataclass
class BatchRunReport:
    status: str  # ok | budget_stopped
    selected_count: int
    drafts: list[DraftResult] = field(default_factory=list)
    stopped_reason: str | None = None


def extract_plain_source_text(raw_bytes: bytes) -> str:
    text = raw_bytes.decode("utf-8", errors="replace")
    text = _SCRIPT_STYLE_RE.sub(" ", text)
    text = unescape(_TAG_RE.sub(" ", text))
    return re.sub(r"\s+", " ", text).strip()


type Fetcher = Callable[[str], bytes | FetchedText]


def source_plain_text(fetched: bytes | FetchedText) -> str:
    return extract_plain_source_text(fetched.body if isinstance(fetched, FetchedText) else fetched)


def verify_candidate_source(
    candidate: dict[str, Any],
    *,
    fetcher: Fetcher,
) -> VerifiedSource:
    """Re-fetch primary URL on the backend; never trust external candidate summaries."""
    url = str(candidate.get("canonical_url") or "").strip()
    if not url.startswith("https://"):
        return VerifiedSource(ok=False, canonical_url=url, rejection_reason="non-https canonical_url")
    try:
        raw = fetcher(url)
    except SourcePendingError as exc:
        return VerifiedSource(ok=False, canonical_url=url, rejection_reason=f"source pending: {exc}", pending=True)
    except Exception as exc:
        return VerifiedSource(ok=False, canonical_url=url, rejection_reason=f"primary source fetch failed: {exc}")
    plain = source_plain_text(raw)
    if len(plain) < MIN_VERIFIED_TEXT_CHARS:
        return VerifiedSource(
            ok=False,
            canonical_url=url,
            rejection_reason=f"primary source text too short ({len(plain)} chars < {MIN_VERIFIED_TEXT_CHARS})",
        )
    abstract_only = isinstance(raw, FetchedText) and raw.abstract_only
    return VerifiedSource(ok=True, canonical_url=url, verified_text=plain, abstract_only=abstract_only)


@dataclass(frozen=True)
class TrialScreen:
    """What ADR-0060 says about a candidate before it is drafted."""

    drop: str | None = None  # the reason, when its trial has no conclusion
    pending: str | None = None  # the registry or the source is not there yet; try again another day
    trial: TrialRecord | None = None
    settled: bool = False  # the registry decided, so the draft model's reading is not asked


def _stated_nct(candidate: dict[str, Any], text: str = "") -> str | None:
    """The candidate's NCT number: from its title, else its metadata, else the text of its source."""
    meta = json.dumps(candidate.get("raw_metadata") or {}, ensure_ascii=False, default=str)
    return find_nct(str(candidate.get("title") or ""), meta, text)


def _ongoing_trial(nct_id: str | None, lookup: TrialLookup) -> TrialScreen:
    """An announcement that a trial is under way: news only when the registry shows it recruiting in Taiwan."""
    try:
        trial = lookup(nct_id) if nct_id else None
    except Exception as exc:
        return TrialScreen(pending=f"trial registry: {exc}")
    if trial is not None and trial.recruits_in_taiwan:
        return TrialScreen(trial=trial, settled=True)
    return TrialScreen(drop=f"{NO_CONCLUSION}: {nct_id or 'no NCT number'}, announces an ongoing trial")


def screen_trial(candidate: dict[str, Any], *, lookup: TrialLookup, fetcher: Fetcher) -> TrialScreen:
    """Drop a trial without a conclusion before it costs a draft. The source is fetched here only when a title announces
    a trial and neither it nor the metadata names the NCT number."""
    url = str(candidate.get("canonical_url") or "").strip()
    title = str(candidate.get("title") or "")
    nct_id = registry_nct(url)
    if nct_id:
        try:
            trial = lookup(nct_id)
        except Exception as exc:
            return TrialScreen(pending=f"trial registry: {exc}")
        if trial is None:
            return TrialScreen()  # the source check then says what is wrong with the page
        return TrialScreen(drop=no_conclusion_reason(trial), trial=trial, settled=True)
    if not announces_ongoing_trial(title, url):
        return TrialScreen()
    nct_id = _stated_nct(candidate)
    if nct_id is None:
        source = verify_candidate_source(candidate, fetcher=fetcher)
        if source.pending:
            return TrialScreen(pending=source.rejection_reason)
        nct_id = find_nct(source.verified_text)
    return _ongoing_trial(nct_id, lookup)


def score_candidate(
    candidate: dict[str, Any],
    *,
    today: date,
    weights: EditorialWeights = EditorialWeights(),
) -> float:
    title = str(candidate.get("title") or "")
    text = f"{title} {candidate.get('verified_source_text') or ''}"
    crs_score = 1.0 if _CRC_RE.search(text) else 0.0

    importance_map = {
        "regulatory": 1.0,
        "safety": 1.0,
        "guideline": 0.95,
        "trial": 0.8,
        "device": 0.65,
        "society": 0.6,
        "clinical": 0.55,
    }
    importance = importance_map.get(str(candidate.get("event_type") or "clinical").lower(), 0.4)

    recency = 0.3
    raw_date = candidate.get("published_at") or candidate.get("event_date")
    if isinstance(raw_date, str) and len(raw_date) >= 10:
        try:
            age_days = max(0, (today - date.fromisoformat(raw_date[:10])).days)
            recency = max(0.0, 1.0 - (age_days / 30.0))
        except ValueError:
            recency = 0.3

    taiwan = 1.0 if str(candidate.get("geography") or "").lower() == "taiwan" else 0.0
    tier_map = {"tier1": 1.0, "tier2": 0.7, "tier3": 0.4}
    quality = tier_map.get(str(candidate.get("trust_tier") or "tier2").lower(), 0.5)

    return round(
        crs_score * weights.crs_relevance
        + importance * weights.clinical_importance
        + recency * weights.recency
        + taiwan * weights.taiwan_relevance
        + quality * weights.source_quality,
        4,
    )


def select_candidates(
    candidates: list[dict[str, Any]],
    *,
    today: date,
    max_candidates: int = MAX_DAILY_CANDIDATES,
    max_per_domain: int = 3,
    weights: EditorialWeights = EditorialWeights(),
) -> list[dict[str, Any]]:
    """Rank verified candidates with CRS filter, weighted scoring, and per-domain diversity cap."""
    scored: list[tuple[float, dict[str, Any]]] = []
    for c in candidates:
        s = score_candidate(c, today=today, weights=weights)
        if not _CRC_RE.search(f"{c.get('title', '')} {c.get('verified_source_text', '')}"):
            continue
        scored.append((s, c))

    scored.sort(key=lambda pair: (-pair[0], str(pair[1].get("dedup_key") or pair[1].get("canonical_url") or "")))

    selected: list[dict[str, Any]] = []
    domain_counts: dict[str, int] = {}
    for score_val, cand in scored:
        if len(selected) >= max_candidates:
            break
        dom = str(cand.get("primary_domain_hint") or "_unhinted")
        if domain_counts.get(dom, 0) >= max_per_domain:
            continue
        domain_counts[dom] = domain_counts.get(dom, 0) + 1
        selected.append({**cand, "editorial_score": score_val})
    return selected


def validate_draft_schema(
    draft: dict[str, Any],
    registry: TaxonomyRegistry,
) -> tuple[bool, bool, list[str]]:
    """Validate structured draft fields, claim-evidence mapping, and registry domains.

    Returns (schema_ok, needs_manual_classification, errors).
    """
    errors: list[str] = []
    for req_field in ("headline", "what_happened", "why_it_matters", "clinical_relevance", "evidence_limitations"):
        val = draft.get(req_field)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"missing non-empty {req_field}")

    claims = draft.get("claims")
    if not isinstance(claims, list) or len(claims) == 0:
        errors.append("claims must be a non-empty list")
    else:
        for idx, claim in enumerate(claims):
            if not isinstance(claim, dict):
                errors.append(f"claims[{idx}] must be an object")
                continue
            for cf in ("claim_text", "evidence_quote", "source_url"):
                if not isinstance(claim.get(cf), str) or not claim[cf].strip():
                    errors.append(f"claims[{idx}] missing {cf}")
            url = str(claim.get("source_url") or "")
            if url and not url.startswith("https://"):
                errors.append(f"claims[{idx}].source_url must start with https://")

    primary = str(draft.get("primary_domain") or "").strip()
    secondaries = draft.get("secondary_domains") or []
    confidence = str(draft.get("classification_confidence") or "low").lower()
    needs_manual = False

    if (
        not primary
        or primary not in registry.active_domain_slugs
        or not isinstance(secondaries, list)
        or any(s not in registry.active_domain_slugs for s in secondaries)
    ):
        needs_manual = True
    else:
        try:
            registry.validate_assignment(primary_domain=primary, secondary_domains=list(secondaries))
        except TaxonomyError:
            needs_manual = True

    if confidence == "low":
        needs_manual = True

    return len(errors) == 0, needs_manual, errors


def build_draft_prompt(candidate: dict[str, Any], verified_text: str, registry: TaxonomyRegistry) -> str:
    domains_desc = "\n".join(f"- {d.slug}: {d.label_zh} ({d.label_en}) — {d.description_zh}" for d in registry.domains)
    abstract_only = bool(candidate.get("abstract_only"))
    abstract_note = (
        "本篇只取得書目資料庫提供的摘要，不是全文；evidence_limitations 必須說明本文僅依摘要撰寫。\n"
        if abstract_only
        else ""
    )
    return (
        "你是 GutHub 大腸直腸外科每日情報編輯。請嚴格依據下方已由後端重新抓取的原始來源文字，"
        "使用繁體中文撰寫結構化臨床短訊，依指定的 JSON 格式回覆。\n"
        "絕對禁止引用原始來源文字以外的數字、療效宣稱、核准範圍或外部摘要。\n"
        "每一個關鍵陳述都必須在 claims 中附上原文逐字摘錄（evidence_quote）與 source_url。\n"
        f"{abstract_note}\n"
        f"## 八大專科領域清單（僅能從此清單選擇，不可自造 slug）\n{domains_desc}\n\n"
        f"## 候選事件\n"
        f"- 標題：{candidate.get('title', '')}\n"
        f"- 來源 URL：{candidate.get('canonical_url', '')}\n"
        f"- 類型：{candidate.get('event_type', 'clinical')}\n"
        f"- 地區：{candidate.get('geography', 'global')}\n"
        f"- 領域提示（僅供參考，須以研究核心問題判斷）：{candidate.get('primary_domain_hint') or '無'}\n\n"
        f"## 後端驗證之原始來源{'摘要' if abstract_only else '全文'}（節錄上限 12000 字元）\n{verified_text[:12000]}\n"
    )


type ModelCaller = Callable[[str, dict[str, Any]], tuple[dict[str, Any], float]]


def api_schema(schema: Any) -> Any:
    """The draft schema without the keywords structured outputs reject."""
    if isinstance(schema, dict):
        return {k: api_schema(v) for k, v in schema.items() if k not in _UNSUPPORTED_SCHEMA_KEYS}
    if isinstance(schema, list):
        return [api_schema(v) for v in schema]
    return schema


def estimate_cost_usd(response: Any, requested_model: str) -> float:
    """Price one response by the model that served it (a refusal fallback may differ), cache tokens included."""
    served = getattr(response, "model", None)
    p_in, p_out, p_write, p_read = PRICES.get(served if isinstance(served, str) else "", PRICES[requested_model])
    usage = getattr(response, "usage", None)

    def tokens(name: str) -> int:
        value = getattr(usage, name, 0)
        return value if isinstance(value, int) else 0

    cost = (
        tokens("input_tokens") * p_in
        + tokens("output_tokens") * p_out
        + tokens("cache_creation_input_tokens") * p_write
        + tokens("cache_read_input_tokens") * p_read
    ) / 1_000_000.0
    return round(cost, 6)


def anthropic_draft_caller(client: Any, *, model: str = DEFAULT_DRAFT_MODEL) -> ModelCaller:
    """Wrap an Anthropic SDK client into a pure ModelCaller returning (draft_dict, estimated_cost_usd).

    The model takes no forced tool choice, so the draft comes back as JSON output (as Paper Watch news does).
    A refused or truncated reply yields {}, which validate_draft_schema rejects; its cost is still returned.
    """

    def _call(prompt: str, tool_schema: dict[str, Any]) -> tuple[dict[str, Any], float]:
        resp = client.beta.messages.create(
            model=model,
            max_tokens=16000,
            output_config={
                "effort": DRAFT_EFFORT,
                "format": {"type": "json_schema", "schema": api_schema(tool_schema["input_schema"])},
            },
            messages=[{"role": "user", "content": prompt}],
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
        cost = estimate_cost_usd(resp, model)
        if getattr(resp, "stop_reason", None) != "end_turn":
            return {}, cost
        text = next((b.text for b in getattr(resp, "content", []) if getattr(b, "type", None) == "text"), "")
        try:
            draft = json.loads(text)
        except json.JSONDecodeError:
            return {}, cost
        return (draft if isinstance(draft, dict) else {}), cost

    return _call


def run_editorial_batch(
    candidates: list[dict[str, Any]],
    *,
    today: date,
    fetcher: Fetcher,
    model_caller: ModelCaller,
    budget: BudgetGuard,
    registry: TaxonomyRegistry | None = None,
    trial_lookup: TrialLookup | None = None,
) -> BatchRunReport:
    """Verify sources, rank, and draft up to daily/monthly caps with fail-closed classification holds.
    With `trial_lookup`, trials without a conclusion are dropped first (ADR-0060)."""
    reg = registry or load_registry()

    verified: list[dict[str, Any]] = []
    rejected_results: list[DraftResult] = []
    for cand in candidates:
        key = str(cand.get("dedup_key") or cand.get("canonical_url") or "")
        hint = cand.get("primary_domain_hint")
        screen = TrialScreen()
        if trial_lookup is not None:
            screen = screen_trial(cand, lookup=trial_lookup, fetcher=fetcher)
            if screen.drop or screen.pending:
                status = "no_conclusion" if screen.drop else "source_pending"
                rejected_results.append(
                    DraftResult(ok=False, candidate_key=key, status=status, reason=screen.drop or screen.pending)
                )
                continue
        # Unknown non-empty domain hints are preserved for audit, never coerced to generic-CRS.
        check = verify_candidate_source(cand, fetcher=fetcher)
        if not check.ok:
            status = "source_pending" if check.pending else "rejected"
            rejected_results.append(
                DraftResult(ok=False, candidate_key=key, status=status, reason=check.rejection_reason)
            )
            continue
        verified.append(
            {
                **cand,
                "verified_source_text": check.verified_text,
                "primary_domain_hint": hint,
                "abstract_only": check.abstract_only,
                "trial_screen": screen,
            }
        )

    selected = select_candidates(verified, today=today, max_candidates=budget.max_daily_candidates)
    results: list[DraftResult] = list(rejected_results)
    stopped = False

    for cand in selected:
        key = str(cand.get("dedup_key") or cand.get("canonical_url") or "")
        if not budget.can_draft():
            stopped = True
            results.append(
                DraftResult(ok=False, candidate_key=key, status="budget_stopped", reason=budget.stopped_reason)
            )
            break

        budget.record_candidate()
        prompt = build_draft_prompt(cand, cand["verified_source_text"], reg)
        draft_payload, cost_usd = model_caller(prompt, DRAFT_TOOL_SCHEMA)
        budget.record_draft(cost_usd)

        schema_ok, needs_manual, errors = validate_draft_schema(draft_payload, reg)
        if not schema_ok:
            results.append(
                DraftResult(
                    ok=False,
                    candidate_key=key,
                    status="rejected",
                    draft=draft_payload,
                    estimated_cost_usd=cost_usd,
                    reason="; ".join(errors),
                )
            )
            continue

        screen = cand["trial_screen"]
        if trial_lookup is not None and not screen.settled:
            # What the title did not show, the model read in the text. The draft is already paid for.
            told = draft_payload.get("trial_news")
            if told == "ongoing":
                screen = _ongoing_trial(_stated_nct(cand, cand["verified_source_text"]), trial_lookup)
            elif told == "stopped_without_conclusion":
                screen = TrialScreen(drop=f"{NO_CONCLUSION}: a trial stopped, not for futility or safety")
            if screen.drop or screen.pending:
                results.append(
                    DraftResult(
                        ok=False,
                        candidate_key=key,
                        status="rejected" if screen.drop else "source_pending",
                        draft=draft_payload,
                        estimated_cost_usd=cost_usd,
                        reason=screen.drop or screen.pending,
                    )
                )
                continue

        # Also hold if the incoming hint was an unknown non-registry slug and model confidence wasn't high.
        incoming_hint = cand.get("primary_domain_hint")
        if incoming_hint and incoming_hint not in reg.active_domain_slugs:
            needs_manual = True

        results.append(
            DraftResult(
                ok=not needs_manual,
                candidate_key=key,
                status="held_classification" if needs_manual else "drafted",
                draft=draft_payload,
                estimated_cost_usd=cost_usd,
                reason="requires manual specialty classification" if needs_manual else None,
                taiwan_trial=screen.trial if screen.trial is not None and screen.trial.recruits_in_taiwan else None,
            )
        )

    return BatchRunReport(
        status="budget_stopped" if stopped else "ok",
        selected_count=len(selected),
        drafts=results,
        stopped_reason=budget.stopped_reason if stopped else None,
    )


def format_report_json(report: BatchRunReport) -> str:
    return json.dumps(
        {
            "status": report.status,
            "selected_count": report.selected_count,
            "stopped_reason": report.stopped_reason,
            "drafts": [
                {
                    "candidate_key": d.candidate_key,
                    "status": d.status,
                    "cost_usd": d.estimated_cost_usd,
                    "reason": d.reason,
                }
                for d in report.drafts
            ],
        },
        ensure_ascii=False,
        indent=2,
    )
