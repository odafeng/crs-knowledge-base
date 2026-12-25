"""Coverage and approval watch (G5 #116): findings from fixed samples, deduplication and unreachable sources."""

import argparse
import contextlib
import email.message
import http.client
import io
import json
import re
import socket
import ssl
import sys
import urllib.error
import urllib.request
import zipfile
from collections.abc import Callable, Iterator
from datetime import UTC, date, datetime, tzinfo
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import nhi_auto_update
import regulatory_watch as watch

FIXTURES = Path(__file__).parent / "fixtures" / "regulatory"
NHI = (FIXTURES / "nhi.csv").read_bytes()
TFDA = (FIXTURES / "tfda.json").read_bytes()
RULE = "https://info.nhi.gov.tw/api/INAE3000/INAE3000S01/getPDF?DurgFileName={}"
TODAY = date(2026, 12, 12)
NOW = datetime(2026, 12, 12, 1, 0, tzinfo=UTC)  # what the frozen clock below reads


class FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz: tzinfo | None = None) -> datetime:  # type: ignore[override]
        return NOW.astimezone(tz)


@pytest.fixture(autouse=True)
def frozen_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    # No test reads the real time, including those that leave licences()/run() on their default clock.
    monkeypatch.setattr(watch, "datetime", FrozenDatetime)


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: pytest.fail(f"a test opened a connection: {a}"))


def on(day: date) -> Callable[[], date]:
    return lambda: day


def row(regimen: str, rule: str, licence: str, checked: str = "2026-11-17") -> tuple[str, dict]:
    return (
        "mCRC-RAS-wt",
        {
            "regimen": regimen,
            "nhiNote": f"給付規定 {rule}",
            "tfdaNote": f"品名（{licence}）",
            "sources": ["https://data.fda.gov.tw/data/opendata/export/37/json", RULE.format(rule)],
            "checkedAt": checked,
        },
    )


CARDS = [
    row("Cetuximab + FOLFIRI", "9.27._20260501.pdf", "衛署菌疫輸字第000877號"),
    row("Panitumumab + FOLFOX", "9.53._20260201.pdf", "衛署菌疫輸字第000941號"),
]


def titles(findings: list[watch.Finding]) -> list[str]:
    return [f.title for f in findings]


def test_cards_that_match_the_sources_raise_nothing() -> None:
    assert watch.nhi_findings(CARDS, watch.rule_versions(NHI)) == []
    assert watch.tfda_findings(CARDS, watch.licences(TFDA)) == []


def test_a_new_rule_version_is_one_finding_per_chapter_listing_every_card() -> None:
    newer = NHI.replace(b"9.27._20260501", b"9.27._20261101")
    cards = [*CARDS, row("Encorafenib + cetuximab", "9.27._20260501.pdf", "衛署菌疫輸字第000877號")]
    [finding] = watch.nhi_findings(cards, watch.rule_versions(newer))
    assert finding.title == "[G5 監測] 健保給付規定 9.27. 有新版 20261101"
    assert "Cetuximab + FOLFIRI" in finding.body and "Encorafenib + cetuximab" in finding.body
    assert "DurgFileName=9.27._20261101.pdf" in finding.body and "20260501" in finding.body


def test_a_chapter_missing_from_the_list_is_reported() -> None:
    gone = NHI.replace(b"9.53.", b"9.99.")
    assert titles(watch.nhi_findings(CARDS, watch.rule_versions(gone))) == [
        "[G5 監測] 健保給付規定 9.53. 不在健保用藥品項中"
    ]


def test_a_licence_changed_after_the_card_was_checked_is_reported_with_its_indication() -> None:
    cards = [row("Panitumumab + FOLFOX", "9.53._20260201.pdf", "衛署菌疫輸字第000941號", checked="2026-02-01")]
    [finding] = watch.tfda_findings(cards, watch.licences(TFDA))
    assert finding.title == "[G5 監測] TFDA 許可證 衛署菌疫輸字第000941號 於 2026-03-01 異動"
    assert "RAS 基因正常轉移性大腸直腸癌" in finding.body


def test_a_revoked_or_missing_licence_is_reported() -> None:
    records = json.loads(TFDA)
    records[2]["註銷狀態"] = "已註銷"
    revoked = json.dumps(records, ensure_ascii=False).encode()
    found = titles(watch.tfda_findings(CARDS, watch.licences(revoked)))
    assert found == ["[G5 監測] TFDA 許可證 衛署菌疫輸字第000941號 已註銷或不在清單中"]


class FakeIssues:
    def __init__(self, existing: list[str]) -> None:
        self.titles = list(existing)
        self.created: list[str] = []

    def existing_titles(self) -> set[str]:
        return set(self.titles)

    def create(self, finding: watch.Finding) -> None:
        self.created.append(finding.title)
        self.titles.append(finding.title)


def fetcher(sources: dict[str, bytes | Exception]):
    def fetch(url: str) -> bytes:
        value = sources[url]
        if isinstance(value, Exception):
            raise value
        return value

    return fetch


def test_findings_open_one_issue_each_and_never_twice(capsys: pytest.CaptureFixture[str]) -> None:
    newer = NHI.replace(b"9.27._20260501", b"9.27._20261101")
    issues = FakeIssues(existing=[])
    pdf = RULE.format("9.27._20261101.pdf")
    fetch = fetcher({watch.NHI_LIST: newer, watch.TFDA_LICENCES: TFDA, pdf: OSError("offline")})
    assert watch.run(CARDS, fetch, issues) == 0
    assert issues.created == ["[G5 監測] 健保給付規定 9.27. 有新版 20261101"]
    # Next week, same sources: the issue exists (open or closed), so nothing new is opened.
    assert watch.run(CARDS, fetch, issues) == 0
    assert len(issues.created) == 1
    assert '"opened": 0' in capsys.readouterr().out.strip().splitlines()[-1]


def test_an_unreachable_source_opens_nothing_for_it_but_the_other_still_runs() -> None:
    issues = FakeIssues(existing=[])
    cards = [row("Panitumumab + FOLFOX", "9.53._20260201.pdf", "衛署菌疫輸字第000941號", checked="2026-02-01")]
    timed_out = watch.SourceUnavailableError("timed out", transient=True)
    fetch = fetcher({watch.NHI_LIST: timed_out, watch.TFDA_LICENCES: TFDA})
    # A timeout is transient: exit 0 with a WARNING line (ADR-0062); the TFDA finding is still opened.
    assert watch.run(cards, fetch, issues) == 0
    assert issues.created == ["[G5 監測] TFDA 許可證 衛署菌疫輸字第000941號 於 2026-03-01 異動"]


class FakeResponse:
    length = None  # http.client.HTTPResponse.length: no Content-Length

    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self, size: int) -> bytes:
        return self.body[:size]


def test_fetch_sends_the_guthub_user_agent_and_accept_on_every_attempt(monkeypatch: pytest.MonkeyPatch) -> None:
    import http.client
    import urllib.request

    sent: list[urllib.request.Request] = []
    replies: list[Exception | bytes] = [http.client.RemoteDisconnected("closed"), b"csv"]

    def urlopen(request: urllib.request.Request, timeout: float) -> FakeResponse:
        sent.append(request)
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return FakeResponse(reply)

    sleeps: list[float] = []
    monkeypatch.setattr(watch, "urlopen", urlopen)
    monkeypatch.setattr(watch.time, "sleep", sleeps.append)
    assert watch.fetch(watch.NHI_LIST) == b"csv"
    assert len(sent) == 2 and sleeps == [30]
    for request in sent:
        assert request.full_url == watch.NHI_LIST
        assert request.get_header("User-agent") == "GutHub-regulatory-watch/1.0 (+https://guthub.tw)"
        assert request.get_header("Accept") == "text/csv, application/json, application/zip, application/pdf, */*;q=0.8"


def test_fetch_gives_up_after_its_attempts_without_really_waiting(monkeypatch: pytest.MonkeyPatch) -> None:
    import http.client

    def urlopen(request: object, timeout: float) -> FakeResponse:
        raise http.client.RemoteDisconnected("Remote end closed connection without response")

    sleeps: list[float] = []
    monkeypatch.setattr(watch, "urlopen", urlopen)
    monkeypatch.setattr(watch.time, "sleep", sleeps.append)
    with pytest.raises(watch.SourceUnavailableError, match="Remote end closed"):
        watch.fetch(watch.NHI_LIST)
    assert sleeps == [30, 60]


NHI_DOWN = watch.SourceUnavailableError("Remote end closed connection without response", transient=True)
TFDA_CARD = row("Panitumumab + FOLFOX", "9.53._20260201.pdf", "衛署菌疫輸字第000941號", checked="2026-02-01")
TFDA_TITLE = "[G5 監測] TFDA 許可證 衛署菌疫輸字第000941號 於 2026-03-01 異動"


def json_lines(out: str) -> list[dict]:
    return [json.loads(line) for line in out.strip().splitlines() if line.startswith("{")]


def test_the_morning_run_defers_an_unreachable_source_and_succeeds(capsys: pytest.CaptureFixture[str]) -> None:
    issues = FakeIssues(existing=[])
    fetch = fetcher({watch.NHI_LIST: NHI_DOWN, watch.TFDA_LICENCES: TFDA})
    assert watch.run([TFDA_CARD], fetch, issues, defer_source_failure=True) == 0
    assert issues.created == [TFDA_TITLE]  # the source that answered is still handled
    summary, warning = json_lines(capsys.readouterr().out)
    assert summary["failedSources"] == [watch.NHI_LIST] and summary["opened"] == 1
    assert warning == {
        "job": "regulatory-watch",
        "severity": "WARNING",
        "deferred": True,
        "failedSources": [watch.NHI_LIST],
        "retryAt": "12:00 Asia/Taipei",
    }


def test_the_noon_retry_still_failing_transiently_warns_and_exits_0(capsys: pytest.CaptureFixture[str]) -> None:
    # #602: RemoteDisconnected at noon no longer alerts (ADR-0062); a failure that is not transient still does.
    issues = FakeIssues(existing=[TFDA_TITLE])  # opened by the morning run
    fetch = fetcher({watch.NHI_LIST: NHI_DOWN, watch.TFDA_LICENCES: TFDA})
    assert watch.run([TFDA_CARD], fetch, issues) == 0
    assert issues.created == []
    summary, warning = json_lines(capsys.readouterr().out)
    assert summary["failedSources"] == [watch.NHI_LIST] and "deferred" not in summary
    assert warning == {
        "job": "regulatory-watch",
        "severity": "WARNING",
        "deferred": True,
        "failedSources": [watch.NHI_LIST],
    }


class FakeCards:
    """app.topics for two runs: apply rewrites the rows as nhi_auto_update.write would, and each run reloads them."""

    def __init__(self, cards: list[tuple[str, dict]]) -> None:
        self.cards = list(cards)
        self.applied: list[str] = []

    def apply(self, chapter: str, checked: str, current: tuple[str, str], affected: list, text: str) -> None:
        self.applied.append(f"{chapter}{current[0]}")
        today = date(2026, 12, 12)
        self.cards = [
            (topic, nhi_auto_update._moved(r, chapter, checked, current, today) if (topic, r) in affected else r)
            for topic, r in self.cards
        ]


NEWER = NHI.replace(b"9.27._20260501", b"9.27._20261101")
NEW_PDF = RULE.format("9.27._20261101.pdf")


