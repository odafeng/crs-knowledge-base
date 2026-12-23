"""ADR-0060: trials without a conclusion are dropped before drafting. Titles, statuses and stop reasons are the ones GutHub
collected between 2026-11-30 and 2026-12-22."""

import json
import os
from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Any

import pytest
from newsroom import pipeline
from newsroom.abstract_sources import SourcePendingError
from newsroom.editorial import DRAFT_TOOL_SCHEMA, BudgetGuard, run_editorial_batch
from newsroom.publisher import NewsroomFlags
from newsroom.sources import FetchResult, UpstreamHTTPError
from newsroom.trial_conclusion import (
    NO_CONCLUSION,
    TrialRecord,
    add_taiwan_sites,
    announces_ongoing_trial,
    fetch_trial,
    no_conclusion_reason,
    parse_trial,
    stopped_with_a_conclusion,
)

TODAY = date(2026, 12, 22)
TAIPEI_SITES = ("National Taiwan University Hospital", "Kaohsiung Veterans General Hospital")


def _study(nct: str, status: str, **kw: Any) -> bytes:
    """A ClinicalTrials.gov API v2 record with the fields the rule reads."""
    sites = [
        {"facility": f, "city": "x", "country": c, **({"status": s} if s else {})} for f, c, s in kw.get("sites", ())
    ]
    return json.dumps(
        {
            "protocolSection": {
                "identificationModule": {"nctId": nct, "briefTitle": "A colorectal cancer trial"},
                "statusModule": {"overallStatus": status, **({"whyStopped": kw["why"]} if "why" in kw else {})},
                "designModule": {
                    "phases": kw.get("phases", ["PHASE2"]),
                    "enrollmentInfo": {"count": kw.get("n", 100), "type": "ACTUAL"},
                },
                "contactsLocationsModule": {"locations": sites},
            },
            "hasResults": kw.get("results", False),
        }
    ).encode()


# --- The registry's own fields ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("record", "news"),
    [
        # Published before this rule.
        (_study("NCT07975266", "NOT_YET_RECRUITING", n=40), False),  # SIRIUS
        (_study("NCT08003619", "NOT_YET_RECRUITING", phases=["PHASE3"]), False),  # YK1001
        (_study("NCT04486378", "TERMINATED", why="Sponsor decision", n=298), False),  # RO7198457
        (_study("NCT03087071", "TERMINATED", why="<75% participation", n=59), False),
        # Results are posted, but for the one patient it enrolled.
        (_study("NCT06006923", "TERMINATED", why="Terminated per directive from Bayer due to funding.", n=1, results=True), False),
        (_study("NCT05141721", "COMPLETED", phases=["PHASE2", "PHASE3"], n=247, results=True), True),
        # Held: 26 sites on 2026-12-23, all in the United States.
        (_study("NCT07750158", "RECRUITING", phases=["PHASE3"], n=600, sites=[("MD Anderson", "United States", "RECRUITING")]), False),
        # The rule's edges.
        (_study("NCT00000001", "RECRUITING", results=True), True),
        (_study("NCT00000002", "ACTIVE_NOT_RECRUITING"), False),
        (_study("NCT00000003", "COMPLETED"), True),
        (_study("NCT00000004", "TERMINATED", why="Futility at the planned interim analysis"), True),
        (_study("NCT00000005", "TERMINATED", why="Slow accrual", n=59, results=True), True),
        (_study("NCT00000006", "WITHDRAWN", why="No funding", n=0), False),
    ],
)  # fmt: skip
def test_a_registry_record_is_news_only_with_a_conclusion(record: bytes, news: bool) -> None:
    reason = no_conclusion_reason(parse_trial(record))
    assert (reason is None) is news
    assert news or reason.startswith(NO_CONCLUSION)


