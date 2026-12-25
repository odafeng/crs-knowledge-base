# ADR-0052: Skip direct-source items more than 14 days old, and undated ones outside two HTML sources

## Status
Accepted (2026-12-10). Issues #460 and #475. Builds on ADR-0038 (direct sources and their baseline) and amends the run summary of ADR-0048 with two counts per source.

## Context
A direct source's first poll is kept as its baseline, so a new source does not flood the queue with old pages. After that, everything a source lists that GutHub has not seen becomes a `new` candidate, whatever its date. #454 fixed the `fda-oncology` press-release links. From then on that feed yields the FDA rectal cancer approval published on 2026-10-19, about 50 days earlier. The source was polled before, so the approval is not baseline. It would go into `app.news_candidates` as `new` and could reach the home page as news.

The same can happen whenever a parser starts matching items it missed before, or a feed republishes old entries.

Most direct sources give each item a date, stored as `published_at` (`YYYY-MM-DD`, the calendar day in the source's own offset, #455). Two do not. `ascrs-escp` and `eras-esge` are HTML list pages, and `parse_society_rss_or_html` reads only their links and labels, so their items have no `published_at` at all. Their protection against old pages is the baseline. `fda-oncology` has a date in every item, but the parser returns None for pubDates with a US zone abbreviation such as `EDT` until #457 lands.

## Decision
- `newsroom/pipeline.py` defines `CANDIDATE_MAX_AGE_DAYS = 14` and `UNDATED_ALLOWED_SOURCES = {"ascrs-escp", "eras-esge"}`. Every check uses these two names; there is no setting or environment variable.
- `collect_direct` checks every collected item on its own, before `merge_story_events`. A merged story keeps its most authoritative member, and among equals the earliest one. Checking after the merge could keep an old item as the story's representative and then drop it, taking a fresh outlet of the same story with it.
- An item's age is the UTC date of the run time minus its `published_at` read as a date, in whole days. The date is not converted to any zone. The run time is `datetime.now(UTC)` unless the caller passes `now`. `collect_direct` keeps using the Taipei date `today` for the baseline, fresh-on-first-poll and existing-story checks.
- An item is skipped when its age is more than 14 days (14 is kept, 15 is skipped; a future date is kept), or when it has no readable `published_at` (None, empty or not a date) and its source is not in `UNDATED_ALLOWED_SOURCES`. The allow-list excuses only a missing date. A dated item from those two sources that is more than 14 days old is skipped like any other.
- An item whose `effective_date` is no more than 14 days past, or still ahead, is kept whatever its `published_at` (#475). A regulatory change is news on the day it takes effect, however long ago it was announced. ADR-0054 narrows this: the item needs a readable `published_at`, the effective date may be at most 365 days ahead, and the inbox gets no exception.
- A skipped item is not written to `app.news_candidates`. Each one logs one `info` line on the `newsroom.pipeline` logger with the source id and either `stale age_days=N` or `undated`, and never the title, URL or description.
- Each source's entry in the `collect_direct` result and in the run summary's `sources` gains `stale` (skipped for age) and `undated` (skipped for a missing date). ADR-0048's summary then holds, per source, fetched, parsed, new, baseline, known, stale and undated. #452 later adds `raw`, the response's item count before the parser's filters, beside `parsed`; stale and undated are counted after the parser, so they come out of `parsed`, not `raw`.
- The inbox (`newsroom/intake.py`, `ingest_batch`) is not changed here. Its handling of dates is #462 (ADR-0054, which also skips dates more than two days ahead). `scripts/nhi_auto_update.py` is not changed either: it sets `published_at` to the day it runs.

## Consequences
- The 2026-10-19 approval, and any other item more than 14 days old, stays out of the candidates even when its source was polled before. Items within 14 days become candidates as they did before.
- A skipped item is never recorded, so it is not in the known set on the next run. Every run that still sees it skips it again, logs it again and counts it again in `stale` or `undated`. At three runs a day, an old item that stays in a feed is logged three times a day until it leaves the feed. The logs carry only the source and the age.
- `newsroom.pipeline` sets up no logging handler, and the job's only printed line is the run summary (ADR-0048). With Python's default configuration the `info` lines are not emitted in Cloud Run. The `stale` and `undated` counts in the summary row are what an operator can see. The per-item lines appear wherever the job's logging is set to `INFO`, for example in tests.
- An item that was already a candidate but is now older than 14 days counts as `stale`, not `known`, so a source's `known` count drops. ADR-0050's freshness alert reads only `new` and its liveness alert reads `fetched`, so neither changes. A source whose items are all old will look quiet to the freshness alert, which is accurate.
- `app.admin_news_source_runs` (ADR-0050) does not expose `stale` or `undated`. They are in the summary row's JSON and the printed line only. Putting them in the view would take a migration. Addendum (#464): `20261226030000_admin_news_stale_undated_counts.sql` is that migration; the view now has them as `stale_items` and `undated_items`.
- `fda-oncology` is deliberately not on the allow-list. Its pubDates with `EDT`/`EST` read as dates since #457.
- Any direct source that starts returning items without dates now loses them, and the summary's `undated` count is the only sign. A new HTML source without dates has to be added to `UNDATED_ALLOWED_SOURCES` on purpose. `tw-nhi-tfda` items have no `published_at` either, but that source is disabled (ADR-0050), so nothing is lost today. If it is turned on, it has to be added to the allow-list or given dates.
- Candidates already in `app.news_candidates` are not touched. An old item that is already `new` there is not withdrawn.
- A notice announced long ago that takes effect within the window, or later, is kept. An old item that names a far-off effective date is therefore a candidate as soon as it is collected, not on its effective day.

## Note (2026-12-10)
#476 (N17, #475) had already put a second gate on main for the same backlog: it kept an item published more than 14 days before collection as a rejected candidate with the reason `stale: published long before it was collected`, unless its `effective_date` was within 14 days or ahead. This decision replaces that gate. Its effective-date exception moved into the skip rule above; `STALE_REASON`, `STALE_AFTER_DAYS` and `_stale` are gone. Rows already written with that reason stay as they are.
