-- #618: app.admin_news_source_runs also reads how many of a direct source's items the candidate age rules skipped for a
-- date too far ahead, so the source health alert can count them when it looks for a source whose whole batch the date
-- rules blocked (stale, undated or future). The pipeline already writes this count (sources.<id>.future); nothing here
-- changes what is skipped.
--
-- The view body is copied unchanged from 20261226030000_admin_news_stale_undated_counts.sql (no later migration
-- redefines it); every existing column keeps its name, type and position, and one is appended:
--   future_items  the source entry's `future` (#463): items skipped for a date too far ahead.
--
-- The count is read when it is a JSON number of one to nine digits; otherwise (missing key, rows written before #463,
-- string, negative, fraction, bool, null, array, object) it is 0. jsonb_typeof is tested before the cast, so a
-- malformed value reads as 0 instead of raising. No table, column or row changes; nothing is backfilled. The grants are
-- re-stated as they were. Safe to re-apply.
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
  end as undated_items,
  case
    when jsonb_typeof(s.value -> 'future') = 'number' and s.value ->> 'future' ~ '^[0-9]{1,9}$'
      then (s.value ->> 'future')::integer
    else 0
  end as future_items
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
