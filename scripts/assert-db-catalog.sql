-- Read-only catalog assertions for the deploy (scripts/assert-db-catalog.sh runs this inside BEGIN READ ONLY ... ROLLBACK).
-- It reads only pg_catalog (pg_class, pg_namespace, pg_attribute, pg_depend, pg_rewrite, pg_constraint, pg_roles and the
-- pg_get_*def() / has_any_column_privilege() / to_regrole() / to_regclass() functions; has_any_column_privilege reads the table and column ACLs stored
-- in pg_class, it does not read table rows). It never selects from an application table or view. This file has no
-- transaction control on purpose: the script wraps it, and scripts/assert-db-catalog.test.sh runs it after a rolled-back
-- mutation to prove each failure mode.
--
-- Output: one row per check item, "check_name|ok|name" (psql -At). ok is t or f. name is the object the row is about:
-- a view name (schema qualified), a table name, a role name or a constraint name. A check that finds nothing to verify
-- returns a failing row, so an empty catalog can never pass. Checks and the number of rows the script requires:
--   hidden_at_filter              at least 1 row
--   allowlist_view_exists         exactly as many rows as there are allowlist entries (1 today)
--   allowlist_no_public_select    at least 1 row
--   display_title_check           exactly 3 rows: app.papers, app.news, app.news_events (the script checks this too)
--
-- hidden_at_filter: every table in schema app that has a live hidden_at column must have every view that reads it,
--   directly or through other views (found by dependency: pg_depend -> pg_rewrite -> view, walked recursively), filter on
--   "hidden_at IS NULL". Default deny: there is no naming convention exception. The only exceptions are the views listed
--   by schema-qualified name in the unfiltered_view_allowlist below; each has a reason. Exceptions are added only
--   through PR review. A non-allowlisted view that reads an allowlisted view (directly or indirectly) also fails, because
--   it can see what the allowlisted view exposes. A hidden_at table that no non-allowlisted view reads, or no hidden_at
--   table at all, is a failing row. A view that reads a filtered view is itself protected (the filtered view already
--   hides the hidden rows).
--   Known limit (L2, follow-up in #443): the filter is a text match on pg_get_viewdef(), not a proof. A view with
--   "WHERE true OR hidden_at IS NULL", "WHERE NOT (hidden_at IS NULL)" or a "hidden_at IS NULL" in an unrelated subquery
--   would pass. The behavioural check (insert a hidden row in the CI database and query each public view) is deferred.
-- allowlist_view_exists: every allowlist entry names a view that exists (otherwise the allowlist is stale).
-- allowlist_no_public_select: the roles anon and authenticated have no SELECT on any allowlisted view, neither on the
--   view as a whole nor on any single column of it (has_any_column_privilege covers table-level and column-level grants). A role that does
--   not exist in the database is skipped (to_regrole() is null).
-- display_title_check: app.papers, app.news and app.news_events each have a validated CHECK constraint on the
--   display_title column only (conkey) whose whole definition, after removing "::text" casts (PostgreSQL prints
--   char_length((display_title)::text) for a varchar column) and then all whitespace and parentheses, equals
--   "CHECKdisplay_titleISNULLORchar_lengthdisplay_title>=1ANDchar_lengthdisplay_title<=30". PostgreSQL 17 prints
--   CHECK (((display_title IS NULL) OR ((char_length(display_title) >= 1) AND (char_length(display_title) <= 30)))).
--   A loosened constraint (an extra OR, another column) does not match.
with recursive unfiltered_view_allowlist(view_name, reason) as (
  values
    ('app.admin_news_review_queue',
     'Admin-only review queue, read exclusively by FastAPI after require_admin (granted to guthub_api only); reviewers must see hidden news events to review them.')
),
hidden_tables as (
  select c.oid, c.relname
  from pg_class c
  join pg_namespace n on n.oid = c.relnamespace
  join pg_attribute a on a.attrelid = c.oid and a.attname = 'hidden_at' and a.attnum > 0 and not a.attisdropped
  where n.nspname = 'app' and c.relkind in ('r', 'p')
),
allowlisted_views as (
  select v.oid as view_oid, al.view_name
  from unfiltered_view_allowlist al
  join pg_class v on v.oid = to_regclass(al.view_name) and v.relkind in ('v', 'm')
),
-- Every view (view or materialized view, outside the system schemas), with its schema-qualified name.
all_views as (
  select v.oid as view_oid, vn.nspname || '.' || v.relname as view_name
  from pg_class v
  join pg_namespace vn on vn.oid = v.relnamespace
  where v.relkind in ('v', 'm') and vn.nspname not in ('pg_catalog', 'information_schema')
),
-- Which views read which relations (tables or views), by dependency: pg_depend -> pg_rewrite -> view.
view_reads as (
  select distinct r.ev_class as view_oid, d.refobjid as base_oid
  from pg_depend d
  join pg_rewrite r on r.oid = d.objid
  where d.refclassid = 'pg_class'::regclass and d.classid = 'pg_rewrite'::regclass and d.deptype = 'n'
    and r.ev_class <> d.refobjid
 ),
-- (hidden table, view, depth, path goes through an allowlisted view) for every view that reads a hidden_at table,
-- directly or through other views.
dep_tree(tbl, view_oid, depth, via_allowlisted) as (
  select t.relname, vr.view_oid, 1, exists (select 1 from allowlisted_views av where av.view_oid = vr.view_oid)
  from hidden_tables t
  join view_reads vr on vr.base_oid = t.oid
  join all_views w on w.view_oid = vr.view_oid
  union
  select dt.tbl, vr.view_oid, dt.depth + 1,
         dt.via_allowlisted or exists (select 1 from allowlisted_views av where av.view_oid = vr.view_oid)
  from dep_tree dt
  join view_reads vr on vr.base_oid = dt.view_oid
  join all_views w on w.view_oid = vr.view_oid
  where dt.depth < 20
),
dep_views as (
  select dt.tbl, dt.view_oid, w.view_name, min(dt.depth) as depth, bool_or(dt.via_allowlisted) as via_allowlisted,
         (pg_get_viewdef(dt.view_oid) ~ '(^|[^A-Za-z0-9_])hidden_at IS NULL') as text_filtered
  from dep_tree dt
  join all_views w on w.view_oid = dt.view_oid
  group by dt.tbl, dt.view_oid, w.view_name
),
-- Direct readers of a hidden_at table (the view's definition reads the table itself).
direct_views as (
  select distinct t.relname as tbl, vr.view_oid
  from hidden_tables t
  join view_reads vr on vr.base_oid = t.oid
),
-- "unsafe" (view, hidden table) pairs: views that may expose hidden rows.
--   base: the path goes through an allowlisted view; or the view reads the hidden table directly and its own definition
--         does not filter on hidden_at IS NULL.
--   step: the view reads (directly) another dependent view of the same hidden table that is unsafe.
-- A view over a filtered view is not unsafe; a view over an unfiltered view (allowlisted or not) is.
unsafe(tbl, view_oid) as (
  select dv.tbl, dv.view_oid
  from dep_views dv
  where dv.via_allowlisted
     or (not dv.text_filtered and exists (select 1 from direct_views d where d.tbl = dv.tbl and d.view_oid = dv.view_oid))
  union
  select dv.tbl, dv.view_oid
  from dep_views dv
  join view_reads vr on vr.view_oid = dv.view_oid
  join unsafe u on u.view_oid = vr.base_oid and u.tbl = dv.tbl
),
-- Views that must be checked: every dependent view except the allowlisted ones themselves.
checked_views as (
  select dv.*
  from dep_views dv
  where not exists (select 1 from allowlisted_views av where av.view_oid = dv.view_oid)
),
hidden_at_checks as (
  select 'hidden_at_filter'::text as check_name,
         not exists (select 1 from unsafe u where u.tbl = cv.tbl and u.view_oid = cv.view_oid) as ok,
         cv.view_name as name
  from checked_views cv
  union all
  select 'hidden_at_filter', false, 'app.' || t.relname || ' (no view reads it)'
  from hidden_tables t
  where not exists (select 1 from checked_views dv where dv.tbl = t.relname)
  union all
  select 'hidden_at_filter', false, '(no table in app has hidden_at)'
  where not exists (select 1 from hidden_tables)
),
allowlist_exists_checks as (
  select 'allowlist_view_exists'::text as check_name,
         (to_regclass(al.view_name) is not null
          and exists (select 1 from pg_class c where c.oid = to_regclass(al.view_name) and c.relkind in ('v', 'm'))) as ok,
         al.view_name as name
  from unfiltered_view_allowlist al
),
public_roles(role_name) as (
  select r.rolname::text from pg_roles r where r.rolname in ('anon', 'authenticated')
),
allowlist_privilege_checks as (
  select 'allowlist_no_public_select'::text as check_name,
         (to_regclass(al.view_name) is null or not has_any_column_privilege(pr.role_name, to_regclass(al.view_name), 'SELECT')) as ok,
         pr.role_name || ' on ' || al.view_name as name
  from unfiltered_view_allowlist al
  cross join public_roles pr
  union all
  select 'allowlist_no_public_select', false, '(neither role anon nor authenticated exists)'
  where not exists (select 1 from public_roles)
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
    and con.conkey = array[(select a.attnum from pg_attribute a
                            where a.attrelid = t.oid and a.attname = 'display_title' and not a.attisdropped)]::smallint[]
    and regexp_replace(regexp_replace(pg_get_constraintdef(con.oid), '::text\M', '', 'g'), '[[:space:]()]', '', 'g')
        = 'CHECKdisplay_titleISNULLORchar_lengthdisplay_title>=1ANDchar_lengthdisplay_title<=30'
),
display_title_checks as (
  select 'display_title_check'::text as check_name,
         count(c.conname) > 0 as ok,
         'app.' || e.tbl as name
  from expected_tables e
  left join display_title_constraints c on c.relname = e.tbl
  group by e.tbl
)
select check_name, ok, name from hidden_at_checks
union all
select check_name, ok, name from allowlist_exists_checks
union all
select check_name, ok, name from allowlist_privilege_checks
union all
select check_name, ok, name from display_title_checks
order by 1, 3;
