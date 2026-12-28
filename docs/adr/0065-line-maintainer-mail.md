# ADR-0065: Mail the maintainer the weekly LINE report and the quota warnings

## Status
Proposed (2026-12-28). #638. Supersedes the parts of ADR-0044 that send maintainer messages through the Paper Watch LINE account. The rest of ADR-0044 is unchanged and its text is not edited.

## Context
ADR-0044 sends the Monday report and the quota warnings to the maintainer through a second LINE account, so the reader account's quota is never used for them. That needs the secrets `paper-watch-line-token` and `paper-watch-line-user-id` and `PAPER_WATCH_LINE_NOTIFY=true` on the production environment. None of them exists in production. On 2026-12-28 `line-weekly` built its report, answered `alert-failed` / `unconfigured` and exited 1, twice. The job had failed on 12-07, 12-14 and 12-21 too; those logs were not read, and the same cause is assumed.

Production already mails the admin accounts every morning: `comment-digest` sends the Newsroom, reviewer and source health alerts through Resend, as `api-runtime`, with `resend-api-key`. The LINE jobs run as that same service account.

## Decision
- `line-weekly` mails its report to the admin accounts (`app.feedback_recipients()`) through Resend. The text is the one it pushed before: counts only, no follower named. Its first line is the subject. The schedule stays Mondays 08:00 Asia/Taipei.
- One delivery per Taipei week, as in #569. The week is claimed in `app.line_weekly_sends` with a key and the text before sending. Every retry mails the stored text under that key as Resend's `Idempotency-Key`. No migration: the columns fit as they are; `sent_at` now means Resend accepted the mail.
- Resend answers 409 when a used key comes with a different mail. LINE's 409 meant "already accepted"; this one does not, so only 200 counts as sent.
- `line-daily` mails its two quota warnings the same way. Its key covers the Japan-time day and the text, so a retry that finds the same numbers does not mail twice.
- Failure behaviour is kept. A report or a `quota-short` warning that was not sent exits 1, so the job-failure alert fires. That covers a missing key (`unconfigured`), no admin address (`no-recipients`), any answer but 200 and an unreachable service (`failed`). A running-low warning that fails is still only in the job log. `--dry-run` sends and records nothing.
- The deploy workflow gives both jobs `resend-api-key` when `COMMENT_DIGEST_ENABLED` is `true`, the switch that already says `api-runtime` can read it. No new secret, permission or variable is needed.
- The LINE push path for the maintainer is removed, with `GUTHUB_MAINTAINER_LINE_TOKEN` and `GUTHUB_MAINTAINER_LINE_USER_ID`. `PAPER_WATCH_LINE_NOTIFY` now concerns only Paper Watch's own notification.

## Consequences
- The report and the warnings arrive where the other admin mail does. If that mailbox stops accepting or forwarding mail, they are lost with it, and the job still succeeds, because Resend accepted the mail.
- Resend remembers a key for 24 hours. A rerun later than that in the same week, after an attempt that Resend took but the job did not record, delivers the report twice. The scheduled retry follows within minutes.
- The recipients are read at send time, not stored with the claim. If an admin is added or removed between a failed attempt and its retry within those 24 hours, Resend can answer 409 and the job fails visibly instead of mailing twice.
- Weekly reports use at most one more of the 100 mails a day the Resend plan allows, and a quota warning one more on its day.
