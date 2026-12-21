-- #569: one LINE weekly report per Taipei week at most. line-weekly pushes only to the maintainer (the Paper Watch
-- account), so one row per week is enough. The job claims the week with a retry key and the rendered body before
-- sending; every retry sends that body with that key, so LINE refuses a second delivery (X-Line-Retry-Key, 409) even
-- if the job died after LINE accepted the message but before sent_at was recorded.
create table app.line_weekly_sends (
  week date primary key check (extract(isodow from week) = 1),
  retry_key uuid not null default gen_random_uuid(),
  body text not null,
  claimed_at timestamptz not null default now(),
  -- Null until LINE accepted the push (200, or 409 for a key it already took); a row still null is retried as is.
  sent_at timestamptz
);

alter table app.line_weekly_sends enable row level security;
revoke all on app.line_weekly_sends from public, anon, authenticated, service_role;
grant select, insert on app.line_weekly_sends to guthub_api;
grant update (sent_at) on app.line_weekly_sends to guthub_api;
create policy guthub_api_access on app.line_weekly_sends to guthub_api using (true) with check (true);
