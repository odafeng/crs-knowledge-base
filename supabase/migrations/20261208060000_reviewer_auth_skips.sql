-- ADR-0022 (reviewer token): make skipped 401 recordings visible in the daily reviewer alert mail.
--
-- app.reviewer_auth_skips: per API process, how many recordings it skipped since the last daily mail, by reason.
-- busy_401 and busy_200 are a 401 or an accepted token not recorded because the shared pool was busy; at_cap is a new
-- source not tracked because app.reviewer_auth_failures was full with no stale row to evict. A process keeps its skips
-- in memory and adds them to its own row (writer, a random id per process) the next time a recording gets a
-- connection, so instances never contend for a row. The comment-digest job reads and deletes every row in the same
-- transaction that stores the mail carrying the totals. Numbers only: no source, token, header or address.

create table app.reviewer_auth_skips (
  writer uuid primary key,
  busy_401 bigint not null default 0 check (busy_401 >= 0),
  busy_200 bigint not null default 0 check (busy_200 >= 0),
  at_cap bigint not null default 0 check (at_cap >= 0)
);

alter table app.reviewer_auth_skips enable row level security;
revoke all on app.reviewer_auth_skips from public, anon, authenticated, service_role, guthub_api;
grant select, insert, delete on app.reviewer_auth_skips to guthub_api;
grant update (busy_401, busy_200, at_cap) on app.reviewer_auth_skips to guthub_api;
create policy guthub_api_access on app.reviewer_auth_skips to guthub_api using (true) with check (true);
