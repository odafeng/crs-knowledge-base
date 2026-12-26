# ADR-0064: Mail the admins when a Newsroom source or the inbox has its whole batch blocked by the date rules twice in a row

## Status
Proposed (2026-12-26). #618, split from #464. Builds on ADR-0050 (the source health mail), ADR-0052 and ADR-0054 (the candidate date rules). The date thresholds are not changed. The migration only appends a column to a view and needs the maintainer's OK before it runs in production.

## Context
The candidate date rules skip an item that is older than `CANDIDATE_MAX_AGE_DAYS` (`stale`), has no readable date and is not from an undated-allowed source (`undated`), or is dated more than `CANDIDATE_MAX_FUTURE_DAYS` ahead (`future`). Each run summary already counts them: per direct source (`sources.<id>.stale`, `.undated`, `.future`) and for the inbox (`intake.items_stale`, `.items_undated`, `.items_future`). If a source's timestamps break, or a feed silently stops updating and only lists old items, every candidate can be skipped run after run without any alert: the source is fetched, so liveness stays quiet, and freshness only notices after the source's expected interval.

## Decision
- `app.admin_news_source_runs` gets `future_items` (integer) appended, read like `stale_items` and `undated_items`: a JSON number of one to nine digits, otherwise 0. Existing columns keep name, type and position; grants are re-stated; no row changes. The inbox counts, `items_future` included, were already exposed by #464.
- A new check, `date_blocked`, in `guthub_api.source_health`, evaluated by the daily comment-digest job with the other source health checks and mailed in the same once-a-day `source_health` mail (same stored payload, same retry, same per-day Idempotency-Key).
- A direct source listing is blocked when it was fetched, at least one item was skipped by a date rule (`stale_items + undated_items + future_items > 0`) and no item got past the date rules (`new_items + baseline_items + known_items = 0`). `future` counts: it is a date rule like the other two, and the one a broken clock produces.
- An inbox listing (every summary run) is blocked when the intake kept no item past the date rules (`items = 0`) and at least one item was skipped by a date rule (`items_stale + items_undated + items_future > 0`).
- Not blocked: a failed fetch, an empty response, a response whose items the content filters all dropped, a batch in which some item passed the date rules (even if baseline or already known), a run with no new inbox batch, and rows written before the skip counts existed (they read as 0).
- Consecutive: only listings count. A run that does not list a source neither extends nor breaks its streak; any listing that is not blocked, a failed fetch included, breaks it. The check holds when the trailing streak is at least 2. Direct sources are checked only when the latest run that listed any source polled them; the inbox is checked every time.
- The mail line names the source id (or `inbox`), the streak length, the Taipei time of the streak's first run and the latest listing's stale, undated and future counts, marked 【新】 or 【續】 as the other findings.

## Consequences
- A source or the inbox whose whole batch the date rules block twice in a row is reported within a day, at most once per Taiwan day.
- A source that is both stale and date-blocked gets one line for each check.
