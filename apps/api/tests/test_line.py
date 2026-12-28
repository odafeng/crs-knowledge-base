"""The LINE daily broadcast (G3 #114) against a mock LINE API and the real database. Needs GUTHUB_TEST_DATABASE_URL;
skips without it unless GUTHUB_REQUIRE_DB=1. No test sends a real message."""

import functools
import json
import os
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import psycopg
import pytest

from guthub_api import maintenance
from guthub_api.line import (
    NOTHING_NEW,
    PUSH_WINDOW,
    broadcast_daily,
    compose,
    compose_window,
    deliver_weekly,
    line_week,
    message,
    project_month_end,
    reply_text,
)

DB_URL = os.environ.get("GUTHUB_TEST_DATABASE_URL")
if not DB_URL:
    if os.environ.get("GUTHUB_REQUIRE_DB") == "1":
        raise RuntimeError("GUTHUB_REQUIRE_DB=1 but GUTHUB_TEST_DATABASE_URL is not set")
    pytest.skip("GUTHUB_TEST_DATABASE_URL not set", allow_module_level=True)
API_DB_URL = f"{DB_URL}{'&' if '?' in DB_URL else '?'}options={quote('-c role=guthub_api')}"
ORIGIN = "https://guthub.tw"
TOKEN = "test-channel-token"
RESEND_KEY = "re_test_key"
TOKYO = ZoneInfo("Asia/Tokyo")
TAIPEI = ZoneInfo("Asia/Taipei")


def sql(statement: Any, params: Any = None) -> list[Any]:
    assert DB_URL
    with psycopg.connect(DB_URL, autocommit=True) as conn:
        cur = conn.execute(statement, params)
        return cur.fetchall() if cur.description else []


