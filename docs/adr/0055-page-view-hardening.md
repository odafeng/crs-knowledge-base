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
- A path with NUL passed validation. Tested locally with TestClient against the old code, NUL makes psycopg raise `DataError` and the server answers 500; this was not checked against any remote environment. DEL (`\x7f`) and other control characters were stored.
- Nothing tested concurrent requests.

## Decision
- **Per-visitor limit.** Each visitor hash is counted at most `page_view_visitor_daily_limit` times per Taiwan day (default 300, `GUTHUB_PAGE_VIEW_VISITOR_DAILY_LIMIT`). The site-wide limit (20,000) stays. Both are checked under the existing advisory lock, site-wide first. An index on `(day, visitor)` serves both counts and replaces the day-only index. The default is 300 rather than 100 because readers behind one hospital NAT address share a hash, and losing their views is a bigger risk than one visitor inflating the count. Two weeks after launch the maintainer checks `visitor_cap_dropped`; the default changes only if views were dropped.
- **No separate limit per address.** The visitor hash includes the browser string, so a client that changes its User-Agent on every request gets a new hash and is not stopped by the per-visitor limit. We accept that risk: the site-wide daily limit still bounds the table, and page views are only traffic we count for ourselves. A per-`client_key` daily limit was not added: it would have to live in each Cloud Run instance's memory, and with several instances it would hold back little.
- **Drops are counted.** A view dropped at either limit adds 1 to `app.page_view_daily_drops` for that Taiwan day (`site_cap_dropped` or `visitor_cap_dropped`). The first time the site-wide limit is hit, the hour is stored in `first_site_cap_at`. The table holds counts only: no path, hash or address. `guthub_api` gets select, insert and update on it, RLS is on, and client roles are revoked. The reader still gets 204.
- **Allowlist.** The API counts only paths matching `PUBLIC_PAGES` in `page_views.py`: the web app's `page.tsx` routes outside `/auth/`, `/unsubscribe/`, `/account/` and `/admin/`. Each `[segment]` matches `[a-z0-9][a-z0-9-]*`, which covers the slugs and ids in use (papers, news, topics, drugs) and forum UUIDs. Anything else gets 204 and is not stored. A test scans `apps/web/src/app/**/page.tsx` and fails when the list and the app differ. A path is accepted with or without the trailing slash and stored with it: `usePathname()` drops the slash on prerendered pages (see `returnPath` in `apps/web/src/lib/auth.ts`).
- **Control characters.** On top of the pattern, the request model rejects C0 (`\x00`-`\x1f`), DEL (`\x7f`) and C1 (`\x80`-`\x9f`) with 422. The database adds `check (path !~ '[\u0001-\u001f\u007f-\u009f]')`, the same range (NUL cannot be in a text value). The range is written out rather than `[[:cntrl:]]`, whose C1 coverage depends on the database locale. Unicode spaces such as NBSP (`\xa0`) are not control characters; the pattern refuses them as whitespace, as before.
- **Hour only.** `viewed_at` is the start of the hour. The API writes it explicitly, from the same moment as `day`. The column default is `date_trunc('hour', now() at time zone 'UTC') at time zone 'UTC'` and a check enforces whole hours. Both use UTC, so the session time zone does not matter, and since Taiwan is UTC+8 a UTC hour is also a Taiwan hour. The migration truncates existing rows, updating only those not already on the hour.
- **The migration deletes rows the endpoint should never have stored.** This is deliberate data loss, limited to two kinds of row the #480 endpoint accepted: paths with a character in the range above, and paths outside the public pages. The second delete is a one-time cleanup, not a lasting rule: its expression is `PUBLIC_PAGES` as it stood when the migration was written, each `[name]` as `SEGMENT`, the path taken with or without its trailing slash. It is not kept in step with `PUBLIC_PAGES` afterwards. Public paths stored without the slash are kept and not rewritten. Without the first delete the new check would make the migration fail on existing rows. The migration first takes an `access exclusive` lock on `app.page_views`, so the #480 API, still running during the deploy, cannot store a row between the cleanup and the new checks. The lock is held until the migration's transaction ends; API requests that touch page views wait meanwhile. A test builds a database in the #480 shape, stores such rows, runs the migration and compares what is left with a frozen copy of the migration's page list, not with `PUBLIC_PAGES`.
- **Who holds the allowlist.** The path allowlist lives only in `PUBLIC_PAGES` in the code. Beyond the length and format check from #480, the database only refuses control characters and holds nothing that names pages, so adding a page needs no migration. A test checks this after the upgrade.
- **Daily purge.** `app.purge_page_views()` deletes salts older than today in Taiwan, and page views and drop counts whose day is more than 13 months before today in Taiwan. It runs as `security definer` with `search_path = ''`, only `guthub_api` may execute it, and it returns three counts. `guthub_api` still has no DELETE on `app.page_views` or `app.page_view_daily_drops`. The first view of a day still deletes earlier salts too.
- **The `purge-deleted-authors` job takes on a second duty.** Until now it only cleared deleted authors (ADR-0017). It now also runs `app.purge_page_views()`: the salts and the 13-month retention. It runs there because this change may not edit `.github/workflows/`, and that job already runs daily at 03:30 Asia/Taipei with the right database role. The two purges are independent steps, each in its own transaction and its own `try`: one failing neither stops nor undoes the other. A failure is logged with the step name and the exception class only, never the message, SQL or connection string, and the job then exits 1 so its retry and failure email fire. The printed JSON line keeps the counts of the step that succeeded (`clearedCommentAuthors` ..., `deletedPageViewSalts`, `deletedPageViews`, `deletedPageViewDrops`) and adds `status: "failed"` with each failed step and exception class. Whether to move the page-view purge into a job of its own is left to a separate issue, next to #464; it is not split now.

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
- Several readers behind one address with the same browser string, such as a hospital network, share one visitor hash. Together they can reach 300 views in a day, and later views from that hash are dropped. The report shows this as `visitor_cap_dropped`, but the views are lost. The limit is a setting, so it can be raised without a code change.
- Changing the User-Agent gets around the per-visitor limit. Only the site-wide limit stops such a client, and once it is reached, every other reader's views that day are dropped too.
- The migration deletes stored rows and cannot be undone; the deleted rows were never valid page views of a public page. While it runs, page-view requests wait on the table lock.
- A new public page in the web app is not counted until it is added to `PUBLIC_PAGES`. The sync test fails in CI first, so the gap cannot go unnoticed, but adding a page now touches the API as well, though never the database.
- A real slug outside `[a-z0-9-]`, or a percent-encoded one, would not be counted. The database enforces this character set for paper slugs, news ids and Newsroom event ids. Topic slugs (`import_content.py`), drug slugs (`apps/web/src/lib/drugs.ts`), robotic pages and taxonomy domains were checked by hand when this was written, and nothing enforces them.
- Views that are dropped are still a request and a lock wait each. The per-minute limit (429) bounds how fast one client can send them.
- Rows stored before this change may hold a path without the trailing slash. They are not rewritten, so the report sees two paths for one page until those rows age out.
- `purge-deleted-authors` now does two unrelated things, so its name no longer says everything it does, and a failure email for it may concern either purge; the log line says which. If either purge fails, the job fails and the job-failure email fires; the other purge has still run and committed, and a rerun repeats both safely.
- Hour precision makes the time of a view less identifying, but hourly totals are still possible.
- Retention is 13 months from the Taiwan day, so a year-on-year comparison of the same month is possible and nothing older is kept.
