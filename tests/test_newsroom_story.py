"""Story-level dedup: the same event from two outlets is one candidate."""

from newsroom.sources import CandidateEvent, make_dedup_key
from newsroom.story import (
    authority_rank,
    event_story_key,
    extract_drug_codes,
    merge_story_events,
    same_story,
    story_key,
    titles_similar,
)


def _ev(source_id: str, title: str, url: str, published: str = "2026-12-03", **meta: object) -> CandidateEvent:
    ev_type = str(meta.pop("event_type", "regulatory"))
    stage = str(meta.pop("milestone_stage", "announcement"))
    return CandidateEvent(
        source_id=source_id,
        title=title,
        canonical_url=url,
        event_type=ev_type,
        milestone_stage=stage,
        dedup_key=make_dedup_key(canonical_url=url, event_type=ev_type),
        published_at=published,
        raw_metadata=dict(meta),
    )


def test_drug_codes_match_program_names_not_biomarkers() -> None:
    assert extract_drug_codes("FDA Grants Fast Track to ARR-217 and STC-1010") == ("ARR-217", "STC-1010")
    assert extract_drug_codes("COVID-19 and HER2-low, KRAS G12C, IL-6") == ()


def test_arr217_onclive_and_targetedonc_are_the_same_story() -> None:
    a = _ev(
        "onclive",
        "FDA Grants Fast Track Designation to ARR-217 in R/R mCRC",
        "https://www.onclive.com/view/fda-grants-fast-track-designation-to-arr-217-in-r-r-mcrc",
        "2026-12-03",
    )
    b = _ev(
        "targetedonc",
        "ARR-217 Receives FDA Fast Track Designation in Relapsed Metastatic Colorectal Cancer",
        "https://www.targetedonc.com/view/arr-217-fast-track-relapsed-mcrc",
        "2026-12-02",
    )
    assert event_story_key(a) == event_story_key(b) == "drug:arr-217|fast-track"
    merged = merge_story_events([a, b])
    assert len(merged) == 1
    # Both are trade news; the earlier report stays canonical.
    keep = merged[0]
    assert keep.canonical_url.endswith("arr-217-fast-track-relapsed-mcrc")
    assert (
        "https://www.onclive.com/view/fda-grants-fast-track-designation-to-arr-217-in-r-r-mcrc"
        in keep.raw_metadata["related_urls"]
    )


def test_press_release_is_preferred_over_trade_coverage() -> None:
    trade = _ev(
        "onclive",
        "FDA Grants Fast Track Designation to ARR-217 in R/R mCRC",
        "https://www.onclive.com/view/arr-217",
    )
    pr = _ev(
        "prnewswire-health",
        "ArriVent Announces FDA Fast Track Designation for ARR-217 in Colorectal Cancer",
        "https://www.prnewswire.com/news-releases/arrivent-arr-217-fast-track",
    )
    keep = merge_story_events([trade, pr])[0]
    assert keep.source_id == "prnewswire-health"
    assert trade.canonical_url in keep.raw_metadata["related_urls"]


def test_arr217_and_stc1010_fast_tracks_stay_distinct() -> None:
    a = _ev(
        "onclive", "FDA Grants Fast Track Designation to ARR-217 in R/R mCRC", "https://www.onclive.com/view/arr-217"
    )
    b = _ev(
        "targetedonc",
        "FDA Grants Fast Track Designation to STC-1010 for First-Line MSS mCRC",
        "https://www.targetedonc.com/view/stc-1010-fast-track-mss-metastatic-colorectal-cancer",
    )
    assert event_story_key(a) != event_story_key(b)
    assert len(merge_story_events([a, b])) == 2


def test_journal_paper_and_trade_writeup_sharing_a_doi_merge() -> None:
    paper = _ev(
        "journals-online-first",
        "Cord-blood-derived natural killer cells plus cetuximab for ctDNA-positive molecular residual disease",
        "https://doi.org/10.1038/s41591-026-04727-6",
        "2026-12-02",
        event_type="trial",
        milestone_stage="publication",
        doi="10.1038/s41591-026-04727-6",
        evidence_status="peer_reviewed",
    )
    trade = _ev(
        "onclive",
        "Cord-Blood NK Cells Plus Cetuximab Show Activity in MRD-Positive Colorectal Cancer",
        "https://www.onclive.com/view/nk-cetuximab-mrd-crc",
        "2026-12-03",
        event_type="trial",
        milestone_stage="announcement",
        summary="The Nature Medicine phase 1 trial (doi: 10.1038/s41591-026-04727-6) enrolled patients with ctDNA-positive MRD.",
    )
    merged = merge_story_events([trade, paper])
    assert len(merged) == 1
    keep = merged[0]
    assert keep.source_id == "journals-online-first"
    assert keep.canonical_url.startswith("https://doi.org/")
    assert trade.canonical_url in keep.raw_metadata["related_urls"]


def test_trial_results_and_recruitment_for_the_same_nct_stay_distinct() -> None:
    recruit = _ev(
        "clinicaltrials-gov",
        "NCT05141721 is recruiting patients with metastatic colorectal cancer",
        "https://clinicaltrials.gov/study/NCT05141721",
        event_type="trial",
        milestone_stage="recruitment",
        nctId="NCT05141721",
    )
    results = _ev(
        "clinicaltrials-gov",
        "NCT05141721 results posted: Phase 2 of a personalized vaccine in mCRC",
        "https://clinicaltrials.gov/study/NCT05141721?tab=results",
        event_type="trial",
        milestone_stage="results",
        nctId="NCT05141721",
    )
    assert event_story_key(recruit) != event_story_key(results)
    assert len(merge_story_events([recruit, results])) == 2


def test_title_similarity_fallback_without_a_drug_code() -> None:
    a = _ev(
        "cancernetwork",
        "Medicare Covers RaDaR ST MRD Assay for Recurrence Monitoring in Colorectal Cancer",
        "https://www.cancernetwork.com/view/medicare-covers-radar-st",
        "2026-12-02",
        event_type="clinical",
    )
    b = _ev(
        "onclive",
        "Medicare coverage granted for the RaDaR ST MRD assay in colorectal cancer recurrence monitoring",
        "https://www.onclive.com/view/medicare-radar-st-mrd",
        "2026-12-02",
        event_type="clinical",
    )
    assert story_key(a.title) is None and story_key(b.title) is None
    assert titles_similar(a.title, b.title)
    assert len(merge_story_events([a, b])) == 1


def test_unrelated_titles_in_the_same_week_do_not_merge() -> None:
    a = _ev(
        "cancernetwork",
        "Medicare Covers RaDaR ST MRD Assay in Colorectal Cancer",
        "https://www.cancernetwork.com/view/radar",
    )
    b = _ev(
        "onclive",
        "CheckMate 8HW reports final overall survival in MSI-H mCRC",
        "https://www.onclive.com/view/8hw",
        event_type="clinical",
    )
    assert not same_story(
        a.title,
        b.title,
        event_type_a="clinical",
        event_type_b="clinical",
        published_a="2026-12-02",
        published_b="2026-12-02",
    )
    assert len(merge_story_events([a, b])) == 2


def test_authority_prefers_regulator_and_journal_over_trade() -> None:
    assert authority_rank("fda-oncology", "https://www.fda.gov/x") < authority_rank(
        "onclive", "https://www.onclive.com/x"
    )
    assert authority_rank("journals-online-first", "https://doi.org/10.1/x") < authority_rank(
        "prnewswire-health", "https://www.prnewswire.com/x"
    )
    assert authority_rank(None, "https://www.globenewswire.com/x") < authority_rank(None, "https://www.onclive.com/x")
