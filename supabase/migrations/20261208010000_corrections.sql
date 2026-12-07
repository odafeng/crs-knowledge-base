-- Q2 #397 (ADR-0045): a public log of what was corrected or withdrawn on a paper, news or event page.
--
-- The target lives in one of three content tables, so there is no foreign key on target_id; the API checks the pair
-- with app.correction_target_path() before inserting. path is the page's path when the correction was written, for
-- display only: lookups always go by (target_kind, target_id), because a slug can change.
--
-- Rows are never deleted by the API: an admin's delete sets deleted_at and deleted_by (guthub_api has no delete
-- privilege here), and the public view leaves such rows out.
create table app.corrections (
  id uuid primary key default gen_random_uuid(),
  target_kind text not null check (target_kind in ('paper', 'news', 'event')),
  target_id text not null check (char_length(target_id) between 1 and 200),
  path text check (path is null or (char_length(path) <= 200 and path ~ '^/')),
  kind text not null check (kind in ('corrected', 'withdrawn')),
  summary text not null check (char_length(btrim(summary)) between 1 and 280),
  corrected_on date not null default (now() at time zone 'Asia/Taipei')::date,
  -- The reader's report this came from, if any. Deleting the report keeps the correction.
  feedback_id uuid references app.feedback (id) on delete set null,
  -- Admin accounts can be purged (app.purge_deleted_authors), so who wrote or removed a row may become unknown.
  created_by uuid references app.accounts (id) on delete set null,
  created_at timestamptz not null default now(),
  deleted_at timestamptz,
  deleted_by uuid references app.accounts (id) on delete set null
);

create index corrections_target_idx on app.corrections (target_kind, target_id) where deleted_at is null;

-- The only way corrections leave the database. It has no feedback_id, created_by or deleted_* columns: a column added
-- to the table later stays private until someone also adds it here.
create view app.corrections_public with (security_invoker = true) as
  select id, target_kind, target_id, path, kind, summary, corrected_on
  from app.corrections
  where deleted_at is null;

alter table app.corrections enable row level security;
revoke all on app.corrections from public, anon, authenticated, service_role;
revoke all on app.corrections_public from public, anon, authenticated, service_role;
grant select, insert on app.corrections to guthub_api;
grant update (deleted_at, deleted_by) on app.corrections to guthub_api;
grant select on app.corrections_public to guthub_api;
create policy guthub_api_access on app.corrections to guthub_api using (true) with check (true);

-- The site path of a correction's target, or null when no such row exists. Withdrawn, draft and unpublished rows
-- count too, so a withdrawal can be recorded for an item that is already down. guthub_api cannot read
-- app.news_events directly (ADR-0021), hence security definer; it returns a path and nothing else of the row.
create function app.correction_target_path(target_kind text, target_id text)
returns text
language sql stable security definer set search_path = '' as $$
  select case correction_target_path.target_kind
    when 'paper' then (
      select '/papers/' || p.slug || '/' from app.papers p where p.id = correction_target_path.target_id)
    when 'news' then (
      select '/news/' || n.id || '/' from app.news n where n.id = correction_target_path.target_id)
    when 'event' then (
      select '/news/events/' || e.id || '/' from app.news_events e where e.id = correction_target_path.target_id)
  end
$$;

revoke all on function app.correction_target_path(text, text) from public, anon, authenticated, service_role;
grant execute on function app.correction_target_path(text, text) to guthub_api;
