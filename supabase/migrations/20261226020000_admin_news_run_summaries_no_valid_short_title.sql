-- #451 (ADR-0051, ADR-0048): app.admin_news_run_summaries also reads each run's no_valid_short_title, the number of
-- stored Newsroom events that ended the run without a short display title, so the daily check can read it.
--
-- The view body is copied unchanged from 20261208030000_newsroom_run_summary_alerts.sql (no later migration redefines
-- it); every existing column keeps its name, type and position, and one is appended:
--   no_valid_short_title  the draft block's `no_valid_short_title` (#450) when it is a JSON number of one to nine
--                         digits; otherwise 0, like the view's other counts when their key is missing. Summary rows
--                         written before #450 have no such key.
-- jsonb_typeof is tested before the cast, so a malformed value reads as 0 instead of raising, and only an integer
-- leaves the view. No table, column or row changes; nothing is backfilled. The grants are re-stated as they were.
create or replace view app.admin_news_run_summaries as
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
  coalesce((r.summary -> 'draft' ->> 'drafts_today')::integer, 0) as drafts_today,
  case
    when jsonb_typeof(r.summary -> 'draft' -> 'no_valid_short_title') = 'number'
      and r.summary -> 'draft' ->> 'no_valid_short_title' ~ '^[0-9]{1,9}$'
      then (r.summary -> 'draft' ->> 'no_valid_short_title')::integer
    else 0
  end as no_valid_short_title
from app.news_runs r
where r.stage = 'summary';

revoke all on app.admin_news_run_summaries from public, anon, authenticated, service_role, guthub_api;
grant select on app.admin_news_run_summaries to guthub_api;
