-- G17: who follows the GutHub LINE official account. The LINE webhook adds a row when someone adds the account as a
-- friend and deletes it when they block or remove it, so only current friends are kept. Stored: the LINE user id
-- (needed to match the later unfollow) and the display name LINE's profile API gives at that moment.
create table app.line_followers (
  user_id text primary key check (user_id ~ '^U[0-9a-f]{32}$'),
  display_name text check (display_name is null or char_length(display_name) between 1 and 200),
  followed_at timestamptz not null,
  updated_at timestamptz not null default now()
);

alter table app.line_followers enable row level security;
revoke all on app.line_followers from public, anon, authenticated, service_role;
grant select, insert, update, delete on app.line_followers to guthub_api;
create policy guthub_api_access on app.line_followers to guthub_api using (true) with check (true);
