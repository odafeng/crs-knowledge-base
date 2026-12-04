-- Newsroom direct sources for oncology trade news and press releases, and a per-item record of what the LINE
-- morning digest already pushed, so a 24-hour window can reach back past the previous 07:00 run without repeats.

alter table app.news_source_registry drop constraint news_source_registry_source_type_check;
alter table app.news_source_registry add constraint news_source_registry_source_type_check check (
  source_type in (
    'regulatory', 'society', 'trial_registry', 'guideline', 'journal', 'intake_repo', 'news', 'press_release'
  )
);

-- One row per site path pushed in a digest. app.line_broadcasts keeps the per-day claim and retry key.
create table app.line_broadcast_items (
  path text primary key check (path ~ '^/'),
  day date not null references app.line_broadcasts (day) on delete cascade,
  sent_at timestamptz not null default now()
);

alter table app.line_broadcast_items enable row level security;
revoke all on app.line_broadcast_items from public, anon, authenticated, service_role;
grant select, insert on app.line_broadcast_items to guthub_api;
create policy guthub_api_access on app.line_broadcast_items to guthub_api using (true) with check (true);
