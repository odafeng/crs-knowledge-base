-- K19: papers added to fill thin specialties are part of the knowledge base but not news. They show on paper,
-- topic and specialty pages and in search, but never in the daily pick, the LINE broadcast, the feeds, the home
-- page's new-papers list or an automatic news story: every one of those dates papers by when they were listed,
-- and a backfilled paper is listed today although it was not published today.
alter table app.papers add column backfill boolean not null default false;

create or replace view app.public_papers with (security_invoker = true) as
  select id, slug, topic_key, year, journal, study_type, n, regimen, endpoint, result, bottom_line, doi, source,
         reviewed_at, review_status, review_published_at, detail_html, added_at, summary, search_text, backfill
  from app.papers where withdrawn_at is null;
