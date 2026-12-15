-- #547 (classification decided in #548): give the ADAGE paper its specialty row.
--
-- Data only, nothing else. The paper behind the news story aparicio-digliverdis-2026-adagetolerance has no
-- app.paper_domains row, so it appears under no specialty. This adds exactly one primary row: colorectal-oncology,
-- subtopic colorectal-ctdna-adjuvant, tag adjuvant-therapy, taxonomy 1.0 (contracts/taxonomy.json). The paper is found
-- through app.news.paper_id, never by a guessed paper id. topic_key, the paper's URL, the sitemap entry and the feed
-- GUIDs are not touched.
--
-- It inserts only when the paper has no app.paper_domains row at all and its topic_key is still generic-CRS; in every
-- other case it changes nothing. A second run finds the row and does nothing. On a database without this news story
-- (a local or CI database) it inserts no rows and raises nothing.
--
-- Undo: docs/runbook-547-pr2-data-fixes.md, independent of 20261216010000_news_event_niche2_colon_rev2.sql.

insert into app.paper_domains (paper_id, domain_slug, is_primary, subtopic_id, tags, taxonomy_version, assigned_by)
select p.id, 'colorectal-oncology', true, 'colorectal-ctdna-adjuvant', '{adjuvant-therapy}', '1.0', 'migration:#547'
from app.news n
join app.papers p on p.id = n.paper_id
where n.id = 'aparicio-digliverdis-2026-adagetolerance'
  and p.topic_key = 'generic-CRS'
  and not exists (select 1 from app.paper_domains pd where pd.paper_id = p.id)
on conflict do nothing;
