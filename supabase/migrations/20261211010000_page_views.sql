-- Page views counted by GutHub itself (ADR-0053), so the maintainer's daily report can read them from the database.
-- Vercel Web Analytics (ADR-0040) keeps counting for the dashboard; its numbers cannot be read by a scheduled report.
--
-- One row is one page view on the production site: the Taiwan day, the path without query string or fragment, and a
-- visitor hash. The API makes the hash from the caller's address and browser string with a salt for that Taiwan day,
-- and deletes the salt once the day is over, so a hash can no longer be recomputed or linked to another day. Neither
-- the address nor the browser string is stored.

create table app.page_views (
  id bigint generated always as identity primary key,
  viewed_at timestamptz not null default now(),
  day date not null default (now() at time zone 'Asia/Taipei')::date,
  path text not null check (char_length(path) <= 200 and path ~ '^/[^[:space:]?#]*$'),
  visitor text not null check (visitor ~ '^[0-9a-f]{32}$')
);

create index page_views_viewed_at on app.page_views (viewed_at);
create index page_views_day on app.page_views (day);

-- One random salt per Taiwan day; the API deletes earlier days' salts.
create table app.page_view_salts (
  day date primary key,
  salt bytea not null check (octet_length(salt) = 32)
);

alter table app.page_views enable row level security;
alter table app.page_view_salts enable row level security;

revoke all on app.page_views, app.page_view_salts from public, anon, authenticated, service_role;
grant select, insert on app.page_views to guthub_api;
grant select, insert, delete on app.page_view_salts to guthub_api;

create policy guthub_api_access on app.page_views to guthub_api using (true) with check (true);
create policy guthub_api_access on app.page_view_salts to guthub_api using (true) with check (true);
