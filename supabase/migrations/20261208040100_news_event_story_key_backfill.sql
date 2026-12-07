-- ADR-0049: copy story_key onto events stored before it was persisted, from the candidate each event was drafted
-- from (the event's dedup_key is the candidate's). UPDATE only; it touches only events whose key is still null,
-- so running it twice changes nothing the second time.
--
-- newsroom.story.story_key() is Python (regular expressions, title classes) and is not repeated here. An event
-- whose candidate has no key keeps a null key; the pre-publish check falls back to drug + category and title
-- similarity for those.

update app.news_events e
set story_key = coalesce(c.story_key, nullif(c.raw_metadata ->> 'story_key', ''))
from app.news_candidates c
where c.dedup_key = e.dedup_key
  and e.story_key is null
  and coalesce(c.story_key, nullif(c.raw_metadata ->> 'story_key', '')) is not null;