def test_a_noon_rerun_after_a_good_morning_neither_reopens_issues_nor_reapplies(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(watch.nhi_rules, "pdf_text", lambda pdf: "rule text")
    db = FakeCards([*CARDS, TFDA_CARD])
    issues = FakeIssues(existing=[])
    fetch = fetcher({watch.NHI_LIST: NEWER, watch.TFDA_LICENCES: TFDA, NEW_PDF: b"%PDF"})
    assert watch.run(db.cards, fetch, issues, db.apply, defer_source_failure=True) == 0  # 09:00
    assert db.applied == ["9.27.20261101"] and issues.created == [TFDA_TITLE]
    assert watch.run(db.cards, fetch, issues, db.apply) == 0  # 12:00, cards reloaded
    assert db.applied == ["9.27.20261101"] and issues.created == [TFDA_TITLE]
    morning, noon = json_lines(capsys.readouterr().out)
    assert morning["autoUpdated"] == ["9.27.20261101"] and noon["autoUpdated"] == [] and noon["opened"] == 0


def test_a_noon_retry_handles_only_what_the_morning_could_not_reach(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(watch.nhi_rules, "pdf_text", lambda pdf: "rule text")
    db = FakeCards([*CARDS, TFDA_CARD])
    issues = FakeIssues(existing=[])
    morning = fetcher({watch.NHI_LIST: NHI_DOWN, watch.TFDA_LICENCES: TFDA})
    assert watch.run(db.cards, morning, issues, db.apply, defer_source_failure=True) == 0
    assert db.applied == [] and issues.created == [TFDA_TITLE]
    noon = fetcher({watch.NHI_LIST: NEWER, watch.TFDA_LICENCES: TFDA, NEW_PDF: b"%PDF"})
    assert watch.run(db.cards, noon, issues, db.apply) == 0
    assert db.applied == ["9.27.20261101"] and issues.created == [TFDA_TITLE]


@pytest.mark.parametrize("defer", [False, True])
def test_reachable_sources_give_the_same_result_with_or_without_the_flag(
    defer: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    issues = FakeIssues(existing=[])
    fetch = fetcher({watch.NHI_LIST: NEWER, watch.TFDA_LICENCES: TFDA, NEW_PDF: OSError("offline")})
    assert watch.run([*CARDS, TFDA_CARD], fetch, issues, defer_source_failure=defer) == 0
    assert issues.created == ["[G5 監測] 健保給付規定 9.27. 有新版 20261101", TFDA_TITLE]
    assert json_lines(capsys.readouterr().out) == [
        {"job": "regulatory-watch", "findings": 2, "opened": 2, "autoUpdated": [], "failedSources": []}
    ]


def free_run_lock(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """main() takes the run lock first (#571); here it is always free. Returns the (url, key) of each lock taken.
    The lock against a real database is tested in test_overlap_locks.py."""
    taken: list[tuple[str, str]] = []

    @contextlib.contextmanager
    def try_run_lock(url: str, key: str) -> Iterator[bool]:
        taken.append((url, key))
        yield True

    monkeypatch.setattr(watch, "try_run_lock", try_run_lock)
    return taken


@pytest.mark.parametrize("flags", [[], ["--defer-source-failure"]])
def test_main_names_a_retry_only_with_the_flag(
    flags: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # NHI_DOWN is transient, so both exit 0 (ADR-0062); only the flagged run has a retry later the same day.
    issues = FakeIssues(existing=[])
    locks = free_run_lock(monkeypatch)
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/repo")
    monkeypatch.setattr(watch, "load_cards", lambda url: [TFDA_CARD])
    monkeypatch.setattr(watch, "fetch", fetcher({watch.NHI_LIST: NHI_DOWN, watch.TFDA_LICENCES: TFDA}))
    monkeypatch.setattr(watch, "GitHubIssues", lambda repo, dry_run: issues)
    monkeypatch.setattr(watch, "card_updater", lambda args: None)
    assert watch.main(["--database-url", "postgresql://unused", *flags]) == 0
    assert locks == [("postgresql://unused", watch.REGULATORY_WATCH_LOCK)]
    assert issues.created == [TFDA_TITLE]
    [deferred] = [line for line in json_lines(capsys.readouterr().out) if line.get("deferred")]
    assert deferred.get("retryAt") == (watch.RETRY_AT if flags else None)


NOT_THE_LIST = {
    "html": b"<!DOCTYPE html><html><body>\xe8\xab\x8b\xe7\xa8\x8d\xe5\xbe\x8c\xe5\x86\x8d\xe8\xa9\xa6</body></html>",
    "json": json.dumps({"code": 500, "message": "error"}).encode(),
    "empty": b"",
}


@pytest.mark.parametrize("reply", NOT_THE_LIST.values(), ids=NOT_THE_LIST.keys())
def test_an_nhi_reply_without_the_rule_column_is_an_unavailable_source(reply: bytes) -> None:
    with pytest.raises(watch.SourceUnavailableError, match="給付規定章節連結"):
        watch.rule_versions(reply)


def test_an_nhi_reply_that_is_not_utf8_is_an_unavailable_source() -> None:
    big5 = "異動,藥品代號,給付規定章節連結\n".encode("big5")
    with pytest.raises(watch.SourceUnavailableError, match="not UTF-8"):
        watch.rule_versions(big5)


def test_the_real_list_layout_still_parses() -> None:
    versions = watch.rule_versions(NHI)
    assert {chapter: version for chapter, (version, _) in versions.items()} == {
        "9.27.": "20260501",
        "9.53.": "20260201",
    }


NO_CHAPTER = {
    "header only": NHI.splitlines(keepends=True)[0],
    "links empty": re.sub(rb",https://info\.nhi\.gov\.tw/[^\r\n]*", b",", NHI),
    "link format changed": NHI.replace(b"DurgFileName=", b"FileName="),
}


@pytest.mark.parametrize("reply", NO_CHAPTER.values(), ids=NO_CHAPTER.keys())
def test_an_nhi_list_that_links_no_chapter_is_an_unavailable_source(reply: bytes) -> None:
    # The column is there, so it passes the column check; before #492's follow-up it named no chapter and every
    # card's chapter came out "不在健保用藥品項中".
    assert "給付規定章節連結".encode() in reply
    with pytest.raises(watch.SourceUnavailableError, match="links a rule chapter"):
        watch.rule_versions(reply)


SPACED_COLUMN = {
    "spaces around the name": NHI.replace(",給付規定章節連結".encode(), ", 給付規定章節連結 ".encode()),
    # Not ASCII whitespace: strip(" \t") would keep them and miss the column.
    "ideographic and no-break spaces": NHI.replace(",給付規定章節連結".encode(), ",　給付規定章節連結 ".encode()),
    "space after the BOM": (
        "﻿ 給付規定章節連結 ,藥品代號\n" + RULE.format("9.27._20260501.pdf") + ",KC00877248\n"
    ).encode(),
}


@pytest.mark.parametrize("reply", SPACED_COLUMN.values(), ids=SPACED_COLUMN.keys())
def test_the_rule_column_is_found_and_read_with_spaces_around_its_name(reply: bytes) -> None:
    versions = watch.rule_versions(reply)
    assert versions["9.27."] == ("20260501", RULE.format("9.27._20260501.pdf"))


def test_a_bom_before_the_rule_column_as_the_first_column_is_dropped() -> None:
    # The fixture's first column is 異動, so a BOM left on it goes unnoticed; here it would hide the rule column.
    reply = ("﻿給付規定章節連結,藥品代號\n" + RULE.format("9.27._20260501.pdf") + ",KC00877248\n").encode()
    assert reply.startswith(b"\xef\xbb\xbf")
    assert watch.rule_versions(reply) == {"9.27.": ("20260501", RULE.format("9.27._20260501.pdf"))}


def test_a_column_that_only_contains_the_rule_column_name_is_not_it() -> None:
    renamed = NHI.replace(",給付規定章節連結".encode(), ",給付規定章節連結備註".encode())
    with pytest.raises(watch.SourceUnavailableError, match="no 給付規定章節連結 column"):
        watch.rule_versions(renamed)


@pytest.mark.parametrize(("defer", "status"), [(False, 1), (True, 0)])
@pytest.mark.parametrize("reply", NO_CHAPTER.values(), ids=NO_CHAPTER.keys())
def test_an_nhi_list_that_links_no_chapter_opens_no_issue(
    reply: bytes, defer: bool, status: int, capsys: pytest.CaptureFixture[str]
) -> None:
    issues = FakeIssues(existing=[])
    fetch = fetcher({watch.NHI_LIST: reply, watch.TFDA_LICENCES: TFDA})
    assert watch.run(CARDS, fetch, issues, defer_source_failure=defer) == status
    assert issues.created == []
    lines = json_lines(capsys.readouterr().out)
    assert lines[0]["failedSources"] == [watch.NHI_LIST] and lines[0]["findings"] == 0
    assert [line.get("deferred") for line in lines[1:]] == ([True] if defer else [])


@pytest.mark.parametrize(("defer", "status"), [(False, 1), (True, 0)])
@pytest.mark.parametrize("reply", [NOT_THE_LIST["html"], NOT_THE_LIST["json"]], ids=["html", "json"])
def test_an_html_or_json_nhi_reply_opens_no_coverage_issue(
    reply: bytes, defer: bool, status: int, capsys: pytest.CaptureFixture[str]
) -> None:
    # Before the column check every card's chapter came out "不在健保用藥品項中" and opened an issue.
    issues = FakeIssues(existing=[])
    fetch = fetcher({watch.NHI_LIST: reply, watch.TFDA_LICENCES: TFDA})
    assert watch.run([*CARDS, TFDA_CARD], fetch, issues, defer_source_failure=defer) == status
    assert issues.created == [TFDA_TITLE]
    lines = json_lines(capsys.readouterr().out)
    assert lines[0]["failedSources"] == [watch.NHI_LIST] and lines[0]["findings"] == 1
    assert [line.get("deferred") for line in lines[1:]] == ([True] if defer else [])


@pytest.mark.parametrize("error", [ValueError("bad csv"), KeyError("給付規定章節連結")], ids=["ValueError", "KeyError"])
@pytest.mark.parametrize("defer", [False, True])
def test_a_programming_error_is_not_a_source_failure_even_with_the_flag(error: Exception, defer: bool) -> None:
    issues = FakeIssues(existing=[])
    fetch = fetcher({watch.NHI_LIST: error, watch.TFDA_LICENCES: TFDA})
    with pytest.raises(type(error)):
        watch.run([TFDA_CARD], fetch, issues, defer_source_failure=defer)
    assert issues.created == []


@pytest.mark.parametrize("error", [ValueError("unknown url type"), KeyError("x")], ids=["ValueError", "KeyError"])
def test_fetch_raises_a_non_network_error_at_once_without_retrying(
    error: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[object] = []

    def urlopen(request: object, timeout: float) -> FakeResponse:
        calls.append(request)
        raise error

    sleeps: list[float] = []
    monkeypatch.setattr(watch, "urlopen", urlopen)
    monkeypatch.setattr(watch.time, "sleep", sleeps.append)
    with pytest.raises(type(error)) as raised:
        watch.fetch(watch.NHI_LIST)
    assert raised.value is error and len(calls) == 1 and sleeps == []


def test_main_sends_the_user_agent_and_accept_to_the_list_the_export_and_the_rule_pdf(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import urllib.request

    replies = {watch.NHI_LIST: NEWER, watch.TFDA_LICENCES: TFDA, NEW_PDF: b"%PDF"}
    sent: list[urllib.request.Request] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> FakeResponse:
        sent.append(request)
        return FakeResponse(replies[request.full_url])  # any other URL fails the test with KeyError

    db = FakeCards([*CARDS, TFDA_CARD])
    issues = FakeIssues(existing=[])
    monkeypatch.setattr(watch, "urlopen", urlopen)
    monkeypatch.setattr(watch.time, "sleep", lambda seconds: pytest.fail("no request failed, nothing should wait"))
    monkeypatch.setattr(watch.nhi_rules, "pdf_text", lambda pdf: "rule text")
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/repo")
    monkeypatch.setattr(watch, "load_cards", lambda url: db.cards)
    monkeypatch.setattr(watch, "GitHubIssues", lambda repo, dry_run: issues)
    monkeypatch.setattr(watch, "card_updater", lambda args: db.apply)
    locks = free_run_lock(monkeypatch)
    assert watch.main(["--database-url", "postgresql://unused", "--defer-source-failure"]) == 0
    assert locks == [("postgresql://unused", watch.REGULATORY_WATCH_LOCK)]
    assert db.applied == ["9.27.20261101"]  # the PDF was read on the way
    assert sorted(request.full_url for request in sent) == sorted(replies)
    for request in sent:
        assert request.get_header("User-agent") == watch.USER_AGENT, request.full_url
        assert request.get_header("Accept") == watch.ACCEPT, request.full_url


@pytest.mark.parametrize("defer", [True, False])
def test_both_sources_down(defer: bool, capsys: pytest.CaptureFixture[str]) -> None:
    # Both transiently: either run succeeds and names both sources; only the 09:00 one names a retry (ADR-0062).
    issues = FakeIssues(existing=[])
    tfda_down = watch.SourceUnavailableError("timed out", transient=True)
    fetch = fetcher({watch.NHI_LIST: NHI_DOWN, watch.TFDA_LICENCES: tfda_down})
    assert watch.run([*CARDS, TFDA_CARD], fetch, issues, defer_source_failure=defer) == 0
    assert issues.created == []
    lines = json_lines(capsys.readouterr().out)
    assert lines[0]["failedSources"] == [watch.NHI_LIST, watch.TFDA_LICENCES]
    [deferred] = [line for line in lines if line.get("deferred")]
    assert deferred["failedSources"] == [watch.NHI_LIST, watch.TFDA_LICENCES]
    assert deferred.get("retryAt") == (watch.RETRY_AT if defer else None)


def test_the_tfda_export_is_read_from_its_zip(tmp_path: Path) -> None:
    import zipfile

    archive = tmp_path / "37.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("37_5.json", TFDA.decode())
    assert set(watch.licences(archive.read_bytes())) == {"衛署菌疫輸字第000877號", "衛署菌疫輸字第000941號"}


def zipped(*members: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
        for i, member in enumerate(members):
            z.writestr(f"37_{i}.json", member)
    return buffer.getvalue()


def corrupt_member(archive: bytes) -> bytes:
    """The central directory is intact but the compressed data is not."""
    start = archive.index(b"PK\x03\x04") + 30 + len("37_0.json")
    return archive[:start] + b"\xff" * 16 + archive[start + 16 :]


NOT_THE_EXPORT = {
    "empty object": b"{}",
    "object": json.dumps({"success": False, "message": "系統維護中"}, ensure_ascii=False).encode(),
    "html": b"<!DOCTYPE html><html><body>maintenance</body></html>",
    "not json": b"temporarily unavailable",
    "not utf8": json.dumps([{"許可證字號": "衛署菌疫輸字第000877號"}], ensure_ascii=False).encode("big5"),
    "items not objects": json.dumps(["衛署菌疫輸字第000877號"], ensure_ascii=False).encode(),
    "empty list": b"[]",
    "no licence field": json.dumps([{"license": "x", "異動日期": "2026/01/01"}]).encode(),
    "broken zip": b"PK\x03\x04 not really a zip",
    "empty zip": zipped(),
    "zip not json": zipped(b"<html>maintenance</html>"),
    "zip data corrupt": corrupt_member(zipped(TFDA * 4)),
}


@pytest.mark.parametrize("reply", NOT_THE_EXPORT.values(), ids=NOT_THE_EXPORT.keys())
def test_a_tfda_reply_that_is_not_the_export_is_an_unavailable_source(reply: bytes) -> None:
    with pytest.raises(watch.SourceUnavailableError, match=re.escape(watch.TFDA_LICENCES)):
        watch.licences(reply)


@pytest.mark.parametrize(("defer", "status"), [(False, 1), (True, 0)])
@pytest.mark.parametrize(
    "reply", [NOT_THE_EXPORT[k] for k in ("empty object", "html", "empty list")], ids=["{}", "html", "[]"]
)
def test_a_tfda_reply_that_is_not_the_export_opens_no_issue(
    reply: bytes, defer: bool, status: int, capsys: pytest.CaptureFixture[str]
) -> None:
    # Before the check, "{}" or [] reported every card's licence as "已註銷或不在清單中"; HTML crashed the run.
    issues = FakeIssues(existing=[])
    fetch = fetcher({watch.NHI_LIST: NHI, watch.TFDA_LICENCES: reply})
    assert watch.run(CARDS, fetch, issues, defer_source_failure=defer) == status
    assert issues.created == []
    lines = json_lines(capsys.readouterr().out)
    assert lines[0]["failedSources"] == [watch.TFDA_LICENCES] and lines[0]["findings"] == 0
    assert [line.get("deferred") for line in lines[1:]] == ([True] if defer else [])


def tfda_with(change: Callable[[dict], object]) -> bytes:
    records = json.loads(TFDA)
    for record in records:
        change(record)
    return json.dumps(records, ensure_ascii=False).encode()


def test_a_tfda_export_with_no_change_date_is_an_unavailable_source() -> None:
    # Licences and 註銷狀態 are there; only 異動日期 is empty everywhere (or renamed), so nothing would look changed.
    reply = tfda_with(lambda record: record.update({"異動日期": ""}))
    assert all("註銷狀態" in record and record["許可證字號"] for record in json.loads(reply))
    with pytest.raises(watch.SourceUnavailableError, match="異動日期"):
        watch.licences(reply)


def test_a_tfda_export_without_the_revocation_field_is_an_unavailable_source() -> None:
    # Licences and dates are there; only the 註銷狀態 key is gone (renamed), so nothing would look revoked.
    reply = tfda_with(lambda record: record.pop("註銷狀態"))
    assert all(record["異動日期"] and record["許可證字號"] for record in json.loads(reply))
    with pytest.raises(watch.SourceUnavailableError, match="註銷狀態"):
        watch.licences(reply)


def test_an_empty_revocation_status_is_a_valid_licence() -> None:
    # The real export leaves 註銷狀態 "" for a licence in force: the key must exist, its value may be empty.
    assert all(record["註銷狀態"] == "" for record in json.loads(TFDA))
    assert not any(licence.revoked for licence in watch.licences(TFDA).values())


@pytest.mark.parametrize("blank", ["   ", "　\t"], ids=["spaces", "ideographic space and tab"])
def test_a_change_date_of_only_whitespace_everywhere_is_an_unavailable_source(blank: str) -> None:
    reply = tfda_with(lambda record: record.update({"異動日期": blank}))
    with pytest.raises(watch.SourceUnavailableError, match="異動日期"):
        watch.licences(reply)


@pytest.mark.parametrize("value", [20260301, 20260301.0], ids=["int", "float"])
def test_a_numeric_change_date_is_normalised_without_crashing(value: int | float) -> None:
    found = watch.licences(tfda_with(lambda record: record.update({"異動日期": value})))
    assert set(found) == {"衛署菌疫輸字第000877號", "衛署菌疫輸字第000941號"}
    assert {licence.changed for licence in found.values()} == {"2026-03-01"}


READABLE_DATES = {
    "dashes": ("2026-03-01", "2026-03-01"),
    "slashes": ("2026/03/01", "2026-03-01"),
    "dots": ("2026.03.01", "2026-03-01"),
    "slashes unpadded": ("2026/3/1", "2026-03-01"),
    "dashes unpadded": ("2026-3-1", "2026-03-01"),
    "dots unpadded": ("2026.3.1", "2026-03-01"),
    "roc slashes": ("115/03/01", "2026-03-01"),
    "roc dashes unpadded": ("115-3-1", "2026-03-01"),
    "roc dots": ("115.03.01", "2026-03-01"),
    "roc two-digit year": ("99/3/1", "2010-03-01"),
    "roc two-digit year padded": ("99/03/01", "2010-03-01"),
    "roc 7 digits int": (1150301, "2026-03-01"),
    "roc 7 digits text": ("1150301", "2026-03-01"),
    "8 digits int": (20260301, "2026-03-01"),
    "8 digits float": (20260301.0, "2026-03-01"),
    "8 digits text": ("20260301", "2026-03-01"),
    "surrounding spaces": ("  2026/03/01\t", "2026-03-01"),
    "ideographic spaces": ("　115/03/01　", "2026-03-01"),
    "leap day": ("113/02/29", "2024-02-29"),
    # A time after one space or a T; the date is taken as written, never converted to another zone.
    "space and seconds": ("2026/03/01 12:30:45", "2026-03-01"),
    "space without seconds": ("2026-03-01 12:30", "2026-03-01"),
    "T and seconds": ("2026-03-01T12:30:45", "2026-03-01"),
    "T without seconds": ("2026-03-01T00:00", "2026-03-01"),
    "fractional seconds and Z": ("2026-03-01T12:30:45.123Z", "2026-03-01"),
    "offset with colon": ("2026-03-01T23:59:59+08:00", "2026-03-01"),
    "offset without colon": ("2026-03-01 00:00:00+0800", "2026-03-01"),
    "Z late in the day is not converted": ("2026-03-01T23:30:00Z", "2026-03-01"),
    "negative offset is not converted": ("2026-03-01T00:30:00-05:00", "2026-03-01"),
    "roc with a time": ("115/03/01 08:00", "2026-03-01"),
    "dots and a time": ("115.3.1 08:00:00", "2026-03-01"),
    "chinese roc padded": ("115年03月01日", "2026-03-01"),
    "chinese roc unpadded": ("115年3月1日", "2026-03-01"),
    "chinese gregorian": ("2026年3月1日", "2026-03-01"),
    "chinese two-digit roc year": ("99年3月1日", "2010-03-01"),
    "chinese with spaces around": ("　115年3月1日 ", "2026-03-01"),
}


@pytest.mark.parametrize(("value", "expected"), READABLE_DATES.values(), ids=READABLE_DATES.keys())
def test_a_change_date_is_normalised_to_iso(value: object, expected: str) -> None:
    found = watch.licences(tfda_with(lambda record: record.update({"異動日期": value})), today=on(TODAY))
    assert {licence.changed for licence in found.values()} == {expected}


UNREADABLE_DATES = {
    "hour 25": "2026-03-01 25:00",
    "hour 24": "2026-03-01T24:00:00",
    "minute 61": "2026-03-01 12:61",
    "second 60": "2026-03-01 12:30:60",
    "one-digit hour": "2026-03-01 8:00",
    "hour only": "2026-03-01 12",
    "fraction without seconds": "2026-03-01T12:30.5",
    "two spaces before the time": "2026-03-01  12:30",
    "lowercase t": "2026-03-01t12:30",
    "text after the time": "2026-03-01 12:30:00 GMT",
    "text before the time": "2026-03-01 at 12:30",
    "am/pm": "2026/03/01 12:30 PM",
    "unknown zone letter": "2026-03-01T12:30:00A",
    "chinese with a time": "115年3月1日 08:00",
    "chinese without 日": "115年3月1",
    "chinese with text after": "115年3月1日起",
    "chinese 3-digit month": "115年003月1日",
    "chinese no such day": "115年2月30日",
    "year 1989": "1989-12-31",
    "roc 1-digit year": "15/3/1",
    "year 2099": "2099/01/01",
    "year next year + 1": "2028-01-01",
    "roc 7 digits before 1990": "0781231",
    "roc 7 digits after next year": "1170101",
    "8 digits before 1990": "19891231",
    "chinese before 1990": "78年12月31日",
    "time after next year": "2028-01-01T00:00:00Z",
    "no such day": "2026-02-30",
    "roc no such day": "115/02/30",
    "month 13": "2026-13-01",
    "not a leap year": "2026/02/29",
    "underscores": "2026_03_01",
    "mixed separators": "2026/03-01",
    "text before": "x2026-03-01",
    "text after": "2026-03-01x",
    "5-digit year": "12026-03-01",
    "3-digit month": "2026-003-01",
    "6 digits": "260301",
    "9 digits": "120260301",
    "6 digits int": 260301,
    "negative int": -20260301,
    "fractional float": 20260301.5,
    "float text": "20260301.0",
    "full-width digits": "２０２６-03-01",
    "true": True,
    "false": False,
    "list": ["2026-03-01"],
}


@pytest.mark.parametrize("value", UNREADABLE_DATES.values(), ids=UNREADABLE_DATES.keys())
def test_an_unreadable_change_date_is_an_unavailable_source(value: object) -> None:
    # Every record here is cited (cited=None), so the first unreadable date stops the export.
    with pytest.raises(watch.SourceUnavailableError, match=re.escape(watch.TFDA_LICENCES)) as raised:
        watch.licences(tfda_with(lambda record: record.update({"異動日期": value})), today=on(TODAY))
    assert "異動日期" in str(raised.value) and str(value)[:30] in str(raised.value)


def test_one_unreadable_change_date_of_a_cited_licence_makes_the_whole_export_unavailable() -> None:
    # The other records are fine; a cited licence's date read wrongly could hide its change, so it is never skipped.
    records = json.loads(TFDA)
    records[1]["異動日期"] = "A" * 30 + "B" * 30
    with pytest.raises(watch.SourceUnavailableError) as raised:
        watch.licences(json.dumps(records, ensure_ascii=False).encode(), {"衛署菌疫輸字第000877號"}, on(TODAY))
    message = str(raised.value)
    assert "A" * 30 in message and "B" not in message  # the value is cut at 30 characters
    assert "Erbitux" not in message and "直腸結腸癌" not in message  # the record itself is not printed


@pytest.mark.parametrize(("checked", "opened"), [("2026-02-01", [TFDA_TITLE]), ("2026-03-02", [])])
def test_a_roc_change_date_is_compared_with_the_card_as_a_date(checked: str, opened: list[str]) -> None:
    # Read as text, "115-03-01" sorted before every 20xx checkedAt, so the change was never reported.
    records = json.loads(TFDA)
    records[2]["異動日期"] = "115/03/01"
    card = row("Panitumumab + FOLFOX", "9.53._20260201.pdf", "衛署菌疫輸字第000941號", checked=checked)
    issues = FakeIssues(existing=[])
    fetch = fetcher({watch.NHI_LIST: NHI, watch.TFDA_LICENCES: json.dumps(records, ensure_ascii=False).encode()})
    assert watch.run([card], fetch, issues) == 0
    assert issues.created == opened


def test_a_change_date_on_only_some_records_is_a_valid_export() -> None:
    records = json.loads(TFDA)
    for record in records[1:]:
        record["異動日期"] = ""
    found = watch.licences(json.dumps(records, ensure_ascii=False).encode())
    assert found["衛署菌疫輸字第000877號"].changed == "2025-08-27"


def test_a_revocation_field_on_only_some_records_is_a_valid_export() -> None:
    records = json.loads(TFDA)
    for record in records[1:]:
        record.pop("註銷狀態")
    found = watch.licences(json.dumps(records, ensure_ascii=False).encode())
    assert set(found) == {"衛署菌疫輸字第000877號", "衛署菌疫輸字第000941號"}
    assert not any(licence.revoked for licence in found.values())


BOM = b"\xef\xbb\xbf"


@pytest.mark.parametrize("reply", [BOM + TFDA, zipped(BOM + TFDA)], ids=["json", "zip"])
def test_a_tfda_export_starting_with_a_bom_is_read(reply: bytes) -> None:
    assert not TFDA.startswith(BOM)
    assert set(watch.licences(reply)) == {"衛署菌疫輸字第000877號", "衛署菌疫輸字第000941號"}


def patched_zip(*, flags: int = 0, method: int | None = None) -> bytes:
    """A one-member stored zip of the fixture with general-purpose flag bits set or the compression method replaced,
    in both the local header and the central directory."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as z:
        z.writestr("37_0.json", TFDA)
    data = bytearray(buffer.getvalue())
    for signature, flag_at in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        start = data.index(signature)
        data[start + flag_at] |= flags
        if method is not None:
            data[start + flag_at + 2 : start + flag_at + 4] = method.to_bytes(2, "little")
    return bytes(data)


UNREADABLE_ZIP = {
    "encrypted": (patched_zip(flags=0x1), RuntimeError),
    "unsupported compression": (patched_zip(method=1), NotImplementedError),  # 1 = shrunk
}


@pytest.mark.parametrize(("reply", "cause"), UNREADABLE_ZIP.values(), ids=UNREADABLE_ZIP.keys())
def test_an_encrypted_or_unsupported_zip_is_an_unavailable_source(reply: bytes, cause: type[Exception]) -> None:
    with zipfile.ZipFile(io.BytesIO(reply)) as archive, pytest.raises(cause):
        archive.read("37_0.json")  # the zip itself raises the error licences() has to convert
    with pytest.raises(watch.SourceUnavailableError, match=re.escape(watch.TFDA_LICENCES)) as raised:
        watch.licences(reply)
    assert type(raised.value.__cause__) is cause


NHI_RENUMBERED = NHI.replace(b"9.27.", b"9.97.").replace(b"9.53.", b"9.98.")
TFDA_RENUMBERED = TFDA.replace("第000877號".encode(), "第100877號".encode()).replace(
    "第000941號".encode(), "第100941號".encode()
)


def test_an_nhi_list_with_none_of_the_cited_chapters_is_an_unavailable_source() -> None:
    def apply(*args: object) -> None:
        pytest.fail("nothing is applied from a list that has none of the cards' chapters")

    with pytest.raises(watch.SourceUnavailableError, match=r"none of the cited chapters 9\.27\., 9\.53\."):
        watch.nhi_findings(CARDS, watch.rule_versions(NHI_RENUMBERED), lambda link: "text", apply)


def test_a_tfda_export_with_none_of_the_cited_licences_is_an_unavailable_source() -> None:
    with pytest.raises(watch.SourceUnavailableError, match="none of the cited licences 衛署菌疫輸字第000877號"):
        watch.tfda_findings(CARDS, watch.licences(TFDA_RENUMBERED))


def test_a_tfda_export_missing_only_some_cited_licences_still_reports_each() -> None:
    gone = TFDA.replace("第000941號".encode(), "第100941號".encode())
    assert titles(watch.tfda_findings(CARDS, watch.licences(gone))) == [
        "[G5 監測] TFDA 許可證 衛署菌疫輸字第000941號 已註銷或不在清單中"
    ]


def test_an_nhi_list_missing_only_some_cited_chapters_still_reports_each() -> None:
    gone = NHI.replace(b"9.27.", b"9.97.")
    assert titles(watch.nhi_findings(CARDS, watch.rule_versions(gone))) == [
        "[G5 監測] 健保給付規定 9.27. 不在健保用藥品項中"
    ]


UNCITED = ("mCRC-RAS-wt", {"regimen": "FOLFOX", "sources": ["https://example.org"], "checkedAt": "2026-11-17"})


def test_cards_citing_no_chapter_or_licence_raise_nothing() -> None:
    # The findings functions accept such cards; run() stops before them (see the configuration-error test below).
    assert watch.nhi_findings([UNCITED], watch.rule_versions(NHI_RENUMBERED)) == []
    assert watch.tfda_findings([UNCITED], watch.licences(TFDA_RENUMBERED)) == []


@pytest.mark.parametrize("defer", [False, True])
@pytest.mark.parametrize("cards", [[], [UNCITED]], ids=["no cards", "cards citing nothing"])
def test_cards_citing_nothing_are_a_configuration_error_that_fetches_nothing(
    cards: list, defer: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    issues = FakeIssues(existing=[])

    def get(url: str) -> bytes:
        pytest.fail(f"nothing should be fetched: {url}")

    assert watch.run(cards, get, issues, defer_source_failure=defer) == 1
    assert issues.created == []
    out = capsys.readouterr()
    assert "no card cites a NHI chapter or a TFDA licence" in out.err
    assert json_lines(out.out) == []


CHAPTER_ONLY = ("mCRC-RAS-wt", {**CARDS[0][1], "tfdaNote": ""})  # text without a licence is the error below
LICENCE_ONLY = ("mCRC-RAS-wt", {**CARDS[0][1], "sources": []})  # text without a chapter is the error below
NOTE_WITHOUT_LICENCE = ("mCRC-RAS-wt", {**CARDS[0][1], "tfdaNote": "品名（衛福部許可證 000877）"})


@pytest.mark.parametrize("card", [CHAPTER_ONLY, LICENCE_ONLY], ids=["chapter only", "licence only"])
def test_cards_citing_only_a_chapter_or_only_a_licence_still_run(card: tuple[str, dict]) -> None:
    fetched: list[str] = []

    def get(url: str) -> bytes:
        fetched.append(url)
        return {watch.NHI_LIST: NHI, watch.TFDA_LICENCES: TFDA}[url]

    assert watch.run([card], get, FakeIssues(existing=[])) == 0
    assert fetched == [watch.NHI_LIST, watch.TFDA_LICENCES]


@pytest.mark.parametrize("defer", [False, True])
def test_chapter_cards_whose_tfda_notes_name_no_licence_are_a_configuration_error(
    defer: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    issues = FakeIssues(existing=[])

    def get(url: str) -> bytes:
        pytest.fail(f"nothing should be fetched: {url}")

    cards = [NOTE_WITHOUT_LICENCE, CHAPTER_ONLY]  # one note with text, one blank
    assert watch.run(cards, get, issues, defer_source_failure=defer) == 1
    assert issues.created == []
    out = capsys.readouterr()
    assert (
        "cards cite NHI chapters but none of their tfdaNote text holds a TFDA licence number (1 cards with a tfdaNote)"
        in out.err
    )
    assert json_lines(out.out) == []


NO_NOTE = ("mCRC-RAS-wt", {k: v for k, v in CARDS[0][1].items() if k != "tfdaNote"})
BLANK_NOTE = ("mCRC-RAS-wt", {**CARDS[0][1], "tfdaNote": " 　"})


@pytest.mark.parametrize(
    "cards",
    [[CHAPTER_ONLY, BLANK_NOTE], [NOTE_WITHOUT_LICENCE, CARDS[1]], [NO_NOTE]],
    ids=["tfdaNote empty or blank", "another card's tfdaNote names a licence", "no tfdaNote field"],
)
def test_chapter_cards_without_tfda_note_text_or_with_one_licence_still_run(cards: list) -> None:
    fetched: list[str] = []

    def get(url: str) -> bytes:
        fetched.append(url)
        return {watch.NHI_LIST: NHI, watch.TFDA_LICENCES: TFDA}[url]

    assert watch.run(cards, get, FakeIssues(existing=[])) == 0
    assert fetched == [watch.NHI_LIST, watch.TFDA_LICENCES]


@pytest.mark.parametrize(("defer", "status"), [(False, 1), (True, 0)])
@pytest.mark.parametrize(
    ("replies", "failed"),
    [
        ({watch.NHI_LIST: NHI_RENUMBERED, watch.TFDA_LICENCES: TFDA}, watch.NHI_LIST),
        ({watch.NHI_LIST: NHI, watch.TFDA_LICENCES: TFDA_RENUMBERED}, watch.TFDA_LICENCES),
    ],
    ids=["nhi", "tfda"],
)
def test_a_source_with_none_of_the_cited_entries_fails_the_source_and_opens_no_issue(
    replies: dict[str, bytes | Exception],
    failed: str,
    defer: bool,
    status: int,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(watch.nhi_rules, "pdf_text", lambda pdf: "rule text")
    db = FakeCards(CARDS)
    issues = FakeIssues(existing=[])
    assert watch.run(db.cards, fetcher(replies), issues, db.apply, defer_source_failure=defer) == status
    assert issues.created == [] and db.applied == []
    out = capsys.readouterr()
    assert "none of the cited" in out.err
    lines = json_lines(out.out)
    assert lines[0]["failedSources"] == [failed] and lines[0]["findings"] == 0
    assert lines[1:] == (
        [{"job": "regulatory-watch", "severity": "WARNING", "deferred": True, "failedSources": [failed],
          "retryAt": "12:00 Asia/Taipei"}] if defer else []
    )  # fmt: skip


def test_licences_listed_after_a_shared_prefix_are_all_read() -> None:
    note = "Lumakras（衛部藥輸字第029167號、第028291號）與 Opdivo（衛部菌疫輸字第001013號）"
    assert watch.licence_numbers(note) == ["衛部藥輸字第029167號", "衛部藥輸字第028291號", "衛部菌疫輸字第001013號"]


# --- only cited licences need a readable 異動日期 (Quincy's review of #501, Paul's decision) ------------------------

CITED = {"衛署菌疫輸字第000877號", "衛署菌疫輸字第000941號"}  # the fixture's licences, cited by CARDS
BAD = "2026/03/01 25:00"  # no such hour: still unreadable


def record(number: str | None, changed: object, name: str = "Filler") -> dict:
    fields = {"註銷狀態": "", "異動日期": changed, "英文品名": name, "適應症": "其他適應症"}
    return fields if number is None else {"許可證字號": number, **fields}


def export(*extra: dict, dated: int) -> bytes:
    """The fixture's three records, `extra`, then readable uncited records until `dated` records have a 異動日期."""
    records = [*json.loads(TFDA), *extra]
    have = sum(1 for r in records if str(r["異動日期"]).strip())
    assert have <= dated
    records += [record(f"衛部藥輸字第{n:06d}號", "2025/01/01") for n in range(dated - have)]
    return json.dumps(records, ensure_ascii=False).encode()


def unrelated(count: int, value: object = BAD) -> list[dict]:
    return [record(f"衛部藥輸字第8{n:05d}號", value, "Unrelated") for n in range(count)]


def warnings(err: str) -> list[str]:
    return [line for line in err.splitlines() if "WARNING" in line]


UNRELATED_BAD = {
    "uncited licence": record("衛部藥輸字第099999號", BAD, "Unrelated"),
    "no licence number": record(None, BAD, "Unrelated"),
    "blank licence number": record("", BAD, "Unrelated"),
}


@pytest.mark.parametrize("defer", [False, True])
@pytest.mark.parametrize("bad", UNRELATED_BAD.values(), ids=UNRELATED_BAD.keys())
def test_an_unrelated_record_with_an_unreadable_date_does_not_hide_a_cited_licence_change(
    bad: dict, defer: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    # Quincy's case: the cited licence really changed, another record's date cannot be read. Before: exit 1, no issue.
    issues = FakeIssues(existing=[])
    fetch = fetcher({watch.NHI_LIST: NHI, watch.TFDA_LICENCES: export(bad, dated=100)})
    assert watch.run([TFDA_CARD], fetch, issues, defer_source_failure=defer, today=on(TODAY)) == 0
    assert issues.created == [TFDA_TITLE]
    out = capsys.readouterr()
    assert warnings(out.err) == [f"WARNING: skipped 1 of 100 TFDA records with an unreadable 異動日期 (e.g. {BAD!r})"]
    assert json_lines(out.out) == [
        {"job": "regulatory-watch", "findings": 1, "opened": 1, "autoUpdated": [], "failedSources": []}
    ]


def test_an_unreadable_date_of_a_cited_licence_is_unavailable_even_among_many_records() -> None:
    # One of 1000 (0.1%): the ratio would pass, but the record is the cited licence's own.
    reply = export(record("衛署菌疫輸字第000941號", BAD), dated=1000)
    with pytest.raises(watch.SourceUnavailableError, match=re.escape(f"unreadable 異動日期 {BAD!r}")):
        watch.licences(reply, CITED, on(TODAY))
    assert watch.licences(reply, {"衛署菌疫輸字第000877號"}, on(TODAY))  # not cited: skipped


@pytest.mark.parametrize(("defer", "status"), [(False, 1), (True, 0)])
def test_a_cited_licence_with_an_unreadable_date_fails_the_tfda_source(
    defer: bool, status: int, capsys: pytest.CaptureFixture[str]
) -> None:
    issues = FakeIssues(existing=[])
    reply = export(record("衛署菌疫輸字第000941號", BAD), dated=1000)
    fetch = fetcher({watch.NHI_LIST: NHI, watch.TFDA_LICENCES: reply})
    assert watch.run([TFDA_CARD], fetch, issues, defer_source_failure=defer, today=on(TODAY)) == status
    assert issues.created == []
    out = capsys.readouterr()
    assert f"source unavailable: {watch.TFDA_LICENCES}: unreadable 異動日期 {BAD!r}" in out.err
    assert warnings(out.err) == []
    lines = json_lines(out.out)
    assert lines[0]["failedSources"] == [watch.TFDA_LICENCES]
    assert [line.get("deferred") for line in lines[1:]] == ([True] if defer else [])


@pytest.mark.parametrize(
    ("dated", "skipped", "readable"),
    [(200, 2, True), (200, 3, False), (100, 1, True), (100, 2, False)],
    ids=["2 of 200 is 1%", "3 of 200 is 1.5%", "1 of 100 is 1%", "2 of 100 is 2%"],
)
def test_more_than_1_percent_of_dated_records_skipped_is_an_unavailable_source(
    dated: int, skipped: int, readable: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    reply = export(*unrelated(skipped), dated=dated)
    if readable:
        assert set(watch.licences(reply, CITED, on(TODAY))) >= CITED
        assert f"skipped {skipped} of {dated} TFDA records" in capsys.readouterr().err
        return
    percent = f"{100 * skipped / dated:.1f}%"
    with pytest.raises(watch.SourceUnavailableError, match=re.escape(f"{skipped} of {dated} records")) as raised:
        watch.licences(reply, CITED, on(TODAY))
    assert percent in str(raised.value) and "more than 1%" in str(raised.value)
    assert warnings(capsys.readouterr().err) == []


@pytest.mark.parametrize(("skipped", "readable"), [(1, True), (2, False)])
def test_records_with_a_blank_date_are_not_counted_in_the_1_percent(
    skipped: int, readable: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    # 100 dated records and 100 blank ones: 2 skipped is 2% of the dated records, not 1% of all 200.
    reply = export(*unrelated(skipped), *unrelated(100, " "), dated=100)
    if readable:
        watch.licences(reply, CITED, on(TODAY))
        assert "skipped 1 of 100 TFDA records" in capsys.readouterr().err
    else:
        with pytest.raises(watch.SourceUnavailableError, match="2 of 100 records"):
            watch.licences(reply, CITED, on(TODAY))


def test_a_skipped_record_never_replaces_a_dated_record_of_the_same_licence() -> None:
    number = "衛部藥輸字第099999號"
    later = "2099/01/01"  # out of range, so unreadable; read as text it would sort after the real date
    reply = export(record(number, later), record(number, "2025/08/27", "Real"), record(number, later), dated=300)
    found = watch.licences(reply, CITED, on(TODAY))
    assert found[number] == watch.Licence("2025-08-27", False, "Real", "其他適應症")


def test_the_skip_warning_is_one_line_with_at_most_three_values_cut_at_30_characters(
    capsys: pytest.CaptureFixture[str],
) -> None:
    values = ["A" * 30 + "B" * 30, "C" * 30 + "D", "2026年3月1日 08:00", "fourth value"]
    bad = [record(f"衛部藥輸字第7{n:05d}號", value, "SecretName") for n, value in enumerate(values)]
    watch.licences(export(*bad, dated=400), CITED, on(TODAY))
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and warnings(err) == [
        "WARNING: skipped 4 of 400 TFDA records with an unreadable 異動日期"
        f" (e.g. {'A' * 30!r}, {'C' * 30!r}, '2026年3月1日 08:00')"
    ]
    assert "fourth" not in err and "SecretName" not in err and "衛部藥輸字" not in err and "其他適應症" not in err


def test_a_clean_export_prints_no_warning(capsys: pytest.CaptureFixture[str]) -> None:
    watch.licences(export(dated=100), CITED, on(TODAY))
    assert capsys.readouterr().err == ""


# --- the year must be from 1990 to next year, by the injected clock ------------------------------------------------

YEARS = {
    "1989 rejected": (date(2026, 12, 12), "1989/12/31", None),
    "1990 accepted": (date(2026, 12, 12), "1990/01/01", "1990-01-01"),
    "next year accepted": (date(2026, 12, 12), "2027/12/31", "2027-12-31"),
    "next year + 1 rejected": (date(2026, 12, 12), "2028/01/01", None),
    "roc 15/3/1 (1926) rejected": (date(2026, 12, 12), "15/3/1", None),
    "roc 79 (1990) accepted": (date(2026, 12, 12), "79/1/1", "1990-01-01"),
    "2099 rejected": (date(2026, 12, 12), "2099-01-01", None),
    "roc 7 digits 1989 rejected": (date(2026, 12, 12), "0781231", None),
    "roc 7 digits 1990 accepted": (date(2026, 12, 12), "0790101", "1990-01-01"),
    "roc 7 digits next year + 1 rejected": (date(2026, 12, 12), "1170101", None),
    "8 digits 1989 rejected": (date(2026, 12, 12), 19891231, None),
    "chinese roc next year accepted": (date(2026, 12, 12), "116年12月31日", "2027-12-31"),
    "with a time next year + 1 rejected": (date(2026, 12, 12), "2028-01-01T00:00:00+08:00", None),
    # Far from the real date, so a clock read anywhere but `today` fails these.
    "2040 clock: 2041 accepted": (date(2040, 6, 1), "2041/12/31", "2041-12-31"),
    "2040 clock: 2042 rejected": (date(2040, 6, 1), "2042/01/01", None),
    "2040 clock: roc 130 accepted": (date(2040, 6, 1), "130/06/01", "2041-06-01"),
    "new year's eve: next year accepted": (date(2030, 12, 31), "2031/12/31", "2031-12-31"),
    "new year's eve: the year after rejected": (date(2030, 12, 31), "2032/01/01", None),
    "new year's day: the year after accepted": (date(2031, 1, 1), "2032/01/01", "2032-01-01"),
    "new year's day: two years on rejected": (date(2031, 1, 1), "2033/01/01", None),
}


@pytest.mark.parametrize(("today", "value", "expected"), YEARS.values(), ids=YEARS.keys())
def test_a_change_date_must_fall_between_1990_and_next_year(today: date, value: object, expected: str | None) -> None:
    reply = tfda_with(lambda record: record.update({"異動日期": value}))
    if expected is None:
        with pytest.raises(watch.SourceUnavailableError, match="unreadable 異動日期"):
            watch.licences(reply, today=on(today))
    else:
        assert {licence.changed for licence in watch.licences(reply, today=on(today)).values()} == {expected}


def test_run_passes_its_clock_to_the_tfda_export() -> None:
    # 2041 is a change on a 2040 clock and unreadable on the frozen default one.
    reply = tfda_with(lambda record: record.update({"異動日期": "2041/03/01"}))
    fetch = fetcher({watch.NHI_LIST: NHI, watch.TFDA_LICENCES: reply})
    issues = FakeIssues(existing=[])
    assert watch.run([TFDA_CARD], fetch, issues, today=on(date(2040, 6, 1))) == 0
    assert issues.created == ["[G5 監測] TFDA 許可證 衛署菌疫輸字第000941號 於 2041-03-01 異動"]
    assert watch.run([TFDA_CARD], fetch, FakeIssues(existing=[])) == 1


def test_the_default_clock_is_the_date_in_taipei(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys.modules[__name__], "NOW", datetime(2026, 12, 31, 16, 30, tzinfo=UTC))
    assert watch.taipei_today() == date(2027, 1, 1)  # still 12-31 in UTC


# --- licence-citing cards whose sources link no chapter (the reverse of the tfdaNote check) -----------------------

SOURCES_WITHOUT_CHAPTER = (
    "mCRC-RAS-wt",
    {
        **CARDS[0][1],
        "sources": [
            "https://data.fda.gov.tw/data/opendata/export/37/json",
            "https://info.nhi.gov.tw/api/INAE3000/INAE3000S01/getPDF?FileName=9.27._20260501.pdf",  # link format changed
        ],
    },
)


@pytest.mark.parametrize("defer", [False, True])
def test_licence_cards_whose_sources_link_no_chapter_are_a_configuration_error(
    defer: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    issues = FakeIssues(existing=[])

    def get(url: str) -> bytes:
        pytest.fail(f"nothing should be fetched: {url}")

    cards = [SOURCES_WITHOUT_CHAPTER, LICENCE_ONLY]  # one card with sources, one without
    assert watch.run(cards, get, issues, defer_source_failure=defer) == 1
    assert issues.created == []
    out = capsys.readouterr()
    assert (
        "cards cite TFDA licences but none of their sources holds an NHI chapter link (1 cards with sources)" in out.err
    )
    assert json_lines(out.out) == []


NO_SOURCES = ("mCRC-RAS-wt", {k: v for k, v in CARDS[0][1].items() if k != "sources"})
BLANK_SOURCES = ("mCRC-RAS-wt", {**CARDS[0][1], "sources": ["", " 　\t"]})
NON_STRING_SOURCES = ("mCRC-RAS-wt", {**CARDS[0][1], "sources": [None, 5, ["x"], {"url": "https://example.org"}]})
SOURCES_NOT_A_LIST = ("mCRC-RAS-wt", {**CARDS[0][1], "sources": None})
NON_STRING_AND_A_CHAPTER = ("mCRC-RAS-wt", {**CARDS[0][1], "sources": [None, RULE.format("9.27._20260501.pdf")]})


@pytest.mark.parametrize(
    "cards",
    [
        [LICENCE_ONLY, BLANK_SOURCES, NO_SOURCES],
        [SOURCES_WITHOUT_CHAPTER, CARDS[1]],
        [NON_STRING_SOURCES],
        [SOURCES_NOT_A_LIST],
        [NON_STRING_AND_A_CHAPTER],
    ],
    ids=[
        "sources empty, blank or missing",
        "another card's sources link a chapter",
        "only non-string sources",
        "sources not a list",
        "a non-string source beside a chapter",
    ],
)
def test_licence_cards_without_source_text_or_with_one_chapter_still_run(cards: list) -> None:
    fetched: list[str] = []

    def get(url: str) -> bytes:
        fetched.append(url)
        return {watch.NHI_LIST: NHI, watch.TFDA_LICENCES: TFDA}[url]

    assert watch.run(cards, get, FakeIssues(existing=[])) == 0
    assert fetched == [watch.NHI_LIST, watch.TFDA_LICENCES]


def test_non_string_sources_beside_text_without_a_chapter_are_the_configuration_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    card = ("mCRC-RAS-wt", {**CARDS[0][1], "sources": [None, 5, "https://example.org"]})

    def get(url: str) -> bytes:
        pytest.fail(f"nothing should be fetched: {url}")

    assert watch.run([card], get, FakeIssues(existing=[])) == 1
    assert "none of their sources holds an NHI chapter link (1 cards with sources)" in capsys.readouterr().err


# --- low-risk hardening (#504) ------------------------------------------------------------------------------------


def test_a_card_update_is_dated_in_taipei_while_utc_is_still_the_day_before(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # 2026-12-12 17:00 UTC is 2026-12-13 01:00 in Taipei: a version that takes effect on 12-13 applies, checked 12-13.
    monkeypatch.setattr(sys.modules[__name__], "NOW", datetime(2026, 12, 12, 17, 0, tzinfo=UTC))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    planned: list[tuple[list, dict]] = []
    real_plan = nhi_auto_update.plan

    def plan(*args: Any) -> tuple[list, dict]:
        planned.append(result := real_plan(*args))
        return result

    monkeypatch.setattr(nhi_auto_update, "plan", plan)
    apply = watch.card_updater(argparse.Namespace(dry_run=True, database_url="postgresql://unused"))
    current = ("20261213", RULE.format("9.27._20261213.pdf"))
    apply("9.27.", "20260501", current, [CARDS[0]], "9.27. 給付規定\n1. 其他藥品（115/12/13）\n")
    [(updates, relevant)] = planned
    assert relevant == {}
    assert [(r["checkedAt"], r["sources"][1]) for _, r in updates] == [("2026-12-13", current[1])]
    assert '"dryRunUpdate"' in capsys.readouterr().out


def blank_dated(blank: str, revoked: str = "") -> bytes:
    """The fixture with the cited 000941 licence's 異動日期 blank; the other records keep theirs."""

    def change(record: dict) -> None:
        if record["許可證字號"] == "衛署菌疫輸字第000941號":
            record.update({"異動日期": blank, "註銷狀態": revoked})

    return tfda_with(change)


@pytest.mark.parametrize("blank", ["", "  　"], ids=["empty", "whitespace"])
def test_a_cited_licence_with_only_a_blank_change_date_counts_as_unchanged_but_its_revocation_is_reported(
    blank: str,
) -> None:
    # ADR-0057, Quincy's L2: a blank 異動日期 is no date, so no change is reported; a revocation still is.
    issues = FakeIssues(existing=[])
    fetch = fetcher({watch.NHI_LIST: NHI, watch.TFDA_LICENCES: blank_dated(blank)})
    assert watch.run([TFDA_CARD], fetch, issues, today=on(TODAY)) == 0
    assert issues.created == []
    fetch = fetcher({watch.NHI_LIST: NHI, watch.TFDA_LICENCES: blank_dated(blank, revoked="已註銷")})
    assert watch.run([TFDA_CARD], fetch, issues, today=on(TODAY)) == 0
    assert issues.created == ["[G5 監測] TFDA 許可證 衛署菌疫輸字第000941號 已註銷或不在清單中"]


def noted(topic: str, note: object) -> tuple[str, dict]:
    """TFDA_CARD's row (chapter 9.53, licence 000941 checked before its change) under `topic`, with `note`."""
    return (topic, {**TFDA_CARD[1], "tfdaNote": note})


CHANGED_FORMAT = "品名（衛福部許可證 000941）"  # text, but not the 衛署菌疫輸字第……號 form LICENCE reads
WITHOUT_NOTE = ("no-field", {k: v for k, v in TFDA_CARD[1].items() if k != "tfdaNote"})
NOT_A_STRING = {
    "number": 941,
    "list": ["衛署菌疫輸字第000941號"],
    "dict": {"licence": "衛署菌疫輸字第000941號"},
    "bytes": "衛署菌疫輸字第000941號".encode(),
    "bool": True,
}


def test_some_cards_whose_tfda_note_names_no_licence_print_one_warning_and_the_run_goes_on(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cards = [TFDA_CARD, noted("topic-a", CHANGED_FORMAT), noted("topic-b", 941), noted("blank", " 　"),
             noted("none", None), WITHOUT_NOTE]  # fmt: skip
    issues = FakeIssues(existing=[])
    assert watch.run(cards, fetcher({watch.NHI_LIST: NHI, watch.TFDA_LICENCES: TFDA}), issues) == 0
    assert issues.created == [TFDA_TITLE]
    out = capsys.readouterr()
    assert warnings(out.err) == [
        "WARNING: 2 of 6 cards have a tfdaNote that names no TFDA licence (e.g. topic-a, topic-b)"
    ]
    assert "衛福部" not in out.err and "000941" not in out.err  # topic keys only, never the note
    assert json_lines(out.out)[0]["findings"] == 1


def test_the_warning_names_at_most_three_topics_once_each(capsys: pytest.CaptureFixture[str]) -> None:
    cards = [TFDA_CARD, *(noted(f"topic-{c}", "無") for c in "abcd"), noted("topic-a", "未在台上市")]
    assert watch.run(cards, fetcher({watch.NHI_LIST: NHI, watch.TFDA_LICENCES: TFDA}), FakeIssues([])) == 0
    assert warnings(capsys.readouterr().err) == [
        "WARNING: 5 of 6 cards have a tfdaNote that names no TFDA licence (e.g. topic-a, topic-b, topic-c)"
    ]


def test_the_warning_names_a_topic_repeated_among_the_first_three_once(capsys: pytest.CaptureFixture[str]) -> None:
    cards = [TFDA_CARD, noted("topic-a", "無"), noted("topic-a", "未在台上市"), noted("topic-b", "無"),
             noted("topic-c", "無")]  # fmt: skip
    assert watch.run(cards, fetcher({watch.NHI_LIST: NHI, watch.TFDA_LICENCES: TFDA}), FakeIssues([])) == 0
    assert warnings(capsys.readouterr().err) == [
        "WARNING: 4 of 5 cards have a tfdaNote that names no TFDA licence (e.g. topic-a, topic-b, topic-c)"
    ]


def test_cards_whose_tfda_notes_all_name_no_licence_stay_a_configuration_error_without_the_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def get(url: str) -> bytes:
        pytest.fail(f"nothing should be fetched: {url}")

    cards = [noted("topic-a", CHANGED_FORMAT), noted("topic-b", 941), noted("blank", "")]
    assert watch.run(cards, get, FakeIssues(existing=[])) == 1
    err = capsys.readouterr().err
    assert "none of their tfdaNote text holds a TFDA licence number (2 cards with a tfdaNote)" in err
    assert warnings(err) == []


def test_cards_whose_tfda_notes_name_a_licence_or_are_blank_print_no_warning(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cards = [TFDA_CARD, noted("blank", " 　"), noted("empty", ""), noted("none", None), WITHOUT_NOTE]
    assert watch.run(cards, fetcher({watch.NHI_LIST: NHI, watch.TFDA_LICENCES: TFDA}), FakeIssues([])) == 0
    assert warnings(capsys.readouterr().err) == []


@pytest.mark.parametrize("note", NOT_A_STRING.values(), ids=NOT_A_STRING.keys())
def test_a_tfda_note_that_is_not_a_string_is_text_naming_no_licence(
    note: object, capsys: pytest.CaptureFixture[str]
) -> None:
    card = noted("topic-x", note)
    assert watch.tfda_findings([card], watch.licences(TFDA)) == []  # no licence is read from inside it

    def get(url: str) -> bytes:
        pytest.fail(f"nothing should be fetched: {url}")

    assert watch.run([card], get, FakeIssues(existing=[])) == 1  # every note unreadable: the configuration error
    assert "(1 cards with a tfdaNote)" in capsys.readouterr().err
    issues = FakeIssues(existing=[])
    assert watch.run([TFDA_CARD, card], fetcher({watch.NHI_LIST: NHI, watch.TFDA_LICENCES: TFDA}), issues) == 0
    assert issues.created == [TFDA_TITLE]
    assert warnings(capsys.readouterr().err) == [
        "WARNING: 1 of 2 cards have a tfdaNote that names no TFDA licence (e.g. topic-x)"
    ]


FALSY_NOT_A_STRING = {
    "zero": 0,
    "float zero": 0.0,
    "False": False,
    "empty list": [],
    "empty dict": {},
    "empty bytes": b"",
}
NO_NOTE_TEXT = [noted("none", None), WITHOUT_NOTE, noted("empty", ""), noted("blank", " 　")]


@pytest.mark.parametrize("note", FALSY_NOT_A_STRING.values(), ids=FALSY_NOT_A_STRING.keys())
def test_a_falsy_tfda_note_that_is_not_a_string_still_counts_as_text_naming_no_licence(
    note: object, capsys: pytest.CaptureFixture[str]
) -> None:
    card = noted("topic-x", note)
    assert watch.tfda_findings([card], watch.licences(TFDA)) == []

    def get(url: str) -> bytes:
        pytest.fail(f"nothing should be fetched: {url}")

    assert watch.run([card], get, FakeIssues(existing=[])) == 1
    assert capsys.readouterr().err == (
        "cards cite NHI chapters but none of their tfdaNote text holds a TFDA licence number (1 cards with a tfdaNote)\n"
    )
    assert watch.run([TFDA_CARD, card], fetcher({watch.NHI_LIST: NHI, watch.TFDA_LICENCES: TFDA}), FakeIssues([])) == 0
    assert warnings(capsys.readouterr().err) == [
        "WARNING: 1 of 2 cards have a tfdaNote that names no TFDA licence (e.g. topic-x)"
    ]


def test_falsy_tfda_notes_are_counted_and_none_missing_or_blank_ones_are_not(
    capsys: pytest.CaptureFixture[str],
) -> None:
    falsy = [noted(f"falsy-{i}", note) for i, note in enumerate(FALSY_NOT_A_STRING.values())]

    def get(url: str) -> bytes:
        pytest.fail(f"nothing should be fetched: {url}")

    assert watch.run([*falsy, *NO_NOTE_TEXT], get, FakeIssues(existing=[])) == 1
    assert capsys.readouterr().err == (
        "cards cite NHI chapters but none of their tfdaNote text holds a TFDA licence number (6 cards with a tfdaNote)\n"
    )
    cards = [TFDA_CARD, *falsy, *NO_NOTE_TEXT]
    assert watch.run(cards, fetcher({watch.NHI_LIST: NHI, watch.TFDA_LICENCES: TFDA}), FakeIssues([])) == 0
    assert warnings(capsys.readouterr().err) == [
        "WARNING: 6 of 11 cards have a tfdaNote that names no TFDA licence (e.g. falsy-0, falsy-1, falsy-2)"
    ]


def test_a_tfda_note_of_none_is_no_note() -> None:
    fetched: list[str] = []

    def get(url: str) -> bytes:
        fetched.append(url)
        return {watch.NHI_LIST: NHI, watch.TFDA_LICENCES: TFDA}[url]

    assert watch.run([noted("topic-x", None)], get, FakeIssues(existing=[])) == 0  # cites a chapter only
    assert fetched == [watch.NHI_LIST, watch.TFDA_LICENCES]


# --- transient source failures at noon (#602, ADR-0062) ------------------------------------------------------------


def http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(watch.NHI_LIST, code, "reason", email.message.Message(), None)


# As urlopen raises them: errors while connecting come wrapped in a URLError, errors after it come as they are.
TRANSIENT: dict[str, OSError] = {
    "remote disconnected": http.client.RemoteDisconnected("Remote end closed connection without response"),
    "read timed out": TimeoutError("The read operation timed out"),
    "connect timed out": urllib.error.URLError(TimeoutError("timed out")),
    "connection reset": ConnectionResetError(54, "Connection reset by peer"),
    "connection refused": urllib.error.URLError(ConnectionRefusedError(61, "Connection refused")),
    "dns failure": urllib.error.URLError(socket.gaierror(8, "nodename nor servname provided, or not known")),
    "dns failure unwrapped": socket.gaierror(8, "nodename nor servname provided, or not known"),
    "http 500": http_error(500),
    "http 503": http_error(503),
}
PERSISTENT: dict[str, OSError] = {
    "http 403": http_error(403),
    "http 404": http_error(404),
    "ssl certificate": urllib.error.URLError(ssl.SSLCertVerificationError(1, "certificate verify failed")),
    "url error text": urllib.error.URLError("no host given"),
}


def serve(monkeypatch: pytest.MonkeyPatch, replies: dict[str, bytes | Exception]) -> list[float]:
    """urlopen answers from `replies` (any other URL fails the test with KeyError); returns the sleeps, not taken."""

    def urlopen(request: urllib.request.Request, timeout: float) -> FakeResponse:
        reply = replies[request.full_url]
        if isinstance(reply, Exception):
            raise reply
        return FakeResponse(reply)

    sleeps: list[float] = []
    monkeypatch.setattr(watch, "urlopen", urlopen)
    monkeypatch.setattr(watch.time, "sleep", sleeps.append)
    return sleeps


@pytest.mark.parametrize(
    ("error", "transient"),
    [*((e, True) for e in TRANSIENT.values()), *((e, False) for e in PERSISTENT.values())],
    ids=[*TRANSIENT, *PERSISTENT],
)
def test_fetch_marks_which_failures_are_transient_and_retries_both_the_same(
    error: OSError, transient: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleeps = serve(monkeypatch, {watch.NHI_LIST: error})
    with pytest.raises(watch.SourceUnavailableError) as raised:
        watch.fetch(watch.NHI_LIST)
    assert raised.value.transient is transient and raised.value.__cause__ is error
    assert sleeps == [30, 60]  # ATTEMPTS and the waits are unchanged


def test_a_reply_that_cannot_be_read_is_not_transient() -> None:
    for read in (lambda: watch.rule_versions(NOT_THE_LIST["html"]), lambda: watch.licences(b"[]")):
        with pytest.raises(watch.SourceUnavailableError) as raised:
            read()
        assert raised.value.transient is False


@pytest.mark.parametrize("error", TRANSIENT.values(), ids=TRANSIENT.keys())
def test_a_noon_run_whose_failed_source_is_transient_warns_without_retry_at_and_exits_0(
    error: OSError, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    serve(monkeypatch, {watch.NHI_LIST: error, watch.TFDA_LICENCES: TFDA})
    issues = FakeIssues(existing=[])
    assert watch.run([TFDA_CARD], watch.fetch, issues) == 0
    assert issues.created == [TFDA_TITLE]
    summary, warning = json_lines(capsys.readouterr().out)
    assert summary["failedSources"] == [watch.NHI_LIST] and summary["opened"] == 1
    assert warning == {
        "job": "regulatory-watch",
        "severity": "WARNING",
        "deferred": True,
        "failedSources": [watch.NHI_LIST],
    }


NOT_TRANSIENT: dict[str, bytes | Exception] = {
    **PERSISTENT,
    "reply not the list": NOT_THE_LIST["html"],
    "list links no chapter": NO_CHAPTER["link format changed"],
}


@pytest.mark.parametrize("nhi", NOT_TRANSIENT.values(), ids=NOT_TRANSIENT.keys())
def test_a_noon_run_whose_failed_source_is_not_transient_exits_1(
    nhi: bytes | Exception, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    serve(monkeypatch, {watch.NHI_LIST: nhi, watch.TFDA_LICENCES: TFDA})
    issues = FakeIssues(existing=[])
    assert watch.run([TFDA_CARD], watch.fetch, issues) == 1
    assert issues.created == [TFDA_TITLE]
    [summary] = json_lines(capsys.readouterr().out)
    assert summary["failedSources"] == [watch.NHI_LIST]


MIXED: dict[str, bytes | Exception] = {
    "http 403": http_error(403),
    "http 404": http_error(404),
    "not the export": NOT_THE_EXPORT["html"],
    "unreadable 異動日期 on a cited licence": tfda_with(lambda record: record.update({"異動日期": "not a date"})),
}


@pytest.mark.parametrize("tfda", MIXED.values(), ids=MIXED.keys())
@pytest.mark.parametrize("nhi", [TRANSIENT["remote disconnected"], http_error(503)], ids=["disconnected", "503"])
def test_a_noon_run_with_a_transient_failure_and_another_exits_1(
    nhi: OSError, tfda: bytes | Exception, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    serve(monkeypatch, {watch.NHI_LIST: nhi, watch.TFDA_LICENCES: tfda})
    assert watch.run([*CARDS, TFDA_CARD], watch.fetch, FakeIssues(existing=[])) == 1
    [summary] = json_lines(capsys.readouterr().out)
    assert summary["failedSources"] == [watch.NHI_LIST, watch.TFDA_LICENCES]


@pytest.mark.parametrize("nhi", [*TRANSIENT.values(), *NOT_TRANSIENT.values()], ids=[*TRANSIENT, *NOT_TRANSIENT])
def test_the_morning_run_still_defers_every_failure_with_retry_at(
    nhi: bytes | Exception, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    serve(monkeypatch, {watch.NHI_LIST: nhi, watch.TFDA_LICENCES: TFDA})
    assert watch.run([TFDA_CARD], watch.fetch, FakeIssues(existing=[]), defer_source_failure=True) == 0
    summary, warning = json_lines(capsys.readouterr().out)
    assert summary["failedSources"] == [watch.NHI_LIST]
    assert warning == {
        "job": "regulatory-watch",
        "severity": "WARNING",
        "deferred": True,
        "failedSources": [watch.NHI_LIST],
        "retryAt": "12:00 Asia/Taipei",
    }


@pytest.mark.parametrize("nhi", [http_error(403), NOT_THE_LIST["html"]], ids=["http 403", "reply not the list"])
@pytest.mark.parametrize("tfda", [TRANSIENT["remote disconnected"], http_error(503)], ids=["disconnected", "503"])
def test_a_noon_run_whose_first_failure_is_not_transient_exits_1_even_if_the_second_is(
    nhi: bytes | Exception, tfda: OSError, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # NHI is checked before TFDA: a later transient failure must not hide the earlier one that is not.
    serve(monkeypatch, {watch.NHI_LIST: nhi, watch.TFDA_LICENCES: tfda})
    assert watch.run([*CARDS, TFDA_CARD], watch.fetch, FakeIssues(existing=[])) == 1
    [summary] = json_lines(capsys.readouterr().out)
    assert summary["failedSources"] == [watch.NHI_LIST, watch.TFDA_LICENCES]


# --- what fetch() may request and how much it may read, and rule PDFs that cannot be downloaded (#493, ADR-0063) ---

MB = 1024 * 1024
EVIL = "https://evil.example/?DurgFileName=9.27._20261101.pdf"


def http_reply(status: str, body: bytes = b"", **headers: object) -> bytes:
    lines = [f"HTTP/1.1 {status}", *(f"{name.replace('_', '-')}: {value}" for name, value in headers.items())]
    return "\r\n".join([*lines, "", ""]).encode() + body


def wire(monkeypatch: pytest.MonkeyPatch, replies: dict[str, bytes]) -> tuple[list[str], list[float]]:
    """The real opener and http.client over a fake TLS socket that answers with raw HTTP; any other URL fails the test
    with KeyError. Returns the URLs requested and the sleeps, not taken."""
    requested: list[str] = []

    class Socket:
        def __init__(self, host: str) -> None:
            self.host = host

        def sendall(self, data: bytes) -> None:
            requested.append(f"https://{self.host}{data.split(b' ')[1].decode()}")

        def makefile(self, mode: str) -> io.BytesIO:
            return io.BytesIO(replies[requested[-1]])

        def close(self) -> None:
            return None

    def connect(connection: Any) -> None:
        connection.sock = Socket(connection.host)

    sleeps: list[float] = []
    monkeypatch.setattr(http.client.HTTPSConnection, "connect", connect)
    monkeypatch.setattr(watch.time, "sleep", sleeps.append)
    return requested, sleeps


NOT_ALLOWED = {
    "http": watch.NHI_LIST.replace("https:", "http:"),
    "file": "file:///etc/passwd",
    "file on an allowed host": "file://info.nhi.gov.tw/etc/passwd",
    "ftp": "ftp://info.nhi.gov.tw/9.27.pdf",
    "data": "data:text/csv,a",
    "other host": EVIL,
    "no scheme": "//evil.example/9.27.pdf",
    "allowed host as a prefix": "https://info.nhi.gov.tw.evil.example/9.27.pdf",
    "allowed host as a suffix": "https://evil-info.nhi.gov.tw/9.27.pdf",
    "parent domain": "https://nhi.gov.tw/9.27.pdf",
    "allowed host as the user": "https://info.nhi.gov.tw@evil.example/9.27.pdf",
    "a user on an allowed host": "https://user:secret@info.nhi.gov.tw/9.27.pdf",
    "encoded dot": "https://info.nhi.gov.tw%2eevil.example/9.27.pdf",
    "backslash": "https://evil.example\\@info.nhi.gov.tw/9.27.pdf",
    "broken host": "https://[info.nhi.gov.tw/9.27.pdf",
}


@pytest.mark.parametrize("url", NOT_ALLOWED.values(), ids=NOT_ALLOWED.keys())
def test_fetch_refuses_a_url_off_the_allowlist_without_a_request(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(watch, "urlopen", lambda *args, **kwargs: pytest.fail("nothing should be requested"))
    monkeypatch.setattr(watch.time, "sleep", lambda seconds: pytest.fail("nothing should be retried"))
    with pytest.raises(watch.SourceUnavailableError, match="not an https URL on") as raised:
        watch.fetch(url)
    assert raised.value.transient is False


def test_the_allowed_host_is_compared_in_lower_case(monkeypatch: pytest.MonkeyPatch) -> None:
    url = "HTTPS://Info.NHI.gov.tw/9.27.pdf"
    serve(monkeypatch, {url: b"%PDF"})
    assert watch.fetch(url) == b"%PDF"


@pytest.mark.parametrize("status", ["301 Moved", "302 Found", "303 See Other", "307 Temporary", "308 Permanent"])
@pytest.mark.parametrize("target", NOT_ALLOWED.values(), ids=NOT_ALLOWED.keys())
def test_a_redirect_off_the_allowlist_is_refused_before_it_is_requested(
    status: str, target: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    requested, sleeps = wire(monkeypatch, {NEW_PDF: http_reply(status, Location=target)})
    with pytest.raises(watch.SourceUnavailableError, match="redirect to .* is not allowed") as raised:
        watch.fetch(NEW_PDF)
    assert raised.value.transient is False
    assert requested == [NEW_PDF] and sleeps == []


def test_a_second_redirect_off_the_allowlist_is_refused_too(monkeypatch: pytest.MonkeyPatch) -> None:
    moved = "https://data.fda.gov.tw/moved.pdf"
    replies = {NEW_PDF: http_reply("302 Found", Location=moved), moved: http_reply("302 Found", Location=EVIL)}
    requested, sleeps = wire(monkeypatch, replies)
    with pytest.raises(watch.SourceUnavailableError, match=re.escape(f"{moved}: redirect to {EVIL!r}")):
        watch.fetch(NEW_PDF)
    assert requested == [NEW_PDF, moved] and sleeps == []


@pytest.mark.parametrize(
    ("location", "target"),
    [("/moved.pdf", "https://info.nhi.gov.tw/moved.pdf"), ("https://data.fda.gov.tw/a", "https://data.fda.gov.tw/a")],
    ids=["relative", "the other allowed host"],
)
def test_an_allowed_redirect_is_followed(location: str, target: str, monkeypatch: pytest.MonkeyPatch) -> None:
    replies = {
        NEW_PDF: http_reply("302 Found", Location=location),
        target: http_reply("200 OK", b"%PDF", Content_Length=4),
    }
    requested, sleeps = wire(monkeypatch, replies)
    assert watch.fetch(NEW_PDF) == b"%PDF"
    assert requested == [NEW_PDF, target] and sleeps == []


def test_the_download_limits() -> None:
    assert (watch.MAX_PDF_BYTES, watch.MAX_EXPORT_BYTES) == (50 * MB, 256 * MB)


@pytest.mark.parametrize(
    ("url", "limit"),
    [(NEW_PDF, 50 * MB), (watch.NHI_LIST, 256 * MB), (watch.TFDA_LICENCES, 256 * MB)],
    ids=["pdf", "nhi", "tfda"],
)
def test_a_content_length_over_the_limit_is_refused_without_reading(
    url: str, limit: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The body is empty: reading it would raise IncompleteRead instead.
    requested, sleeps = wire(monkeypatch, {url: http_reply("200 OK", Content_Length=limit + 1)})
    with pytest.raises(watch.SourceUnavailableError, match=f"Content-Length {limit + 1} is over the limit") as raised:
        watch.fetch(url)
    assert raised.value.transient is False
    assert requested == [url] and sleeps == []


def chunked(body: bytes) -> bytes:
    return http_reply("200 OK", b"%x\r\n%s\r\n0\r\n\r\n" % (len(body), body), Transfer_Encoding="chunked")


@pytest.mark.parametrize("reply", [lambda body: http_reply("200 OK", body), chunked], ids=["no length", "chunked"])
def test_a_pdf_over_50_mb_without_a_content_length_is_refused(
    reply: Callable[[bytes], bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    requested, sleeps = wire(monkeypatch, {NEW_PDF: reply(b"x" * (50 * MB + 1))})
    with pytest.raises(watch.SourceUnavailableError, match="reply is over the limit") as raised:
        watch.fetch(NEW_PDF)
    assert raised.value.transient is False
    assert requested == [NEW_PDF] and sleeps == []


def test_a_pdf_over_50_mb_with_a_content_length_that_is_too_small_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    # http.client itself stops at Content-Length; this response does not, so only the limit on the body is left.
    sizes: list[int] = []

    class Forged(FakeResponse):
        length = 10

        def read(self, size: int) -> bytes:
            sizes.append(size)
            return super().read(size)

    monkeypatch.setattr(watch, "urlopen", lambda request, timeout: Forged(b"x" * (50 * MB + 100)))
    monkeypatch.setattr(watch.time, "sleep", lambda seconds: pytest.fail("nothing should be retried"))
    with pytest.raises(watch.SourceUnavailableError, match="reply is over the limit") as raised:
        watch.fetch(NEW_PDF)
    assert raised.value.transient is False
    assert sizes == [50 * MB + 1]  # one read, never more than a byte over the limit


@pytest.mark.parametrize("url", [watch.NHI_LIST, watch.TFDA_LICENCES], ids=["nhi", "tfda"])
def test_a_list_or_export_over_its_own_limit_without_a_content_length_is_refused(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(watch, "MAX_EXPORT_BYTES", 1000)  # instead of building 256 MB
    requested, sleeps = wire(monkeypatch, {url: http_reply("200 OK", b"x" * 1001)})
    with pytest.raises(watch.SourceUnavailableError, match="reply is over the limit of 1000 bytes") as raised:
        watch.fetch(url)
    assert raised.value.transient is False
    assert requested == [url] and sleeps == []


@pytest.mark.parametrize("with_length", [True, False])
def test_an_nhi_list_over_50_mb_is_still_read(with_length: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    body = NHI + b"\n" * (51 * MB)
    headers = {"Content_Length": len(body)} if with_length else {}
    wire(monkeypatch, {watch.NHI_LIST: http_reply("200 OK", body, **headers)})
    assert len(watch.fetch(watch.NHI_LIST)) == len(body)


def test_a_pdf_of_exactly_the_limit_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(watch, "MAX_PDF_BYTES", 1000)
    wire(monkeypatch, {NEW_PDF: http_reply("200 OK", b"x" * 1000, Content_Length=1000)})
    assert watch.fetch(NEW_PDF) == b"x" * 1000


def test_a_truncated_reply_is_still_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    # read(n), unlike read(), returns what there is; half a list would report the missing chapters as gone. ADR-0062
    # leaves IncompleteRead to crash the run.
    requested, sleeps = wire(monkeypatch, {watch.NHI_LIST: http_reply("200 OK", NHI[:100], Content_Length=len(NHI))})
    with pytest.raises(http.client.IncompleteRead):
        watch.fetch(watch.NHI_LIST)
    assert requested == [watch.NHI_LIST] and sleeps == []


NEW_VERSION_TITLE = "[G5 監測] 健保給付規定 9.27. 有新版 20261101"


@pytest.mark.parametrize("defer", [True, False])
@pytest.mark.parametrize(
    ("error", "transient"),
    [*((e, True) for e in TRANSIENT.values()), *((e, False) for e in PERSISTENT.values())],
    ids=[*TRANSIENT, *PERSISTENT],
)
def test_a_rule_pdf_that_cannot_be_downloaded_is_a_failed_source(
    error: OSError, transient: bool, defer: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    serve(monkeypatch, {watch.NHI_LIST: NEWER, watch.TFDA_LICENCES: TFDA, NEW_PDF: error})
    issues = FakeIssues(existing=[])
    status = watch.run([*CARDS, TFDA_CARD], watch.fetch, issues, defer_source_failure=defer)
    assert status == (0 if defer or transient else 1)
    assert issues.created == [NEW_VERSION_TITLE, TFDA_TITLE]  # both sources are still handled
    out = capsys.readouterr()
    assert out.err.count(f"source unavailable: {NEW_PDF}: ") == 1
    summary, *warning = json_lines(out.out)
    assert summary["failedSources"] == [NEW_PDF]
    deferred = {"job": "regulatory-watch", "severity": "WARNING", "deferred": True, "failedSources": [NEW_PDF]}
    if defer:
        assert warning == [{**deferred, "retryAt": "12:00 Asia/Taipei"}]
    else:
        assert warning == ([deferred] if transient else [])


@pytest.mark.parametrize("defer", [True, False])
@pytest.mark.parametrize("case", ["other host", "redirect", "too large"])
def test_a_rule_pdf_that_fetch_refuses_is_a_failed_source_that_is_not_transient(
    case: str, defer: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    link = EVIL if case == "other host" else NEW_PDF
    pdf = {
        "other host": {},  # never requested
        "redirect": {NEW_PDF: http_reply("302 Found", Location=EVIL)},
        "too large": {NEW_PDF: http_reply("200 OK", Content_Length=50 * MB + 1)},
    }[case]
    replies = {
        watch.NHI_LIST: http_reply("200 OK", NEWER.replace(NEW_PDF.encode(), link.encode())),
        watch.TFDA_LICENCES: http_reply("200 OK", TFDA),
    }
    requested, sleeps = wire(monkeypatch, {**replies, **pdf})
    issues = FakeIssues(existing=[])
    status = watch.run([*CARDS, TFDA_CARD], watch.fetch, issues, defer_source_failure=defer)
    assert status == (0 if defer else 1)
    assert issues.created == [NEW_VERSION_TITLE, TFDA_TITLE]
    assert requested == [watch.NHI_LIST, *pdf, watch.TFDA_LICENCES] and sleeps == []
    assert json_lines(capsys.readouterr().out)[0]["failedSources"] == [link]


def test_a_transient_pdf_failure_does_not_hide_a_tfda_failure_that_is_not(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    serve(monkeypatch, {watch.NHI_LIST: NEWER, watch.TFDA_LICENCES: http_error(403), NEW_PDF: http_error(503)})
    assert watch.run(CARDS, watch.fetch, FakeIssues(existing=[])) == 1
    assert json_lines(capsys.readouterr().out)[0]["failedSources"] == [NEW_PDF, watch.TFDA_LICENCES]


def test_a_pdf_read_for_two_old_versions_is_listed_once(capsys: pytest.CaptureFixture[str]) -> None:
    cards = [*CARDS, row("Encorafenib + cetuximab", "9.27._20260101.pdf", "衛署菌疫輸字第000877號")]
    down = watch.SourceUnavailableError("timed out", transient=True)
    fetch = fetcher({watch.NHI_LIST: NEWER, watch.TFDA_LICENCES: TFDA, NEW_PDF: down})
    assert watch.run(cards, fetch, FakeIssues(existing=[])) == 0
    assert json_lines(capsys.readouterr().out)[0]["failedSources"] == [NEW_PDF]


def test_the_finding_still_says_why_the_pdf_could_not_be_read() -> None:
    def read(link: str) -> str:
        raise watch.SourceUnavailableError(f"{link}: HTTP Error 404")

    [finding] = watch.nhi_findings(CARDS, watch.rule_versions(NEWER), read)
    assert f"無法讀取新版 PDF 擷取條次日期（{NEW_PDF}: HTTP Error 404），請人工對照。" in finding.body


def test_a_pdf_that_downloads_but_cannot_be_parsed_is_not_a_failed_source(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    serve(monkeypatch, {watch.NHI_LIST: NEWER, watch.TFDA_LICENCES: TFDA, NEW_PDF: b"<html>not a PDF</html>"})
    issues = FakeIssues(existing=[])
    assert watch.run(CARDS, watch.fetch, issues) == 0
    assert issues.created == [NEW_VERSION_TITLE]
    [summary] = json_lines(capsys.readouterr().out)
    assert summary["failedSources"] == []
