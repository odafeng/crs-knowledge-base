"""purge-deleted-authors runs its two purges separately (ADR-0055); both stubbed, so no database."""

import json
import logging

import pytest

from guthub_api import maintenance

URL = "postgresql://user:hunter2@db.example.test/unused"  # never connected; must not appear in any output
AUTHORS = {"clearedCommentAuthors": 1, "clearedForumAuthors": 0, "removedAccounts": 2}
PAGE_VIEWS = {"deletedPageViewSalts": 1, "deletedPageViews": 3, "deletedPageViewDrops": 0}
SECRET = "row value 203.0.113.7"  # an exception message must never reach the log or the printed line


def stub(monkeypatch: pytest.MonkeyPatch, *, authors_fail: bool = False, page_views_fail: bool = False) -> list[str]:
    ran: list[str] = []

    def authors(url: str) -> dict[str, int]:
        assert url == URL
        ran.append("authors")
        if authors_fail:
            raise RuntimeError(SECRET)
        return AUTHORS

    def page_views(url: str) -> dict[str, int]:
        assert url == URL
        ran.append("page_views")
        if page_views_fail:
            raise ConnectionError(SECRET)
        return PAGE_VIEWS

    monkeypatch.setattr(maintenance, "purge_deleted_authors", authors)
    monkeypatch.setattr(maintenance, "purge_page_views", page_views)
    monkeypatch.setenv("GUTHUB_DATABASE_URL", URL)
    return ran


def run(capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture) -> tuple[int, dict, str]:
    with caplog.at_level(logging.ERROR, logger="guthub_api.maintenance"):
        code = maintenance.main(["purge-deleted-authors"])
    out, err = capsys.readouterr()
    everything = out + err + caplog.text
    assert SECRET not in everything and "hunter2" not in everything and "Traceback" not in everything
    return code, json.loads(out), caplog.text


def test_both_purges_run_and_their_counts_are_printed_together(monkeypatch, capsys, caplog) -> None:
    ran = stub(monkeypatch)
    code, printed, log = run(capsys, caplog)
    assert code == 0
    assert ran == ["authors", "page_views"]
    assert printed == {"job": "purge-deleted-authors", **AUTHORS, **PAGE_VIEWS}
    assert log == ""


def test_a_failed_author_purge_still_runs_the_page_view_purge_and_fails_the_job(monkeypatch, capsys, caplog) -> None:
    ran = stub(monkeypatch, authors_fail=True)
    code, printed, log = run(capsys, caplog)
    assert code == 1
    assert ran == ["authors", "page_views"]
    assert printed == {
        "job": "purge-deleted-authors",
        **PAGE_VIEWS,
        "status": "failed",
        "failed": [{"step": "purge_deleted_authors", "error": "RuntimeError"}],
    }
    assert "purge_deleted_authors" in log and "RuntimeError" in log


def test_a_failed_page_view_purge_keeps_the_author_purge_and_fails_the_job(monkeypatch, capsys, caplog) -> None:
    ran = stub(monkeypatch, page_views_fail=True)
    code, printed, log = run(capsys, caplog)
    assert code == 1
    assert ran == ["authors", "page_views"]
    assert printed == {
        "job": "purge-deleted-authors",
        **AUTHORS,
        "status": "failed",
        "failed": [{"step": "purge_page_views", "error": "ConnectionError"}],
    }
    assert "purge_page_views" in log and "ConnectionError" in log


def test_both_purges_failing_reports_both(monkeypatch, capsys, caplog) -> None:
    stub(monkeypatch, authors_fail=True, page_views_fail=True)
    code, printed, _ = run(capsys, caplog)
    assert code == 1
    assert [failure["step"] for failure in printed["failed"]] == ["purge_deleted_authors", "purge_page_views"]
