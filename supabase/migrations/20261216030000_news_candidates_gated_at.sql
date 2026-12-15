-- #552 (ADR-0048): app.news_candidates.gated_at records when a candidate was actually stopped, so the daily
-- gate_failures alert counts by it instead of updated_at. updated_at also moves when a still-held candidate only gets
-- another outlet URL (newsroom/story.py _attach_urls), which made the alert count old candidates again.
--
-- The pipeline sets gated_at in the same UPDATE that turns a candidate held or rejected, and only when its status or
-- gate_route changes. The column is nullable with no default and nothing is backfilled: a row from before #552 keeps
-- NULL and is never counted.
--
-- The view body is copied unchanged from 20261208030000_newsroom_run_summary_alerts.sql (no later migration redefines
-- it); every existing column keeps its name, type and position, and gated_at is appended. The grants are re-stated as
-- they were.
alter table app.news_candidates add column if not exists gated_at timestamptz;

create or replace view app.admin_news_gate_queue as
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
  c.updated_at,
  c.gated_at
from app.news_candidates c
where c.gate_route is not null;

revoke all on app.admin_news_gate_queue from public, anon, authenticated, service_role, guthub_api;
grant select on app.admin_news_gate_queue to guthub_api;
