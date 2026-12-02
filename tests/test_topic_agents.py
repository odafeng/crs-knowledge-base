"""Tests for topic agent prompt generation."""

from topic_agents import _PAPERS_JS, SPECIALTY_JOURNAL_NOTE, build_paper_prompt, build_system_prompt


class TestBuildSystemPrompt:
    def test_contains_topic_context(self):
        prompt = build_system_prompt("mCRC-BRAF-V600E")
        assert "BRAF V600E" in prompt
        assert "BEACON" in prompt
        assert "BREAKWATER" in prompt

    def test_contains_existing_papers(self):
        prompt = build_system_prompt("mCRC-BRAF-V600E")
        assert "beacon-2019" in prompt
        assert "10.1056/NEJMoa1908075" in prompt

    def test_contains_scoring_rubric(self):
        prompt = build_system_prompt("mCRC-BRAF-V600E")
        assert "Relevance Score" in prompt
        assert "Practice-changing" in prompt

    def test_all_topics_have_prompts(self):
        topics = [
            "mCRC-BRAF-V600E",
            "mCRC-KRAS-G12C",
            "mCRC-MSI-H",
            "mCRC-HER2",
            "mCRC-RAS-wt",
            "generic-CRS",
            "robotic-surgery",
        ]
        for topic in topics:
            prompt = build_system_prompt(topic)
            assert len(prompt) > 500, f"Prompt too short for {topic}"

    def test_contexts_reflect_recent_kb_milestones(self):
        assert "AZUR-1" in build_system_prompt("mCRC-MSI-H")
        assert "CheckMate 8HW" in build_system_prompt("mCRC-MSI-H")
        assert "STELLAR-303" in build_system_prompt("generic-CRS")
        assert "ctDNA-guided" in build_system_prompt("generic-CRS")
        assert "garsorasib" in build_system_prompt("mCRC-KRAS-G12C")
        surgery_prompt = build_system_prompt("robotic-surgery")
        assert "TaTME" in surgery_prompt
        assert "anastomotic leak" in surgery_prompt

    def test_unknown_topic_still_works(self):
        prompt = build_system_prompt("unknown-topic")
        assert "Relevance Score" in prompt


class TestBuildPaperPrompt:
    def test_includes_all_fields(self, sample_candidate):
        prompt = build_paper_prompt(sample_candidate)
        assert "BRAF V600E" in prompt
        assert "Smith J" in prompt
        assert "N Engl J Med" in prompt
        assert "10.1056/NEJMoa9999999" in prompt
        assert "encorafenib" in prompt


class TestPapersJson:
    def test_loads_all_topics(self):
        assert "mCRC-BRAF-V600E" in _PAPERS_JS
        assert "mCRC-RAS-wt" in _PAPERS_JS
        assert "mCRC-KRAS-G12C" in _PAPERS_JS
        assert "mCRC-MSI-H" in _PAPERS_JS
        assert "mCRC-HER2" in _PAPERS_JS

    def test_braf_contains_beacon(self):
        assert "beacon-2019" in _PAPERS_JS["mCRC-BRAF-V600E"]


def test_classifier_and_repair_prompts_offer_a_phaseless_rct() -> None:
    # #316: a randomised trial that states no phase must have a badge the prompts allow.
    from classify import _build_repair_prompt

    allowed = build_system_prompt("anorectal-diseases").split("studyType 只能用：", 1)[1].split("\n", 1)[0]
    assert "RCT" in [v.strip() for v in allowed.split(",")]
    assert "`RCT`" in _build_repair_prompt({"topic": "anorectal-diseases"}, ["x"])


def test_relevance_rubric_scores_clinical_value_not_retrospective_design() -> None:
    # A retrospective study is not an automatic 2. Design is stated; sample and decision value set the score.
    prompt = build_system_prompt("mCRC-RAS-wt")
    assert "回顧性小樣本" not in prompt
    assert "不可只因為是回溯性" in prompt
    assert "全國或多中心登錄" in prompt
    score4 = prompt.split("- 4 = ", 1)[1].split("\n", 1)[0]
    assert "回溯性真實世界研究" in score4
    assert "直接回答本主題的關鍵臨床問題" in score4
    assert "隨機對照試驗與統合分析" in prompt
    assert "Practice-changing" in prompt
    assert "寫明研究設計與資料來源" in prompt
    # Surgical topics still cap small uncontrolled series. That cap is sample and control, not the design label.
    surgery = build_system_prompt("robotic-surgery")
    assert "score <= 2" in surgery
    assert "扣的是樣本與對照，不是回溯性本身" in surgery
    from config import RELEVANCE_THRESHOLD

    assert RELEVANCE_THRESHOLD == 3


def test_specialty_journal_papers_may_score_a_retrospective_study_three() -> None:
    # ADR-0035 (#329): the note reaches both the classifier and self-repair, whichever spelling the journal has.
    from classify import _build_repair_prompt

    for journal in ("Colorectal Dis", "Int J Colorectal Dis", "Tech Coloproctol", "Dis Colon Rectum", "DCR"):
        paper = {"topic": "anorectal-diseases", "journal": journal, "title": "t"}
        assert SPECIALTY_JOURNAL_NOTE in build_paper_prompt(paper)
        assert SPECIALTY_JOURNAL_NOTE in _build_repair_prompt(paper, ["x"])

    other = {"topic": "anorectal-diseases", "journal": "N Engl J Med", "title": "t"}
    assert SPECIALTY_JOURNAL_NOTE not in build_paper_prompt(other)
    assert SPECIALTY_JOURNAL_NOTE not in _build_repair_prompt(other, ["x"])
