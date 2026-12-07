-- ADR-0022 (reviewer token): mail the admins when one source keeps getting 401 on the reviewer route.
--
-- 1. app.reviewer_auth_failures: per source, the times of its last five 401s on GET /admin/surgeon-reviewer/queue
--    and how many 401s it has had since its last accepted token. A source is a keyed HMAC-SHA256 of the caller's
--    address (IPv6 per /64), never the address itself; no token, header or request detail is stored. An accepted
--    token deletes the source's row. Rows untouched for a day are pruned by the daily comment-digest job.
-- 2. app.reviewer_auth_alerts: one row per source and Taiwan day once its last five 401s fell within 15 minutes, so a
--    source is alerted at most once a day. mail_day names the day's mail that carries it.
-- 3. The mail itself reuses app.newsroom_alert_mail (stored payload, retried as stored) under the alert id
--    'reviewer_auth_failures', one mail per Taiwan day listing the sources not mailed yet.

create table app.reviewer_auth_failures (
  source_hash bytea primary key check (octet_length(source_hash) = 32),
  -- The last five 401s, oldest first.
  recent timestamptz[] not null check (cardinality(recent) between 1 and 5),
  -- 401s since the last accepted token (or since the row was pruned).
  failures integer not null check (failures >= 1),
  updated_at timestamptz not null
);

create index reviewer_auth_failures_updated_idx on app.reviewer_auth_failures (updated_at);

create table app.reviewer_auth_alerts (
  source_hash bytea not null check (octet_length(source_hash) = 32),
  -- The Taiwan day the source first met the threshold.
  day date not null,
  -- The largest run of consecutive 401s seen while the threshold held that day, and its first and last 401.
  failures integer not null check (failures >= 5),
  first_at timestamptz not null,
  last_at timestamptz not null,
  -- The day of the app.newsroom_alert_mail row that lists this alert; null until a mail is stored.
  mail_day date,
  created_at timestamptz not null default now(),
  primary key (source_hash, day)
);

create index reviewer_auth_alerts_unmailed_idx on app.reviewer_auth_alerts (day) where mail_day is null;

alter table app.reviewer_auth_failures enable row level security;
alter table app.reviewer_auth_alerts enable row level security;
revoke all on app.reviewer_auth_failures, app.reviewer_auth_alerts
  from public, anon, authenticated, service_role, guthub_api;
grant select, insert, update, delete on app.reviewer_auth_failures to guthub_api;
grant select, insert, delete on app.reviewer_auth_alerts to guthub_api;
grant update (failures, last_at, mail_day) on app.reviewer_auth_alerts to guthub_api;
create policy guthub_api_access on app.reviewer_auth_failures to guthub_api using (true) with check (true);
create policy guthub_api_access on app.reviewer_auth_alerts to guthub_api using (true) with check (true);

alter table app.newsroom_alert_mail drop constraint newsroom_alert_mail_alert_id_check;
alter table app.newsroom_alert_mail add constraint newsroom_alert_mail_alert_id_check check (
  alert_id in (
    'inbox_unprocessed', 'no_source_items', 'no_events_published', 'budget_stopped_twice', 'gate_failures',
    'reviewer_auth_failures'
  )
);
