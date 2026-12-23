-- ADR-0060: take the trials without a conclusion that came in before the rule off the site.
--
-- Data only, nothing else, and only these seven ids (the owner's decision of 2026-12-23):
-- - Five published events are hidden (ADR-0049). Their rows, revisions, sources and audit trail stay. Undo with
--   `update ... set hidden_at = null` on the same ids, in a new migration.
-- - Two events held as ambiguous_duplicate are rejected, with the rows newsroom/publisher.py writes for a reject.
-- An event that is no longer in the state this was written for is left alone, so a second run changes nothing. On a
-- database without these ids (local, CI, staging) nothing is updated.

update app.news_events
set hidden_at = now(), updated_at = now()
where id in (
    '2026-12-03-0473ad2d6e', -- NCT06006923 regorafenib + pembrolizumab: terminated for funding, 1 enrolled
    '2026-12-06-6688f9e36f', -- NCT07975266 SIRIUS: not yet recruiting
    '2026-12-10-c03dd5d580', -- NCT03087071 panitumumab +/- trametinib: terminated, participation below 75%
    '2026-12-20-e2d46f62e9', -- NCT08003619 YK1001: not yet recruiting
    '2026-12-23-0913b8a7a3'  -- NCT04486378 RO7198457: terminated, sponsor decision
  )
  and status = 'published'
  and hidden_at is null;

with rejected as (
  update app.news_events
  set status = 'rejected', updated_at = now()
  where id in (
      '2026-12-19-a90e97349d', -- NCT07750158 STELLAR-316: recruiting, no site in Taiwan
      '2026-12-22-23c91f2c17'  -- NCT07808151 porustobart: phase 2, recruiting
    )
    and status = 'pending_review'
  returning id, current_revision_id
), audited as (
  insert into app.news_review_actions (event_id, revision_id, actor_label, action, reason)
  select id, current_revision_id, 'migration:adr-0060', 'reject', 'no trial conclusion (ADR-0060)'
  from rejected
)
insert into app.publish_events (key, action, summary)
select 'migration:adr-0060:reject:' || id, 'news_reject', 'reject news_event ' || id
from rejected;
