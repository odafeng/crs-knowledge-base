"""K19: filling a thin specialty with older papers that are published but never treated as news."""

import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import fetch_pubmed
import main


def _candidates(n: int) -> list[dict]:
    return [{"pmid": str(i), "title": f"Trial {i}", "abstract": "x" * 400, "topic": "endoscopy"} for i in range(n)]


def test_backfill_stops_once_enough_are_published_and_never_announces(monkeypatch) -> None:
    classified_batches: list[int] = []

    def classify(batch, dry_run=False, **_):
        classified_batches.append(len(batch))
        for p in batch:
            p["ai_score"] = 4
        return batch

    def publish(papers, today, dry_run, *, backfill=False, **_):
        assert backfill is True
        for p in papers:
            p["kb_id"] = f"id-{p['pmid']}"
        return papers, []

    with (
        patch.object(main, "fetch_backfill", return_value=_candidates(40)) as fetch,
        patch.object(main, "split_commentary", side_effect=lambda c: (c, [])),
        patch.object(main, "classify_all", side_effect=classify),
        patch.object(main, "publish_or_hold", side_effect=publish),
        patch.object(main, "summarize_new") as summarize,
        patch.object(main, "fill_domains") as domains,
        patch.object(main, "revalidate_site") as revalidate,
        patch.object(main, "update_tracking") as tracking,
        patch.object(main, "write_news_for_new") as news,
        patch.object(main, "notify_papers") as notify,
    ):
        assert main.run_backfill("endoscopy", add=12, since_year=2021, max_candidates=40) == 12
    assert fetch.call_args.args[:3] == ("endoscopy", 2021, 40)
    # Two batches of 10 cover 12 papers; the other 20 candidates are never classified, so never paid for.
    assert classified_batches == [10, 10]
    assert len(summarize.call_args.args[0]) == 12
    domains.assert_called_once()
    revalidate.assert_called_once()
    assert len(tracking.call_args.args[0]) == 20
    news.assert_not_called()
    notify.assert_not_called()


def test_a_dry_run_backfill_writes_nothing() -> None:
    with (
        patch.object(main, "fetch_backfill", return_value=_candidates(3)),
        patch.object(main, "split_commentary", side_effect=lambda c: (c, [])),
        patch.object(main, "classify_all", side_effect=lambda b, dry_run=False, **_: b),
        patch.object(main, "publish_or_hold", side_effect=lambda p, t, d, backfill=False, **_: ([], p)),
        patch.object(main, "summarize_new") as summarize,
        patch.object(main, "update_tracking") as tracking,
    ):
        assert main.run_backfill("endoscopy", add=2, since_year=2021, max_candidates=3, dry_run=True) == 0
    summarize.assert_not_called()
    tracking.assert_not_called()


def test_the_backfill_search_asks_for_lasting_evidence_in_a_date_range(monkeypatch) -> None:
    asked: dict = {}

    def esearch(query, reldate=None, *, mindate=None, maxdate=None, retmax=50):
        asked.update(query=query, mindate=mindate, maxdate=maxdate, retmax=retmax)
        return ["1", "2", "3"]

    monkeypatch.setattr(fetch_pubmed, "esearch", esearch)
    monkeypatch.setattr(fetch_pubmed, "efetch", lambda ids: [{"pmid": i, "doi": f"10.1/{i}"} for i in ids])
    monkeypatch.setattr(fetch_pubmed, "load_tracked_dois", lambda: {})
    monkeypatch.setattr(fetch_pubmed, "tracked_ids", lambda _: ({"10.1/2"}, set()))
    monkeypatch.setattr(fetch_pubmed, "is_tracked", lambda art, dois, pmids: art["doi"] in dois)
    monkeypatch.setattr(fetch_pubmed.time, "sleep", lambda _: None)
    found = fetch_pubmed.fetch_backfill("endoscopy", 2021, limit=5, until="2026/12/01")
    assert [c["pmid"] for c in found] == ["1", "3"]
    assert all(c["topic"] == "endoscopy" and c["primary_domain"] == "endoscopy" for c in found)
    assert "randomized controlled trial[pt]" in asked["query"] and "meta-analysis[pt]" in asked["query"]
    assert (asked["mindate"], asked["maxdate"]) == ("2021/01/01", "2026/12/01")


def test_a_backfilled_entry_is_marked_and_others_are_not() -> None:
    import publish

    paper = {
        "ai_suggested_js": {"id": "x-2022", "year": 2022, "studyType": "RCT"},
        "topic": "endoscopy",
        "abstract": "",
    }
    with patch.object(publish, "evaluate_paper_gate") as gate:
        gate.return_value.passed = True
        assert publish.build_entry(paper, {}, "auto", "2026-12-01", backfill=True)["backfill"] is True
        assert "backfill" not in publish.build_entry(paper, {}, "auto", "2026-12-01")
