-- Read-only catalog assertions for the deploy (scripts/assert-db-catalog.sh runs this inside BEGIN READ ONLY ... ROLLBACK).
-- It reads only pg_catalog (pg_class, pg_namespace, pg_attribute, pg_depend, pg_rewrite, pg_constraint and the
-- pg_get_*def() functions). It never selects from an application table or view, so no data row is read. This file has no
-- transaction control on purpose: the script wraps it, and scripts/assert-db-catalog.test.sh runs it after a rolled-back
-- mutation to prove each failure mode.
--
-- Output: one row per check item, "check_name|ok|name" (psql -At). ok is t or f. name is only used when ok is f:
-- a constraint name, a table name or a view name. A check that finds nothing to verify returns a failing row, so an
-- empty catalog can never pass.
--
-- hidden_at_filter: every table in schema app that has a live hidden_at column must have every view that reads it
--   (found by dependency: pg_depend -> pg_rewrite -> view) filter on "hidden_at IS NULL", except views named admin_*
--   (the review queue legitimately lists hidden rows). Default deny: a new view over such a table has to filter or be
--   named admin_*. A hidden_at table that no non-admin view reads, or no hidden_at table at all, is a failing row.
-- display_title_check: app.papers, app.news and app.news_events each have a validated CHECK constraint that is
--   "display_title IS NULL OR char_length(display_title) BETWEEN 1 AND 30" (matched on the definition, not the name).
with hidden_tables as (
  select c.oid, c.relname
  from pg_class c
  join pg_namespace n on n.oid = c.relnamespace
  join pg_attribute a on a.attrelid = c.oid and a.attname = 'hidden_at' and a.attnum > 0 and not a.attisdropped
  where n.nspname = 'app' and c.relkind in ('r', 'p')
),
dependent_views as (
  select distinct t.relname as tbl, v.oid as view_oid, vn.nspname || '.' || v.relname as view_name
  from hidden_tables t
  join pg_depend d on d.refclassid = 'pg_class'::regclass and d.refobjid = t.oid
    and d.classid = 'pg_rewrite'::regclass and d.deptype = 'n'
  join pg_rewrite r on r.oid = d.objid
  join pg_class v on v.oid = r.ev_class and v.oid <> t.oid and v.relkind in ('v', 'm')
  join pg_namespace vn on vn.oid = v.relnamespace
  where vn.nspname not in ('pg_catalog', 'information_schema') and v.relname not like 'admin\_%'
),
hidden_at_checks as (
  select 'hidden_at_filter'::text as check_name,
         (pg_get_viewdef(view_oid) ~ '(^|[^A-Za-z0-9_])hidden_at IS NULL') as ok,
         view_name as name
  from dependent_views
  union all
  select 'hidden_at_filter', false, 'app.' || t.relname || ' (no view reads it)'
  from hidden_tables t
  where not exists (select 1 from dependent_views dv where dv.tbl = t.relname)
  union all
  select 'hidden_at_filter', false, '(no table in app has hidden_at)'
  where not exists (select 1 from hidden_tables)
),
expected_tables(tbl) as (
  values ('papers'), ('news'), ('news_events')
),
display_title_constraints as (
  select con.conname, t.relname
  from pg_constraint con
  join pg_class t on t.oid = con.conrelid
  join pg_namespace n on n.oid = t.relnamespace
  where n.nspname = 'app' and con.contype = 'c' and con.convalidated
    and pg_get_constraintdef(con.oid) ~ 'display_title IS NULL'
    and pg_get_constraintdef(con.oid) ~ 'char_length\(display_title\) >= 1\)'
    and pg_get_constraintdef(con.oid) ~ 'char_length\(display_title\) <= 30\)'
),
display_title_checks as (
  select 'display_title_check'::text as check_name,
         count(c.conname) > 0 as ok,
         coalesce(max(c.conname), 'app.' || e.tbl) as name
  from expected_tables e
  left join display_title_constraints c on c.relname = e.tbl
  group by e.tbl
)
select check_name, ok, name from hidden_at_checks
union all
select check_name, ok, name from display_title_checks
order by 1, 3;
