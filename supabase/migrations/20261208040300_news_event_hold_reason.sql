-- ADR-0049 (2026-12-08 revision): a candidate held by the pre-publish duplicate check now becomes an event in
-- status 'pending_review' instead of leaving no row at all, so a maintainer can see it in the existing admin review
-- queue. The reason code it was held for is kept on the event.
--
-- hold_reason holds a reason code only, never a headline or a URL; the check constraint is what guarantees that.
-- A null means the event was not held. Nothing is deleted and no existing row changes.

alter table app.news_events add column hold_reason text
  check (hold_reason in ('duplicate_story_key', 'duplicate_drug_event_type', 'ambiguous_duplicate'));

-- app.admin_news_review_queue is unchanged except for the new last column, so this is a replace, not a drop:
-- the view's grants (select to guthub_api only, 20261128000000_newsroom_review_and_publisher.sql) are preserved.
-- The view still has no status filter; the API filters to 'pending_review' (GET /admin/news-events).
create or replace view app.admin_news_review_queue as
select
  e.id,
  e.category,
  e.geography,
  e.evidence_status,
  e.risk_tier,
  e.status,
  e.review_status,
  e.event_date,
  e.published_at,
  e.effective_date,
  e.created_at,
  e.updated_at,
  r.id as revision_id,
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
  coalesce(
    (
      select jsonb_agg(
        jsonb_build_object(
          'claimText', c.claim_text,
          'evidenceQuote', c.evidence_quote,
          'sourceUrl', c.source_url,
          'verified', c.verified
        )
        order by c.created_at, c.id
      )
      from app.news_claims c
      where c.revision_id = r.id
    ),
    '[]'::jsonb
  ) as claims,
  e.hold_reason
from app.news_events e
join app.news_revisions r on r.id = e.current_revision_id;
