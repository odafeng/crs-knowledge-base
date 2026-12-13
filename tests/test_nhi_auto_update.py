"""Automatic card updates for a new NHI rule version (G14 #344, ADR-0037), on the real 9.69 text of 115/12/1."""

import os
import sys
from datetime import date
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import nhi_auto_update as auto
import nhi_rules
import regulatory_watch as watch

TEXT = (Path(__file__).parent / "fixtures" / "regulatory" / "nhi_9.69_20261201.txt").read_text()
PDF = "https://info.nhi.gov.tw/api/INAE3000/INAE3000S01/getPDF?DurgFileName=9.69._{}.pdf"
NEW = ("20261201", PDF.format("20261201"))
TODAY = date(2026, 12, 1)
PEMBRO = "Pembrolizumab（一線 MSI-H/dMMR）"
NIVO_IPI = "Nivolumab + ipilimumab（一線 MSI-H/dMMR）"


def card(regimen: str, **fields: str) -> tuple[str, dict[str, Any]]:
    return (
        "mCRC-MSI-H",
        {
            "regimen": regimen,
            "fda": "approved",
            "tfda": "approved",
            "sources": ["https://data.fda.gov.tw/data/opendata/export/37/json", PDF.format("20261001")],
            "checkedAt": "2026-11-16",
            **fields,
        },
    )


CARDS = [
    card(
        PEMBRO,
        nhi="conditional",
        nhiClause="9.69 1.(11)",
        nhiEffective="2025-06-01",
        nhiNote="給付規定 9.69（115/10/1 版）1.(11)：限 MSI-H／dMMR CRC 第一線",
    ),
    card(NIVO_IPI, nhi="none", nhiNote="給付規定 9.69（115/10/1 版）大腸直腸癌僅給付 pembrolizumab"),
]
QUOTE = "限ipilimumab 與 nivolumab 併用至多使用 4 個療程，接續單用 nivolumab 治療"
NOTE = "給付規定 9.69（115/12/1 版）2.(12)：限 ipilimumab 與 nivolumab 併用至多 4 個療程，用於 MSI-H／dMMR CRC 第一線"


def answer(**nivo: str) -> dict[str, Any]:
    return {
        "rows": [
            {"regimen": PEMBRO, "change": "none", "nhi": "conditional", "nhiClause": "9.69 1.(11)", "nhiNote": "", "quote": ""},
            {"regimen": NIVO_IPI, "change": "update", "nhi": "conditional", "nhiClause": "9.69 2.(12)",
             "nhiNote": NOTE, "quote": QUOTE, **nivo},
        ]
    }  # fmt: skip


def decider(reply: dict[str, Any], prompts: list[str] | None = None) -> auto.Decider:
    def decide(text: str, schema: dict[str, Any]) -> dict[str, Any]:
        assert schema is auto.RESPONSE_SCHEMA
        if prompts is not None:
            prompts.append(text)
        return reply

    return decide


def plan(reply: dict[str, Any] | None, cards=CARDS, current=NEW, prompts: list[str] | None = None):
    decide = None if reply is None else decider(reply, prompts)
    return auto.plan("9.69.", "20261001", current, TEXT, cards, decide, TODAY)


def test_the_amended_clauses_are_found_by_their_date() -> None:
    amended = nhi_rules.amended_clauses(TEXT, "9.69", date(2026, 12, 1))
    assert list(amended) == ["9.69 2.(1)", "9.69 2.(2)", "9.69 2.(12)", "9.69 3.(3)"]
    assert "大腸直腸癌" in amended["9.69 2.(12)"]
    assert nhi_rules.roc("20261201") == "115/12/1"


def test_the_new_colorectal_clause_updates_the_row_it_covers() -> None:
    prompts: list[str] = []
    rows, relevant = plan(answer(), prompts=prompts)
    assert "9.69 2.(12)" in relevant and "9.69 2.(12)" in prompts[0]
    pembro, nivo = (row for _, row in rows)
    assert nivo | {} == nivo and {k: nivo[k] for k in ("nhi", "nhiClause", "nhiEffective", "nhiNote")} == {
        "nhi": "conditional",
        "nhiClause": "9.69 2.(12)",
        "nhiEffective": "2026-12-01",
        "nhiNote": NOTE,
    }
    # The row that did not change only moves to the new PDF, label and check date.
    assert pembro["nhiEffective"] == "2025-06-01" and pembro["nhiNote"].startswith("給付規定 9.69（115/12/1 版）1.(11)")
    for row in (pembro, nivo):
        assert row["sources"][-1] == NEW[1] and row["checkedAt"] == "2026-12-01"
        assert row["sources"][0].startswith("https://data.fda.gov.tw")


