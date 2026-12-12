# ADR-0057: Regulatory watch identifies itself and retries the same day at noon

## Status
Accepted (2026-12-12). Amends how the coverage watch (G5 #116, ADR-0037) reports an unreachable source. The 12:00 job needs a change to `.github/workflows/deploy.yml` that this change does not make.

## Context
`regulatory-watch` runs every day at 09:00 Asia/Taipei (scheduler `regulatory-watch-daily`, `--max-retries=0`). On 12/10, 12/11 and 12/12 it exited 1: the NHI drug list (`info.nhi.gov.tw`, E41001) closed the connection without a response (`http.client.RemoteDisconnected`) on all three attempts. The TFDA export answered normally. Each failure opened the "GutHub Cloud Run job failed" alert at about 09:07, which closed by itself at 09:12.

`fetch()` sent urllib's defaults: `User-Agent: Python-urllib/3.x` and no `Accept`. We suspect NHI blocks that agent or cloud addresses; we have not confirmed which.

The alert (`tools/setup_monitoring.py`, `JOB_ALERT`) is a metric condition on `run.googleapis.com/job/completed_execution_count` with `result="failed"`, grouped by `job_name`. It fires for any failed execution of any job. It does not read logs.

## Decision
- **Identify ourselves.** Every request from `fetch()`, including the rule PDFs that `run()` reads through the same function, sends `User-Agent: GutHub-regulatory-watch/1.0 (+https://guthub.tw)` and `Accept: text/csv, application/json, application/zip, application/pdf, */*;q=0.8`. These are the formats the sources return: CSV for the NHI list, a zip holding JSON for TFDA, PDF for the rules.
- **The 09:00 run defers a source failure.** With `--defer-source-failure`, an unreachable source is still skipped and the other source is still handled, but the run prints one JSON line `{"job": "regulatory-watch", "severity": "WARNING", "deferred": true, "failedSources": [...], "retryAt": "12:00 Asia/Taipei"}` and exits 0. Cloud Logging takes `severity` from the JSON.
- **A 12:00 run, every day, without the flag.** It is a second job, `regulatory-watch-retry`, with the same image and secrets, and its own scheduler `regulatory-watch-retry-noon` (`0 12 * * *`, Asia/Taipei). It runs whether or not 09:00 succeeded; nothing tells it how the morning went. If a source is down at 12:00 it exits 1. Cloud Scheduler could instead override the args of one job, but that needs `run.jobs.runWithOverrides`, which `roles/run.invoker` does not grant.
- **Alert when the 12:00 run fails.** The 09:00 execution succeeds when it defers, so `JOB_ALERT` sees nothing; a failed 12:00 execution is a failed execution of `regulatory-watch-retry` and fires the existing alert. That includes a day on which 09:00 succeeded and only 12:00 failed. `tools/setup_monitoring.py` is unchanged. A failure at 09:00 followed by success at 12:00 leaves only the WARNING line.
- **A reply that is not the NHI list counts as unreachable.** A reply without the `給付規定章節連結` column (a JSON error, an HTML page served with 200) or one that is not UTF-8 raises `SourceUnavailableError`, with or without the flag. So does a list with the column in which no row links a chapter: the column left empty, or a link format that `RULE` no longer matches. Otherwise every card's chapter would come out missing from the list and open an issue each. Column names are compared after `strip()`, and only as whole names: `" 給付規定章節連結 "` is the column, `給付規定章節連結備註` is not.
- **A reply that is not the TFDA export counts as unreachable.** A broken zip, an empty zip, bytes that are not UTF-8, text that is not JSON (an HTML page), JSON that is not a list of objects (`{}`, an error object), and a list that names no licence (`[]`, or records without `許可證字號`) raise `SourceUnavailableError`. Otherwise every card's licence would be reported as revoked or gone, or the run would crash on a `JSONDecodeError`.
- **The default is unchanged.** Without the flag (manual runs, and the 09:00 job until `deploy.yml` passes it) a failed source still exits 1. Otherwise a 09:00 failure would pass silently while no 12:00 job exists.
- **Running twice a day is idempotent with the existing state, no new marker.** The job keeps no state of its own: each run reloads the cards from the database.
  - A chapter applied at 09:00 has moved its rows to the new PDF (`nhi_auto_update._moved`, then `write`), so at 12:00 the card cites the current version, it is no longer a finding, and `apply` is not called again. The news candidate is only written inside `apply`, so it is not duplicated either.
  - A chapter not yet in effect (`NotYetEffectiveError`) raises nothing at either run.
  - Every issue is checked against all existing titles in any state, so a finding opened at 09:00 is not opened again at 12:00.
  - Tests run both schedules against one fake issue list and one fake card store that rewrites rows the way `write` does.

`deploy.yml` (not changed here; `.github/workflows/` needs someone with that permission): pass `--defer-source-failure` to `regulatory-watch`; deploy `regulatory-watch-retry` without it; create `regulatory-watch-retry-noon` at `0 12 * * *` Asia/Taipei. In staging both jobs keep `--dry-run`. The workflow deploys `regulatory-watch-retry` and its scheduler first and the flagged 09:00 job after it, both in one workflow PR and one deploy, after this change has been merged and deployed; a 09:00 job that defers with no 12:00 job behind it would hide a source outage. The PR description carries the exact diff.

## Consequences
- Until the `deploy.yml` change is applied and Deploy production runs, nothing changes for alerts: the 09:00 job runs without the flag and a source failure still alerts at 09:07. Only the new headers take effect.
- The headers are a guess. If NHI blocks cloud addresses rather than the agent, both runs keep failing and the alert fires at about 12:07 instead of 09:07. That is three hours later than today for a real outage.
- A source that is down at 09:00 and back by 12:00 is handled three hours late, with no alert. The only trace is the WARNING line.
- A source that answered at 09:00 and is down at 12:00 alerts, although the day's work was already done. We accept that page: the noon run cannot tell the two cases apart without state.
- An empty result is treated as an outage, not as news. If NHI ever really delisted every chapter, or TFDA every licence, the job would report the source as unavailable (and alert at 12:00) instead of opening issues. A partial loss is still reported per chapter or licence: a list that names some chapters but not a card's chapter, or an export missing one licence, still opens that issue, so a format change that breaks only some rows can still open false issues.
- A second job doubles the daily load on both sources when 09:00 fails, and adds a second daily run even when it succeeded: the NHI list is about 97 MB.
- Issue deduplication relies on `gh issue list --search`, which reads GitHub's search index. An issue created at 09:00 is indexed long before 12:00, but a run minutes after another could miss it and open a duplicate. Three hours apart, we accept that.
- The flag covers unreachable sources only. Any other error at 09:00 (a database error in `write`, a failing `gh`) still crashes the run and alerts at once. `write` runs in one transaction, so a chapter whose write failed is tried again whole at 12:00.
- `RETRY_AT` in the script names 12:00 in the warning. If the schedule in `deploy.yml` moves, the constant must move with it.