@pytest.mark.parametrize(
    ("status", "phases", "site", "kept"),
    [
        ("RECRUITING", ["PHASE3"], ("NTUH", "Taiwan", "RECRUITING"), True),
        ("RECRUITING", ["PHASE2", "PHASE3"], ("NTUH", "Taiwan", "RECRUITING"), True),
        ("RECRUITING", ["PHASE2"], ("NTUH", "Taiwan", "RECRUITING"), False),
        ("RECRUITING", ["PHASE3"], ("NTUH", "Taiwan", "NOT_YET_RECRUITING"), False),
        ("RECRUITING", ["PHASE3"], ("NTUH", "Taiwan", None), False),
        ("RECRUITING", ["PHASE3"], ("Kashiwa", "Japan", "RECRUITING"), False),
        ("ACTIVE_NOT_RECRUITING", ["PHASE3"], ("NTUH", "Taiwan", "RECRUITING"), False),
        ("TERMINATED", ["PHASE3"], ("NTUH", "Taiwan", "RECRUITING"), False),
    ],
)
def test_only_a_recruiting_phase_3_with_a_recruiting_site_in_taiwan_is_kept(
    status: str, phases: list[str], site: tuple[str, str, str | None], kept: bool
) -> None:
    trial = parse_trial(_study("NCT00000007", status, phases=phases, sites=[site]))
    assert (no_conclusion_reason(trial) is None) is kept


@pytest.mark.parametrize(
    ("why", "conclusive"),
    [
        ("Futility", True),
        ("Lack of efficacy", True),
        ("IDMC recommendation due to safety concerns", True),
        ("Unacceptable toxicity", True),
        ("The study did not meet its primary endpoint", True),
        ("did not show benefit for patients", True),
        ("Not enough efficacy", True),
        ("Not due to safety but to futility", True),
        ("Sponsor decision", False),
        ("Slow accrual", False),
        ("Business decision, not related to safety or efficacy", False),
        ("Strategic decision. No safety concerns were identified.", False),
        ("Sponsor decision unrelated to safety", False),
        ("Funding, rather than toxicity or futility", False),
        ("The decision was not based on any safety or futility finding", False),
        ("", False),
    ],
)
def test_only_futility_or_safety_makes_a_stop_a_conclusion(why: str, conclusive: bool) -> None:
    assert stopped_with_a_conclusion(why) is conclusive


def test_a_trial_the_registry_does_not_have_is_none_and_any_other_failure_raises() -> None:
    asked: list[str] = []

    def answer(status: int):
        def fetch(url: str) -> FetchResult:
            asked.append(url)
            if status != 200:
                raise UpstreamHTTPError(status, url)
            return FetchResult(url=url, status=200, body=_study("NCT07750158", "RECRUITING"))

        return fetch

    trial = fetch_trial("NCT07750158", fetch=answer(200))
    assert trial is not None and trial.status == "RECRUITING"
    assert asked == ["https://clinicaltrials.gov/api/v2/studies/NCT07750158"]
    assert fetch_trial("NCT07750158", fetch=answer(404)) is None
    with pytest.raises(UpstreamHTTPError):
        fetch_trial("NCT07750158", fetch=answer(403))


# --- Titles of press releases and papers ----------------------------------------------------------------------------------

