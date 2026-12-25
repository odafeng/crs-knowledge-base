-- #464 (ADR-0052, ADR-0054): the admin views also read how many items the candidate age rules skipped, so an operator
-- can see them without opening the summary row's JSON. The pipeline already writes these counts; nothing here changes
-- what is skipped, and no alert reads them.
--
-- app.admin_news_source_runs: the view body is copied unchanged from
-- 20261216020000_admin_news_source_runs_raw_dropped.sql (no later migration redefines it); every existing column keeps
-- its name, type and position, and two are appended:
--   stale_items    the source entry's `stale` (#463): items skipped for their age.
--   undated_items  the source entry's `undated` (#463): items skipped for having no readable date.
-- app.admin_news_run_summaries: the view body is copied unchanged from
-- 20261226020000_admin_news_run_summaries_no_valid_short_title.sql (no later migration redefines it); every existing
-- column keeps its name, type and position, and three are appended, the inbox counts of the `intake` block (#462):
--   items_stale    inbox items skipped for their age.
--   items_undated  inbox items skipped for having no readable date.
--   items_future   inbox items skipped for a date too far ahead.
--
-- Each count is read when it is a JSON number of one to nine digits; otherwise it is 0, like the views' other counts
-- when their key is missing. Summary rows written before #463 and #462 have no such keys. jsonb_typeof is tested before
-- the cast, so a malformed value reads as 0 instead of raising. No table, column or row changes; nothing is backfilled.
-- The grants are re-stated as they were.
create or replace view app.admin_news_source_runs as
select
  r.id as run_id,
  r.started_at,
  r.status as run_status,
  coalesce(r.summary ->> 'direct_setup_failed' = '1', false) as direct_setup_failed,
  s.key as source_id,
  case
    when jsonb_typeof(s.value -> 'fetched') = 'number' and s.value ->> 'fetched' = '1' then true
    else false
  end as fetched,
  case
    when jsonb_typeof(s.value -> 'parsed') = 'number' and s.value ->> 'parsed' ~ '^[0-9]{1,9}$'
      then (s.value ->> 'parsed')::integer
    else 0
  end as parsed_items,
  case
    when jsonb_typeof(s.value -> 'new') = 'number' and s.value ->> 'new' ~ '^[0-9]{1,9}$'
      then (s.value ->> 'new')::integer
    else 0
  end as new_items,
  case
    when jsonb_typeof(s.value -> 'baseline') = 'number' and s.value ->> 'baseline' ~ '^[0-9]{1,9}$'
      then (s.value ->> 'baseline')::integer
    else 0
  end as baseline_items,
  case
    when jsonb_typeof(s.value -> 'known') = 'number' and s.value ->> 'known' ~ '^[0-9]{1,9}$'
      then (s.value ->> 'known')::integer
    else 0
  end as known_items,
  g.name as source_name,
  g.source_type,
  case
    when jsonb_typeof(s.value -> 'raw') = 'number' and s.value ->> 'raw' ~ '^[0-9]{1,9}$'
      then (s.value ->> 'raw')::integer
  end as raw_items,
  case
    when jsonb_typeof(s.value -> 'dropped') = 'object'
      and not exists (
        select 1
        from jsonb_each(
          case when jsonb_typeof(s.value -> 'dropped') = 'object' then s.value -> 'dropped' else '{}'::jsonb end
        ) as d(reason, n)
        where d.reason not in ('invalid', 'not_crc', 'not_research', 'no_abstract')
          or jsonb_typeof(d.n) <> 'number'
          or not (d.n #>> '{}') ~ '^[0-9]{1,9}$'
      )
      then s.value -> 'dropped'
  end as dropped,
  case
    when jsonb_typeof(s.value -> 'stale') = 'number' and s.value ->> 'stale' ~ '^[0-9]{1,9}$'
      then (s.value ->> 'stale')::integer
    else 0
  end as stale_items,
  case
    when jsonb_typeof(s.value -> 'undated') = 'number' and s.value ->> 'undated' ~ '^[0-9]{1,9}$'
      then (s.value ->> 'undated')::integer
    else 0
  end as undated_items
from app.news_runs r
cross join lateral jsonb_each(
  case when jsonb_typeof(r.summary -> 'sources') = 'object' then r.summary -> 'sources' else '{}'::jsonb end
) as s(key, value)
left join app.news_source_registry g on g.id = s.key
where r.stage = 'summary'
  -- Source ids have the registry's shape; any other key is not a source and never reaches the API.
  and s.key ~ '^[a-z0-9][a-z0-9-]*$'
  and jsonb_typeof(s.value) = 'object';

revoke all on app.admin_news_source_runs from public, anon, authenticated, service_role, guthub_api;
grant select on app.admin_news_source_runs to guthub_api;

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
  end as no_valid_short_title,
  case
    when jsonb_typeof(r.summary -> 'intake' -> 'items_stale') = 'number'
      and r.summary -> 'intake' ->> 'items_stale' ~ '^[0-9]{1,9}$'
      then (r.summary -> 'intake' ->> 'items_stale')::integer
    else 0
  end as items_stale,
  case
    when jsonb_typeof(r.summary -> 'intake' -> 'items_undated') = 'number'
      and r.summary -> 'intake' ->> 'items_undated' ~ '^[0-9]{1,9}$'
      then (r.summary -> 'intake' ->> 'items_undated')::integer
    else 0
  end as items_undated,
  case
    when jsonb_typeof(r.summary -> 'intake' -> 'items_future') = 'number'
      and r.summary -> 'intake' ->> 'items_future' ~ '^[0-9]{1,9}$'
      then (r.summary -> 'intake' ->> 'items_future')::integer
    else 0
  end as items_future
from app.news_runs r
where r.stage = 'summary';

revoke all on app.admin_news_run_summaries from public, anon, authenticated, service_role, guthub_api;
grant select on app.admin_news_run_summaries to guthub_api;