class MockLine:
    """Answers like the Messaging API: broadcast, quota and insight.

    Posts are kept in `requests` (the broadcast tests count those). Reads are kept in `reads`.
    Quota defaults to unlimited so a test that only broadcasts does not trip the guard.
    """

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.reads: list[dict[str, Any]] = []
        self.statuses: list[int] = []
        self.accepted: set[str] = set()
        self.quota: dict[str, Any] = {"type": "none"}
        self.quota_status: int | None = None
        self.consumption: dict[str, Any] = {"totalUsage": 0}
        self.insight: dict[str, Any] = {}
        self.delivery: dict[str, Any] = {}

    def handler(self) -> type[BaseHTTPRequestHandler]:
        line = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                pass

            def _query_date(self) -> str:
                query = self.path.partition("?")[2]
                return dict(part.split("=", 1) for part in query.split("&") if "=" in part).get("date", "")

            def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler protocol
                bare = self.path.split("?", 1)[0]
                line.reads.append({"path": self.path, "auth": self.headers.get("Authorization")})
                if bare == "/v2/bot/message/quota" and line.quota_status:
                    self.send_response(line.quota_status)
                    self.end_headers()
                    return
                if bare == "/v2/bot/message/quota":
                    body = line.quota
                elif bare == "/v2/bot/message/quota/consumption":
                    body = line.consumption
                elif bare == "/v2/bot/insight/followers":
                    body = line.insight.get(self._query_date(), {"status": "unready"})
                elif bare == "/v2/bot/insight/message/delivery":
                    body = line.delivery.get(self._query_date(), {"status": "unready"})
                else:
                    body = {"status": "unready"}
                raw = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("content-length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler protocol
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                key = self.headers.get("X-Line-Retry-Key", "")
                record = {"path": self.path, "auth": self.headers.get("Authorization"), "key": key, "body": body}
                line.requests.append(record)
                status = line.statuses.pop(0) if line.statuses else (409 if key in line.accepted else 200)
                if status == 200:
                    line.accepted.add(key)
                record["status"] = status
                self.send_response(status)
                self.send_header("content-length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

        return Handler


@pytest.fixture
def line() -> Iterator[tuple[str, MockLine]]:
    mock = MockLine()
    server = ThreadingHTTPServer(("127.0.0.1", 0), mock.handler())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}", mock
    server.shutdown()


class MockResend:
    """Answers like Resend's POST /emails. A key it accepted answers 200 again for the same mail without delivering
    it twice, and 409 for a different one. `statuses` scripts the next answers instead."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.statuses: list[int] = []
        self.delivered: dict[str, dict[str, Any]] = {}

    def handler(self) -> type[BaseHTTPRequestHandler]:
        resend = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                pass

            def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler protocol
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                key = self.headers["Idempotency-Key"]
                if resend.statuses:
                    status = resend.statuses.pop(0)
                else:
                    status = 200 if resend.delivered.setdefault(key, body) == body else 409
                auth = self.headers.get("Authorization")
                resend.requests.append({"path": self.path, "auth": auth, "key": key, "body": body, "status": status})
                self.send_response(status)
                self.send_header("content-length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

        return Handler


@pytest.fixture
def mail() -> Iterator[tuple[str, MockResend]]:
    """A local stand-in for Resend, and an admin account to mail."""
    admin = uuid.uuid4()
    sql("insert into auth.users (id, email) values (%s, %s)", (admin, f"admin-{admin}@example.test"))
    sql("insert into app.accounts (id, display_name, is_admin) values (%s, 'Maintainer', true)", (admin,))
    mock = MockResend()
    server = ThreadingHTTPServer(("127.0.0.1", 0), mock.handler())
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", mock
    finally:
        server.shutdown()
        sql("delete from app.accounts where id = %s", (admin,))
        sql("delete from auth.users where id = %s", (admin,))


def _admins() -> list[str]:
    return sorted(row[0] for row in sql("select email from app.feedback_recipients()"))


@pytest.fixture
def day() -> Iterator[date]:
    """A day with exactly one new story, far from real content and outside every conference window (March)."""
    run = uuid.uuid4().hex[:8]
    the_day = date(2031, 3, 1 + int(run, 16) % 28)
    paper = f"g3-{run}"
    sql("insert into app.topics (key, slug, label, title) values ('mCRC-MSI-H', 'msi-h', 'MSI-H', 'MSI-H mCRC')"
        " on conflict do nothing")  # fmt: skip
    sql(
        "insert into app.papers (id, slug, topic_key, year, journal, study_type, regimen, endpoint, result, bottom_line,"
        " source, reviewed_at, detail_html) values (%s, %s, 'mCRC-MSI-H', 2026, 'NEJM', 'Phase 3 RCT', 'Drug', 'OS',"
        " 'HR 0.5', '5 年存活 58.7%%', 'fulltext', '2026-11-01', '<p>x</p>')",
        (paper, paper),
    )
    sql(
        "insert into app.news (id, paper_id, published_at, headline, dek, key, body, review_status)"
        " values (%s, %s, %s, '[\"NICHE-2 \", \"五年追蹤\"]', '術前雙免疫後 5 年存活 58.7%%', '{}',"
        ' \'[{"heading": "為什麼重要", "text": "長期追蹤結果支持術前免疫策略。"}]\', \'accepted\')',
        (f"g3-news-{run}", paper, the_day),
    )
    yield the_day
    sql("delete from app.line_broadcasts where day = %s", (the_day,))
    sql("delete from app.news where paper_id = %s", (paper,))
    sql("delete from app.papers where id = %s", (paper,))


def test_message_is_the_daily_pick_text_under_a_heading_dated_the_morning_it_is_sent() -> None:
    from guthub_api.daily import Candidate

    pick = Candidate(
        "news",
        "x",
        "NICHE-2 五年追蹤",
        "術前雙免疫後 5 年存活 58.7%",
        "/news/x/",
        date(2026, 11, 17),
        "長期追蹤結果支持術前免疫策略。",
    )
    # Published the 17th, sent the morning of the 18th: the heading says the 18th (H18 #394).
    assert message(pick, date(2026, 11, 18), ORIGIN) == (
        "GutHub 晨間摘要｜11 月 18 日\n\n"
        "NICHE-2 五年追蹤\n\n"
        "重點：術前雙免疫後 5 年存活 58.7%\n\n"
        "臨床意義：長期追蹤結果支持術前免疫策略。\n\n"
        "閱讀完整整理：\nhttps://guthub.tw/news/x/?src=line"
    )


def test_broadcasts_the_days_pick_once(day: date, line: tuple[str, MockLine]) -> None:
    base, mock = line
    result = broadcast_daily(API_DB_URL, day, ORIGIN, TOKEN, base)
    assert result["status"] == "sent"
    [request] = mock.requests
    assert request["path"] == "/v2/bot/message/broadcast"
    assert request["auth"] == f"Bearer {TOKEN}"
    uuid.UUID(request["key"])  # a valid retry key
    [text] = request["body"]["messages"]
    assert text["type"] == "text" and "五年追蹤" in text["text"] and "5 年存活 58.7%" in text["text"]
    # The schedule fires again, or someone reruns the job: nothing is sent.
    assert broadcast_daily(API_DB_URL, day, ORIGIN, TOKEN, base)["status"] == "already-sent"
    assert len(mock.requests) == 1


def test_during_a_conference_the_message_lists_the_day(line: tuple[str, MockLine]) -> None:
    # 2031-10-xx falls in the ESMO window: one message, every addition of the day in it (G9 #120).
    run = uuid.uuid4().hex[:8]
    the_day = date(2031, 10, 1 + int(run, 16) % 28)
    papers = [f"g9-{run}-{i}" for i in range(2)]
    sql("insert into app.topics (key, slug, label, title) values ('mCRC-MSI-H', 'msi-h', 'MSI-H', 'MSI-H mCRC')"
        " on conflict do nothing")  # fmt: skip
    try:
        for i, paper in enumerate(papers):
            sql(
                "insert into app.papers (id, slug, topic_key, year, journal, study_type, regimen, endpoint, result,"
                " bottom_line, source, reviewed_at, detail_html) values (%s, %s, 'mCRC-MSI-H', 2031, 'Lancet',"
                " 'Phase 3 RCT', %s, 'OS', 'HR 0.7', %s, 'fulltext', %s, '<p>x</p>')",
                (paper, paper, f"Drug {i}", f"結論 {i}", the_day),
            )
        base, mock = line
        assert broadcast_daily(API_DB_URL, the_day, ORIGIN, TOKEN, base)["status"] == "sent"
        [request] = mock.requests
        [text] = request["body"]["messages"]
        assert text["text"].startswith("GutHub｜ESMO Congress 期間速報")
        assert "結論 0" in text["text"] and "結論 1" in text["text"]
    finally:
        sql("delete from app.line_broadcasts where day = %s", (the_day,))
        sql("delete from app.papers where id = any(%s)", (papers,))


def test_a_failed_send_is_retried_with_the_same_key(day: date, line: tuple[str, MockLine]) -> None:
    base, mock = line
    mock.statuses = [500]
    with pytest.raises(RuntimeError):
        broadcast_daily(API_DB_URL, day, ORIGIN, TOKEN, base)
    assert sql("select sent_at from app.line_broadcasts where day = %s", (day,)) == [(None,)]
    assert broadcast_daily(API_DB_URL, day, ORIGIN, TOKEN, base)["status"] == "sent"
    assert mock.requests[0]["key"] == mock.requests[1]["key"]


def test_line_refusing_a_repeat_counts_as_sent(day: date, line: tuple[str, MockLine]) -> None:
    # LINE accepted the message but the job died before recording it: the retry gets 409 for the same key.
    base, mock = line
    sql("insert into app.line_broadcasts (day, retry_key, url) values (%s, %s, '/news/x/')", (day, uuid.uuid4()))
    key = str(sql("select retry_key from app.line_broadcasts where day = %s", (day,))[0][0])
    mock.accepted.add(key)
    assert broadcast_daily(API_DB_URL, day, ORIGIN, TOKEN, base)["status"] == "sent"
    assert mock.requests[0]["key"] == key


def test_a_day_without_new_content_sends_nothing(line: tuple[str, MockLine]) -> None:
    base, mock = line
    assert broadcast_daily(API_DB_URL, date(2001, 1, 1), ORIGIN, TOKEN, base) == {"status": "nothing-new"}
    assert mock.requests == []


def test_dry_run_prints_and_sends_nothing(day: date, line: tuple[str, MockLine]) -> None:
    base, mock = line
    result = broadcast_daily(API_DB_URL, day, ORIGIN, None, base)
    assert result["status"] == "dry-run" and "五年追蹤" in result["text"]
    assert mock.requests == [] and sql("select 1 from app.line_broadcasts where day = %s", (day,)) == []


def test_the_job_needs_a_token_unless_dry_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GUTHUB_DATABASE_URL", API_DB_URL)
    monkeypatch.delenv("GUTHUB_LINE_CHANNEL_ACCESS_TOKEN", raising=False)
    assert maintenance.main(["line-daily"]) == 1
    assert maintenance.main(["line-daily", "--dry-run", "--date", "2001-01-01"]) == 0


def test_single_line_job_broadcasts_published_news_event_once_with_regulatory_priority(
    line: tuple[str, MockLine],
) -> None:
    """N7 #292: published Newsroom events flow through the single existing line-daily job with idempotency."""
    run = uuid.uuid4().hex[:8]
    the_day = date(2032, 3, 1 + int(run, 16) % 28)
    event_id = f"n7-reg-{run}"
    draft_id = f"n7-draft-{run}"
    try:
        for eid, status, headline in (
            (event_id, "published", "TFDA 核准大腸直腸癌新標靶"),
            (draft_id, "draft", "不可推播的草稿事件"),
        ):
            sql(
                "insert into app.news_events"
                " (id, dedup_key, category, geography, evidence_status, risk_tier, status, review_status, published_at)"
                " values (%s, %s, 'regulatory', 'taiwan', 'approved', 'low', %s, 'reviewed', %s)",
                (eid, f"dedup-{eid}", status, the_day),
            )
            [(rev_id,)] = sql(
                "insert into app.news_revisions"
                " (event_id, revision_number, headline, what_happened, why_it_matters,"
                "  clinical_relevance, evidence_limitations, created_by)"
                " values (%s, 1, %s, 'TFDA 正式公告核准', '提供病患新選擇', '臨床適用', '需確認基因型', 'test')"
                " returning id",
                (eid, headline),
            )
            sql("update app.news_events set current_revision_id = %s where id = %s", (rev_id, eid))

        base, mock = line
        first = broadcast_daily(API_DB_URL, the_day, ORIGIN, TOKEN, base)
        assert first == {"status": "sent", "url": f"/news/events/{event_id}/"}
        assert len(mock.requests) == 1
        [text] = mock.requests[0]["body"]["messages"]
        assert "TFDA 核准大腸直腸癌新標靶" in text["text"]
        assert f"https://guthub.tw/news/events/{event_id}/?src=line\n" in f"{text['text']}\n"
        assert "不可推播的草稿事件" not in text["text"]

        # Rerun on the same day never broadcasts a second message.
        assert broadcast_daily(API_DB_URL, the_day, ORIGIN, TOKEN, base) == {"status": "already-sent"}
        assert len(mock.requests) == 1
    finally:
        sql("delete from app.line_broadcasts where day = %s", (the_day,))
        sql("delete from app.news_events where id = any(%s)", ([event_id, draft_id],))


def test_a_backfilled_paper_is_never_the_days_pick(line: tuple[str, MockLine]) -> None:
    # K19: a paper added to fill a thin specialty is listed today but is not news; it must not reach LINE.
    from guthub_api.daily import collect, latest_day

    run = uuid.uuid4().hex[:8]
    the_day = date(2031, 3, 1 + int(run, 16) % 28)
    paper = f"k19-{run}"
    sql("insert into app.topics (key, slug, label, title) values ('mCRC-MSI-H', 'msi-h', 'MSI-H', 'MSI-H mCRC')"
        " on conflict do nothing")  # fmt: skip
    try:
        sql(
            "insert into app.papers (id, slug, topic_key, year, journal, study_type, regimen, endpoint, result,"
            " bottom_line, source, reviewed_at, detail_html, backfill) values (%s, %s, 'mCRC-MSI-H', 2022, 'Lancet',"
            " 'RCT', 'Old drug', 'OS', 'HR 0.8', '舊試驗', 'abstract', %s, '<p>x</p>', true)",
            (paper, paper, the_day),
        )
        with psycopg.connect(API_DB_URL) as conn:
            assert collect(conn, the_day) == []
            assert latest_day(conn, the_day + timedelta(days=1)) != the_day
        base, mock = line
        assert broadcast_daily(API_DB_URL, the_day, ORIGIN, TOKEN, base)["status"] != "sent"
        assert mock.requests == []
    finally:
        sql("delete from app.line_broadcasts where day = %s", (the_day,))
        sql("delete from app.papers where id = %s", (paper,))


def _recorded() -> int:
    return int(sql("select count(*) from app.line_followers")[0][0])


def _friends(n: int) -> list[str]:
    ids = [f"U{uuid.uuid4().hex}" for _ in range(n)]
    for user_id in ids:
        sql(
            "insert into app.line_followers (user_id, display_name, followed_at) values (%s, '測試', now())",
            (user_id,),
        )
    return ids


def _drop_friends(ids: list[str]) -> None:
    sql("delete from app.line_followers where user_id = any(%s)", (ids,))


def _limited(mock: MockLine, *, remaining: int, insight_date: str, followers: int, blocks: int, reaches: int) -> None:
    mock.quota = {"type": "limited", "value": remaining}
    mock.consumption = {"totalUsage": 0}
    mock.insight[insight_date] = {
        "status": "ready",
        "followers": followers,
        "targetedReaches": reaches,
        "blocks": blocks,
    }


def test_reply_text_is_the_morning_roundup_or_a_pointer_to_the_site(day: date) -> None:
    morning = datetime(day.year, day.month, day.day, 7, tzinfo=TAIPEI) + timedelta(days=1)
    with psycopg.connect(API_DB_URL) as conn:
        replied = reply_text(conn, ORIGIN, morning)
        assert "五年追蹤" in replied
        # Links in a reply are told apart from the morning broadcast's (ADR-0056).
        assert "?src=line-reply" in replied and "?src=line\n" not in f"{replied}\n"
        assert reply_text(conn, ORIGIN, datetime(2001, 1, 2, 7, tzinfo=TAIPEI)) == NOTHING_NEW


def test_quota_short_skips_and_mails_the_maintainer(
    day: date, line: tuple[str, MockLine], mail: tuple[str, MockResend]
) -> None:
    # 00:30 Japan time is still the previous Taipei date, so the insight date proves the billing zone.
    now = datetime(2026, 12, 10, 0, 30, tzinfo=TOKYO)
    recorded = _recorded()
    need = recorded + 40
    base, mock = line
    _limited(mock, remaining=need - 1, insight_date="20261209", followers=need + 5, blocks=5, reaches=1)
    mail_base, resend = mail

    def run() -> dict[str, Any]:
        return broadcast_daily(API_DB_URL, day, ORIGIN, TOKEN, base, mail_key=RESEND_KEY, mail_base=mail_base, now=now)

    result = run()
    assert result["status"] == "quota-short"
    assert result["need"] == need and result["remaining"] == need - 1 and result["alert"] == "sent"
    assert mock.requests == []  # nothing is sent through LINE
    [sent] = resend.requests
    assert sent["path"] == "/emails" and sent["auth"] == f"Bearer {RESEND_KEY}"
    assert sent["body"]["from"] == "GutHub <no-reply@guthub.tw>" and sent["body"]["to"] == _admins()
    assert sent["body"]["subject"] == "GutHub｜LINE 配額不足，今日晨間摘要未發送"
    assert "沒有發送" in sent["body"]["text"] and "沒有發送" in sent["body"]["html"]
    assert any("date=20261209" in read["path"] for read in mock.reads)
    assert not any("date=20261208" in read["path"] for read in mock.reads)
    assert sql("select 1 from app.line_broadcasts where day = %s", (day,)) == []
    assert TOKEN not in json.dumps(sent["body"]) and RESEND_KEY not in json.dumps(sent["body"])
    # A rerun with the same numbers is the same mail; with other numbers it is a new one, never a 409.
    assert run()["alert"] == "sent" and len(resend.delivered) == 1
    mock.consumption = {"totalUsage": mock.consumption["totalUsage"] + 1}
    assert run()["alert"] == "sent" and len(resend.delivered) == 2


@pytest.mark.parametrize("failure", ["refused", "unreachable", "no-recipients"])
def test_a_quota_alert_that_cannot_be_mailed_says_so(
    day: date, line: tuple[str, MockLine], mail: tuple[str, MockResend], failure: str
) -> None:
    base, mock = line
    mock.quota = {"type": "limited", "value": 0}
    mail_base, resend = mail
    resend.statuses = [500]
    admins = [row[0] for row in sql("select id from app.accounts where is_admin and deleted_at is null")]
    if failure == "no-recipients":
        sql("update app.accounts set is_admin = false where id = any(%s)", (admins,))
    elif failure == "unreachable":
        mail_base = "http://127.0.0.1:1"
    ids = _friends(1)
    try:
        result = broadcast_daily(API_DB_URL, day, ORIGIN, TOKEN, base, mail_key=RESEND_KEY, mail_base=mail_base)
    finally:
        _drop_friends(ids)
        sql("update app.accounts set is_admin = true where id = any(%s)", (admins,))
    assert result["status"] == "quota-short"
    assert result["alert"] == ("no-recipients" if failure == "no-recipients" else "failed")
    assert mock.requests == [] and len(resend.requests) == (1 if failure == "refused" else 0)
    assert maintenance._failed(result)  # so the job-failure email still fires


def test_the_webhook_list_wins_when_it_is_larger_than_insight(day: date, line: tuple[str, MockLine]) -> None:
    ids = _friends(15)
    try:
        now = datetime(2026, 12, 10, 12, tzinfo=TOKYO)
        base, mock = line
        _limited(mock, remaining=10, insight_date="20261209", followers=2, blocks=0, reaches=1)
        result = broadcast_daily(API_DB_URL, day, ORIGIN, TOKEN, base, now=now)
        assert result["status"] == "quota-short" and result["need"] >= 15
        assert mock.requests == []
    finally:
        _drop_friends(ids)


def test_insight_wins_when_the_webhook_has_not_seen_everyone(day: date, line: tuple[str, MockLine]) -> None:
    now = datetime(2026, 12, 10, 12, tzinfo=TOKYO)
    recorded = _recorded()
    base, mock = line
    _limited(
        mock,
        remaining=recorded + 29,
        insight_date="20261209",
        followers=recorded + 10,
        blocks=0,
        reaches=recorded + 30,
    )
    result = broadcast_daily(API_DB_URL, day, ORIGIN, TOKEN, base, now=now)
    assert result == {
        "status": "quota-short",
        "need": recorded + 30,
        "remaining": recorded + 29,
        "alert": "unconfigured",
    }


def test_an_unready_insight_falls_back_to_the_webhook_list(day: date, line: tuple[str, MockLine]) -> None:
    ids = _friends(12)
    try:
        now = datetime(2026, 12, 10, 12, tzinfo=TOKYO)
        base, mock = line
        mock.quota = {"type": "limited", "value": 5}
        mock.consumption = {"totalUsage": 0}
        result = broadcast_daily(API_DB_URL, day, ORIGIN, TOKEN, base, now=now)
        assert result["status"] == "quota-short" and result["need"] >= 12 and result["alert"] == "unconfigured"
        assert mock.requests == []
    finally:
        _drop_friends(ids)


def test_low_quota_still_sends_and_warns(day: date, line: tuple[str, MockLine], mail: tuple[str, MockResend]) -> None:
    now = datetime(2026, 12, 10, 12, tzinfo=TOKYO)
    recorded = _recorded()
    need = recorded + 80
    base, mock = line
    _limited(mock, remaining=need * 3, insight_date="20261209", followers=need, blocks=0, reaches=0)
    mail_base, resend = mail
    result = broadcast_daily(API_DB_URL, day, ORIGIN, TOKEN, base, mail_key=RESEND_KEY, mail_base=mail_base, now=now)
    assert result["status"] == "sent" and result["quota"] == "running-low" and result["alert"] == "sent"
    assert [request["path"] for request in mock.requests] == ["/v2/bot/message/broadcast"]
    assert mock.requests[0]["auth"] == f"Bearer {TOKEN}"
    [warning] = resend.requests
    assert warning["body"]["subject"] == "GutHub｜LINE 配額偏低，今日晨間摘要已發送"
    assert "還能再發 2 天" in warning["body"]["text"]


def test_the_last_day_of_the_japan_month_does_not_warn_when_today_fits(
    day: date, line: tuple[str, MockLine], mail: tuple[str, MockResend]
) -> None:
    now = datetime(2026, 12, 31, 12, tzinfo=TOKYO)
    recorded = _recorded()
    need = recorded + 10
    base, mock = line
    _limited(mock, remaining=need + 5, insight_date="20261230", followers=need, blocks=0, reaches=0)
    mail_base, resend = mail
    result = broadcast_daily(API_DB_URL, day, ORIGIN, TOKEN, base, mail_key=RESEND_KEY, mail_base=mail_base, now=now)
    assert result["status"] == "sent" and "quota" not in result
    assert [request["path"] for request in mock.requests] == ["/v2/bot/message/broadcast"]
    assert resend.requests == []


def test_a_quota_outage_does_not_broadcast(day: date, line: tuple[str, MockLine]) -> None:
    base, mock = line
    mock.quota_status = 500
    with pytest.raises(RuntimeError, match="HTTP 500") as error:
        broadcast_daily(API_DB_URL, day, ORIGIN, TOKEN, base)
    assert TOKEN not in str(error.value)
    assert mock.requests == []
    assert sql("select 1 from app.line_broadcasts where day = %s", (day,)) == []


@pytest.fixture
def weekly_sends() -> Iterator[None]:
    """app.line_weekly_sends holds one row per Taipei week; the weekly tests start and end with it empty."""
    sql("delete from app.line_weekly_sends")
    yield
    sql("delete from app.line_weekly_sends")


def test_weekly_report_is_mailed_to_the_admins(
    line: tuple[str, MockLine], mail: tuple[str, MockResend], weekly_sends: None
) -> None:
    # 15:30 UTC is 00:30 the next day in Japan and 23:30 the same day in Taipei, so the two calendars differ.
    now = datetime(2026, 12, 1, 15, 30, tzinfo=UTC)
    sent_day = date(2026, 11, 24)  # inside the Taipei week, outside a week that ended on the Japan date
    base, mock = line
    mail_base, resend = mail
    mock.quota = {"type": "limited", "value": 3000}
    mock.consumption = {"totalUsage": 600}
    mock.insight["20261201"] = {"status": "ready", "followers": 120, "targetedReaches": 100, "blocks": 5}
    mock.insight["20261124"] = {"status": "ready", "followers": 110, "targetedReaches": 90, "blocks": 4}
    mock.delivery["20261125"] = {"status": "ready", "apiBroadcast": 98}
    sql(
        "insert into app.line_broadcasts (day, retry_key, url, sent_at) values (%s, %s, '/news/x/', now())",
        (sent_day, uuid.uuid4()),
    )
    try:
        dry = _weekly(base, mail_base, now, dry_run=True)
        assert dry["status"] == "dry-run" and resend.requests == []
        assert "12 月 1 日" in dry["text"] and "+10" in dry["text"]
        assert "11 月 24 日 已發送，API 群發 98" in dry["text"]
        assert str(project_month_end(600, date(2026, 12, 2))) in dry["text"]
        assert "預估會超過上限" in dry["text"]
        result = _weekly(base, mail_base, now)
        assert result["status"] == "sent"
        [sent] = resend.requests
        assert sent["path"] == "/emails" and sent["auth"] == f"Bearer {RESEND_KEY}"
        assert sent["body"]["from"] == "GutHub <no-reply@guthub.tw>" and sent["body"]["to"] == _admins()
        assert sent["body"]["subject"] == "GutHub｜LINE 每週統計"
        assert sent["body"]["text"] == result["text"] == dry["text"]
        assert "已發送，API 群發 98<br>" in sent["body"]["html"]
        # Claimed on the Monday of the Taipei week (Tuesday 1 December, 23:30), with the key the mail carried.
        [(week, key)] = sql("select week, retry_key::text from app.line_weekly_sends where sent_at is not null")
        assert week == date(2026, 11, 30) and sent["key"] == f"line-weekly/{key}"
        # LINE is only read, never written to: no reader and no quota is touched.
        assert mock.requests == []
        assert any(read["auth"] == f"Bearer {TOKEN}" and "date=20261201" in read["path"] for read in mock.reads)
    finally:
        sql("delete from app.line_broadcasts where day = %s", (sent_day,))


def test_the_weekly_job_needs_the_reader_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GUTHUB_DATABASE_URL", API_DB_URL)
    monkeypatch.delenv("GUTHUB_LINE_CHANNEL_ACCESS_TOKEN", raising=False)
    assert maintenance.main(["line-weekly"]) == 1
    assert maintenance.main(["line-weekly", "--dry-run"]) == 1


MONDAY = datetime(2026, 12, 21, 8, tzinfo=TAIPEI)


def _weekly(base: str, mail_base: str, now: datetime, **kwargs: Any) -> dict[str, Any]:
    return deliver_weekly(API_DB_URL, TOKEN, RESEND_KEY, base=base, mail_base=mail_base, now=now, **kwargs)


def _weekly_rows() -> list[Any]:
    return sql("select week, retry_key, body, sent_at from app.line_weekly_sends order by week")


def test_the_weekly_week_is_the_taipei_monday() -> None:
    # 16:30 UTC on Sunday 20 December is 00:30 on Monday 21 December in Taipei: a new week.
    assert line_week(datetime(2026, 12, 20, 16, 30, tzinfo=UTC)) == date(2026, 12, 21)
    # 15:59 UTC is still Sunday 23:59 in Taipei: the week that began on the 14th.
    assert line_week(datetime(2026, 12, 20, 15, 59, tzinfo=UTC)) == date(2026, 12, 14)
    assert line_week(datetime(2026, 12, 27, 23, 59, tzinfo=TAIPEI)) == date(2026, 12, 21)


def test_a_weekly_run_late_on_utc_sunday_claims_the_taipei_monday(
    line: tuple[str, MockLine], mail: tuple[str, MockResend], weekly_sends: None
) -> None:
    assert _weekly(line[0], mail[0], datetime(2026, 12, 20, 16, 30, tzinfo=UTC))["status"] == "sent"
    assert [row[0] for row in _weekly_rows()] == [date(2026, 12, 21)]


# 409 is Resend refusing a used key with another mail (say, an admin was added in between): not a delivery.
@pytest.mark.parametrize("failure", [500, 422, 409])
def test_a_failed_weekly_mail_is_retried_with_the_stored_key_and_text(
    line: tuple[str, MockLine], mail: tuple[str, MockResend], weekly_sends: None, failure: int
) -> None:
    base, mock = line
    mail_base, resend = mail
    mock.consumption = {"totalUsage": 600}
    resend.statuses = [failure]
    first = _weekly(base, mail_base, MONDAY)
    assert first["status"] == "alert-failed" and first["alert"] == "failed" and maintenance._failed(first)
    [(week, key, body, sent_at)] = _weekly_rows()
    assert week == date(2026, 12, 21) and sent_at is None and "已用 600 則" in body
    # The numbers move before the retry; the retry still sends what was claimed.
    mock.consumption = {"totalUsage": 700}
    assert _weekly(base, mail_base, MONDAY + timedelta(minutes=5)) == {"status": "sent", "text": body}
    assert [sent["status"] for sent in resend.requests] == [failure, 200]
    assert {sent["key"] for sent in resend.requests} == {f"line-weekly/{key}"}
    assert resend.requests[0]["body"] == resend.requests[1]["body"] and resend.requests[0]["body"]["text"] == body
    [(_, _, _, sent_at)] = _weekly_rows()
    assert sent_at is not None


def test_a_weekly_mail_resend_already_took_is_not_delivered_twice(
    line: tuple[str, MockLine], mail: tuple[str, MockResend], weekly_sends: None
) -> None:
    # Resend took the mail but the job died before recording it: the retry repeats the same mail under the same key.
    base, _ = line
    mail_base, resend = mail
    assert _weekly(base, mail_base, MONDAY)["status"] == "sent"
    sql("update app.line_weekly_sends set sent_at = null")
    assert _weekly(base, mail_base, MONDAY + timedelta(minutes=5))["status"] == "sent"
    assert [sent["status"] for sent in resend.requests] == [200, 200] and len(resend.delivered) == 1
    [(_, _, _, sent_at)] = _weekly_rows()
    assert sent_at is not None


def test_an_unreachable_mail_service_fails_the_weekly_job(
    line: tuple[str, MockLine], mail: tuple[str, MockResend], weekly_sends: None
) -> None:
    result = _weekly(line[0], "http://127.0.0.1:1", MONDAY)
    assert result["status"] == "alert-failed" and result["alert"] == "failed" and maintenance._failed(result)
    [(_, _, _, sent_at)] = _weekly_rows()
    assert sent_at is None


def test_the_scheduled_weekly_job_mails_once_a_week_with_the_resend_key(
    line: tuple[str, MockLine],
    mail: tuple[str, MockResend],
    weekly_sends: None,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The job as Cloud Run starts it (only the two addresses and the clock are swapped in). #638: it needs nothing but
    the reader token, for the figures, and the Resend key the comment digest already uses."""
    mail_base, resend = mail
    monkeypatch.setenv("GUTHUB_DATABASE_URL", API_DB_URL)
    monkeypatch.setenv("GUTHUB_LINE_CHANNEL_ACCESS_TOKEN", TOKEN)

    def run(now: datetime, *args: str) -> tuple[int, dict[str, Any]]:
        job = functools.partial(deliver_weekly, base=line[0], mail_base=mail_base, now=now)
        monkeypatch.setattr(maintenance, "deliver_weekly", job)
        capsys.readouterr()
        code = maintenance.main(["line-weekly", *args])
        return code, json.loads(capsys.readouterr().out)

    # Without the key the job fails, so the job-failure email fires, and the week stays free.
    monkeypatch.delenv("GUTHUB_RESEND_API_KEY", raising=False)
    code, result = run(MONDAY)
    assert code == 1 and result["alert"] == "unconfigured" and _weekly_rows() == []

    monkeypatch.setenv("GUTHUB_RESEND_API_KEY", RESEND_KEY)
    code, result = run(MONDAY, "--dry-run")
    assert code == 0 and result["status"] == "dry-run" and _weekly_rows() == [] and resend.requests == []

    code, result = run(MONDAY)
    assert code == 0 and result["status"] == "sent" and len(resend.requests) == 1
    # The log line carries counts, never an address.
    assert "@example.test" not in json.dumps(result)
    for later in (MONDAY + timedelta(hours=1), MONDAY + timedelta(days=2)):
        assert run(later) == (0, {"job": "line-weekly", "status": "already-sent", "week": "2026-12-21"})
    assert len(resend.requests) == 1 and len(_weekly_rows()) == 1


def test_the_next_monday_is_a_new_weekly_send(
    line: tuple[str, MockLine], mail: tuple[str, MockResend], weekly_sends: None
) -> None:
    base, _ = line
    mail_base, resend = mail
    assert _weekly(base, mail_base, MONDAY)["status"] == "sent"
    assert _weekly(base, mail_base, MONDAY + timedelta(days=7))["status"] == "sent"
    rows = _weekly_rows()
    assert [row[0] for row in rows] == [date(2026, 12, 21), date(2026, 12, 28)]
    assert rows[0][1] != rows[1][1] and all(row[3] is not None for row in rows)
    assert [sent["key"] for sent in resend.requests] == [f"line-weekly/{row[1]}" for row in rows]


def test_an_item_a_busier_morning_left_unsent_goes_out_on_a_later_morning(line: tuple[str, MockLine]) -> None:
    """Two stories go up the same day; the morning after sends one, the next morning the other (#631).

    Outside conference season the push carries one pick, so the second story was more than 24 hours old by the next
    morning and never went out. The push now reads PUSH_WINDOW back, still minus what was already pushed, while a
    今日 reply keeps the 24-hour window. A story older than PUSH_WINDOW still does not go out."""
    run = uuid.uuid4().hex[:8]
    the_day = date(2034, 3, 1 + int(run, 16) % 20)
    ids = [f"bl-{run}-{n}" for n in range(3)]
    headlines = ["ZEP-41 獲 FDA 突破性療法認定", "日本更新直腸癌全直腸間膜切除指引", "韓國啟動結腸鏡篩檢年齡下修試辦"]
    went_up = [
        datetime(the_day.year, the_day.month, the_day.day, 7, 30, tzinfo=TAIPEI),
        datetime(the_day.year, the_day.month, the_day.day, 8, 0, tzinfo=TAIPEI),
        datetime(the_day.year, the_day.month, the_day.day, 6, 0, tzinfo=TAIPEI) - timedelta(days=1),
    ]
    first = datetime(the_day.year, the_day.month, the_day.day, 7, tzinfo=TAIPEI) + timedelta(days=1)
    second = first + timedelta(days=1)
    try:
        for event_id, at, headline in zip(ids, went_up, headlines, strict=True):
            sql(
                "insert into app.news_events (id, dedup_key, category, geography, evidence_status, risk_tier, status,"
                " review_status, published_at, first_published_at)"
                " values (%s, %s, 'regulatory', 'us', 'press_release', 'low', 'published', 'reviewed', %s, %s)",
                (event_id, f"dedup-{event_id}", at.date(), at),
            )
            [(rev_id,)] = sql(
                "insert into app.news_revisions (event_id, revision_number, headline, what_happened, why_it_matters,"
                " clinical_relevance, evidence_limitations, created_by)"
                " values (%s, 1, %s, '用於轉移性大腸直腸癌', '早期藥物', '臨床試驗中', '尚無療效數據', 'test') returning id",
                (event_id, headline),
            )
            sql("update app.news_events set current_revision_id = %s where id = %s", (rev_id, event_id))
        paths = [f"/news/events/{event_id}/" for event_id in ids]

        base, mock = line
        sent_first = broadcast_daily(API_DB_URL, None, ORIGIN, TOKEN, base, now=first)
        assert sent_first["status"] == "sent" and sent_first["url"] in paths[:2]
        left = next(p for p in paths[:2] if p != sent_first["url"])

        with psycopg.connect(API_DB_URL) as conn:
            assert left not in reply_text(conn, ORIGIN, second)  # a 今日 reply still reads 24 hours
        assert broadcast_daily(API_DB_URL, None, ORIGIN, TOKEN, base, now=second) == {"status": "sent", "url": left}

        # The story that went up a day earlier is 73 hours old on the second morning: never sent.
        sent = {row[0] for row in sql("select path from app.line_broadcast_items where path = any(%s)", (paths,))}
        assert sent == set(paths[:2])
        assert timedelta(hours=72) == PUSH_WINDOW
        assert len(mock.requests) == 2
    finally:
        for day in (the_day, the_day + timedelta(days=1)):
            sql("delete from app.line_broadcasts where day = %s", (day,))
        for event_id in ids:
            sql("delete from app.news_events where id = %s", (event_id,))


def test_the_morning_job_reads_the_past_24_hours_and_never_pushes_an_item_twice(line: tuple[str, MockLine]) -> None:
    """A Fast Track story dated three days back that GutHub published at 07:30 yesterday is this morning's pick.

    The day-based read once filtered on the source date and missed it; it now dates an event by the Taipei day GutHub
    first published it (daily.EVENT_DAY), so it finds the story on that day and not on its source date."""
    run = uuid.uuid4().hex[:8]
    the_day = date(2033, 3, 1 + int(run, 16) % 27)
    event_id = f"win-{run}"
    published = datetime(the_day.year, the_day.month, the_day.day, 7, 30, tzinfo=TAIPEI)
    morning = datetime(the_day.year, the_day.month, the_day.day, 7, tzinfo=TAIPEI) + timedelta(days=1)
    try:
        sql(
            "insert into app.news_events (id, dedup_key, category, geography, evidence_status, risk_tier, status,"
            " review_status, published_at, first_published_at)"
            " values (%s, %s, 'regulatory', 'us', 'press_release', 'low', 'published', 'reviewed', %s, %s)",
            (event_id, f"dedup-{event_id}", the_day - timedelta(days=3), published),
        )
        [(rev_id,)] = sql(
            "insert into app.news_revisions (event_id, revision_number, headline, what_happened, why_it_matters,"
            " clinical_relevance, evidence_limitations, created_by)"
            " values (%s, 1, 'ARR-217 獲 FDA 快速審查資格', '用於復發轉移性大腸直腸癌', '早期藥物', '臨床試驗中',"
            " '尚無療效數據',"
            " 'test') returning id",
            (event_id,),
        )
        sql("update app.news_events set current_revision_id = %s where id = %s", (rev_id, event_id))
        path = f"/news/events/{event_id}/"
        with psycopg.connect(API_DB_URL) as conn:
            assert compose(conn, the_day - timedelta(days=3), ORIGIN) is None  # not on its source date
            by_day = compose(conn, the_day, ORIGIN)  # but on the day it went up
            assert by_day is not None and by_day.path == path
            made = compose_window(conn, morning, ORIGIN)
            assert made is not None and made.path == path
            sent = morning.date()  # the heading is the morning readers get it, not the day it went up (H18 #394)
            assert made.text.startswith(f"GutHub 晨間摘要｜{sent.month} 月 {sent.day} 日\n")

        dry = broadcast_daily(API_DB_URL, None, ORIGIN, None, now=morning)
        assert dry["status"] == "dry-run" and dry["url"] == path

        base, mock = line
        assert broadcast_daily(API_DB_URL, None, ORIGIN, TOKEN, base, now=morning) == {"status": "sent", "url": path}
        assert sql("select url from app.line_broadcasts where day = %s and sent_at is not null", (the_day,)) == [
            (path,)
        ]
        assert sql("select day from app.line_broadcast_items where path = %s", (path,)) == [(the_day,)]

        # A later run whose window still holds it (a rerun at 07:20) does not push it again, but a reader asking for
        # 今日 still gets it.
        later = morning + timedelta(minutes=20)
        with psycopg.connect(API_DB_URL) as conn:
            assert compose_window(conn, later, ORIGIN) is None
            assert "ARR-217" in reply_text(conn, ORIGIN, later)
        assert len(mock.requests) == 1
    finally:
        sql("delete from app.line_broadcasts where day = %s", (the_day,))
        sql("delete from app.news_events where id = %s", (event_id,))
