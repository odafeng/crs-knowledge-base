"""Trials without a conclusion are not news (ADR-0060).

The owner's rule (2026-12-23): a trial that is still planned, recruiting or running, or that stopped early without saying
anything about the treatment, gets no news. Two exceptions:

- A recruiting phase 3 trial with a recruiting site in Taiwan, because readers can refer patients to it.
- A trial stopped for futility or safety, because that is a conclusion.

A ClinicalTrials.gov record answers this from its own fields. A press release or a paper is recognised by its title, and
its trial is then looked up by NCT number. Everything here runs before a draft is written, so a dropped candidate uses
no draft slot; the draft model's own reading (editorial.DRAFT_TOOL_SCHEMA, trial_news) catches what a title hides.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from newsroom.abstract_sources import doi_from_url
from newsroom.sources import FetchResult, UpstreamHTTPError, ctgov_api_url, safe_fetch

# Every rejection_reason written for this rule starts with it; pipeline.collect_direct reads it back.
NO_CONCLUSION = "no trial conclusion"

ONGOING_STATUSES = frozenset(
    {"NOT_YET_RECRUITING", "RECRUITING", "ENROLLING_BY_INVITATION", "ACTIVE_NOT_RECRUITING", "UNKNOWN"}
)
STOPPED_STATUSES = frozenset({"TERMINATED", "WITHDRAWN", "SUSPENDED"})
# US sponsors must post results even for a trial that stopped after one patient (NCT06006923). Results of a trial that
# stopped with fewer participants than this say nothing about the treatment.
MIN_STOPPED_ENROLLMENT = 10

_NCT_RE = re.compile(r"NCT\d{8}", re.IGNORECASE)


@dataclass(frozen=True)
class TrialRecord:
    """The fields of a ClinicalTrials.gov record this rule reads."""

    nct_id: str
    status: str
    has_results: bool = False
    why_stopped: str = ""
    phases: tuple[str, ...] = ()
    enrollment: int | None = None
    taiwan_sites: tuple[str, ...] = ()  # recruiting sites in Taiwan only

    @property
    def recruits_in_taiwan(self) -> bool:
        return self.status == "RECRUITING" and "PHASE3" in self.phases and bool(self.taiwan_sites)


type TrialLookup = Callable[[str], TrialRecord | None]


def parse_trial(json_bytes: bytes) -> TrialRecord:
    study = json.loads(json_bytes.decode("utf-8"))
    proto = study.get("protocolSection") or {}
    status = proto.get("statusModule") or {}
    design = proto.get("designModule") or {}
    count = (design.get("enrollmentInfo") or {}).get("count")
    sites = [
        str(loc.get("facility") or loc.get("city") or "").strip()
        for loc in (proto.get("contactsLocationsModule") or {}).get("locations") or []
        if str(loc.get("country") or "").startswith("Taiwan") and loc.get("status") == "RECRUITING"
    ]
    return TrialRecord(
        nct_id=str((proto.get("identificationModule") or {}).get("nctId") or "").upper(),
        status=str(status.get("overallStatus") or "").upper(),
        has_results=bool(study.get("hasResults")),
        why_stopped=str(status.get("whyStopped") or ""),
        phases=tuple(str(p) for p in design.get("phases") or ()),
        enrollment=count if isinstance(count, int) else None,
        taiwan_sites=tuple(dict.fromkeys(s for s in sites if s)),
    )


def fetch_trial(nct_id: str, *, fetch: Callable[[str], FetchResult] = safe_fetch) -> TrialRecord | None:
    """The registry's record, or None when it has none by that number. Any other failure raises: not knowing is no
    reason to drop a trial, nor to publish it."""
    api = ctgov_api_url(study_url(nct_id))
    assert api is not None
    try:
        return parse_trial(fetch(api).body)
    except UpstreamHTTPError as exc:
        if exc.status == 404:
            return None
        raise


def study_url(nct_id: str) -> str:
    return f"https://clinicaltrials.gov/study/{nct_id}"


def registry_nct(url: str) -> str | None:
    """The NCT number when the URL is a ClinicalTrials.gov study page."""
    api = ctgov_api_url(url)
    return api.rsplit("/", 1)[1] if api else None


def find_nct(*texts: str) -> str | None:
    """The first NCT number in the texts, in order."""
    return next((m.group(0).upper() for text in texts if (m := _NCT_RE.search(text or ""))), None)


# --- Why a trial stopped ---------------------------------------------------------------------------------------------

# "Business decision, not related to safety or efficacy" names both words and means neither.
_NOT_THE_REASON_RE = re.compile(
    r"\b(?:(?:not|nor|never)\s+(?:(?:directly|solely|primarily|specifically|in any way|at all)\s+)?"
    r"(?:related|due|because|based|driven|caused|prompted|for|a result|"
    r"linked|associated)|unrelated|rather than|"
    r"(?:no|without)\s+(?:any\s+|new\s+)*(?:safety|efficacy)(?:\s+or\s+(?:safety|efficacy))?\s+"
    r"(?:concern|issue|signal|reason|finding|problem)s?)\b(?:(?!\bbut\b)[^.;])*",
    re.IGNORECASE,
)
_CONCLUSIVE_STOP_RE = re.compile(
    r"\b(?:futil\w*|safety|toxicit\w*|adverse|harm\w*|side effects?|ineffective\w*|not effective|inefficac\w*|"
    r"interim analys[ie]s|(?:lack|absence) of (?:\w+ )?(?:efficacy|effect\w*|benefit|activity|response)|"
    r"(?:no|not enough|insufficient|inadequate|limited|low|poor) (?:\w+ )?(?:efficacy|benefit|activity|response rate)|"
    r"(?:did|does) not (?:meet|reach|show|demonstrate)|failed to (?:meet|reach|show|demonstrate)|"
    r"superior\w*|efficacy (?:boundary|criteri\w+|endpoint))\b",
    re.IGNORECASE,
)


def stopped_with_a_conclusion(why_stopped: str) -> bool:
    """The stated reason is futility or safety (or efficacy already shown), not money, accrual or strategy."""
    return bool(_CONCLUSIVE_STOP_RE.search(_NOT_THE_REASON_RE.sub(" ", why_stopped)))


def no_conclusion_reason(trial: TrialRecord) -> str | None:
    """Why this trial is not news, or None when it may be. A completed trial is left to the other checks."""
    if trial.status in STOPPED_STATUSES:
        reported = trial.has_results and (trial.enrollment is None or trial.enrollment >= MIN_STOPPED_ENROLLMENT)
        if reported or stopped_with_a_conclusion(trial.why_stopped):
            return None
        return f"{NO_CONCLUSION}: {trial.nct_id} {trial.status}, not for futility or safety"
    if trial.has_results or trial.recruits_in_taiwan or trial.status not in ONGOING_STATUSES:
        return None
    return f"{NO_CONCLUSION}: {trial.nct_id} {trial.status}, no results"


# --- Press releases and papers, by title -------------------------------------------------------------------------------

_SUBJECT = r"(?:patients?|participants?|subjects?|volunteers?)"
_TRIAL = r"(?:trials?|stud(?:y|ies))"
# "Launch Global Phase III LIBRA Trial", but not "Launches an MRD Test ... in a Trial" or "Start Chemo Late, Study Finds".
_ADJACENT = r"(?:\s+(?!(?:for|in|with|after|of|and|or|to|on|as|by|from|than|that)\b)[^\s,:;]+){0,7}?\s+"
_ONGOING_TITLE_RE = re.compile(
    rf"\bfirst\s+(?:\w+\s+)?{_SUBJECT}\s+(?:has\s+been\s+|have\s+been\s+|is\s+|are\s+)?(?:dosed|enrol+ed|randomi[sz]ed)\b"
    rf"|\b(?:dos(?:es|ed|ing)|enrol+(?:s|ed|ing)?|randomi[sz]e[sd]?)\s+(?:the\s+|its\s+)?first\s+(?:\w+\s+)?{_SUBJECT}\b"
    rf"|\bfirst\s+(?:\w+\s+)?{_SUBJECT}\s+treated\b.*\b(?:phase|trial|study)\b"
    rf"|\b(?:launch(?:es|ed)?|initiat(?:es?|ed|ion of)|starts?|started|begins?|began|opens?|commence[sd]?){_ADJACENT}{_TRIAL}\b"
    rf"|\b{_TRIAL}\s+(?:launched|initiated|(?:is\s+|are\s+)?(?:now\s+|currently\s+)?(?:recruiting|enrol+ing|underway)|"
    r"(?:opens?|begins?|starts?)\s+(?:for\s+|to\s+)?(?:enrol|recruit|accrual|dosing))"
    r"|\b(?:complet(?:es?|ed|ion of)|begins?|starts?|opens?)\s+(?:\w+\s+){0,2}?(?:enrol+ment|recruitment|accrual)\b"
    r"|\b(?:enrol+ment|recruitment|accrual)\s+(?:\w+\s+){0,3}?(?:complete[d]?|begins?|opens?|underway)\b"
    r"|\bnot yet recruiting\b"
    r"|\b(?:clears?|cleared|clearance of|accepts?|submits?)\s+(?:\w+\s+){0,3}?(?:IND|investigational new drug)\b"
    r"|\bIND\s+(?:application\s+)?(?:clear\w*|accept\w*|submission)\b"
    r"|首(?:位|例|名)(?:\S{0,6})(?:給藥|收案|入組|納入)|(?:啟動|展開|開始)\S{0,20}(?:試驗|收案)|(?:試驗|臨床)\S{0,6}(?:啟動|送件|開始收案)|收案中",
    re.IGNORECASE,
)
# A protocol paper or a trial-in-progress abstract. The only patterns read in a paper's title.
_PROTOCOL_TITLE_RE = re.compile(
    r"\b(?:study|trial) protocol\b|\bprotocol (?:for|of) (?:a|an|the)\b[^.:]{0,100}\b(?:trial|study)\b"
    r"|\brationale and (?:study |trial )?design\b|\btrials?[- ]in[- ]progress\b|^\d{1,4}e?TiP\b",
    re.IGNORECASE,
)
# The title also reports something of its own: findings, or a regulator's decision about the drug.
_REPORTS_MORE_RE = re.compile(
    r"\b(?:results?|data|findings|outcomes?|survival|respon(?:se|ses|ders?)|efficacy|shows?|showed|demonstrat\w+|"
    r"improv\w+|reduc\w+|readout|met|meets|fails?|failed|terminat\w+|discontinu\w+|halt\w*|"
    r"approv\w+|designation|fast[- ]track|breakthrough|orphan|priority review|coverage)\b|結果|數據|核准|認定",
    re.IGNORECASE,
)


def announces_ongoing_trial(title: str, url: str) -> bool:
    """The title says only that a trial is planned, opened, recruiting or dosing. Titles that also report something else
    are left to the draft stage, which reads the whole text."""
    if _PROTOCOL_TITLE_RE.search(title):
        return True
    if doi_from_url(url) is not None:
        return False
    return bool(_ONGOING_TITLE_RE.search(title)) and not _REPORTS_MORE_RE.search(title)


# --- The Taiwan exception, on the page ----------------------------------------------------------------------------------

_MAX_NAMED_SITES = 5


def add_taiwan_sites(draft: dict[str, Any], trial: TrialRecord) -> dict[str, Any]:
    """The draft with the trial's recruiting sites in Taiwan named, since they are the reason it is news. The sentence
    is built from the registry's fields, not by the model, so it is added after the gate checked the draft."""
    named = "、".join(trial.taiwan_sites[:_MAX_NAMED_SITES])
    more = "等" if len(trial.taiwan_sites) > _MAX_NAMED_SITES else ""
    note = f"依 ClinicalTrials.gov（{trial.nct_id}）登錄，台灣目前有 {len(trial.taiwan_sites)} 個收案中的試驗點：{named}{more}。"
    return {**draft, "clinical_relevance": f"{str(draft['clinical_relevance']).strip()}{note}"}
