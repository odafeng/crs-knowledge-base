# ADR-0055: Page-view limits, allowlist, hourly time and retention

## Status
Accepted (2026-12-12). Amends ADR-0053. Issue #484, from the post-merge review of #480.

## Context
ADR-0053 (#480) went to production without a pre-merge review. The review afterwards found these gaps:
- One visitor could fill the site's daily limit of 20,000 views alone. Past that limit views were dropped without a trace, so the daily report showed a lower number and nobody could tell.
- Any path that passed the pattern was stored, including paths of pages that do not exist.
- `viewed_at` was stored to the microsecond, while the privacy page said only the date was kept.
- Earlier days' salts were deleted only by the first view of a new day. A day with no views left yesterday's salt in place.
- Rows were kept until the maintainer deleted them, with no fixed period.
- A path with NUL passed validation and failed in the database (psycopg `DataError`, a 500). DEL (`\x7f`) was stored.
- Nothing tested concurrent requests.

## Decision
- **Per-visitor limit.** Each visitor hash is counted at most `page_view_visitor_daily_limit` times per Taiwan day (default 100, `GUTHUB_PAGE_VIEW_VISITOR_DAILY_LIMIT`). The site-wide limit (20,000) stays. Both are checked under the existing advisory lock, site-wide first. An index on `(day, visitor)` serves both counts and replaces the day-only index.
- **Drops are counted.** A view dropped at either limit adds 1 to `app.page_view_daily_drops` for that Taiwan day (`site_cap_dropped` or `visitor_cap_dropped`). The first time the site-wide limit is hit, the hour is stored in `first_site_cap_at`. The table holds counts only: no path, hash or address. `guthub_api` gets select, insert and update on it, RLS is on, and client roles are revoked. The reader still gets 204.
- **Allowlist.** The API counts only paths matching `PUBLIC_PAGES` in `page_views.py`: the web app's `page.tsx` routes outside `/auth/`, `/unsubscribe/`, `/account/` and `/admin/`. Each `[segment]` matches `[a-z0-9][a-z0-9-]*`, which covers the slugs and ids in use (papers, news, topics, drugs) and forum UUIDs. Anything else gets 204 and is not stored. A test scans `apps/web/src/app/**/page.tsx` and fails when the list and the app differ. A path is accepted with or without the trailing slash and stored with it: `usePathname()` drops the slash on prerendered pages (see `returnPath` in `apps/web/src/lib/auth.ts`).
- **Control characters.** On top of the pattern, the request model rejects `\x00`-`\x1f` and `\x7f` with 422. The database adds `check (path !~ '[[:cntrl:]]')`.
- **Hour only.** `viewed_at` is the start of the hour. The API writes it explicitly, from the same moment as `day`. The column default is `date_trunc('hour', now() at time zone 'UTC') at time zone 'UTC'` and a check enforces whole hours. Both use UTC, so the session time zone does not matter, and since Taiwan is UTC+8 a UTC hour is also a Taiwan hour. The migration truncates existing rows.
- **Daily purge.** `app.purge_page_views()` deletes salts older than today in Taiwan, and page views and drop counts whose day is more than 13 months before today in Taiwan. It runs as `security definer` with `search_path = ''`, only `guthub_api` may execute it, and it returns three counts. `guthub_api` still has no DELETE on `app.page_views` or `app.page_view_daily_drops`. Workflows were not changed: the existing `purge-deleted-authors` job (03:30 Asia/Taipei) calls the function after `app.purge_deleted_authors()`, in its own transaction, and prints `deletedPageViewSalts`, `deletedPageViews` and `deletedPageViewDrops`. The first view of a day still deletes earlier salts too.

The daily report reads the drops like this (yesterday in Taiwan; `site_limit_reached` true means the report must say "已達上限" with the hour and the number dropped, because the view count is then a lower bound):

```sql
with report as (select (now() at time zone 'Asia/Taipei')::date - 1 as day)
select r.day,
       (select count(*) from app.page_views v where v.day = r.day) as views,
       (select count(distinct visitor) from app.page_views v where v.day = r.day) as visitors,
       coalesce(d.site_cap_dropped, 0) > 0 as site_limit_reached,
       coalesce(d.site_cap_dropped, 0) as site_cap_dropped,
       to_char(d.first_site_cap_at at time zone 'Asia/Taipei', 'HH24:00') as site_limit_reached_at,
       coalesce(d.visitor_cap_dropped, 0) as visitor_cap_dropped
from report r left join app.page_view_daily_drops d on d.day = r.day;
```

## Consequences
- Several readers behind one address with the same browser string, such as a hospital network, share one visitor hash. Together they can reach 100 views in a day, and later views from that hash are dropped. The report shows this as `visitor_cap_dropped`, but the views are lost. The limit is a setting, so it can be raised without a code change.
- A new public page in the web app is not counted until it is added to `PUBLIC_PAGES`. The sync test fails in CI first, so the gap cannot go unnoticed, but adding a page now touches the API as well.
- A real slug outside `[a-z0-9-]`, or a percent-encoded one, would not be counted. The database enforces this character set for paper slugs, news ids and Newsroom event ids. Topic slugs (`import_content.py`), drug slugs (`apps/web/src/lib/drugs.ts`), robotic pages and taxonomy domains were checked by hand when this was written, and nothing enforces them.
- Views that are dropped are still a request and a lock wait each. The per-minute limit (429) bounds how fast one client can send them.
- Rows stored before this change may hold a path without the trailing slash. They are not rewritten, so the report sees two paths for one page until those rows age out.
- If the page-view purge fails, the job fails and the job-failure email fires. The author purge has already committed by then, and a rerun repeats it safely.
- Hour precision makes the time of a view less identifying, but hourly totals are still possible.
- Retention is 13 months from the Taiwan day, so a year-on-year comparison of the same month is possible and nothing older is kept.