ONGOING_TITLES = [
    "Immunome Announces First Patient Dosed in Phase 1 Trial Evaluating IM-1340, a Potential First-in-Class ADC, in Patients with Advanced Solid Tumors",
    "圓祥 AP505 全球二期臨床送件，搶進下一代癌症免疫基石藥物",
    "Myriad Genetics and DoMore Diagnostics Launch Global Phase III LIBRA Trial in Colon Cancer",
    "Solstice Oncology Doses First Patient in Phase 2 Trial of Porustobart in Combination with Pembrolizumab for Neoadjuvant Treatment of MSS Colon Cancer",
    "Adagene Announces First Patients Dosed with Muzastotug in Combination with Ivonescimab for the Treatment of MSS Colorectal Cancer",
    "Harbour BioMed's Partner, Solstice Oncology, Doses First Patient in Phase 2 Trial of Porustobart in Combination with Pembrolizumab for Neoadjuvant Treatment of MSS Colon Cancer",
    # Not seen yet.
    "Acme Completes Enrollment in Pivotal Phase 3 Colorectal Cancer Trial",
    "Acme Announces FDA Clearance of IND for ABC-101 in Colorectal Cancer",
    "全新大腸癌疫苗第三期試驗啟動，首位受試者完成給藥",
]
OTHER_TITLES = [
    "FDA Approves First Locally Applied Treatment to Reduce Surgical Site Infections After Colorectal Surgery",
    "FDA Grants Fast Track Designation to ARR-217 in R/R mCRC",
    "FDA Grants Fast Track Designation to STC-1010 for First-Line MSS mCRC",
    "Medicare Covers RaDaR ST MRD Assay for Recurrence Monitoring in Colorectal Cancer",
    "健保癌藥給付擴大乳癌肺癌接軌國際 落實健康台灣",
    "PMDA「先駆け総合評価相談」を完了し、国内製造販売承認申請を実施",
    "Agenus Reports Long-Term Survival and Broad Clinical Activity with BOT+BAL Across Five Historically Immunotherapy-Resistant Cancers at ESMO Asia 2026",
    "Low Colonoscopy Quality/High-Risk Polyps Linked to Higher Postcolonoscopy CRC Risk",
    "Neoadjuvant Ipi-Nivo Yields Long-Term Survival in Locally Advanced dMMR Colon Cancer",
    "CapsoVision Announces Results From Pivotal Study Evaluating AI-Assisted CapsoCam® Colon Capsule Endoscopy System Meet Management Expectations",
    "CytomX Therapeutics to Present Interim Phase 1 Data for Varsetatug Masetecan (Varseta-M) in Metastatic Colorectal Cancer at the 2027 ASCO Gastrointestinal Cancers Symposium",
    "BillionToOne Launches Northstar Clear™, an Ultrasensitive Tissue-Free MRD Test With Proven Performance Against Both Exome- and Genome-Based Tissue-Informed Testing",
    "KRAS G12C Setbacks and RAS Inhibitor Toxicities",
    "Dr Lieu on the Potential of SAR445877 in MSS Metastatic Colorectal Cancer",
    "Early-Onset CRC More Likely to Present With Symptoms or Emergencies",
    "ASCRS Announces Premier Sponsorship with Medtronic",
    # Not seen yet: the words of the rule in a title that reports something else.
    "Patients Who Start Chemotherapy Late Fare Worse, Study Finds",
    "Phase 3 Trial of ABC-101 Meets Primary Endpoint in First Patients Dosed",
    "Enhanced Recovery Protocol of a Tertiary Centre: Length of Stay After Colectomy",
]  # fmt: skip


@pytest.mark.parametrize("title", ONGOING_TITLES)
def test_a_title_that_only_announces_a_trial_is_recognised(title: str) -> None:
    assert announces_ongoing_trial(title, "https://www.prnewswire.com/news-releases/x.html")


@pytest.mark.parametrize("title", OTHER_TITLES)
def test_a_title_that_reports_something_else_is_not(title: str) -> None:
    assert not announces_ongoing_trial(title, "https://www.prnewswire.com/news-releases/x.html")


def test_in_a_paper_only_a_protocol_or_a_trial_in_progress_counts() -> None:
    doi = "https://doi.org/10.1016/j.annonc.2026.10.999"
    assert announces_ongoing_trial("250TiP A phase III trial of X in colon cancer（Annals of Oncology）", doi)
    assert announces_ongoing_trial("X versus Y in rectal cancer: study protocol for a randomised trial", doi)
    assert not announces_ongoing_trial("First patients treated in a phase I trial of X in colon cancer", doi)
    assert not announces_ongoing_trial("191eP Sodium nucleinate in metastatic CRC: A randomized trial", doi)


# --- Inside the editorial batch --------------------------------------------------------------------------------------------

PRESS_URL = "https://www.prnewswire.com/news-releases/x.html"
NCT_PAGE = "https://clinicaltrials.gov/study/NCT07750158"
PRESS_TITLE = ONGOING_TITLES[5]
PRESS_TEXT = (
    "Harbour BioMed today announced that its partner has dosed the first patient in a Phase 2 trial (NCT07808151) of"
    " porustobart in combination with pembrolizumab in colon cancer. Data are expected in the second half of 2027."
)
TAIWAN_TRIAL = TrialRecord("NCT07808151", "RECRUITING", phases=("PHASE3",), taiwan_sites=TAIPEI_SITES)


