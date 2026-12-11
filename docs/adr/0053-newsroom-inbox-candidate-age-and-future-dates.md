# ADR-0053: Apply the candidate age rule to the inbox, and skip items dated more than two days ahead

## Status
Accepted (2026-12-11). Issue #462. Amends ADR-0052 and the run summary of ADR-0048.

## Context
ADR-0052 skips direct-source items more than 14 days old, and undated ones outside two HTML sources. It left the inbox (`newsroom/intake.py`, `ingest_batch`) as it was, so a News Radar batch could still bring a weeks-old or undated item into `app.news_candidates`. ADR-0052 also kept every future date, so a wrong date such as `2099-01-01` passed as fresh. Its date reader took the first 10 characters of `published_at`, so `2026-12-09abc` read as 2026-12-09, and a run time without a zone was read as UTC.

The tests also wrote items with fixed dates and let the run time default to the clock. Once the inbox is checked, those tests fail as their fixtures age past 14 days (from 2026-12-13 for the 2026-11-28 fixtures).

## Decision
- The rule moves to `newsroom/freshness.py`, which both `collect_direct` and `ingest_batch` use. `intake.py` cannot import `pipeline.py`, which imports it. `pipeline.py` re-exports `CANDIDATE_MAX_AGE_DAYS`, `UNDATED_ALLOWED_SOURCES` and `candidate_age_days`.
- `CANDIDATE_MAX_FUTURE_DAYS = 2`. An item whose `published_at` is more than 2 days after the run's UTC date is skipped as `future`, in both paths. Two days covers a source a day ahead of UTC and an item stamped for the next morning. A near `effective_date` does not excuse it: the date is wrong, so nothing else about the item's timing can be trusted.
- A date is read only when the whole value is `YYYY-MM-DD` and a real day. Anything else (`2026-12-09abc`, `2026-12-09T10:00:00Z`, `2026-02-30`) counts as no date. Every direct parser already writes bare dates (`_parse_iso_date`), and the inbox schema already requires them.
- `ingest_batch` takes `now` like `collect_direct`, and both raise `ValueError` for a run time without a zone. `pipeline.intake` passes the run's `now` to every batch.
- In `ingest_batch`, each item of an `ingested` batch is checked before the batch is merged into stories, for the same reason as in ADR-0052. Its source id is empty, so it is never on `UNDATED_ALLOWED_SOURCES`, and an undated inbox item is always skipped. The `effective_date` exception applies as it does to direct sources. A skipped item is not written to `app.news_candidates`, and logs one `info` line with `source=inbox` and the reason. The batch row in `app.news_ingest_batches` still records the full `item_count` and payload.
- `UNDATED_ALLOWED_SOURCES` is matched exactly: no case folding or trimming.
- The run summary gains `future` per source, and `items_stale`, `items_undated` and `items_future` under `intake`. `ingest_batch` returns `stale`, `undated` and `future` (0 for a duplicate, a conflict or an isolated test batch).
- Tests pin the run time (`now=`) wherever they feed dated fixtures, so they no longer depend on the day they run.

## Consequences
- A News Radar item more than 14 days old, dated more than 2 days ahead, or without a date stays out of the candidates. The radar prompt asks for items from the last 72 hours with a date, so a well-formed batch loses nothing.
- A skipped inbox item is not recorded as a candidate, so a re-delivered batch with a new batch id is checked again and skipped again. A duplicate delivery (same producer, batch id and hash) is still a no-op.
- `app.admin_news_source_runs` (ADR-0050) shows none of the new counts. They are in the summary row's JSON and the printed line only.
- The backlog from the whitelisted HTML sources (#443) and the meaning of `published_at` for `clinicaltrials-gov` and journal online-first items are not changed here.
