"""The daily LINE broadcast (G3 #114, ADR-0022) and the quota around it (ADR-0044).

Runs as a Cloud Run job at 07:00 Taiwan time (maintenance line-daily) and sends the pick from what went public in the
past 72 hours (PUSH_WINDOW, #631; Newsroom events by when GutHub published them), leaving out every path an earlier morning already sent
(app.line_broadcast_items). Only mornings with something new are sent, never a fallback to an older item, and at most once a day: the job claims the day in
app.line_broadcasts with a retry key before sending and reuses that key on every retry, so LINE refuses a second
delivery (it answers 409 for a key it has already accepted) even if the job died after LINE took the message but before
sent_at was recorded.

The reader account is on the 中用量 plan: 3,000 free messages a month, counted per recipient, reset at midnight Japan
time, with no add-on. Going over makes LINE answer 429. Before a send the job reads the month's limit and consumption
and skips (status quota-short) when the remainder cannot cover this broadcast. The audience is the larger of the
friends recorded in app.line_followers and yesterday's insight (cumulative adds minus current blocks, and targeted
reaches when that is larger). Fewer than three further days of quota, and only when those days are still inside this
Japan-time month, still sends and tells the maintainer the quota is running low. Maintainer alerts are emails to the
admin accounts (alert_maintainer, ADR-0065), never a message from this reader account.

During a conference (G9 #120: the windows Paper Watch scans daily) the one message lists the day's additions instead of
picking one, up to ROUNDUP of them in the pick's order with a link to the rest; outside those windows it goes back to
the single pick on its own. A reader who sends 今日, 今天 or 摘要 gets that same text back through the free Reply API.

Every site link in these messages carries ?src= (PUSH_SOURCE in the morning broadcast, REPLY_SOURCE in a reply), so the
page-view count can tell the daily report how many views came from LINE (ADR-0056). The paths recorded as sent stay
plain.

Mondays at 08:00 Taiwan time, line-weekly emails the admin accounts follower counts, the past seven broadcasts and
this month's quota (ADR-0065). The same numbers are on /admin/line-followers. It goes out once per Taipei week (#569):
the job claims the week in app.line_weekly_sends with a key and the rendered text, and every retry mails that stored
text with that key as Resend's Idempotency-Key, so a retry after a partial send does not deliver the report twice.
"""

import calendar
import hashlib
import html
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row

from guthub_api.conference import season_on
from guthub_api.daily import TAIPEI, Candidate, collect, collect_window, item_text, pick_text, ranked, site_link
from guthub_api.digest import RESEND_API, SENDER, _send
from guthub_api.headline import plain_headline
from guthub_api.story import collapse_same_story

LINE_API = "https://api.line.me"
TIMEOUT = 30
READ_TIMEOUT = 10
HEADING = "GutHub 晨間摘要"
ROUNDUP = 5
LOW_MORE_DAYS = 3
TOKYO = ZoneInfo("Asia/Tokyo")
# The ?src= labels on links in LINE messages (ADR-0056); guthub_api.page_views.SOURCES lists the labels it keeps.
PUSH_SOURCE = "line"
REPLY_SOURCE = "line-reply"
NOTHING_NEW = f"今天還沒有新的整理。最新內容請看 https://guthub.tw/?src={REPLY_SOURCE}"
WINDOW = timedelta(hours=24)
# The morning push looks further back than a 今日 reply: outside conference season it sends one pick a day, so an item
# that went public beside a better one would otherwise fall out of the 24-hour window unsent (#631).
PUSH_WINDOW = timedelta(hours=72)

logger = logging.getLogger("guthub_api.line")


def line_day(now: datetime) -> date:
    """The day line-daily claims in app.line_broadcasts: the day before the run (#114). Not the heading's date."""
    return now.astimezone(TAIPEI).date() - timedelta(days=1)


def line_week(now: datetime) -> date:
    """The week line-weekly claims in app.line_weekly_sends: the Monday of `now`'s Taipei week (#569)."""
    day = now.astimezone(TAIPEI).date()
    return day - timedelta(days=day.weekday())