def _draft(url: str = PRESS_URL, **kw: Any) -> dict[str, Any]:
    return {
        "headline": "Porustobart 併用 pembrolizumab 試驗完成首例給藥",
        "what_happened": "合作夥伴宣布，porustobart 併用 pembrolizumab 的試驗已完成首位病人給藥。",
        "why_it_matters": "這是結腸癌術前免疫治療組合的隨機試驗，結果尚未公布。",
        "clinical_relevance": "符合條件的病人可評估是否轉介。",
        "evidence_limitations": "來源為公司新聞稿，沒有任何結果。",
        "primary_domain": "colorectal-oncology",
        "secondary_domains": [],
        "classification_confidence": "high",
        "trial_news": "ongoing",
        "claims": [
            {
                "claim_text": "首位病人已給藥",
                "evidence_quote": "has dosed the first patient",
                "source_url": url,
            }
        ],
        **kw,
    }


def _batch(
    title: str = PRESS_TITLE,
    url: str = PRESS_URL,
    *,
    lookup: Any,
    text: str | Exception = PRESS_TEXT,
    draft: dict[str, Any] | None = None,
    meta: dict[str, Any] | None = None,
) -> tuple[Any, dict[str, list[str]]]:
    asked: dict[str, list[str]] = {"trial": [], "page": [], "draft": []}

    def trial_lookup(nct_id: str) -> TrialRecord | None:
        asked["trial"].append(nct_id)
        if isinstance(lookup, Exception):
            raise lookup
        return lookup

    def fetcher(page: str) -> bytes:
        asked["page"].append(page)
        if isinstance(text, Exception):
            raise text
        return f"<p>{text}</p>".encode()

    def caller(prompt: str, schema: dict[str, Any]) -> tuple[dict[str, Any], float]:
        asked["draft"].append(prompt)
        return draft or _draft(url), 0.01

    report = run_editorial_batch(
        [{"dedup_key": "k", "title": title, "canonical_url": url, "event_type": "trial", "raw_metadata": meta or {}}],
        today=TODAY,
        fetcher=fetcher,
        model_caller=caller,
        budget=BudgetGuard(),
        trial_lookup=trial_lookup,
    )
    (result,) = report.drafts
    return result, asked


def test_a_recruiting_trial_in_the_registry_is_dropped_without_a_fetch_or_a_draft() -> None:
    result, asked = _batch(
        "STELLAR-316 in colorectal cancer", NCT_PAGE, lookup=TrialRecord("NCT07750158", "RECRUITING")
    )
    assert result.status == "no_conclusion" and result.draft is None
    assert result.reason == f"{NO_CONCLUSION}: NCT07750158 RECRUITING, no results"
    assert asked == {"trial": ["NCT07750158"], "page": [], "draft": []}


def test_a_press_release_is_looked_up_by_the_number_in_its_metadata_or_else_its_text() -> None:
    elsewhere = TrialRecord("NCT07808151", "RECRUITING", phases=("PHASE3",))
    result, asked = _batch(lookup=elsewhere, meta={"external_id": "nct07808151-first-patient-dosed"})
    assert result.status == "no_conclusion" and asked == {"trial": ["NCT07808151"], "page": [], "draft": []}
    result, asked = _batch(lookup=elsewhere)
    assert result.status == "no_conclusion" and asked == {"trial": ["NCT07808151"], "page": [PRESS_URL], "draft": []}
    # LIBRA is registered in Japan only: without an NCT number nothing shows a site in Taiwan.
    result, asked = _batch(ONGOING_TITLES[2], lookup=elsewhere, text="UMIN000062786. " + "Colon cancer trial. " * 9)
    assert result.status == "no_conclusion" and "no NCT number" in result.reason
    assert asked["trial"] == [] and asked["draft"] == []


@pytest.mark.parametrize("url", [PRESS_URL, "https://clinicaltrials.gov/study/NCT07808151"])
def test_a_trial_recruiting_in_taiwan_is_drafted_whatever_the_model_calls_it(url: str) -> None:
    result, asked = _batch(url=url, lookup=TAIWAN_TRIAL)
    assert result.status == "drafted" and result.taiwan_trial == TAIWAN_TRIAL and len(asked["draft"]) == 1


def test_a_registry_that_does_not_answer_leaves_the_candidate_for_another_day() -> None:
    for url in (PRESS_URL, NCT_PAGE):
        result, asked = _batch(url=url, lookup=OSError("upstream HTTP 503"))
        assert result.status == "source_pending" and "503" in result.reason and asked["draft"] == []


