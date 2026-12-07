-- ADR-0050: mail the admins when a Newsroom direct source goes quiet for longer than expected (freshness) or its fetch
-- keeps failing (liveness).
--
-- 1. app.admin_news_source_runs: one row per source listed in a pipeline run's summary row (ADR-0048), with that run's
--    id, start, status and direct_setup_failed, and the source's fetched/parsed/new/baseline/known counts. It reads only
--    the numbers the summary row already holds and adds the source's name and type from the registry. No error text,
--    title, URL or config. A run that lists no source (collection off, direct setup failed, a run that failed before
--    collecting) has no row here; app.admin_news_run_summaries still has it. Owned like app.admin_news_run_summaries,
--    so guthub_api reads it with no privilege on app.news_runs or app.news_source_registry.
-- 2. The mail reuses app.newsroom_alert_mail (stored payload, retried as stored) under the alert id 'source_health',
--    one mail per Taiwan day. The CHECK on alert_id is dropped and re-created with that one extra value; nothing else
--    in the table changes.

-- A count the summary row holds as a JSON number of at most nine digits; anything else (a string, a negative, a
-- fraction, an object, a missing key) reads as 0, so a malformed row can never make the view raise.
create view app.admin_news_source_runs as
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
  g.source_type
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

alter table app.newsroom_alert_mail drop constraint newsroom_alert_mail_alert_id_check;
alter table app.newsroom_alert_mail add constraint newsroom_alert_mail_alert_id_check check (
  alert_id in (
    'inbox_unprocessed', 'no_source_items', 'no_events_published', 'budget_stopped_twice', 'gate_failures',
    'reviewer_auth_failures', 'source_health'
  )
);
