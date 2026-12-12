-- #484, ADR-0055: hardening of the self-counted page views (ADR-0053) after the post-merge review of #480.
--
-- viewed_at keeps the hour only. Taiwan is a whole 8 hours from UTC, so a UTC hour is a Taiwan hour. The default and the
-- check work on "viewed_at at time zone 'UTC'", so the session time zone cannot change what is stored or allowed.

-- The API from #480 keeps writing until the new one is deployed. A row it stored between the cleanup below and the new
-- checks would make the checks fail, so nothing else may read or write the table until this file's transaction ends
-- (supabase db push runs each file as one). access exclusive is the lock the alter table below takes anyway; taking it
-- first, rather than a weaker lock and then this one, cannot deadlock with an API request that already read the table.
-- Requests wait for these few statements instead. Inside do so it cannot fail as "only in transaction blocks" when the
-- file is run some other way.
-- While this lock waits for a request that is still open, every later request queues behind it, so it gives up after
-- 10 seconds and the migration fails rather than stalling the site; run it again. This is set, not set local, with a
-- reset at the end of the file, so it holds whether or not the file runs inside a transaction (set local only warns and
-- does nothing outside one): run without one, it applies to this connection and the reset restores it afterwards.
set lock_timeout = '10s';
do $$ begin lock table app.page_views in access exclusive mode; end $$;

-- This deletes data on purpose, and only rows the endpoint should never have stored (ADR-0055):
-- 1. Paths with a control character: C0 (\u0001-\u001f; NUL cannot be in a text value at all), DEL and C1
--    (\u007f-\u009f), the range CONTROL in page_views.py rejects. The #480 endpoint stored them, and the new check below
--    would refuse this migration while one remains. The range is spelled out instead of [[:cntrl:]], whose C1 coverage
--    depends on the database's locale. The second delete removes these rows as well (no public path has a control
--    character); this one stays so the cleanup the new check needs does not hang on the allowlist.
-- 2. Paths outside the site's public pages, which the #480 endpoint stored when they passed the pattern (/auth/...,
--    /wp-login.php, pages that do not exist). This is a one-time cleanup of the rows #480 stored, not a lasting rule:
--    the expression is the public pages as they were when this file was written (PUBLIC_PAGES in page_views.py then,
--    each [name] as SEGMENT), with or without the trailing slash. From now on the path allowlist lives only in
--    PUBLIC_PAGES in the code; the database refuses control characters but holds no list of pages, so a new page never
--    needs a migration. test_page_views_upgrade_db checks this file against a frozen copy of the list, not against
--    PUBLIC_PAGES. Public paths stored without the slash are kept as they are, not rewritten.
delete from app.page_views where path ~ '[\u0001-\u001f\u007f-\u009f]';
delete from app.page_views
where (case when path like '%/' then path else path || '/' end) !~ (
  '^(/|/about/|/conferences/|/corrections/|/drugs/|/drugs/[a-z0-9][a-z0-9-]*/|/forum/|/forum/[a-z0-9][a-z0-9-]*/'
  '|/forum/new/|/login/|/mcrc/|/mcrc/[a-z0-9][a-z0-9-]*/|/news/|/news/[a-z0-9][a-z0-9-]*/'
  '|/news/events/[a-z0-9][a-z0-9-]*/|/papers/[a-z0-9][a-z0-9-]*/|/privacy/|/robotic/|/robotic/[a-z0-9][a-z0-9-]*/'
  '|/specialties/[a-z0-9][a-z0-9-]*/|/subscribe/|/topics/|/tumor-board/|/tumor-board/[a-z0-9][a-z0-9-]*/|/updates/)$'
);

update app.page_views set viewed_at = date_trunc('hour', viewed_at at time zone 'UTC') at time zone 'UTC'
where viewed_at <> date_trunc('hour', viewed_at at time zone 'UTC') at time zone 'UTC';

alter table app.page_views
  alter column viewed_at set default (date_trunc('hour', now() at time zone 'UTC') at time zone 'UTC'),
  add constraint page_views_viewed_at_hour
    check (date_trunc('hour', viewed_at at time zone 'UTC') = viewed_at at time zone 'UTC'),
  -- The API rejects these with 422 (CONTROL in page_views.py); this is the database's own guard, the same range as the
  -- cleanup above.
  add constraint page_views_path_no_control check (path !~ '[\u0001-\u001f\u007f-\u009f]');

-- The API counts one visitor's views per day under its lock; (day, visitor) also serves the per-day count, so the
-- day-only index goes.
create index page_views_day_visitor on app.page_views (day, visitor);
drop index app.page_views_day;

-- Views dropped at a daily limit, per Taiwan day, so the daily report can say the limit was reached instead of showing a
-- quietly lower number. Counts only: no path, hash or address. first_site_cap_at is the hour the site-wide limit was
-- first reached that day.
create table app.page_view_daily_drops (
  day date primary key,
  site_cap_dropped integer not null default 0 check (site_cap_dropped >= 0),
  visitor_cap_dropped integer not null default 0 check (visitor_cap_dropped >= 0),
  first_site_cap_at timestamptz
    check (date_trunc('hour', first_site_cap_at at time zone 'UTC') = first_site_cap_at at time zone 'UTC'),
  check ((site_cap_dropped > 0) = (first_site_cap_at is not null))
);

alter table app.page_view_daily_drops enable row level security;
revoke all on app.page_view_daily_drops from public, anon, authenticated, service_role;
grant select, insert, update on app.page_view_daily_drops to guthub_api;
create policy guthub_api_access on app.page_view_daily_drops to guthub_api using (true) with check (true);

-- Run daily by the purge-deleted-authors job: deletes every salt older than today in Taiwan (also on days nobody
-- visits), and page views and drop counts older than 13 months. security definer because guthub_api has no DELETE on
-- app.page_views or app.page_view_daily_drops; this fixed rule is the only way it can remove them. Returns counts only.
create function app.purge_page_views(out salts bigint, out views bigint, out drops bigint)
language sql security definer set search_path = '' as $$
  with cutoff as (
    select (now() at time zone 'Asia/Taipei')::date as today,
           ((now() at time zone 'Asia/Taipei')::date - interval '13 months')::date as kept_from
  ),
  s as (delete from app.page_view_salts where day < (select today from cutoff) returning 1),
  v as (delete from app.page_views where day < (select kept_from from cutoff) returning 1),
  d as (delete from app.page_view_daily_drops where day < (select kept_from from cutoff) returning 1)
  select (select count(*) from s), (select count(*) from v), (select count(*) from d);
$$;

revoke all on function app.purge_page_views() from public, anon, authenticated, service_role;
grant execute on function app.purge_page_views() to guthub_api;

-- Undoes the set lock_timeout at the top of this file (see there).
reset lock_timeout;
