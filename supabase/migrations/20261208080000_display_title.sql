-- ADR-0051: a short Traditional Chinese reader-facing title for the home page headline (GET /daily-pick).
--
-- 1. display_title on app.papers, app.news and app.news_events: nullable, at most 30 characters. It is written only
--    by the pipelines (scripts/display_title.py) after a deterministic rule check passes; when generation or the
--    check fails it stays null and the page falls back to the original title, which keeps its own column.
-- 2. The column is appended at the end of app.public_papers, app.public_news and app.public_news_events. Every other
--    column keeps its position, the filters are unchanged, and security_invoker stays where it was set, so the
--    existing grants and RLS apply as before. create or replace view keeps the grants on the views.
-- 3. One data-only backfill for the paper that is today's headline.
--
-- Nothing is dropped. The content importer (import_content.py) upserts only the columns it lists, so it never
-- overwrites or clears display_title.

alter table app.papers add column display_title text
  check (display_title is null or char_length(display_title) between 1 and 30);
alter table app.news add column display_title text
  check (display_title is null or char_length(display_title) between 1 and 30);
alter table app.news_events add column display_title text
  check (display_title is null or char_length(display_title) between 1 and 30);

-- Same columns and filter as 20261201030000_paper_backfill.sql, plus display_title at the end.
create or replace view app.public_papers with (security_invoker = true) as
  select id, slug, topic_key, year, journal, study_type, n, regimen, endpoint, result, bottom_line, doi, source,
         reviewed_at, review_status, review_published_at, detail_html, added_at, summary, search_text, backfill,
         display_title
  from app.papers where withdrawn_at is null;

-- Same columns, join and filter as 20261124010000_search_trgm.sql, plus the story's own display_title at the end.
create or replace view app.public_news with (security_invoker = true) as
  select n.id, n.paper_id, n.published_at, n.headline, n.dek, n.key, n.figures, n.figure_note, n.body,
         n.review_status, n.review_published_at, n.search_text, n.display_title
  from app.news n join app.papers p on p.id = n.paper_id
  where n.withdrawn_at is null and p.withdrawn_at is null;

-- Same columns, joins and filter as 20261208040000_news_event_hidden.sql, plus display_title at the end.
create or replace view app.public_news_events as
select
  e.id,
  e.category,
  e.geography,
  e.evidence_status,
  e.review_status,
  e.event_date,
  e.published_at,
  e.effective_date,
  e.first_published_at,
  e.updated_at,
  r.revision_number,
  r.headline,
  r.what_happened,
  r.why_it_matters,
  r.clinical_relevance,
  r.evidence_limitations,
  r.correction_note,
  (
    select ed.domain_slug
    from app.news_event_domains ed
    where ed.event_id = e.id and ed.is_primary = true
    limit 1
  ) as primary_domain,
  coalesce(
    (
      select array_agg(ed.domain_slug order by d.sort_order, ed.domain_slug)
      from app.news_event_domains ed
      join app.domains d on d.slug = ed.domain_slug
      where ed.event_id = e.id and ed.is_primary = false
    ),
    '{}'::text[]
  ) as secondary_domains,
  coalesce(
    (
      select jsonb_agg(
        jsonb_build_object(
          'url', s.url,
          'title', s.title,
          'publisher', s.publisher,
          'sourceKind', s.source_kind,
          'publishedAt', s.published_at
        )
        order by s.published_at desc nulls last, s.url
      )
      from app.news_event_sources s
      where s.event_id = e.id
    ),
    '[]'::jsonb
  ) as sources,
  e.display_title
from app.news_events e
join app.news_revisions r on r.id = e.current_revision_id
where e.status = 'published'
  and e.withdrawn_at is null
  and e.hidden_at is null;

-- Backfill: the headline of 2026-12-08 (paper chiang-liver-limited, Oncol Res 2026). The title has no number, no
-- year, no journal and no recommendation wording, and is exactly 30 characters, so it passes the same rule check
-- (scripts/display_title.py). A row that is missing or already has a title is left alone.
update app.papers
set display_title = 'RAS 野生型肝轉移：panitumumab 轉化手術率最高'
where id = 'chiang-liver-limited' and display_title is null;
