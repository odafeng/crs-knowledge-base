-- ADR-0056: where a landing page view came from, so the daily report can count the views GutHub's LINE messages bring.
--
-- Links in the morning LINE broadcast carry ?src=line and links in a reply to 今日 / 今天 / 摘要 carry ?src=line-reply.
-- The web app sends that label with the first view of the page the reader lands on, then takes it out of the address
-- bar. source is null for every other view, and for every row stored before this file.
--
-- Only a coarse label is kept: no referrer, no other query string. The list of labels the API keeps is SOURCES in
-- page_views.py; the database checks the format alone (as it holds no list of pages, ADR-0055), so a new label needs no
-- migration.

-- Adding a nullable column with no default only changes the catalog, but it still needs a brief access exclusive lock
-- on app.page_views. Give up after 10 seconds rather than queue every page-view request behind a long-running one, as
-- 20261212010000_page_views_hardening.sql does; run it again if it fails.
set local lock_timeout = '10s';

alter table app.page_views
  add column source text check (source ~ '^[a-z][a-z0-9-]{0,19}$');
