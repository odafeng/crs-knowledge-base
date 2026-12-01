-- D6 #354: a member's own picture. The processed image (256 px square WebP, metadata stripped) lives here rather than
-- in Supabase Storage: the API, which already holds the only database role it needs, does the processing, and the
-- row goes when the account does. `key` is the public name of the picture; it changes with every new picture so the
-- old one can be cached forever, and it says nothing about the account.
create table app.avatars (
  account_id uuid primary key references app.accounts (id) on delete cascade,
  key uuid not null unique default gen_random_uuid(),
  image bytea not null check (octet_length(image) between 1 and 65536),
  source text not null check (source in ('upload', 'google')),
  created_at timestamptz not null default now()
);

alter table app.avatars enable row level security;
revoke all on app.avatars from public, anon, authenticated, service_role;
grant select, insert, update, delete on app.avatars to guthub_api;
create policy guthub_api_access on app.avatars to guthub_api using (true) with check (true);

-- An account marked deleted loses its picture at once, not when the row is purged 90 days later.
create function app.drop_deleted_account_avatar() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  delete from app.avatars where account_id = new.id;
  return new;
end $$;

create trigger accounts_drop_avatar
after update of deleted_at on app.accounts
for each row when (new.deleted_at is not null and old.deleted_at is null)
execute function app.drop_deleted_account_avatar();

-- Same view, plus the picture of signed posts. Anonymous and AI posts never carry one, and still no author column.
-- The live-account join is a second guard behind the trigger above.
create or replace view app.visible_forum_posts with (security_invoker = true) as
  select p.id, p.thread_id, p.title, p.topic_key, p.paper_id, p.body, p.anonymous, p.display_name, p.created_at,
         p.updated_at, p.pinned_at, p.ai,
         case when not p.anonymous and not p.ai and acc.deleted_at is null then a.key end as avatar_key
  from app.forum_posts p left join app.forum_posts t on t.id = p.thread_id
  left join app.avatars a on a.account_id = p.author_id
  left join app.accounts acc on acc.id = a.account_id
  where p.status = 'published' and p.deleted_at is null
    and (p.thread_id is null or (t.status = 'published' and t.deleted_at is null));
