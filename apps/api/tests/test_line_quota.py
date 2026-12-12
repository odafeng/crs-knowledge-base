"""Quota arithmetic and which LINE messages earn a free reply. No database and no network."""

from datetime import date
from pathlib import Path
from typing import Any

import yaml
from jsonschema import Draft202012Validator

from guthub_api.line import NOTHING_NEW, Quota, project_month_end, quota_payload, quota_plan, weekly_text
from guthub_api.line_webhook import reply_token_for

SPEC = yaml.safe_load((Path(__file__).resolve().parents[3] / "contracts/openapi.yaml").read_text())


def _event(text: str, *, mode: str = "active", token: str | None = "reply-token") -> dict[str, object]:
    event: dict[str, object] = {
        "type": "message",
        "mode": mode,
        "message": {"type": "text", "text": text},
    }
    if token is not None:
        event["replyToken"] = token
    return event


def test_only_the_three_words_are_pulled() -> None:
    assert reply_token_for(_event("  今日  ")) == "reply-token"
    assert reply_token_for(_event("今天")) == "reply-token"
    assert reply_token_for(_event("摘要\n")) == "reply-token"
    assert reply_token_for(_event("今日好")) is None
    assert reply_token_for(_event("你好")) is None
    assert reply_token_for(_event("摘要。")) is None
    assert reply_token_for(_event("今日", mode="standby")) is None
    assert reply_token_for(_event("今日", token=None)) is None
    sticker = _event("今日")
    sticker["message"] = {"type": "sticker"}
    assert reply_token_for(sticker) is None


def test_nothing_new_points_at_the_site() -> None:
    assert NOTHING_NEW == "今天還沒有新的整理。最新內容請看 https://guthub.tw/?src=line-reply"


def test_short_when_the_remainder_cannot_cover_this_broadcast() -> None:
    assert quota_plan(Quota(True, 3000, 2950, 50), 51, date(2026, 12, 10)) == "short"


def test_low_when_fewer_than_three_further_days_fit_before_the_reset() -> None:
    # 400 left covers a 100-person send and three more days. 300 left covers today and only two more.
    assert quota_plan(Quota(True, 3000, 2600, 400), 100, date(2026, 12, 10)) == "ok"
    assert quota_plan(Quota(True, 3000, 2700, 300), 100, date(2026, 12, 10)) == "low"


def test_the_horizon_shrinks_to_the_days_left_in_the_japan_month() -> None:
    # 29 December: two days remain after today. Exactly those two days is enough; one short is low.
    assert quota_plan(Quota(True, 3000, 2700, 300), 100, date(2026, 12, 29)) == "ok"
    assert quota_plan(Quota(True, 3000, 2701, 299), 100, date(2026, 12, 29)) == "low"
    # The last day does not warn when today itself fits, and still skips when it does not.
    assert quota_plan(Quota(True, 3000, 2900, 100), 100, date(2026, 12, 31)) == "ok"
    assert quota_plan(Quota(True, 3000, 2950, 50), 100, date(2026, 12, 31)) == "short"


def test_unlimited_and_an_empty_audience_do_not_warn() -> None:
    assert quota_plan(Quota(False, None, 10, None), 100, date(2026, 12, 10)) == "unlimited"
    assert quota_plan(Quota(True, 3000, 3000, 0), 0, date(2026, 12, 10)) == "ok"


def test_month_end_projection_uses_the_japan_calendar() -> None:
    assert project_month_end(100, date(2026, 12, 10)) == 310
    assert project_month_end(0, date(2026, 12, 1)) == 0


def _schema(name: str) -> Draft202012Validator:
    return Draft202012Validator({"$ref": f"#/components/schemas/{name}", "components": SPEC["components"]})


def _broadcast(day: str, status: str, api: int | None) -> dict[str, Any]:
    return {"day": day, "status": status, "apiBroadcast": api}


def test_the_weekly_summary_matches_the_admin_contract() -> None:
    days = [f"2026-11-{day:02d}" for day in range(24, 31)]
    broadcasts = [_broadcast(day, "none", None) for day in days]
    broadcasts[0] = _broadcast("2026-11-24", "sent", 98)
    broadcasts[1] = _broadcast("2026-11-25", "claimed", None)
    current = {"date": "2026-12-01", "followers": 120, "targetedReaches": 100, "blocks": 5}
    previous = {"date": "2026-11-24", "followers": 110, "targetedReaches": 90, "blocks": 4}
    quota = quota_payload(Quota(True, 3000, 600, 2400), date(2026, 12, 2))
    body = {
        "followers": {"current": current, "previous": previous},
        "broadcasts": broadcasts,
        "quota": quota,
    }
    body["summary"] = weekly_text(body)
    _schema("LineWeeklyStats").validate(body)
    assert "較上週 +10" in body["summary"] and "預估會超過上限" in body["summary"]
    missing = {
        "followers": {"current": None, "previous": None},
        "broadcasts": [_broadcast(day, "none", None) for day in days],
        "quota": quota_payload(None, date(2026, 12, 2)),
    }
    missing["summary"] = weekly_text(missing)
    followers = {"total": 0, "items": [], "stats": missing}
    _schema("LineFollowers").validate(followers)
    _schema("LineFollowers").validate({**followers, "stats": None})