def message(pick: Candidate, day: date, origin: str, source: str = PUSH_SOURCE) -> str:
    """The single pick under a heading dated `day`, the morning it is sent (H18 #394), not the pick's own date."""
    return f"{HEADING}｜{day.month} 月 {day.day} 日\n\n{pick_text(pick, origin, source=source)}"


def roundup(season: str, day: date, picks: list[Candidate], origin: str, source: str = PUSH_SOURCE) -> str:
    """The conference-season message: the day's additions in plain language, best first, with links."""
    parts = [
        f"GutHub｜{season} 期間速報（{day.month} 月 {day.day} 日）",
        *(item_text(pick, origin, source=source) for pick in picks[:ROUNDUP]),
    ]
    if len(picks) > ROUNDUP:
        parts.append(f"還有 {len(picks) - ROUNDUP} 則更新：\n{site_link(origin, '/updates/', source)}")
    return "\n\n".join(parts)


@dataclass(frozen=True)
class Roundup:
    text: str
    path: str
    paths: tuple[str, ...] = ()


def _made(day: date, picks: list[Candidate], origin: str, source: str) -> Roundup | None:
    if not picks:
        return None
    pick = picks[0]
    season = season_on(day)
    if season:
        text = roundup(season, day, picks, origin, source)
        return Roundup(text, pick.path, tuple(p.path for p in picks[:ROUNDUP]))
    return Roundup(message(pick, day, origin, source), pick.path, (pick.path,))


def compose(conn: Any, day: date, origin: str) -> Roundup | None:
    """The morning roundup for `day`, or None when that day has nothing new. Used for an explicit --date."""
    return _made(day, collapse_same_story(ranked(collect(conn, day))), origin, PUSH_SOURCE)


def _titles_for_paths(conn: Any, paths: set[str]) -> list[str]:
    """Headlines of items already sent, looked up from the public views the API may read."""
    if not paths:
        return []
    event_ids = [p[len("/news/events/") :].strip("/") for p in paths if p.startswith("/news/events/")]
    news_ids = [
        p[len("/news/") :].strip("/") for p in paths if p.startswith("/news/") and not p.startswith("/news/events/")
    ]
    slugs = [p[len("/papers/") :].strip("/") for p in paths if p.startswith("/papers/")]
    cur = conn.cursor(row_factory=dict_row)
    titles: list[str] = []
    if event_ids:
        titles.extend(
            r["headline"]
            for r in cur.execute(
                "select headline from app.public_news_events where id = any(%s)", (event_ids,)
            ).fetchall()
            if r.get("headline")
        )
    if news_ids:
        titles.extend(
            plain_headline(r["headline"]) if isinstance(r["headline"], list) else str(r["headline"])
            for r in cur.execute("select headline from app.public_news where id = any(%s)", (news_ids,)).fetchall()
            if r.get("headline")
        )
    if slugs:
        titles.extend(
            r["regimen"] or r["slug"]
            for r in cur.execute(
                "select slug, regimen from app.public_papers where slug = any(%s)", (slugs,)
            ).fetchall()
        )
    return titles


def pushed_paths(conn: Any) -> set[str]:
    """Every site path a morning digest has already sent, including those sent before the per-item record."""
    cur = conn.cursor(row_factory=dict_row)
    rows = cur.execute(
        "select path from app.line_broadcast_items union select url from app.line_broadcasts where sent_at is not null"
    ).fetchall()
    return {r["path"] for r in rows}


def compose_window(
    conn: Any, now: datetime, origin: str, *, exclude_pushed: bool = True, source: str = PUSH_SOURCE
) -> Roundup | None:
    """The morning roundup from what went public before `now`, minus what was already pushed.

    The push reads PUSH_WINDOW (72 hours) back, so what a busier morning left unsent goes out on a later one (#631); a
    今日 reply, which keeps pushed items, reads the 24-hour WINDOW. Items dated only by day (papers, older news) are
    matched by Taipei date, so 72 hours from 07:00 spans four dates and reaches back close to 96 hours.

    The heading carries the Taiwan date of `now`, the morning readers receive it (H18 #394); the claim stays on
    line_day(now)."""
    picks = ranked(collect_window(conn, now - (PUSH_WINDOW if exclude_pushed else WINDOW), now))
    already: list[str] = []
    if exclude_pushed:
        done = pushed_paths(conn)
        picks = [p for p in picks if p.path not in done]
        already = _titles_for_paths(conn, done)
    return _made(now.astimezone(TAIPEI).date(), collapse_same_story(picks, already), origin, source)


