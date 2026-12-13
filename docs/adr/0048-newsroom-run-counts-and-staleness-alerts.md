# ADR-0048: Date daily views by first publication, count every Newsroom run, and mail the admins when it stalls

## Status
Proposed (2026-12-08). Amends ADR-0034, which removed the admin review page for Newsroom events, and builds on ADR-0031 (run telemetry in `app.news_runs`) and ADR-0038 (direct sources).

- Update 2026-12-08 (ADR-0050): the same morning run also mails per-source freshness and liveness alerts (`source_health`), read from a new view over the summary rows' `sources`, and stored in `app.newsroom_alert_mail` like these alerts.
- Update 2026-12-09 (ADR-0052, #460): each source in the summary also counts `stale` (items more than 14 days old, skipped) and `undated` (items without a date, skipped).
- Update 2026-12-11 (ADR-0054, #462): each source also counts `future` (items dated more than 2 days ahead, skipped), and the inbox counts `items_stale`, `items_undated` and `items_future`.

## Context
Newsroom events published on 12/5 and 12/6 (Taipei) did not appear in `/daily-brief` or `/daily-pick` for either day. The daily views filtered on `app.news_events.published_at`, which the pipeline sets to the source's own date (12/3 and 12/4 here), not to the day GutHub published the event. The LINE morning digest (`collect_window`) already used `first_published_at`.

Nobody noticed for two days. The pipeline printed one JSON line per run, and that line held titles, URLs and gate reasons, so it could not be shared or alerted on freely. Nothing compared one run with the next, so three kinds of silent failure went unseen:

- The inbox had a batch with items, but intake inserted nothing. A format change, `test_mode` left on, or an edited issue all look like this.
- No direct source listed anything, or no run happened at all.
- Nothing was published for a day, or the draft budget stopped run after run.

When the editorial check or the event gate stopped a candidate, the only record was a row in `app.news_candidates`, and only the database could show it. ADR-0034 removed `/admin/review/` because nobody has time to approve events, and that still holds.

The pipeline runs as the `newsroom-pipeline` Cloud Run job. It has no Resend key, and adding one means changing the deploy workflow. The API image's `comment-digest` job already has that key. It runs daily at 07:30 Taipei and mails new home-page feedback to the admin accounts (`app.feedback_recipients()`).

## Decision
- `/daily-brief`, `/daily-pick` and the `recent` fallback put a Newsroom event on its Taipei date of `first_published_at`, falling back to `published_at` for events published before that column was filled. The payload's `publishedAt` stays the source's date.
- Every pipeline run ends with one `summary` row in `app.news_runs`, also printed as the run's only log line. It holds counts, statuses and source ids: inbox issues seen, untrusted, invalid, new, and with items; items and items already known; candidates inserted; per source fetched (0/1), parsed, new, baseline, known, stale and undated (ADR-0052); then drafted, published, held, rejected and budget-stopped, which cap stopped drafting (`monthly`, `daily_candidates`, `daily_drafts`), the Taipei day's drafts so far, and whether `NEWSROOM_AUTO_PUBLISH_ENABLED` was on. Since #452 each source also has `raw`: how many items the fetched response held before any keyword, stage or host filter (RSS items or Atom entries, HTML anchors, Crossref works, ClinicalTrials.gov studies, TSCRS list entries, regulatory findings). `parsed` keeps its meaning, the items the parser kept after those filters, and `raw` is never below it. Raw above 0 with parsed 0 means the feed had items and all were filtered out; raw 0 means an empty response, a not-modified answer or a failed fetch (`fetched` tells the last apart). It holds no title, URL, issue body, author, address or error text. The row is written even when a stage raises, and a failed insert never stops the run. Titles, URLs and gate reasons stay in the existing stage rows and in `app.news_candidates`.
- A candidate stopped by the editorial check or the event gate records which check stopped it in `app.news_candidates.gate_route` (`editorial_reject`, `classification_hold`, `gate_hold`, `gate_reject`). Baseline and not-selected candidates keep it null. The summary row also counts the run's stops per route under `draft.gate_routes`, all four always present and 0 when none, so their sum is held plus rejected and the log shows which check stopped what without a database query (#483). Candidates held by the duplicate check (ADR-0049) have no route and are in neither count.
- `guthub_api` still has no privilege on `app.news_runs` or `app.news_candidates`. It reads two views: `app.admin_news_run_summaries` (numeric columns plus a draft status from a fixed set) and `app.admin_news_gate_queue` (stopped candidates only).
- `GET /admin/newsroom/gate-failures` (admins only) and the `/admin/newsroom/` page list the latest 200 stopped candidates as plain text. Nothing on the list waits for approval, and there is no approve button. Held items stay unpublished, as ADR-0034 says.
- The `comment-digest` run evaluates five alerts from the summary rows and the public events view, and mails each one to the admin accounts:
  - `inbox_unprocessed`: a run in the last 24 hours inserted no candidate, though it saw an issue it could not parse, or new batches whose items were not all already known.
  - `no_source_items`: no run in the last 24 hours fetched a direct source that listed an item. This also fires when no run happened at all.
  - `no_events_published`: no event was first published in the last 24 hours, and the latest run had `NEWSROOM_AUTO_PUBLISH_ENABLED` on. The latest run is the newest summary row of any age, not only one from the last 48 hours.
  - `budget_stopped_twice`: in the last 24 hours, the draft budget ran out. Either two consecutive runs stopped on the monthly budget, or the first run of a Taipei day stopped on the budget before the day had `MAX_DAILY_DRAFTS` drafts. One run is enough for the second case, since a day has only one first run. A run that stops because the day's drafts are already written has hit the designed cap and never counts, and neither does a later run of the day that stops on the daily candidate cap.
  - `gate_failures`: candidates were held or rejected since the last such mail went out. The count ends at a cutoff taken before the query. The mail stores that cutoff, and once the mail is sent the next count starts from it. After held and rejected, the mail gives the same window's count for each of the four routes (#483). It carries no titles, URLs or reasons; those stay on `/admin/newsroom/`.

  The alerts are skipped where no summary row exists yet, or where the latest run says collection is off. Each alert is mailed at most once per Taipei day (`app.newsroom_alert_mail`), with a per-day Resend Idempotency-Key. The mail is stored in that table before it is sent. A retry sends the stored payload, so a mail Resend accepted without answering is neither sent twice nor refused with a 409. A mail contains the alert id and its numbers, and the gate-failure mail also gives the admin page's URL. A failed send is logged by HTTP status or exception type only and never raises.

## Consequences
- The daily views count a day the way readers saw it: an event whose source is dated days earlier appears on the day it went up.
- The alerts reuse the existing Resend key and recipients. No new secret, setting or workflow change is needed. They depend on `COMMENT_DIGEST_ENABLED`: where the comment-digest job is not deployed, no alert is mailed, though the summary rows and the admin list still work.
- The alerts arrive once a day, at 07:30. A problem in the 12:30 run is mailed the next morning. Evaluating in the API job, not in the pipeline, means a pipeline that stopped entirely still raises `no_source_items`, and `no_events_published` too unless its last run had auto-publish off.
- "Once per Taipei day" is not quite "once per 24 hours". The scheduled job runs at 07:30 every day, so normal mails are 24 hours apart. A manual rerun after midnight but before 07:30 could send a second mail about 17 hours after the first.
- `inbox_unprocessed` keeps firing, once a day, while an issue that intake cannot parse stays open in the inbox, because intake never closes issues. Closing the issue stops it.
- A busy news day sends no budget mail. Once the day's three drafts are written (`MAX_DAILY_DRAFTS` is unchanged), the 12:30 and 18:30 stops are expected. The alert needs the pipeline to say which cap stopped it, so it relies on the summary row's `budget_cap`.
- A monthly budget that runs out after the first run of the day is mailed only once a second run has stopped on it too. With runs at 07:30, 12:30 and 18:30, that is the same day or the next morning's first run.
- `no_events_published` is not mailed while `NEWSROOM_AUTO_PUBLISH_ENABLED` is off. The API job does not have the flag, so the alert reads it from the latest run's summary row, however old. A row without the flag counts as on.
- A stored mail that was never marked sent is retried only on its own Taipei day. If a `gate_failures` mail was never marked sent, the window does not move, so the next mail counts its candidates again.
- `app.newsroom_alert_mail` holds the admin addresses each mail went to, because the retry must send the same body.
- The per-run log line no longer lists rejected URLs and reasons (#336). They are on `/admin/newsroom/` and in `app.news_runs`.
- Candidates stopped before this change have no `gate_route` and are not listed.
- The two views run with their owner's rights, like `app.admin_news_review_queue`. A column added to `app.news_candidates` later stays private unless someone adds it to the view.
