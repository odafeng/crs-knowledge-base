-- ADR-0048: soft-hide for Newsroom events. A hidden event keeps its row, revisions, sources and audit trail, and
-- stays visible to the pipeline's duplicate check, but leaves every public read. guthub_api reads events only
-- through app.public_news_events (ADR-0021), so the view's filter covers the API, the web pages, sitemap, feeds,
-- search, the daily brief and pick, LINE and push.
--
-- story_key and its index on app.news_events already exist (20261204010000_newsroom_story_key.sql).
-- No row is deleted or changed here.

alter table app.news_events add column hidden_at timestamptz;

-- Same columns and joins as 20261127010000_newsroom_core.sql; only the last condition is new.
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
  ) as sources
from app.news_events e
join app.news_revisions r on r.id = e.current_revision_id
where e.status = 'published'
  and e.withdrawn_at is null
  and e.hidden_at is null;