def test_a_version_with_no_relevant_amendment_needs_no_model() -> None:
    rows, relevant = plan(None, cards=CARDS[:1], current=("20260401", PDF.format("20260401")))
    assert relevant == {}
    [(_, row)] = rows
    assert row["nhiNote"].startswith("給付規定 9.69（115/4/1 版）") and row["sources"][-1].endswith(
        "9.69._20260401.pdf"
    )


@pytest.mark.parametrize(
    ("nivo", "reason"),
    [
        ({"quote": "限 nivolumab 單用於大腸直腸癌第一線治療且無療程限制"}, "引用的原文不在條次"),
        ({"nhiClause": "9.69 1.(11)", "quote": "大腸直腸癌：限pembrolizumab 做為無法切除或轉移性"}, "沒有提到"),
        ({"nhiClause": "9.69 2.(99)"}, "新版找不到條次"),
        ({"nhiClause": "9.27 1."}, "不屬於"),
        ({"nhi": "none"}, "不會把給付改成未給付"),
        ({"nhi": "maybe"}, "不在允許值內"),
        ({"nhiNote": "給付規定 9.69（115/10/1 版）2.(12)：舊版標籤"}, "開頭"),
    ],
)
def test_an_update_that_fails_a_check_rejects_the_chapter(nivo: dict[str, str], reason: str) -> None:
    with pytest.raises(auto.AutoUpdateError, match=reason):
        plan(answer(**nivo))


def test_an_answer_that_skips_a_row_is_rejected() -> None:
    reply = answer()
    reply["rows"] = reply["rows"][1:]
    with pytest.raises(auto.AutoUpdateError, match="方案與卡片不符"):
        plan(reply)


def test_a_relevant_amendment_without_a_model_is_left_to_a_person() -> None:
    with pytest.raises(auto.AutoUpdateError, match="沒有設定模型"):
        plan(None)


def test_a_row_whose_clause_date_moved_cannot_be_called_unchanged() -> None:
    cards = [card(PEMBRO, nhi="conditional", nhiClause="9.69 1.(11)", nhiEffective="2024-01-01", nhiNote="x"), CARDS[1]]
    with pytest.raises(auto.AutoUpdateError, match="模型卻判斷沒有改變"):
        plan(answer(), cards=cards)


NHI_LIST = "給付規定章節連結\n" + PDF.format("20261201") + "\n"


def test_an_applied_chapter_raises_no_finding_and_a_refused_one_names_the_new_clause() -> None:
    applied: list[str] = []

    def apply(chapter, checked, current, affected, text) -> None:
        applied.append(chapter)

    versions = watch.rule_versions(NHI_LIST.encode())
    assert watch.nhi_findings(CARDS, versions, lambda link: TEXT, apply) == [] and applied == ["9.69."]

    def refuse(*_: Any) -> None:
        raise auto.AutoUpdateError("引用的原文不在條次 9.69 2.(12) 裡")

    [finding] = watch.nhi_findings(CARDS, versions, lambda link: TEXT, refuse)
    assert "無法自動更新卡片：引用的原文不在條次" in finding.body
    assert "9.69 2.(12)" in finding.body and "無關" not in finding.body


DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")


@pytest.mark.skipif(not DB_URL and os.environ.get("GUTHUB_REQUIRE_DB") != "1", reason="no test database")
def test_write_replaces_only_the_updated_rows() -> None:
    import psycopg
    from psycopg.types.json import Jsonb

    assert DB_URL
    other = {"title": "other card", "regulatory": [{"regimen": "Other", "nhi": "none", "checkedAt": "2026-11-16"}]}
    soc = [{"title": "MSI-H", "regulatory": [row for _, row in CARDS]}, other]
    with psycopg.connect(DB_URL) as conn, conn.transaction(force_rollback=True):
        conn.execute(
            "insert into app.topics (key, slug, label, title, standard_of_care)"
            " values ('mCRC-MSI-H', 'mcrc-msi-h', 'MSI-H', 'MSI-H', %s)"
            " on conflict (key) do update set standard_of_care = excluded.standard_of_care",
            (Jsonb(soc),),
        )
        rows, _ = plan(answer())
        assert auto.write(conn, rows) == 2
        found = conn.execute("select standard_of_care from app.topics where key = 'mCRC-MSI-H'").fetchone()
        assert found
        stored = found[0]
        assert stored[1] == other and stored[0]["title"] == "MSI-H"
        assert [r["nhi"] for r in stored[0]["regulatory"]] == ["conditional", "conditional"]
        assert stored[0]["regulatory"][1]["nhiClause"] == "9.69 2.(12)"


def test_a_failed_model_call_is_left_to_a_person() -> None:
    import anthropic

    class Down(anthropic.APIConnectionError):
        def __init__(self) -> None:  # the SDK's constructor wants its HTTP library's request object
            Exception.__init__(self, "connection error")

    class Client:
        class beta:  # noqa: N801
            class messages:  # noqa: N801
                @staticmethod
                def create(**_: Any) -> None:
                    raise Down()

    with pytest.raises(auto.AutoUpdateError, match="模型呼叫失敗"):
        auto.plan("9.69.", "20261001", NEW, TEXT, CARDS, auto.anthropic_decider(Client()), TODAY)


