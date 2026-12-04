-- Story identity for Newsroom candidates and events, so the same happening reported by two outlets
-- (a Fast Track on OncLive and Targeted Oncology, a press release and its trade write-up) can be
-- matched without relying on the page URL. Application code writes the key; several older rows stay null.

alter table app.news_candidates add column story_key text;
alter table app.news_events add column story_key text;

create index news_candidates_story_key_idx on app.news_candidates (story_key)
  where story_key is not null;
create index news_events_story_key_idx on app.news_events (story_key)
  where story_key is not null;
