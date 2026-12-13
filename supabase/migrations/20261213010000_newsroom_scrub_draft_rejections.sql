-- #523: draft.rejections keeps ids and route codes only, for the rows stored before the change too.
--
-- The draft stage row in app.news_runs lists each candidate the run stopped (#336). Until #523 that list carried the
-- candidate's canonical URL and up to 500 characters of the editorial or gate reason, kept indefinitely. The pipeline
-- now writes only the candidate's dedup key (a hash, never a URL), its status and the gate route; a held duplicate
-- keeps its reason code with the matched event ids, and the held event id (ADR-0049).
--
-- This rewrites every stored list to that shape. The URLs and reason text in existing rows are removed; the full reason
-- is still in app.news_candidates.rejection_reason, which /admin/newsroom/ reads. Rows stored before #523 have no
-- candidate key in their stops, so theirs is null; the route comes from the status, which maps one to one.
--
-- Only summary -> 'rejections' changes, and only in rows where it is a non-empty array (in practice draft stage rows).
-- A row already in the new shape is rewritten to the same value and skipped, so running this again changes nothing.
-- app.news_runs has no trigger; the migration runs as the table owner, which RLS does not restrict.

with scrubbed as (
  select
    r.id,
    jsonb_agg(
      case
        when x ->> 'status' = 'held_duplicate' then jsonb_build_object(
          'candidate', x -> 'candidate',
          'status', x -> 'status',
          'reason', x -> 'reason',
          'event', x -> 'event'
        )
        else jsonb_build_object(
          'candidate', x -> 'candidate',
          'status', x -> 'status',
          'route', case x ->> 'status'
            when 'rejected' then 'editorial_reject'
            when 'held' then 'classification_hold'
            when 'gate_hold' then 'gate_hold'
            when 'gate_reject' then 'gate_reject'
          end
        )
      end
      order by e.ord
    ) as rejections
  from app.news_runs r
  cross join lateral jsonb_array_elements(r.summary -> 'rejections') with ordinality as e(x, ord)
  where jsonb_typeof(r.summary -> 'rejections') = 'array'
  group by r.id
)
update app.news_runs r
set summary = jsonb_set(r.summary, '{rejections}', s.rejections)
from scrubbed s
where r.id = s.id
  and jsonb_typeof(r.summary -> 'rejections') = 'array'
  and r.summary -> 'rejections' is distinct from s.rejections;