def test_a_version_published_ahead_waits_for_its_effective_day() -> None:
    with pytest.raises(auto.NotYetEffectiveError):
        auto.plan("9.69.", "20261001", NEW, TEXT, CARDS, decider(answer()), date(2026, 11, 30))

    def ahead(*_: Any) -> None:
        raise auto.NotYetEffectiveError("9.69.20261201")

    versions = watch.rule_versions(NHI_LIST.encode())
    assert watch.nhi_findings(CARDS, versions, lambda link: TEXT, ahead) == []


@pytest.mark.skipif(not DB_URL and os.environ.get("GUTHUB_REQUIRE_DB") != "1", reason="no test database")
def test_a_coverage_change_is_queued_as_newsroom_news_once() -> None:
    # N15 #345: the card changes on its own; the Newsroom should say so too.
    import psycopg

    assert DB_URL
    rows, _ = plan(answer())
    with psycopg.connect(DB_URL) as conn, conn.transaction(force_rollback=True):
        key = auto.news_candidate(conn, "9.69.", NEW, CARDS, rows, TODAY)
        assert key and auto.news_candidate(conn, "9.69.", NEW, CARDS, rows, TODAY) == key
        found = conn.execute(
            "select count(*), min(title), min(status), min(effective_date::text), min(source_id),"
            " min(raw_metadata->>'evidence_status') from app.news_candidates where dedup_key = %s",
            (key,),
        ).fetchone()
        assert found == (
            1,
            f"健保藥品給付規定 9.69（115/12/1 生效）：{NIVO_IPI}改為有條件給付",
            "new",
            "2026-12-01",
            "tw-nhi-tfda",
            "approved",
        )


def test_a_version_that_only_moved_the_pdf_is_not_news() -> None:
    class NoDb:
        def execute(self, *_: Any) -> None:
            raise AssertionError("nothing should be written")

    rows, _ = plan(None, cards=CARDS[:1], current=("20260401", PDF.format("20260401")))
    assert auto.news_candidate(NoDb(), "9.69.", ("20260401", PDF.format("20260401")), CARDS[:1], rows, TODAY) is None


OLD_PDF = PDF.format("20261001")


def moved(sources: object) -> dict[str, Any]:
    return auto._moved({"regimen": PEMBRO, "sources": sources}, "9.69.", "20261001", NEW, TODAY)


def test_a_moved_row_replaces_only_string_links_and_keeps_everything_else_in_its_list() -> None:
    other: list[object] = [None, 5, {"url": OLD_PDF}, [OLD_PDF]]
    row = moved([*other, "https://example.org", OLD_PDF])
    assert row["sources"] == [*other, "https://example.org", NEW[1]]
    assert row["checkedAt"] == TODAY.isoformat()


@pytest.mark.parametrize("sources", [None, OLD_PDF, {"url": OLD_PDF}], ids=["None", "a string", "a dict"])
def test_a_moved_row_leaves_sources_that_are_not_a_list_as_they_are(sources: object) -> None:
    assert moved(sources)["sources"] == sources


def test_a_moved_row_without_sources_gains_none() -> None:
    row = auto._moved({"regimen": PEMBRO}, "9.69.", "20261001", NEW, TODAY)
    assert "sources" not in row and row["checkedAt"] == TODAY.isoformat()


def moved_note(note: object) -> dict[str, Any]:
    return auto._moved({"regimen": PEMBRO, "nhiNote": note}, "9.69.", "20261001", NEW, TODAY)


@pytest.mark.parametrize(
    "note",
    [None, 941, ["給付規定 9.69（115/10/1 版）"], {"text": "給付規定 9.69（115/10/1 版）"}, True,
     "給付規定 9.69（115/10/1 版）".encode()],
    ids=["None", "a number", "a list", "a dict", "a bool", "bytes"],
)  # fmt: skip
def test_a_moved_row_keeps_an_nhi_note_that_is_not_a_string_as_it_is(note: object) -> None:
    row = moved_note(note)
    assert row["nhiNote"] is note and type(row["nhiNote"]) is type(note)
    assert row["checkedAt"] == TODAY.isoformat()


def test_a_moved_row_moves_a_string_nhi_note_to_the_new_label_and_leaves_the_rest() -> None:
    assert (
        moved_note("給付規定 9.69（115/10/1 版）1.(11)：限一線")["nhiNote"]
        == "給付規定 9.69（115/12/1 版）1.(11)：限一線"
    )
    assert moved_note("沒有版次標籤")["nhiNote"] == "沒有版次標籤"
    assert "nhiNote" not in auto._moved({"regimen": PEMBRO}, "9.69.", "20261001", NEW, TODAY)
