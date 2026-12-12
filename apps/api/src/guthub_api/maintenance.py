"""Scheduled maintenance jobs (E3 #76), run as Cloud Run jobs from the API image.

python -m guthub_api.maintenance purge-deleted-authors
python -m guthub_api.maintenance announce-news
python -m guthub_api.maintenance line-daily [--dry-run] [--date YYYY-MM-DD]
python -m guthub_api.maintenance line-weekly [--dry-run]
python -m guthub_api.maintenance comment-digest [--dry-run] [--date YYYY-MM-DD] [--sample-to ADDRESS]

purge-deleted-authors clears the private author mapping of comments and forum posts deleted more than 90 days ago and removes
accounts deleted that long ago (app.purge_deleted_authors, ADR-0017). The privacy policy promises this, so it runs
daily. Since ADR-0055 the same job also deletes the page-view salts of earlier Taiwan days, also on days nobody
visited, and page views and their drop counts older than 13 months (app.purge_page_views). The two purges run
separately: if one fails the other still runs, the failure is logged by step name and exception class only, and the
job exits 1. It prints counts only. announce-news pushes stories published in the last two days to subscribed browsers, each story once
(guthub_api.announce, C5 #95); it also needs GUTHUB_VAPID_PRIVATE_KEY and GUTHUB_VAPID_SUBJECT. Both connect as
guthub_api through GUTHUB_DATABASE_URL, like the API. line-daily broadcasts the day's pick to the GutHub LINE account
(guthub_api.line, G3 #114) with GUTHUB_LINE_CHANNEL_ACCESS_TOKEN; --dry-run prints it without sending. It runs at 07:00
and sends what went public in the 24 hours before it (Paper Watch publishes at 16:00, the Newsroom at 07:30, 12:30
and 18:30), leaving out anything an earlier morning already sent (app.line_broadcast_items). It reads the monthly quota first and
skips rather than exceeding it. line-weekly runs Mondays at 08:00 and pushes follower, broadcast and quota counts to
the maintainer. Both alerts use GUTHUB_MAINTAINER_LINE_TOKEN and GUTHUB_MAINTAINER_LINE_USER_ID (the Paper Watch LINE
account); they never push with the reader account token. comment-digest emails each follower
how many comments others published the day before on the papers they follow (guthub_api.digest, G8 #119) with
GUTHUB_RESEND_API_KEY; --dry-run counts and previews without sending, --sample-to mails one made-up digest to the
given address instead (to check the key) and touches no reader's data. The same run mails new home-page feedback to
the admin accounts (guthub_api.feedback, G15 #350) and any Newsroom alert not mailed yet that day
(guthub_api.newsroom_admin, ADR-0048), any source that kept getting 401 on the reviewer token route
(guthub_api.reviewer_alerts, ADR-0022), and any Newsroom direct source with no new data for longer than expected or
whose fetch kept failing (guthub_api.source_health, ADR-0050).
"""

import argparse
import json
import logging
import sys
from datetime import date, datetime
from typing import Any

import psycopg

from guthub_api.announce import announce_news, web_push
from guthub_api.daily import TAIPEI
from guthub_api.digest import send_digests, send_sample
from guthub_api.feedback import send_feedback_digest
from guthub_api.line import Maintainer, broadcast_daily, deliver_weekly, line_day
from guthub_api.newsroom_admin import send_newsroom_alerts
from guthub_api.reviewer_alerts import send_reviewer_alerts
from guthub_api.settings import Settings
from guthub_api.source_health import send_source_health_alerts

logger = logging.getLogger("guthub_api.maintenance")

DUE = "deleted_at < now() - interval '90 days'"


def _maintainer(settings: Settings) -> Maintainer | None:
    token, user = settings.maintainer_line_token, settings.maintainer_line_user_id
    if token is None or user is None:
        return None
    return Maintainer(token.get_secret_value(), user.get_secret_value())


def _failed(result: dict[str, Any]) -> bool:
    status = result.get("status")
    if status == "failed" or status == "alert-failed":
        return True
    # A skipped broadcast with no maintainer push must still fail the job, so the job-failure email fires.
    return status == "quota-short" and result.get("alert") != "sent"


def purge_deleted_authors(url: str) -> dict[str, int]:
    with psycopg.connect(url, autocommit=True) as conn, conn.transaction():
        comments = conn.execute(f"select count(*) from app.comments where author_id is not null and {DUE}").fetchone()
        posts = conn.execute(f"select count(*) from app.forum_posts where author_id is not null and {DUE}").fetchone()
        accounts = conn.execute(f"select count(*) from app.accounts where {DUE}").fetchone()
        conn.execute("select app.purge_deleted_authors()")
    return {
        "clearedCommentAuthors": comments[0] if comments else 0,
        "clearedForumAuthors": posts[0] if posts else 0,
        "removedAccounts": accounts[0] if accounts else 0,
    }