def test_a_protocol_whose_abstract_is_not_out_yet_waits_instead_of_being_dropped() -> None:
    """Its NCT number, and so a site in Taiwan, can only be read once the abstract is there."""
    title = "Neoadjuvant porustobart in colon cancer: study protocol for a randomised phase 3 trial"
    result, asked = _batch(title, "https://doi.org/10.1000/x", lookup=TAIWAN_TRIAL, text=SourcePendingError("HTTP 403"))
    assert (result.status, result.reason) == ("source_pending", "source pending: HTTP 403")
    assert asked["trial"] == [] and asked["draft"] == []


def test_the_model_catches_a_trial_its_title_hides() -> None:
    title = "Harbour BioMed Provides Update on Porustobart in Colon Cancer"
    here = TrialRecord("NCT07808151", "RECRUITING", phases=("PHASE2",), taiwan_sites=TAIPEI_SITES)
    result, _ = _batch(title, lookup=here)
    # Paid for, so it is a rejection a person can see, unlike the ones above.
    assert result.status == "rejected" and result.reason.startswith(NO_CONCLUSION) and result.estimated_cost_usd == 0.01
    result, _ = _batch(title, lookup=here, draft=_draft(trial_news="stopped_without_conclusion"))
    assert result.status == "rejected" and "stopped" in result.reason
    result, _ = _batch(title, lookup=TAIWAN_TRIAL)
    assert result.status == "drafted" and result.taiwan_trial == TAIWAN_TRIAL
    # The number is read from the title and the metadata too, as it is before the draft.
    no_number = PRESS_TEXT.replace(" (NCT07808151)", "")
    result, asked = _batch(title, lookup=TAIWAN_TRIAL, text=no_number, meta={"external_id": "nct07808151-update"})
    assert result.status == "drafted" and asked["trial"] == ["NCT07808151"]
    result, asked = _batch(title, lookup=here, draft=_draft(trial_news="none"))
    assert result.status == "drafted" and result.taiwan_trial is None and asked["trial"] == []


def test_the_model_does_not_overrule_the_registry() -> None:
    stopped = TrialRecord("NCT07750158", "TERMINATED", why_stopped="Futility")
    result, _ = _batch("X in colon cancer", NCT_PAGE, lookup=stopped, draft=_draft(NCT_PAGE, trial_news="ongoing"))
    assert result.status == "drafted" and result.taiwan_trial is None


def test_the_model_must_say_what_kind_of_trial_news_it_is() -> None:
    schema = DRAFT_TOOL_SCHEMA["input_schema"]
    assert "trial_news" in schema["required"]
    assert schema["properties"]["trial_news"]["enum"] == ["none", "ongoing", "stopped_without_conclusion"]


def test_the_taiwan_sites_are_named_from_the_registry() -> None:
    draft = add_taiwan_sites(_draft(), TAIWAN_TRIAL)
    assert draft["clinical_relevance"] == (
        "符合條件的病人可評估是否轉介。依 ClinicalTrials.gov（NCT07808151）登錄，台灣目前有 2 個收案中的試驗點："
        "National Taiwan University Hospital、Kaohsiung Veterans General Hospital。"
    )
    many = TrialRecord("NCT07808151", "RECRUITING", phases=("PHASE3",), taiwan_sites=tuple("ABCDEFG"))
    assert add_taiwan_sites(_draft(), many)["clinical_relevance"].endswith("7 個收案中的試驗點：A、B、C、D、E等。")


# --- Inside a run, against the database --------------------------------------------------------------------------------------

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")


@pytest.fixture
def conn() -> Iterator[Any]:
    if not DB_URL:
        if os.environ.get("GUTHUB_REQUIRE_DB"):
            pytest.fail("GUTHUB_TEST_DATABASE_URL is required")
        pytest.skip("GUTHUB_TEST_DATABASE_URL not set")
    import psycopg

    with psycopg.connect(DB_URL, autocommit=True) as connection, connection.transaction(force_rollback=True):
        yield connection


def _insert(conn: Any, url: str, title: str) -> None:
    conn.execute(
        "insert into app.news_candidates (dedup_key, canonical_url, title, event_type, published_at,"
        " primary_domain_hint, raw_metadata) values ('evt:trial', %s, %s, 'trial', %s, 'colorectal-oncology',"
        ' \'{"evidence_status": "press_release"}\')',
        (url, title, TODAY),
    )


