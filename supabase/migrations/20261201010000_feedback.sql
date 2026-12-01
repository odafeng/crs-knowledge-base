-- G15 #350: reader feedback from the home page. Anyone may send a message; an email address is optional and only
-- there so the maintainer can reply. Letters, digits and ._+- only, so an address cannot carry mailto parameters
-- (?cc=, &body=) into the admin's mail client. No account, IP address or browser detail is stored with it.
create table app.feedback (
  id uuid primary key default gen_random_uuid(),
  message text not null check (char_length(btrim(message)) between 1 and 2000),
  email text check (email is null or (char_length(email) <= 254 and email ~ '^[A-Za-z0-9._+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$')),
  page text check (page is null or (char_length(page) <= 200 and page ~ '^/')),
  created_at timestamptz not null default now(),
  handled_at timestamptz,
  -- Set when the daily email to the maintainers included this message, so each one is mailed once.
  notified_at timestamptz
);

create index feedback_created_idx on app.feedback (created_at desc);

alter table app.feedback enable row level security;
revoke all on app.feedback from public, anon, authenticated, service_role;
grant select, insert, update, delete on app.feedback to guthub_api;
create policy guthub_api_access on app.feedback to guthub_api using (true) with check (true);

-- Who receives the daily feedback email: the addresses of admin accounts. Emails live only in auth.users, which
-- guthub_api cannot read; this function hands out exactly these addresses, hence security definer.
create function app.feedback_recipients()
returns table (email text)
language sql stable security definer set search_path = '' as $$
  select u.email::text
  from app.accounts a
  join auth.users u on u.id = a.id and u.email is not null
  where a.is_admin and a.deleted_at is null
$$;

revoke all on function app.feedback_recipients() from public, anon, authenticated, service_role;
grant execute on function app.feedback_recipients() to guthub_api;