def reply_text(conn: Any, origin: str, now: datetime) -> str:
    """What a 今日 / 今天 / 摘要 reply says: the same past-24-hours roundup, already pushed or not.

    Nothing new points at the site; the reader's words are not kept."""
    made = compose_window(conn, now, origin, exclude_pushed=False, source=REPLY_SOURCE)
    return made.text if made else NOTHING_NEW


@dataclass(frozen=True)
class Quota:
    limited: bool
    limit: int | None
    used: int | None
    remaining: int | None


@dataclass(frozen=True)
class Plan:
    action: str  # unlimited, ok, low, short
    need: int
    remaining: int | None
    limit: int | None
    used: int | None


def _url(base: str, path: str, query: dict[str, str] | None = None) -> str:
    url = f"{base.rstrip('/')}{path}"
    if query:
        url = f"{url}?{urllib.parse.urlencode(query)}"
    return url


def _get(
    base: str, token: str, path: str, query: dict[str, str] | None = None, *, timeout: float = READ_TIMEOUT
) -> tuple[int, Any]:
    request = urllib.request.Request(_url(base, path, query), headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
            return response.status, json.loads(raw) if raw else None
    except urllib.error.HTTPError as error:
        error.close()
        return error.code, None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as error:
        logger.warning("LINE read failed", extra={"error": type(error).__name__, "path": path})
        return 0, None


def _post(
    base: str,
    token: str,
    path: str,
    payload: dict[str, Any],
    *,
    timeout: float = TIMEOUT,
) -> int:
    request = urllib.request.Request(
        _url(base, path),
        data=json.dumps(payload).encode(),
        method="POST",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as error:
        error.close()
        return error.code
    except (urllib.error.URLError, TimeoutError):
        return 0


def _broadcast(base: str, token: str, retry_key: str, text: str) -> int:
    request = urllib.request.Request(
        f"{base.rstrip('/')}/v2/bot/message/broadcast",
        data=json.dumps({"messages": [{"type": "text", "text": text}]}).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "X-Line-Retry-Key": retry_key,
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def _count(body: Any, key: str) -> int | None:
    if not isinstance(body, dict):
        return None
    value = body.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _consumption(base: str, token: str, *, timeout: float) -> int:
    status, body = _get(base, token, "/v2/bot/message/quota/consumption", timeout=timeout)
    used = _count(body, "totalUsage")
    if status != 200 or used is None:
        raise RuntimeError(f"LINE quota consumption failed with HTTP {status}")
    return used


def fetch_quota(base: str, token: str, *, timeout: float = READ_TIMEOUT) -> Quota:
    """This month's limit and use. The month boundary is Japan time; LINE applies that on its side."""
    status, body = _get(base, token, "/v2/bot/message/quota", timeout=timeout)
    if status != 200 or not isinstance(body, dict):
        raise RuntimeError(f"LINE quota failed with HTTP {status}")
    kind = body.get("type")
    if kind == "none":
        try:
            used = _consumption(base, token, timeout=timeout)
        except RuntimeError:
            used = None
        return Quota(False, None, used, None)
    if kind != "limited":
        raise RuntimeError("LINE quota type is not limited or none")
    limit = _count(body, "value")
    if limit is None:
        raise RuntimeError("LINE quota has no limit")
    used = _consumption(base, token, timeout=timeout)
    return Quota(True, limit, used, max(0, limit - used))


def audience_need(conn: Any, base: str, token: str, today_jst: date, *, timeout: float = READ_TIMEOUT) -> int:
    """How many recipients this broadcast will be charged for.

    The webhook list misses friends who joined before it was turned on. Insight's `followers` counts every first add
    and never falls, so current friends are about that minus `blocks`. `targetedReaches` leaves out people whose
    demographics are uncertain, so it is often smaller; if it is larger, the broadcast uses that instead. The need is
    the larger of that estimate and the webhook list. Insight is yesterday in Japan time: today's count is not ready yet.
    """
    row = conn.cursor(row_factory=dict_row).execute("select count(*) as n from app.line_followers").fetchone()
    recorded = int(row["n"]) if row else 0
    yesterday = (today_jst - timedelta(days=1)).strftime("%Y%m%d")
    status, body = _get(base, token, "/v2/bot/insight/followers", {"date": yesterday}, timeout=timeout)
    if status != 200 or not isinstance(body, dict) or body.get("status") != "ready":
        return recorded
    followers, blocks, reaches = _count(body, "followers"), _count(body, "blocks"), _count(body, "targetedReaches")
    estimate: int | None = None
    if followers is not None and blocks is not None:
        estimate = max(0, followers - blocks)
    if reaches is not None:
        estimate = reaches if estimate is None else max(estimate, reaches)
    if estimate is None and followers is not None:
        estimate = followers
    if estimate is None:
        return recorded
    return max(recorded, estimate)


def quota_plan(quota: Quota, need: int, today_jst: date) -> str:
    """unlimited, ok, low or short. `low` means today's send fits but fewer than three further days do, inside this month."""
    if not quota.limited or quota.remaining is None:
        return "unlimited"
    if need > quota.remaining:
        return "short"
    if need <= 0:
        return "ok"
    days_after = calendar.monthrange(today_jst.year, today_jst.month)[1] - today_jst.day
    horizon = min(LOW_MORE_DAYS, days_after)
    if quota.remaining - need < need * horizon:
        return "low"
    return "ok"


def project_month_end(used: int, today_jst: date) -> int:
    """Straight-line projection of month-end consumption. `today_jst` is a day in LINE's billing month."""
    days = calendar.monthrange(today_jst.year, today_jst.month)[1]
    return round(used * days / today_jst.day)


def plan_broadcast(conn: Any, base: str, token: str, today_jst: date) -> Plan:
    quota = fetch_quota(base, token)
    if not quota.limited:
        return Plan("unlimited", 0, None, None, quota.used)
    need = audience_need(conn, base, token, today_jst)
    return Plan(quota_plan(quota, need, today_jst), need, quota.remaining, quota.limit, quota.used)


def mail_maintainer(conn: Any, api_key: str | None, key: str, text: str, base: str = RESEND_API) -> str:
    """Email `text` to the admin accounts; its first line is the subject. Returns sent, unconfigured, no-recipients or
    failed. `key` is Resend's Idempotency-Key: the same mail under the same key is delivered once. The recipients are
    sorted so that a retry carries the same mail. A failure is logged by HTTP status or exception type only."""
    if not api_key:
        return "unconfigured"
    rows = conn.cursor(row_factory=dict_row).execute("select email from app.feedback_recipients()").fetchall()
    recipients = sorted(row["email"] for row in rows)
    if not recipients:
        return "no-recipients"
    payload = {
        "from": SENDER,
        "to": recipients,
        "subject": text.partition("\n")[0],
        "text": text,
        "html": f"<p>{html.escape(text).replace(chr(10), '<br>')}</p>",
    }
    try:
        status = _send(base, api_key, key, payload)
    except Exception as error:
        logger.warning("LINE maintainer mail failed error=%s", type(error).__name__)
        return "failed"
    if status != 200:
        logger.warning("LINE maintainer mail not sent status=%d", status)
        return "failed"
    return "sent"


def alert_maintainer(conn: Any, api_key: str | None, day: date, text: str, base: str = RESEND_API) -> str:
    """Mail a quota warning. The key covers the day and the text, so a rerun that finds the same numbers does not mail
    twice, and one that finds other numbers is not refused for reusing a key."""
    digest = hashlib.sha256(text.encode()).hexdigest()[:16]
    return mail_maintainer(conn, api_key, f"line-quota/{day}/{digest}", text, base)


def quota_short_message(plan: Plan) -> str:
    remaining = plan.remaining if plan.remaining is not None else 0
    limit = plan.limit if plan.limit is not None else 0
    used = plan.used if plan.used is not None else 0
    return (
        "GutHub｜LINE 配額不足，今日晨間摘要未發送\n"
        f"日本時間這個月的免費則數剩 {remaining}（已用 {used}／{limit}），"
        f"這次約要發給 {plan.need} 人，不夠，所以沒有發送。\n"
        "中用量每月 3,000 則，不能加購；配額在日本時間每月 1 日 0 時重設。"
        "人數取網站好友名單，以及 LINE 統計的加入次數減去封鎖數（可觸及人數若更高就用那個），兩者較大的那個。"
    )


def quota_low_message(plan: Plan) -> str:
    remaining = plan.remaining or 0
    need = plan.need
    after = remaining - need
    more = after // need if need else 0
    return (
        "GutHub｜LINE 配額偏低，今日晨間摘要已發送\n"
        f"發送後約剩 {after} 則。以每天約 {need} 則估計，還能再發 {more} 天，不到 3 天。\n"
        "中用量每月 3,000 則，不能加購；配額在日本時間每月 1 日 0 時重設。"
    )


def post_reply(base: str, token: str, reply_token: str, text: str) -> int:
    """Reply API. Free, and not counted against the monthly quota. The reply token is not logged."""
    return _post(
        base, token, "/v2/bot/message/reply", {"replyToken": reply_token, "messages": [{"type": "text", "text": text}]}
    )


def _month(today: date) -> str:
    return f"{today:%Y-%m}"


def quota_payload(quota: Quota | None, today: date) -> dict[str, Any]:
    if quota is None:
        return {
            "available": False,
            "limited": False,
            "used": None,
            "remaining": None,
            "limit": None,
            "projected": None,
            "month": _month(today),
        }
    if not quota.limited:
        return {
            "available": True,
            "limited": False,
            "used": quota.used,
            "remaining": None,
            "limit": None,
            "projected": None,
            "month": _month(today),
        }
    used = quota.used if quota.used is not None else 0
    return {
        "available": True,
        "limited": True,
        "used": used,
        "remaining": quota.remaining,
        "limit": quota.limit,
        "projected": project_month_end(used, today),
        "month": _month(today),
    }


def follower_snapshot(base: str, token: str, day: date, *, timeout: float) -> dict[str, Any] | None:
    status, body = _get(base, token, "/v2/bot/insight/followers", {"date": day.strftime("%Y%m%d")}, timeout=timeout)
    if status != 200 or not isinstance(body, dict) or body.get("status") != "ready":
        return None
    followers, reaches, blocks = _count(body, "followers"), _count(body, "targetedReaches"), _count(body, "blocks")
    if followers is None or reaches is None or blocks is None:
        return None
    return {"date": day.isoformat(), "followers": followers, "targetedReaches": reaches, "blocks": blocks}


def _delivery(base: str, token: str, day: date, *, timeout: float) -> int | None:
    """apiBroadcast on the morning the content day is sent (the next calendar day), or None when LINE has no figure."""
    status, body = _get(
        base, token, "/v2/bot/insight/message/delivery", {"date": day.strftime("%Y%m%d")}, timeout=timeout
    )
    if status != 200 or not isinstance(body, dict) or body.get("status") != "ready":
        return None
    return _count(body, "apiBroadcast")


def weekly_stats(
    conn: Any,
    base: str,
    token: str,
    now: datetime | None = None,
    *,
    strict: bool = False,
    read_timeout: float = READ_TIMEOUT,
) -> dict[str, Any]:
    """Follower counts, the last seven morning broadcasts and this month's quota. No friend is named."""
    moment = now if now is not None else datetime.now(TOKYO)
    today_jst = moment.astimezone(TOKYO).date()
    end = moment.astimezone(TAIPEI).date() - timedelta(days=1)
    try:
        quota = quota_payload(fetch_quota(base, token, timeout=read_timeout), today_jst)
    except RuntimeError:
        if strict:
            raise
        logger.warning("LINE quota not read")
        quota = quota_payload(None, today_jst)
    current_day = today_jst - timedelta(days=1)
    days = [end - timedelta(days=6 - index) for index in range(7)]
    found = {
        row["day"]: row
        for row in conn.cursor(row_factory=dict_row)
        .execute("select day, sent_at from app.line_broadcasts where day = any(%s)", (days,))
        .fetchall()
    }
    broadcasts = []
    for day in days:
        row = found.get(day)
        if row is None:
            status = "none"
        elif row["sent_at"] is not None:
            status = "sent"
        else:
            status = "claimed"
        broadcasts.append(
            {
                "day": day.isoformat(),
                "status": status,
                "apiBroadcast": _delivery(base, token, day + timedelta(days=1), timeout=read_timeout),
            }
        )
    stats = {
        "followers": {
            "current": follower_snapshot(base, token, current_day, timeout=read_timeout),
            "previous": follower_snapshot(base, token, current_day - timedelta(days=7), timeout=read_timeout),
        },
        "broadcasts": broadcasts,
        "quota": quota,
    }
    stats["summary"] = weekly_text(stats)
    return stats


def _md(iso: str) -> str:
    month, day = (int(part) for part in iso.split("-")[1:])
    return f"{month} 月 {day} 日"


def _delta(current: int, previous: int | None) -> str:
    if previous is None:
        return "上週沒有數字"
    change = current - previous
    if change > 0:
        return f"較上週 +{change}"
    if change < 0:
        return f"較上週 {change}"
    return "與上週相同"


def _count_phrase(label: str, value: int, previous: int | None) -> str:
    return f"{label} {value}（{_delta(value, previous)}）"


def weekly_text(stats: dict[str, Any]) -> str:
    """The maintainer's Monday message. Counts only."""
    lines = ["GutHub｜LINE 每週統計"]
    current = stats["followers"]["current"]
    previous = stats["followers"]["previous"]
    if current is None:
        lines.append("好友數：LINE 統計還沒好（通常要到隔日，日本時間）。")
    else:
        earlier = previous or {}
        lines.append(
            "好友（截至 "
            + _md(current["date"])
            + "，日本時間）："
            + _count_phrase("加入", current["followers"], earlier.get("followers") if previous else None)
            + "、"
            + _count_phrase("可觸及", current["targetedReaches"], earlier.get("targetedReaches") if previous else None)
            + "、"
            + _count_phrase("封鎖", current["blocks"], earlier.get("blocks") if previous else None)
        )
    lines.append("近 7 日晨間摘要：")
    labels = {"sent": "已發送", "claimed": "已認領未送出", "none": "無紀錄"}
    for item in stats["broadcasts"]:
        line = f"{_md(item['day'])} {labels[item['status']]}"
        if item["apiBroadcast"] is not None:
            line += f"，API 群發 {item['apiBroadcast']}"
        lines.append(line)
    quota = stats["quota"]
    month = quota["month"]
    if not quota["available"]:
        lines.append(f"本月配額（日本時間 {month}）：讀不到。")
    elif not quota["limited"]:
        used = "不知道" if quota["used"] is None else str(quota["used"])
        lines.append(f"本月配額（日本時間 {month}）：沒有上限，已用 {used} 則。")
    else:
        over = ""
        projected, limit = quota["projected"], quota["limit"]
        if isinstance(projected, int) and isinstance(limit, int) and projected > limit:
            over = "，預估會超過上限"
        lines.append(
            f"本月配額（日本時間 {month}）：已用 {quota['used']}／{limit}，"
            f"剩餘 {quota['remaining']}，月底預估約 {projected} 則{over}。"
        )
    return "\n".join(lines)


def deliver_weekly(
    url: str,
    token: str,
    mail_key: str | None,
    *,
    base: str = LINE_API,
    mail_base: str = RESEND_API,
    now: datetime | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Build the Monday report and email it to the admin accounts, once per Taipei week (#569, ADR-0065).

    Dry-run reads LINE, sends nothing and records nothing. Without a Resend key nothing is claimed either, so the week
    can still be sent once one is set. Otherwise the week is claimed with the text and a key; a week already sent (a
    rerun, also later that week) is already-sent. A failed send leaves sent_at null, and the retry mails the stored
    text with the stored key, so Resend answers for the first mail if an earlier attempt did go out."""
    moment = now if now is not None else datetime.now(TAIPEI)
    week = line_week(moment)
    with psycopg.connect(url, autocommit=True) as conn:
        stats = weekly_stats(conn, base, token, moment, strict=True)
        text = stats["summary"]
        if dry_run:
            return {"status": "dry-run", "text": text}
        if not mail_key:
            return {"status": "alert-failed", "alert": "unconfigured", "text": text}
        cur = conn.cursor(row_factory=dict_row)
        cur.execute(
            "insert into app.line_weekly_sends (week, body) values (%s, %s) on conflict (week) do nothing", (week, text)
        )
        claim = cur.execute(
            "select retry_key, body, sent_at from app.line_weekly_sends where week = %s", (week,)
        ).fetchone()
        assert claim is not None
        body = claim["body"]
        if claim["sent_at"] is not None:
            return {"status": "already-sent", "week": week.isoformat()}
        alert = mail_maintainer(conn, mail_key, f"line-weekly/{claim['retry_key']}", body, mail_base)
        if alert != "sent":
            return {"status": "alert-failed", "alert": alert, "text": body}
        cur.execute("update app.line_weekly_sends set sent_at = now() where week = %s", (week,))
    return {"status": "sent", "text": body}


def broadcast_daily(
    url: str,
    day: date | None,
    origin: str,
    token: str | None,
    base: str = LINE_API,
    *,
    mail_key: str | None = None,
    mail_base: str = RESEND_API,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Send the morning pick. Without a token it is a dry run: it shows the text and records nothing.

    With `day` None (the 07:00 job) it reads what went public in the PUSH_WINDOW (72 hours) before `now` and leaves
    out every path an earlier digest sent; the claim is still one per line_day. An explicit `day` sends that day's pick.
    Every path a send carried goes into app.line_broadcast_items so the next window does not repeat it.

    A live send checks the quota first. quota-short skips without claiming the day, so a later run can still send.
    The alert is an email to the admin accounts, sent with `mail_key` (the Resend key). The reader token is only used to
    read quota and to broadcast.
    """
    moment = now if now is not None else datetime.now(TAIPEI)
    today_jst = moment.astimezone(TOKYO).date()
    with psycopg.connect(url, autocommit=True) as conn:
        cur = conn.cursor(row_factory=dict_row)
        if day is None:
            day = line_day(moment)
            made = compose_window(conn, moment, origin)
        else:
            made = compose(conn, day, origin)
        if made is None:
            return {"status": "nothing-new"}
        if token is None:
            return {"status": "dry-run", "text": made.text, "url": made.path, "paths": list(made.paths)}
        plan = plan_broadcast(conn, base, token, today_jst)
        if plan.action == "short":
            alert = alert_maintainer(conn, mail_key, today_jst, quota_short_message(plan), mail_base)
            return {"status": "quota-short", "need": plan.need, "remaining": plan.remaining, "alert": alert}
        cur.execute(
            "insert into app.line_broadcasts (day, retry_key, url) values (%s, %s, %s) on conflict (day) do nothing",
            (day, uuid.uuid4(), made.path),
        )
        claim = cur.execute("select retry_key, sent_at from app.line_broadcasts where day = %s", (day,)).fetchone()
        assert claim is not None
        if claim["sent_at"] is not None:
            return {"status": "already-sent"}
        status = _broadcast(base, token, str(claim["retry_key"]), made.text)
        # 409: LINE already accepted this retry key, i.e. an earlier attempt went out.
        if status not in (200, 409):
            raise RuntimeError(f"LINE broadcast failed with HTTP {status}")
        cur.execute("update app.line_broadcasts set sent_at = now() where day = %s", (day,))
        for path in made.paths or (made.path,):
            cur.execute(
                "insert into app.line_broadcast_items (path, day) values (%s, %s) on conflict (path) do nothing",
                (path, day),
            )
        result: dict[str, Any] = {"status": "sent", "url": made.path}
        if plan.action == "low":
            result["quota"] = "running-low"
            result["alert"] = alert_maintainer(conn, mail_key, today_jst, quota_low_message(plan), mail_base)
        return result
