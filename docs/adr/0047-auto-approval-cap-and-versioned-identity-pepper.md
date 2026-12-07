# ADR-0047: Cap automatic surgeon approval per day and version the identity pepper

## Status
Proposed (2026-12-08). Hardens the automatic check from H10 #168 (ADR-0022) and the provisional membership from PR #406.

## Context
`PUT /me/surgeon` grants a provisional colorectal surgeon membership at once when the society's doctor map lists the name at the hospital, the session was opened from a link mailed to that hospital's domain, and no earlier application shares the identity. Three gaps remained:

- Nothing limited how many grants a day could bring. A flaw in the rules, or a new trick to get past them, would let in as many accounts as came, and the maintainer would find out at the next spot-check.
- The rules were spread through `apply()`. Nothing recorded which rule held for a grant, and one rule depended on the strict roster match while the admin page showed a looser one (`listed`). It was easy to wire the wrong one in.
- Identity fingerprints are HMACs under `GUTHUB_IDENTITY_PEPPER`. A fingerprint made under one key never matches one made under another. Rotating the key in place would quietly forget every rejected, revoked and earlier applicant, and each of them could come back in automatically.

Cloud Run runs several instances and scales to zero, so any count kept in memory is wrong.

## Decision
- The rules are one pure function. `surgeon_autoapprove.evaluate()` takes the roster, the form and `User.mailed_email` and returns four booleans and a reason. It reads no database, no network and no clock:
  - (a) `on_roster`: the map lists exactly this name.
  - (b) `same_hospital`: one of that doctor's postings maps to the same `HOSPITALS` entry as the hospital applied for. Branches (分院) and hospitals missing from `HOSPITALS` never count.
  - (c) `hospital_mail`: the session came from a link or code mailed to that hospital's domain. `auth.py` sets `mailed_email` only when the token's `amr` holds `otp` or `magiclink`, so a password session fails this rule.
  - (d) `new_identity`: no other account's fingerprint matches, and this account was never rejected or revoked.

  The function reuses `surgeon_roster.check`, `hospital_of` and `mail_at`. Only `check().approve`, the strict match, can grant. The four booleans explain a refusal; they never grant on their own. `listed` never grants.
- Every refusal waits for the maintainer. Automatic approval only ever grants a provisional membership. It never rejects anyone. A failed rule, the cap, a missing key or an unreadable map all leave the application in the review queue, the same as when the feature is off.
- Daily cap. `GUTHUB_SURGEON_AUTO_APPROVE_DAILY_CAP` (default 5) limits grants per Asia/Taipei calendar day. The count is the number of `app.surgeon_verification_events` rows with action `auto_provisional` on that day, with the day boundary computed in SQL (`at time zone 'Asia/Taipei'`). The maintainer's approvals and confirmations never count. Before counting, the request takes `pg_advisory_xact_lock(DAILY_CAP_LOCK)`, always after `IDENTITY_LOCK`. The lock is held until the transaction that writes the grant's audit row commits, so two requests cannot both take the last place. A cap of 0 turns automatic approval off.
- What is recorded. A grant's audit row gets a `detail` jsonb column holding the four booleans and the reason. A check constraint allows exactly those five keys, booleans for the rules and a reason from the fixed list, and only on `auto_provisional` rows. A name, hospital, address, certificate digits or fingerprint cannot be stored there. A refusal adds no row. It is logged with its reason category only (`daily_cap_reached`, `not_on_roster` and so on).
- The flag. `GUTHUB_SURGEON_AUTO_APPROVE` stays the only switch; there is no admin toggle. Turning it off stops new grants only. Existing provisional members keep their membership and stay in the spot-check queue.
- Versioned pepper, never rotated in place. Each fingerprint row records its `pepper_version` (smallint, default 1, so every existing row is version 1). `GUTHUB_IDENTITY_PEPPER` stays version 1 and `GUTHUB_IDENTITY_PEPPER_V2` is version 2. An applicant is fingerprinted under every configured version and compared only with rows of the same version. New rows are stored under the newest version. A rotation never deletes old rows. If rows exist under a version whose key is no longer set, nobody is granted automatically (reason `identity_key_missing`) until that key is back.
- Secret Manager. `identity-pepper` holds version 1: a random 32-byte value. Never change its value and never add a new secret version to it; that is rotating in place. To rotate, create a new secret `identity-pepper-v2`, pass it as `GUTHUB_IDENTITY_PEPPER_V2`, and keep `identity-pepper` set as well.

## Consequences
- On a busy day, eligible surgeons past the fifth wait for the maintainer like any other applicant. Five is a guess. It can be changed with the environment variable without a release.
- An attacker who gets past the rules is limited to five provisional accounts a day. They are still provisional, and the maintainer still has to spot-check them.
- The cap is a single global count, so the advisory lock serialises the last step of eligible applications. At a handful a day this costs nothing measurable.
- The audit rows say which rules held but not who the person was. Investigating a bad grant still needs the application row, which exists only until the spot-check.
- Each configured pepper version adds one HMAC and two compared rows per application. Retiring version 1 is possible only once no version-1 rows remain; until then both keys must stay set.
- `deploy.yml` does not pass `GUTHUB_SURGEON_AUTO_APPROVE_DAILY_CAP` or `GUTHUB_IDENTITY_PEPPER_V2` yet. Production uses the default cap of 5 and has no version 2. Automatic approval and the pepper stay off or unset in production; this change turns neither on.
- One migration file adds `detail` to the events table and `pepper_version` to the fingerprints table (`supabase/migrations/20261208020000_surgeon_autoapprove_cap.sql`). It has not been run against any database yet.
- Rule (b) is judged on the listed name's own postings, so it cannot hold when (a) fails. The recorded booleans read (false, false, …) in that case.

## References
- [ADR-0022](0022-engagement-and-gated-forum.md) (自動審核, H10 #168)
- `apps/api/src/guthub_api/surgeon_autoapprove.py`, `surgeon_identity.py`, `settings.py`
