"""Weekly activity for the maintainer (G10 #121): counts only, computed from records the site already keeps.

An active reader is an account that commented, liked or reported during the week (Asia/Taipei, weeks start on
Monday). Nothing is stored for this: no page views, no sign-in history, no per-reader list leaves the API. Readers who
only read while signed in are not counted, because Supabase keeps only each account's latest sign-in. Counts for old
weeks can drop later, when deleted comments lose their author after 90 days and purged accounts take their likes.

An active surgeon (Q4 #399) is an active reader who is a full member now: surgeon_since is set and no provisional
application is left (surgeons.py). Past membership is not reconstructed, so a member revoked later disappears from old
weeks too, and one confirmed later appears in them.

The pending applications are the ones /admin/surgeon-applications lists; provisional members waiting for their
spot-check are not among them. The oldest one's wait is in whole 24-hour days by the database clock: 0 before the first
full day, null when nothing is pending.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response

from guthub_api.accounts import require_admin
from guthub_api.auth import User
from guthub_api.comments import PRIVATE
from guthub_api.db import Conn, get_conn

router = APIRouter()

type Db = Annotated[Conn, Depends(get_conn)]
type Admin = Annotated[User, Depends(require_admin)]

WEEKS = 12
TIMEZONE = "Asia/Taipei"

# Each count is a scalar subquery over one table, so no join can multiply rows. Weeks run oldest first.
WEEKLY = """
with weeks as (
  select start, start + interval '1 week' as finish
  from generate_series(
    date_trunc('week', now() at time zone %(tz)s) - %(span)s * interval '1 week',
    date_trunc('week', now() at time zone %(tz)s),
    interval '1 week'
  ) as start
),
actions as (
  select author_id as account_id, created_at from app.comments where author_id is not null
  union all select account_id, created_at from app.comment_like_events
  union all select reporter_id, created_at from app.comment_reports
),
surgeons as (
  select x.id from app.accounts x
  where x.surgeon_since is not null and x.deleted_at is null
    and not exists (select 1 from app.surgeon_applications s where s.account_id = x.id and s.provisional)
)
select
  w.start::date as week,
  (select count(distinct a.account_id) from actions a
    where a.created_at at time zone %(tz)s >= w.start and a.created_at at time zone %(tz)s < w.finish) as active_readers,
  (select count(distinct a.account_id) from actions a
    where a.account_id in (select id from surgeons)
      and a.created_at at time zone %(tz)s >= w.start and a.created_at at time zone %(tz)s < w.finish) as active_surgeons,
  (select count(*) from app.accounts x
    where x.created_at at time zone %(tz)s >= w.start and x.created_at at time zone %(tz)s < w.finish) as new_accounts,
  (select count(*) from app.comments c
    where c.created_at at time zone %(tz)s >= w.start and c.created_at at time zone %(tz)s < w.finish) as comments,
  (select count(*) from app.comment_likes l
    where l.created_at at time zone %(tz)s >= w.start and l.created_at at time zone %(tz)s < w.finish) as likes
from weeks w
order by w.start
"""

# The same rows as the maintainer's queue (surgeons.list_applications). min() over no rows is null, so the wait is too.
PENDING = """
select count(*) as pending, floor(extract(epoch from now() - min(s.submitted_at)) / 86400)::int as oldest_days
from app.surgeon_applications s join app.accounts a on a.id = s.account_id
where a.deleted_at is null and not s.provisional
"""


@router.get("/admin/stats/weekly")
def weekly_activity(admin: Admin, db: Db, response: Response) -> Any:
    response.headers.update(PRIVATE)
    rows = db.execute(WEEKLY, {"tz": TIMEZONE, "span": WEEKS - 1}).fetchall()
    [waiting] = db.execute(PENDING).fetchall()
    return {
        "timezone": TIMEZONE,
        "weeks": [
            {
                "week": row["week"].isoformat(),
                "activeReaders": row["active_readers"],
                "activeSurgeons": row["active_surgeons"],
                "newAccounts": row["new_accounts"],
                "comments": row["comments"],
                "likes": row["likes"],
            }
            for row in rows
        ],
        "pendingSurgeonApplications": waiting["pending"],
        "oldestPendingSurgeonApplicationDays": waiting["oldest_days"],
    }
