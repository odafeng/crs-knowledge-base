-- Provisional colorectal surgeon membership (臨時會員) and repeat-identity checks (ADR-0022, H10 #168).
--
-- Automatic approval now grants a provisional membership instead of a full one. The account gets surgeon_since at
-- once, so the forum opens as before, and its application row stays, marked provisional: the real name, hospital and
-- certificate digits are kept only so the maintainer can check them against the public registers. Confirming or
-- revoking deletes them in the same transaction, like every other decision, and leaves an audit row naming who
-- decided. Nothing scheduled ever confirms a provisional member: it stays provisional until the maintainer decides.
--
-- Backfill: existing members have no application row, so every one of them stays a full member.

alter table app.surgeon_applications add column provisional boolean not null default false;
-- The name with the hospital, or the name with the certificate digits, matched another account's: a hint for the
-- maintainer, and the reason the application was not granted automatically.
alter table app.surgeon_applications add column repeat_identity boolean not null default false;

alter table app.surgeon_verification_events drop constraint surgeon_verification_events_action_check;
alter table app.surgeon_verification_events
  add constraint surgeon_verification_events_action_check
  check (action in ('approve', 'reject', 'revoke', 'auto_approve', 'auto_provisional', 'confirm'));

-- Identity fingerprints, so a repeat applicant is recognised after the details are gone. Each application leaves two:
-- HMAC-SHA256 of the normalised (name, hospital) and (name, certificate digits), keyed with GUTHUB_IDENTITY_PEPPER,
-- which lives only in Secret Manager. No name, hospital or digits are stored here, and without the key the digests
-- cannot be tested against guesses. The last three digits alone are never fingerprinted: they are not an identity.
--
-- Retention: an applicant's own fingerprints are replaced when the application is edited and deleted when a pending
-- application is withdrawn or the account is deleted. They are marked retained, and kept also after the account is
-- purged (account_id becomes null), when the maintainer rejects or revokes, or when the account is deleted while still
-- provisional (unchecked), so the same person cannot come back through a new account and be granted automatically.
-- Rotating the key forgets every fingerprint.
create table app.surgeon_identity_fingerprints (
  id bigint generated always as identity primary key,
  account_id uuid references app.accounts (id) on delete set null,
  fingerprint bytea not null check (octet_length(fingerprint) = 32),
  retained boolean not null default false,
  created_at timestamptz not null default now(),
  unique (account_id, fingerprint)
);

create index surgeon_identity_fingerprints_fingerprint_idx on app.surgeon_identity_fingerprints (fingerprint);

-- An account deleted while provisional was never checked: its fingerprints stay, so deleting the account cannot dodge
-- the spot-check. Called by both triggers below, before the application row goes.
create function app.forget_surgeon_fingerprints(account uuid) returns void
language sql security definer set search_path = '' as $$
  update app.surgeon_identity_fingerprints set retained = true
  where account_id = account
    and exists (select 1 from app.surgeon_applications s where s.account_id = account and s.provisional);
  delete from app.surgeon_identity_fingerprints where account_id = account and not retained;
$$;

revoke all on function app.forget_surgeon_fingerprints(uuid) from public, anon, authenticated, service_role;

-- A deleted account loses its membership, its application and its fingerprints at once, except retained ones.
create or replace function app.drop_surgeon_data_on_account_delete() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  if new.deleted_at is not null and old.deleted_at is null then
    perform app.forget_surgeon_fingerprints(new.id);
    delete from app.surgeon_applications where account_id = new.id;
    new.surgeon_since := null;
  end if;
  return new;
end $$;

-- An account removed outright (the 90-day purge, or its auth user deleted) is handled the same way; without this,
-- on delete set null would keep every fingerprint as if retained.
create function app.drop_surgeon_fingerprints_on_account_purge() returns trigger
language plpgsql security definer set search_path = '' as $$
begin
  perform app.forget_surgeon_fingerprints(old.id);
  return old;
end $$;

create trigger accounts_drop_surgeon_fingerprints
before delete on app.accounts
for each row execute function app.drop_surgeon_fingerprints_on_account_purge();

alter table app.surgeon_identity_fingerprints enable row level security;
revoke all on app.surgeon_identity_fingerprints from public, anon, authenticated, service_role;
grant select, insert, delete, update (retained) on app.surgeon_identity_fingerprints to guthub_api;
create policy guthub_api_access on app.surgeon_identity_fingerprints to guthub_api using (true) with check (true);
