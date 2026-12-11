-- #484, ADR-0055: hardening of the self-counted page views (ADR-0053) after the post-merge review of #480.
--
-- viewed_at keeps the hour only. Taiwan is a whole 8 hours from UTC, so a UTC hour is a Taiwan hour. The default and the
-- check work on "viewed_at at time zone 'UTC'", so the session time zone cannot change what is stored or allowed.

update app.page_views set viewed_at = date_trunc('hour', viewed_at at time zone 'UTC') at time zone 'UTC';

alter table app.page_views
  alter column viewed_at set default (date_trunc('hour', now() at time zone 'UTC') at time zone 'UTC'),
  add constraint page_views_viewed_at_hour
    check (date_trunc('hour', viewed_at at time zone 'UTC') = viewed_at at time zone 'UTC'),
  -- The API rejects control characters (422); this is the database's own guard. NUL cannot reach a text column at all.
  add constraint page_views_path_no_control check (path !~ '[[:cntrl:]]');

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