def purge_page_views(url: str) -> dict[str, int]:
    with psycopg.connect(url, autocommit=True) as conn:
        row = conn.execute("select salts, views, drops from app.purge_page_views()").fetchone()
    assert row is not None
    return {"deletedPageViewSalts": row[0], "deletedPageViews": row[1], "deletedPageViewDrops": row[2]}


def purge(url: str) -> dict[str, Any]:
    """Both purges of purge-deleted-authors, each on its own: one failing neither stops nor undoes the other.

    A failure is reported by step name and exception class only; the message could carry SQL, a value or the
    connection string. The result then has status "failed", so the job exits non-zero and its retry and failure email
    fire.
    """
    result: dict[str, Any] = {}
    failed: list[dict[str, str]] = []
    for step, run in (("purge_deleted_authors", purge_deleted_authors), ("purge_page_views", purge_page_views)):
        try:
            result.update(run(url))
        except Exception as exc:
            logger.error("purge step failed: %s (%s)", step, type(exc).__name__)
            failed.append({"step": step, "error": type(exc).__name__})
    if failed:
        result["status"] = "failed"
        result["failed"] = failed
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "job", choices=["purge-deleted-authors", "announce-news", "line-daily", "line-weekly", "comment-digest"]
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="line-daily, line-weekly, comment-digest: print, send nothing"
    )
    parser.add_argument(
        "--date",
        type=date.fromisoformat,
        help="line-daily: send that day's pick instead of the past 24 hours; comment-digest: the day to report on"
        " (default: yesterday, Taiwan)",
    )
    parser.add_argument("--sample-to", help="comment-digest: mail one made-up digest to this address and stop")
    args = parser.parse_args(argv)
    settings = Settings()
    if settings.database_url is None:
        print("GUTHUB_DATABASE_URL is required", file=sys.stderr)
        return 1
    url = settings.database_url.get_secret_value()
    if args.job == "line-daily":
        token = settings.line_channel_access_token
        if token is None and not args.dry_run:
            print("GUTHUB_LINE_CHANNEL_ACCESS_TOKEN is required (or use --dry-run)", file=sys.stderr)
            return 1
        result = broadcast_daily(
            url,
            args.date,  # None: the past 24 hours, minus what earlier mornings already sent
            settings.site_origin,
            None if args.dry_run or token is None else token.get_secret_value(),
            maintainer=None if args.dry_run else _maintainer(settings),
        )
    elif args.job == "line-weekly":
        token = settings.line_channel_access_token
        if token is None:
            print("GUTHUB_LINE_CHANNEL_ACCESS_TOKEN is required", file=sys.stderr)
            return 1
        result = deliver_weekly(
            url,
            token.get_secret_value(),
            None if args.dry_run else _maintainer(settings),
            dry_run=args.dry_run,
        )
    elif args.job == "comment-digest":
        key = settings.resend_api_key
        if key is None and not args.dry_run:
            print("GUTHUB_RESEND_API_KEY is required (or use --dry-run)", file=sys.stderr)
            return 1
        day = args.date or line_day(datetime.now(TAIPEI))
        if args.sample_to:
            if key is None:
                print("--sample-to sends a real email and needs GUTHUB_RESEND_API_KEY", file=sys.stderr)
                return 1
            result = send_sample(args.sample_to, day, settings.site_origin, key.get_secret_value())
        else:
            api_key = None if args.dry_run or key is None else key.get_secret_value()
            result = send_digests(url, day, settings.site_origin, api_key)
            # The same morning mail run tells the maintainers about new home-page feedback (G15 #350).
            result["feedback"] = send_feedback_digest(url, settings.site_origin, api_key)
            # And about a stalled Newsroom or what its checks stopped (ADR-0048); never raises, counts only.
            result["newsroom"] = send_newsroom_alerts(url, settings.site_origin, api_key)
            # And about a source that kept getting 401 on the reviewer token route (ADR-0022); hash prefixes only.
            result["reviewer"] = send_reviewer_alerts(url, api_key)
            # And about a direct source gone quiet or failing (ADR-0050); source ids, dates and numbers only.
            result["source_health"] = send_source_health_alerts(url, api_key)
            parts = (
                result["feedback"]["status"],
                result["newsroom"]["status"],
                result["reviewer"]["status"],
                result["source_health"]["status"],
            )
            if "failed" in parts:
                result["status"] = "failed"
    elif args.job == "announce-news":
        if settings.vapid_private_key is None or not settings.vapid_subject:
            print("GUTHUB_VAPID_PRIVATE_KEY and GUTHUB_VAPID_SUBJECT are required", file=sys.stderr)
            return 1
        result = announce_news(url, web_push(settings.vapid_private_key.get_secret_value(), settings.vapid_subject))
    else:
        result = purge(url)
    # One JSON line, so Cloud Logging can parse it; no identifiers, only counts. Never a token.
    print(json.dumps({"job": args.job, **result}, ensure_ascii=False))
    # A digest that could not be sent stays claimed but unsent, so the job's retry sends it; fail to trigger that.
    # A quota skip that could not reach the maintainer fails too, so the job-failure email is the backup alert.
    return 1 if _failed(result) else 0


if __name__ == "__main__":
    sys.exit(main())
