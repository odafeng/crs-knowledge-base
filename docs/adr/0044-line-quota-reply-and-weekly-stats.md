# ADR-0044: Guard the LINE quota, answer 今日 for free, and report usage weekly

## Status
Accepted (2026-12-02). Extends the daily broadcast of ADR-0022 and the friend list of ADR-0042.

## Context
The GutHub reader official account (@742rxviu, Messaging API channel 2012650508) moved to the 中用量 plan: 3,000 free messages a month, with no way to buy more. Past the limit, LINE answers 429 and the morning broadcast does not go out. The broadcast is a core feature and stays on its 07:00 Asia/Taipei schedule. The plan's month resets at midnight Japan time, which is an hour ahead of Taipei.

Reply messages are not counted. A reader who asks for today's roundup can be answered for free. The privacy policy allows the friend list to keep only the LINE user id, the display name and the follow time, so the question itself is not stored. Other keywords already have Official Account Manager auto-replies; answering those as well would send two messages.

The maintainer wants a weekly picture of followers, broadcasts and quota, and a warning before the month runs out. That warning must not be pushed with the reader account's token, which is the quota being protected. Paper Watch already has a separate LINE account for the maintainer (`paper-watch-line-token`, `paper-watch-line-user-id`). Job-failure email is the backup when that account is not configured.

## Decision
- Before `line-daily` broadcasts, it reads `GET /v2/bot/message/quota` and `/quota/consumption`. When the limit is `limited` and the remainder is below the audience, the job records nothing and returns `quota-short`. The audience is the larger of `app.line_followers` and yesterday's insight (adds minus blocks, or targeted reaches when that is higher). Insight that is not ready falls back to the webhook list.
- When the remainder covers today but fewer than three further days, and those days are still inside the Japan-time month, the broadcast still goes out and the maintainer is told the quota is running low. The message text and the 07:00 schedule do not change.
- Maintainer pushes use only the Paper Watch token. If that push does not happen, a quota skip exits non-zero so the existing job-failure alert fires. A running-low warning that cannot be pushed is only in the job log, because the broadcast itself succeeded and a retry would see `already-sent`.
- `POST /line/webhook` answers a text message of 今日, 今天 or 摘要 with the same roundup the morning job would send, via the Reply API, after the 200. Nothing new gets a short note pointing at https://guthub.tw. Every other message is ignored. The reply task is given the reply token and not the text.
- `line-weekly` runs Mondays at 08:00 Asia/Taipei, behind the same `LINE_ENABLED` gate, and pushes follower counts (with the change from seven days earlier), the past seven `app.line_broadcasts` rows plus delivery insight when LINE has it, and month-to-date quota with a straight-line month-end projection. `/admin/line-followers` shows that same summary when the API holds the channel token.

## Consequences
- A month that would 429 now skips the morning message and says so, instead of failing inside LINE.
- Friends who joined before the webhook are counted once insight is ready, so the guard does not under-count them.
- Readers can pull the morning roundup without spending quota. The account does not learn what else they typed.
- Turning the alerts on needs `api-runtime` to read the two Paper Watch secrets and `PAPER_WATCH_LINE_NOTIFY=true` on the production environment. Until then, a skip or a Monday report fails the job and the email alert is the notice.
