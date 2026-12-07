-- Hardening automatic provisional approval of colorectal surgeons (ADR-0047, H10 #168).
--
-- 1. Why a grant was made. An automatic grant ('auto_provisional') now records which of the four rules held and the
--    reason, and nothing else: the check below admits exactly those five keys, four booleans and a reason from a
--    fixed list, so no name, hospital, address, certificate digits or fingerprint can be stored here. Only automatic
--    grants carry a detail; the maintainer's decisions and every earlier row keep null. The daily cap counts these
--    rows per Asia/Taipei day (surgeon_autoapprove.py); refusals add no row. All five keys are required: a missing
--    key or a JSON null makes a term below NULL rather than false, and a CHECK lets NULL through, hence the coalesce.
alter table app.surgeon_verification_events add column detail jsonb;
alter table app.surgeon_verification_events
  add constraint surgeon_verification_events_detail_check
  check (
    detail is null
    or coalesce(
      action = 'auto_provisional'
      and jsonb_typeof(detail) = 'object'
      and detail ?& array['on_roster', 'same_hospital', 'hospital_mail', 'new_identity', 'reason']
      and detail - array['on_roster', 'same_hospital', 'hospital_mail', 'new_identity', 'reason'] = '{}'::jsonb
      and jsonb_typeof(detail -> 'on_roster') = 'boolean'
      and jsonb_typeof(detail -> 'same_hospital') = 'boolean'
      and jsonb_typeof(detail -> 'hospital_mail') = 'boolean'
      and jsonb_typeof(detail -> 'new_identity') = 'boolean'
      and detail ->> 'reason' in (
        'approved', 'disabled', 'identity_key_missing', 'no_hospital_mail', 'roster_unavailable', 'not_on_roster',
        'hospital_mismatch', 'repeat_identity', 'daily_cap_reached'
      ),
      false
    )
  );

grant insert (detail) on app.surgeon_verification_events to guthub_api;

-- 2. Versioned identity peppers. A fingerprint is an HMAC under GUTHUB_IDENTITY_PEPPER; one made under another key
--    never matches it, so the pepper must never be rotated in place: that would silently forget every rejected,
--    revoked or earlier applicant. A rotation adds a new version (GUTHUB_IDENTITY_PEPPER_V2) beside the old one
--    instead. Each row records the version it was made under, applicants are compared only within the same version,
--    and old rows are never dropped by a rotation. Every existing row was made under the one pepper there is: version 1.
alter table app.surgeon_identity_fingerprints
  add column pepper_version smallint not null default 1 check (pepper_version >= 1);
