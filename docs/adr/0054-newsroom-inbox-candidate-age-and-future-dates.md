# ADR-0054: Apply the candidate age rule to the inbox, and skip items dated more than two days ahead

## Status
Accepted (2026-12-11, revised 2026-12-12 after review of #479). Issue #462. Amends ADR-0052 and the run summary of ADR-0048.

## Context
ADR-0052 skips direct-source items more than 14 days old, and undated ones outside two HTML sources. It left the inbox (`newsroom/intake.py`, `ingest_batch`) as it was, so a News Radar batch could still bring a weeks-old or undated item into `app.news_candidates`. ADR-0052 also kept every future date, so a wrong date such as `2099-01-01` passed as fresh. Its date reader took the first 10 characters of `published_at`, so `2026-12-09abc` read as 2026-12-09, and a run time without a zone was read as UTC.

ADR-0052's `effective_date` exception (#475, shipped with #478 and already in production) is checked before the undated rule and puts no upper bound on the effective date. A direct-source item with no `published_at` at all is kept whenever its `effective_date` is within the last 14 days or anywhere ahead, `9999-12-31` included. So is an item whose `published_at` is months old.

The tests also wrote items with fixed dates and let the run time default to the clock. Once the inbox is checked, those tests fail as their fixtures age past 14 days (from 2026-12-13 for the 2026-11-28 fixtures).

## Decision
- The rule moves to `newsroom/freshness.py`, which both `collect_direct` and `ingest_batch` use. `intake.py` cannot import `pipeline.py`, which imports it. `pipeline.py` re-exports `CANDIDATE_MAX_AGE_DAYS`, `UNDATED_ALLOWED_SOURCES` and `candidate_age_days`.
- `CANDIDATE_MAX_FUTURE_DAYS = 2`. An item whose `published_at` is more than 2 days after the run's UTC date is skipped as `future`, in both paths. Two days covers a source a day ahead of UTC and an item stamped for the next morning. A near `effective_date` does not excuse it: the date is wrong, so nothing else about the item's timing can be trusted.
- A date is read only when the whole value is `YYYY-MM-DD` and a real day. Anything else (`2026-12-09abc`, `2026-12-09T10:00:00Z`, `2026-02-30`) counts as no date. Every direct parser already writes bare dates (`_parse_iso_date`). The inbox schema requires them too, and its check now uses `fullmatch`: the old `^…$` pattern with `match` accepted a trailing newline (`"2026-12-09\n"`).
- `ingest_batch` takes `now` like `collect_direct`, and both raise `ValueError` for a run time without a zone. `pipeline.intake` passes the run's `now` to every batch.
- In `ingest_batch`, each item of an `ingested` batch is checked before the batch is merged into stories, for the same reason as in ADR-0052. Its source id is empty, so it is never on `UNDATED_ALLOWED_SOURCES`, and an undated inbox item is always skipped. A skipped item is not written to `app.news_candidates`, and logs one `info` line with `source=inbox` and the reason. The batch row in `app.news_ingest_batches` still records the full `item_count` and payload.
- The inbox gets no `effective_date` exception: its items are judged by `published_at` alone. `skip_reason` takes `allow_effective_date_exception` as a required keyword argument. `collect_direct` passes `True` and `ingest_batch` passes `False`. The empty source id is not used to tell the two paths apart.
- For the direct sources, the `effective_date` exception now holds only when both dates can be trusted. `published_at` must be readable. `effective_date` must be readable, no more than 14 days before the run's UTC date, and no more than `EFFECTIVE_DATE_MAX_AHEAD_DAYS = 365` days after it (+365 is kept, +366 is not). Otherwise the ordinary rule decides: no readable `published_at` means `undated` (unless the source is on `UNDATED_ALLOWED_SOURCES`), and more than 14 days old means `stale`. `takes_effect_soon` is renamed `effective_date_excuses_age`.
- `UNDATED_ALLOWED_SOURCES` is matched exactly: no case folding or trimming.
- The run summary gains `future` per source, and `items_stale`, `items_undated` and `items_future` under `intake`. `ingest_batch` returns `stale`, `undated` and `future` (0 for a duplicate, a conflict or an isolated test batch).
- Tests pin the run time (`now=`) wherever they feed dated fixtures, so they no longer depend on the day they run.

## Consequences
- A News Radar item more than 14 days old, dated more than 2 days ahead, or without a date stays out of the candidates. The radar prompt asks for items from the last 72 hours with a date, so a well-formed batch loses nothing.
- A radar item about a change that takes effect soon is still skipped as `stale` if its `published_at` is more than 14 days old. Only a direct source can bring in such an item.
- A direct-source item with no readable `published_at` is now skipped as `undated` even when it takes effect today, unless its source is on `UNDATED_ALLOWED_SOURCES`. A source that dates its items only by `effective_date` loses them, and the summary's `undated` count is the only sign. An old notice for a change more than 365 days ahead is skipped as `stale`. It can come in on a later run, once its effective date is within a year, if the source still lists it then.
- A skipped inbox item is not recorded as a candidate, so a re-delivered batch with a new batch id is checked again and skipped again.
- A batch re-sent under the same producer and batch id is never processed again. `ingest_batch` looks up `(producer, batch_id)` first. With the same payload hash it returns `duplicate_noop`; with a different hash it marks the stored batch `conflict` and returns. Neither path checks or inserts any item. An item skipped under these rules does not come back when the same batch is re-sent, even after the rules change.
- `app.admin_news_source_runs` (ADR-0050) shows none of the new counts. They are in the summary row's JSON and the printed line only. Addendum (#464): `items_stale`, `items_undated` and `items_future` are now columns of `app.admin_news_run_summaries` and fields of `newsroom_admin.Run`. The per-source `future` count is still not in any view.
- The backlog from the whitelisted HTML sources (#443) and the meaning of `published_at` for `clinicaltrials-gov` and journal online-first items are not changed here.
