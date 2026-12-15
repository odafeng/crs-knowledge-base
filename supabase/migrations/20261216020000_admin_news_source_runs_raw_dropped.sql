-- #551 (ADR-0048, ADR-0050): app.admin_news_source_runs also reads each source's raw count and dropped counts, so the
-- source health alert can tell a general-oncology feed whose items were all filtered out by the colorectal filter
-- (onclive, targetedonc, prnewswire-health on a day without a colorectal item) from one that is broken.
--
-- The view body is copied unchanged from 20261208070000_newsroom_source_health_alerts.sql (no later migration
-- redefines it); every existing column keeps its name, type and position, and two are appended:
--   raw_items  the summary row's `raw` (#452) when it is a JSON number of at most nine digits; otherwise NULL, not 0
--              (ADR-0048): summary rows written before #452 have no `raw` key, and a missing count is not an empty
--              response.
--   dropped    the summary row's `dropped` (#551) when it is a JSON object whose every key is one of invalid, not_crc,
--              not_research, no_abstract and whose every value is a JSON number of at most nine digits; otherwise NULL.
--              Rows from before #551 and sources whose parser keeps no dropped counts have no `dropped` key: NULL.
-- jsonb_typeof is tested before any cast and jsonb_each only ever sees an object, so a malformed row reads as NULL
-- instead of raising. No table, column or row changes; nothing is backfilled. The grants are re-stated as they were.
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
  end as dropped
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
