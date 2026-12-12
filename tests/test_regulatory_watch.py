"""Coverage and approval watch (G5 #116): findings from fixed samples, deduplication and unreachable sources."""

import io
import json
import re
import sys
import zipfile
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import nhi_auto_update
import regulatory_watch as watch

FIXTURES = Path(__file__).parent / "fixtures" / "regulatory"
NHI = (FIXTURES / "nhi.csv").read_bytes()
TFDA = (FIXTURES / "tfda.json").read_bytes()
RULE = "https://info.nhi.gov.tw/api/INAE3000/INAE3000S01/getPDF?DurgFileName={}"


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
    fetch = fetcher({watch.NHI_LIST: watch.SourceUnavailableError("timed out"), watch.TFDA_LICENCES: TFDA})
    # Exit status 1 so the job-failure alert fires; the TFDA finding is still opened.
    assert watch.run(cards, fetch, issues) == 1
    assert issues.created == ["[G5 監測] TFDA 許可證 衛署菌疫輸字第000941號 於 2026-03-01 異動"]


class FakeResponse:
    def __init__(self, body: bytes) -> None:
        self.body = body

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self.body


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
    monkeypatch.setattr(watch.urllib.request, "urlopen", urlopen)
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
    monkeypatch.setattr(watch.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(watch.time, "sleep", sleeps.append)
    with pytest.raises(watch.SourceUnavailableError, match="Remote end closed"):
        watch.fetch(watch.NHI_LIST)
    assert sleeps == [30, 60]


NHI_DOWN = watch.SourceUnavailableError("Remote end closed connection without response")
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


def test_the_noon_retry_still_failing_exits_1_for_the_alert(capsys: pytest.CaptureFixture[str]) -> None:
    issues = FakeIssues(existing=[TFDA_TITLE])  # opened by the morning run
    fetch = fetcher({watch.NHI_LIST: NHI_DOWN, watch.TFDA_LICENCES: TFDA})
    assert watch.run([TFDA_CARD], fetch, issues) == 1
    assert issues.created == []
    [summary] = json_lines(capsys.readouterr().out)
    assert summary["failedSources"] == [watch.NHI_LIST] and "deferred" not in summary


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


@pytest.mark.parametrize(("flags", "status"), [([], 1), (["--defer-source-failure"], 0)])
def test_main_defers_only_with_the_flag(
    flags: list[str], status: int, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    issues = FakeIssues(existing=[])
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/repo")
    monkeypatch.setattr(watch, "load_cards", lambda url: [TFDA_CARD])
    monkeypatch.setattr(watch, "fetch", fetcher({watch.NHI_LIST: NHI_DOWN, watch.TFDA_LICENCES: TFDA}))
    monkeypatch.setattr(watch, "GitHubIssues", lambda repo, dry_run: issues)
    monkeypatch.setattr(watch, "card_updater", lambda args: None)
    assert watch.main(["--database-url", "postgresql://unused", *flags]) == status
    assert issues.created == [TFDA_TITLE]
    deferred = [line for line in json_lines(capsys.readouterr().out) if line.get("deferred")]
    assert len(deferred) == (1 if flags else 0)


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
    "space after the BOM": (
        "﻿ 給付規定章節連結 ,藥品代號\n" + RULE.format("9.27._20260501.pdf") + ",KC00877248\n"
    ).encode(),
}


@pytest.mark.parametrize("reply", SPACED_COLUMN.values(), ids=SPACED_COLUMN.keys())
def test_the_rule_column_is_found_and_read_with_spaces_around_its_name(reply: bytes) -> None:
    versions = watch.rule_versions(reply)
    assert versions["9.27."] == ("20260501", RULE.format("9.27._20260501.pdf"))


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
    monkeypatch.setattr(watch.urllib.request, "urlopen", urlopen)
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
    monkeypatch.setattr(watch.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(watch.time, "sleep", lambda seconds: pytest.fail("no request failed, nothing should wait"))
    monkeypatch.setattr(watch.nhi_rules, "pdf_text", lambda pdf: "rule text")
    monkeypatch.setenv("GITHUB_REPOSITORY", "example/repo")
    monkeypatch.setattr(watch, "load_cards", lambda url: db.cards)
    monkeypatch.setattr(watch, "GitHubIssues", lambda repo, dry_run: issues)
    monkeypatch.setattr(watch, "card_updater", lambda args: db.apply)
    assert watch.main(["--database-url", "postgresql://unused", "--defer-source-failure"]) == 0
    assert db.applied == ["9.27.20261101"]  # the PDF was read on the way
    assert sorted(request.full_url for request in sent) == sorted(replies)
    for request in sent:
        assert request.get_header("User-agent") == watch.USER_AGENT, request.full_url
        assert request.get_header("Accept") == watch.ACCEPT, request.full_url


@pytest.mark.parametrize(("defer", "status"), [(True, 0), (False, 1)])
def test_both_sources_down(defer: bool, status: int, capsys: pytest.CaptureFixture[str]) -> None:
    # With the flag the 09:00 run still succeeds and names both sources; the 12:00 run is the one that alerts.
    issues = FakeIssues(existing=[])
    tfda_down = watch.SourceUnavailableError("timed out")
    fetch = fetcher({watch.NHI_LIST: NHI_DOWN, watch.TFDA_LICENCES: tfda_down})
    assert watch.run([*CARDS, TFDA_CARD], fetch, issues, defer_source_failure=defer) == status
    assert issues.created == []
    lines = json_lines(capsys.readouterr().out)
    assert lines[0]["failedSources"] == [watch.NHI_LIST, watch.TFDA_LICENCES]
    deferred = [line for line in lines if line.get("deferred")]
    assert [line["failedSources"] for line in deferred] == ([[watch.NHI_LIST, watch.TFDA_LICENCES]] if defer else [])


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


def test_licences_listed_after_a_shared_prefix_are_all_read() -> None:
    note = "Lumakras（衛部藥輸字第029167號、第028291號）與 Opdivo（衛部菌疫輸字第001013號）"
    assert watch.licence_numbers(note) == ["衛部藥輸字第029167號", "衛部藥輸字第028291號", "衛部菌疫輸字第001013號"]