def _run(conn: Any, trial: TrialRecord, *, auto: bool = False, collect: Any = None) -> dict[str, Any]:
    return pipeline.run(
        conn,
        flags=NewsroomFlags(collect_enabled=True, draft_enabled=True, auto_publish_enabled=auto),
        today=TODAY,
        poll=lambda: [],
        repo="o/inbox",
        fetcher=lambda url: f"<p>{PRESS_TEXT}</p>".encode(),
        model_caller=lambda: ((lambda prompt, schema: (_draft(), 0.01)), "test-model"),
        collect=collect,
        now=datetime(2026, 12, 22, 1, tzinfo=UTC),
        trial_lookup=lambda nct_id: trial,
    )


def test_a_dropped_trial_is_counted_and_takes_no_slot_and_raises_no_alert(conn: Any) -> None:
    _insert(conn, NCT_PAGE, "STELLAR-316 in colorectal cancer")
    out = _run(conn, TrialRecord("NCT07750158", "RECRUITING"))
    assert out["draft"]["counts"] == {"no_conclusion": 1} and out["draft"]["rejections"] == []
    summary = out["summary"]["draft"]
    assert (summary["no_conclusion"], summary["rejected"], summary["held"], summary["drafts_today"]) == (1, 0, 0, 0)
    row = conn.execute(
        "select status, gate_route, rejection_reason from app.news_candidates where dedup_key = 'evt:trial'"
    ).fetchone()
    assert row == ("rejected", None, f"{NO_CONCLUSION}: NCT07750158 RECRUITING, no results")
    budget = pipeline.budget_for_today(conn, TODAY)
    assert (budget.daily_candidates_processed, budget.daily_drafts_created) == (0, 0)


def test_a_dropped_trial_comes_back_when_its_results_are_posted(conn: Any) -> None:
    from newsroom.sources import SourceHealth, parse_clinicaltrials_v2

    _insert(conn, NCT_PAGE, "STELLAR-316 in colorectal cancer")
    _run(conn, TrialRecord("NCT07750158", "RECRUITING"))
    # An earlier successful poll, or everything would count as the source's baseline. The table is empty until a sync.
    pipeline.sync_source_registry(conn)
    polled = conn.execute("update app.news_source_registry set last_success_at = now() where id = 'clinicaltrials-gov'")
    assert polled.rowcount == 1
    study = json.loads(_study("NCT07750158", "ACTIVE_NOT_RECRUITING", results=True))
    study["protocolSection"]["statusModule"]["resultsFirstPostDateStruct"] = {"date": "2026-12-21"}
    events = parse_clinicaltrials_v2(json.dumps({"studies": [study]}).encode())

    def collect() -> Any:
        return events, [SourceHealth("clinicaltrials-gov", ok=True, items_collected=1)]

    direct = pipeline.collect_direct(conn, collect, TODAY, datetime(2026, 12, 22, 1, tzinfo=UTC))
    assert direct["sources"]["clinicaltrials-gov"]["new"] == 1
    again = pipeline.collect_direct(conn, collect, TODAY, datetime(2026, 12, 22, 1, tzinfo=UTC))
    assert again["sources"]["clinicaltrials-gov"]["new"] == 0


def test_a_trial_recruiting_in_taiwan_is_stored_with_its_sites_and_registry_page(conn: Any) -> None:
    _insert(conn, PRESS_URL, PRESS_TITLE)
    out = _run(conn, TAIWAN_TRIAL)
    (event,) = out["draft"]["events"]
    text = conn.execute(
        "select r.clinical_relevance from app.news_events e join app.news_revisions r on r.id = e.current_revision_id"
        " where e.id = %s",
        (event["id"],),
    ).fetchone()[0]
    assert "台灣目前有 2 個收案中的試驗點" in text
    urls = {r[0] for r in conn.execute("select url from app.news_event_sources where event_id = %s", (event["id"],))}
    assert urls == {PRESS_URL, "https://clinicaltrials.gov/study/NCT07808151"}


def test_the_job_asks_the_registry() -> None:
    import inspect

    assert "trial_lookup=fetch_trial" in inspect.getsource(pipeline.main)
