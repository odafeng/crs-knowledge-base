# ADR-0039: Take reader feedback on the home page, without an account, and mail it to the admins

## Status
Accepted (2026-12-01). Tracked in G15 (#350). Uses the Resend sender from the comment digest (ADR-0022, G8 #119).

## Context
Readers had no way to report a mistake or ask for a topic. The only contact was the privacy address at the bottom of the privacy page. Most readers never sign in, so a channel that needs an account would miss them. A public form that anyone can post to invites spam, and the site has no CAPTCHA (ADR-0017 relies on per-account limits, which do not apply here).

## Decision
- A form on the home page takes a message (required, up to 2000 characters) and an email address (optional, only for a reply). It needs no sign-in, and it never sends the session, so a message is not tied to an account. The form also shows the contact address for readers who prefer to write.
- `app.feedback` stores the message, the optional email and the path it was sent from. No account, IP address or browser detail is stored.
- Abuse is bounded without a CAPTCHA, in three layers:
  - A hidden field that people never fill. When a bot fills it, the API answers as if the message was received and drops it.
  - A limit of 3 messages per client address per minute on each API instance. Addresses are counted in memory only.
  - A limit of 100 messages per Taiwan day across the site, counted in the database under an advisory lock.
- Admins read, mark handled and delete messages at `/admin/feedback/`. Deleting removes the email with the message.
- Each message is mailed to every admin account's address once. The address comes from `app.feedback_recipients()`, a security-definer function like `app.comment_digest`. The first 10 messages of a Taiwan day are mailed as they arrive, after the API has answered the reader. The rest, and any instant mail that failed, go out in the 07:30 comment-digest run. `notified_by` records which path sent each message. The API service reads the comment digest's Resend key (`resend-api-key`, same `api-runtime` account) when `COMMENT_DIGEST_ENABLED` is on. No new secret or scheduled job is needed.
- The instant cap exists because the Resend plan sends at most 100 emails a day, sign-in links included. A flood of feedback must not use up the mails readers need to sign in.

## Consequences
- Readers can reach the maintainer without an account, and the maintainer usually hears about it within a minute, without visiting the admin page.
- After the 10th message of a day, notice falls back to the next morning. On a busy or abused day, a real report can wait until 07:30.
- The API service now holds the Resend key. A bug in the API could send mail, which until now only the digest job could do.
- A determined sender who rotates addresses can still post up to the daily cap. When that happens, the cap also blocks real readers for the rest of the day. They still have the email address.
- Messages are kept until an admin deletes them. There is no automatic expiry, and the privacy policy says so.
- If no admin account has an email address, the mail step reports `no-recipients`, and messages wait on the admin page.
