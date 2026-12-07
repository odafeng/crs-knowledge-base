-- ADR-0048: Newsroom run counts, staleness alerts and the gate-failure list on /admin/newsroom/.
--
-- 1. Each pipeline run ends with one 'summary' row in app.news_runs: counts, statuses and source ids only.
-- 2. A candidate closed by the editorial check or the event gate records which check stopped it (gate_route). Only
--    those rows are listed for the admins; baseline and not-selected candidates keep gate_route null.
-- 3. guthub_api still has no privilege on app.news_runs or app.news_candidates (ADR-0021, ADR-0031). It reads two
--    views owned like app.admin_news_review_queue, each exposing only the columns the admin page and the alerts need.
-- 4. app.newsroom_alert_mail holds each Taiwan day's mail per alert: the payload is stored before the send and a retry
--    sends exactly that payload, so Resend's per-day Idempotency-Key never meets a different body.

alter table app.news_runs drop constraint news_runs_stage_check;
alter table app.news_runs add constraint news_runs_stage_check
  check (stage in ('intake', 'collect', 'select', 'draft', 'gate', 'publish', 'summary'));

create index news_runs_summary_idx on app.news_runs (started_at desc) where stage = 'summary';

alter table app.news_candidates
  add column gate_route text check (
    gate_route is null or gate_route in ('editorial_reject', 'classification_hold', 'gate_hold', 'gate_reject')
  );

create index news_candidates_gate_route_idx on app.news_candidates (updated_at desc) where gate_route is not null;

-- What the editorial check or the event gate stopped, newest first. Read by FastAPI after require_admin only.
-- Title, URL and reason come from outside (the inbox, a source page, the gate's message): the site renders them as
-- plain text.
create view app.admin_news_gate_queue as
select
  c.id,
  c.source_id,
  c.title,
  c.canonical_url,
  c.event_type,
  c.status,
  c.gate_route,
  c.rejection_reason,
  c.created_at,
  c.updated_at
from app.news_candidates c
where c.gate_route is not null;

-- The numbers of each run's summary row. A key the pipeline did not write reads as 0; the draft status is one of a
-- fixed set, so no text from the run reaches the API.
create view app.admin_news_run_summaries as
select
  r.id,
  r.started_at,
  r.status,
  -- NEWSROOM_AUTO_PUBLISH_ENABLED at the time of the run. A row without it counts as on, so the alert still fires.
  coalesce((r.summary ->> 'auto_publish')::integer, 1) = 1 as auto_publish,
  coalesce((r.summary -> 'intake' ->> 'issues_seen')::integer, 0) as issues_seen,
  coalesce((r.summary -> 'intake' ->> 'issues_invalid')::integer, 0) as issues_invalid,
  coalesce((r.summary -> 'intake' ->> 'issues_new')::integer, 0) as issues_new,
  coalesce((r.summary -> 'intake' ->> 'issues_with_items')::integer, 0) as issues_with_items,
  coalesce((r.summary -> 'intake' ->> 'items')::integer, 0) as items,
  coalesce((r.summary -> 'intake' ->> 'items_known')::integer, 0) as items_known,
  coalesce((r.summary -> 'intake' ->> 'candidates_inserted')::integer, 0) as candidates_inserted,
  coalesce((r.summary ->> 'sources_fetched')::integer, 0) as sources_fetched,
  coalesce((r.summary ->> 'sources_with_items')::integer, 0) as sources_with_items,
  case
    when r.summary -> 'draft' ->> 'status' in ('ok', 'budget_stopped', 'disabled', 'failed', 'not_run')
      then r.summary -> 'draft' ->> 'status'
    else 'unknown'
  end as draft_status,
  coalesce((r.summary -> 'draft' ->> 'drafted')::integer, 0) as drafted,
  coalesce((r.summary -> 'draft' ->> 'published')::integer, 0) as published,
  coalesce((r.summary -> 'draft' ->> 'held')::integer, 0) as held,
  coalesce((r.summary -> 'draft' ->> 'rejected')::integer, 0) as rejected,
  coalesce((r.summary -> 'draft' ->> 'budget_stopped')::integer, 0) as budget_stopped,
  -- Which cap stopped the run, from a fixed set, and the Taipei day's drafts so far, earlier runs included.
  case
    when r.summary -> 'draft' ->> 'budget_cap' in ('monthly', 'daily_candidates', 'daily_drafts')
      then r.summary -> 'draft' ->> 'budget_cap'
    else 'none'
  end as budget_cap,
  coalesce((r.summary -> 'draft' ->> 'drafts_today')::integer, 0) as drafts_today
from app.news_runs r
where r.stage = 'summary';

revoke all on app.admin_news_gate_queue, app.admin_news_run_summaries
  from public, anon, authenticated, service_role, guthub_api;
grant select on app.admin_news_gate_queue, app.admin_news_run_summaries to guthub_api;

create table app.newsroom_alert_mail (
  alert_id text not null check (
    alert_id in ('inbox_unprocessed', 'no_source_items', 'no_events_published', 'budget_stopped_twice', 'gate_failures')
  ),
  day date not null,
  -- The mail as rendered the first time (alert id, numbers, admin addresses). Every send of this row uses it.
  payload jsonb not null,
  -- gate_failures only: the upper bound of the candidates the mail counts. Once the mail is sent, the next window
  -- starts here.
  cutoff timestamptz,
  created_at timestamptz not null default now(),
  -- Null until Resend accepted the mail; a row still null is retried with its payload.
  sent_at timestamptz,
  primary key (alert_id, day)
);

alter table app.newsroom_alert_mail enable row level security;
revoke all on app.newsroom_alert_mail from public, anon, authenticated, service_role, guthub_api;
grant select, insert on app.newsroom_alert_mail to guthub_api;
grant update (sent_at) on app.newsroom_alert_mail to guthub_api;
create policy guthub_api_access on app.newsroom_alert_mail to guthub_api using (true) with check (true);
