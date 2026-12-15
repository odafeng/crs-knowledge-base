# ADR-0050: Mail the admins when a Newsroom direct source goes quiet or keeps failing

## Status
Proposed (2026-12-08). Builds on ADR-0048 (run summary rows, the daily alert mail and `app.newsroom_alert_mail`) and ADR-0038 (direct sources). The migration drops and re-creates one CHECK constraint and needs the maintainer's OK before it runs in production.

- Update 2026-12-16 (#551): a stale finding for a feed whose last three listings were all filtered is logged as info (`filtered`) instead of mailed, and onclive, targetedonc and prnewswire-health get 21 days. Only those three sources can become info; for every other source an all-filtered streak stays a stale alert. See "Filtered, not stale (#551)" below.

## Context
The Newsroom polls eleven direct sources defined in `newsroom/sources.py`. Ten are enabled; `tw-nhi-tfda` is not polled, because the regulatory watch job writes its candidates. A source can break in two ways that ADR-0048's alerts miss:

- It answers, but nothing new comes through for days. A feed that moved, a parser that stopped matching, or a filter that drops everything all look like this. `no_source_items` stays quiet as long as any one source lists an item.
- Its fetch fails run after run. `app.news_source_registry.last_error_at` records the latest failure, but nobody reads it, and it does not say how many runs in a row failed.

Every pipeline run (07:30, 12:30 and 18:30 Taipei) already writes one `summary` row in `app.news_runs`. Its `sources` object holds, per polled source, `fetched` (0 or 1), `parsed`, `new`, `baseline` and `known`, as numbers only. That is enough history to answer both questions without a new counter. `guthub_api` has no privilege on `app.news_runs` or `app.news_source_registry`.

## Decision
- A new view, `app.admin_news_source_runs`, owned like `app.admin_news_run_summaries`, expands each summary row's `sources` into one row per source: run id, start, run status, `direct_setup_failed`, source id, `fetched` (boolean), `parsed_items`, `new_items`, `baseline_items`, `known_items`, and the source's name and type from the registry. A count reads as 0 unless it is a JSON number of at most nine digits, and keys that are not shaped like a source id are dropped, so a malformed row cannot make the view raise. The view carries no error text, title, URL or config. `guthub_api` gets `select` on it; `public`, `anon`, `authenticated` and `service_role` get nothing.
- The 07:30 `comment-digest` job calls `send_source_health_alerts` (`guthub_api.source_health`) after the reviewer alert. It flags a source for either reason:
  - Freshness: the Taipei date of the evaluation minus the Taipei date of the latest run in which the source had `new > 0` is larger than the source's expected interval. Only `new` counts; baseline items (a source's first poll) and items already known do not. A source that never had `new > 0` is measured from the first summary run that lists it, and its line says "自紀錄開始（date）起無新資料".
  - Liveness: the source's last three or more listings, counting back from its latest, all had `fetched = 0`.
- Expected intervals, in Taipei days. A source is flagged once the count is larger than this number:

  | Applies to | Days | Why |
  |---|---|---|
  | `news` (cancernetwork) | 3 | Trade news filtered to colorectal; several items a week is normal |
  | `press_release` | 3 | Type default; the only press release source has its own value |
  | onclive, targetedonc, prnewswire-health | 21 | General-oncology feeds kept only for colorectal items; most days have none (#551) |
  | `journal` (journals-online-first) | 7 | Colorectal research in eight journals, about weekly |
  | `trial_registry` (clinicaltrials-gov) | 7 | Substantive milestones among the 20 latest-updated colorectal studies |
  | `regulatory` | 7 | Type default; the only enabled regulatory source has its own value |
  | `society` (ascrs-escp, tw-crs-society) | 14 | Society news pages post a few times a month |
  | `guideline` | 30 | Type default; the only guideline source has its own value |
  | `fda-oncology` | 30 | Two FDA feeds kept only when an item names colorectal or anal cancer: a handful of approvals a year |
  | `eras-esge` | 60 | The ERAS guideline page gains a guideline a few times a year |
  | unknown type | 14 | A source the registry has no type for |

  These are starting values from what each source publishes, not from production history: summary rows only exist since 2026-12-08. They live in `DAYS_BY_TYPE` and `EXPECTED_DAYS` and should be tuned once a few weeks of rows exist.
- Liveness needs three failed listings in a row (`FAILURE_STREAK`), about one day at three runs a day. Only runs that list the source count. A run with no per-source entries (collection off, direct setup failed, a run that failed before collecting) and a run that never happened neither extend nor break a streak, because they say nothing about that source. `no_source_items` (ADR-0048) already mails a pipeline that fetched nothing for a day, setup failures included. A successful fetch ends the streak.
- The sources evaluated are the ones the latest run that listed any source polled. That is the collector's own list. The registry's `enabled` column is not used: `sync_source_registry` never updates it, so it can disagree with what the pipeline polls. A source switched off in code (`tw-nhi-tfda`) stops being listed and is named nowhere. The inbox (ChatGPT News Radar) is not a direct source and stays with `inbox_unprocessed`.
- Nothing is evaluated where the Newsroom has never run or its latest run says collection is off, as in ADR-0048.
- Repetition: one mail per Taipei day lists every flagged source, one line per check, for example `【續】cancernetwork: 仍無新資料，自 2026-12-03 起（5 天，預期 3 天內）` or `【新】fda-oncology: 連續 4 次抓取失敗，自 2026-12-07 12:30 起`. 【新】 means the same check did not hold at the same time the day before, recomputed from the same history, so no state is stored for it. No mail is sent when nothing is flagged. The mail is stored in `app.newsroom_alert_mail` under the alert id `source_health` before it is sent, and a retry sends the stored payload with the per-day Idempotency-Key `source-health/<day>`. Only today's stored mail is retried; the next day's evaluation replaces it.
- The mail holds source ids, Taipei dates and times, and numbers. A failed send is logged by HTTP status or exception type only and never raises into the job. Without a Resend key the job is a dry run that sends and stores nothing. It runs only where `COMMENT_DIGEST_ENABLED` deploys the job; there is no new flag.
- To load history, the job reads the last 60 days (`LOOKBACK`) row by row and reduces everything older to two dates per source: its first listing and its latest run with new data before the window. Freshness stays exact for a source quiet longer than that.
- Migration `20261208070000_newsroom_source_health_alerts.sql` creates the view and drops `newsroom_alert_mail_alert_id_check`, then re-creates it with `source_health` added, the same way `20261208050000` added `reviewer_auth_failures`. No table, column, view or row is dropped.

### Filtered, not stale (#551)
- onclive, targetedonc and prnewswire-health are general-oncology feeds that the pipeline keeps only for colorectal items. On most days none of their items is about colorectal cancer, so at 3 days they were flagged almost every morning while they worked. Their own interval in `EXPECTED_DAYS` is onclive, targetedonc and prnewswire-health: 21 days. cancernetwork and every other source keep their values.
- A freshness finding becomes the info kind `filtered` when the source's last three listings (`FAILURE_STREAK`) up to the evaluation time were all filtered. A listing is all filtered (`all_filtered`) when it fetched the source, `raw_items` is above 0, `parsed_items` is 0, `dropped` is not NULL, the dropped counts add up to `raw_items` exactly, and every reason with a count above 0 is a content rule (`CONTENT_RULES`: `not_crc`, `not_research`, `no_abstract`). `invalid` is not a content rule. Items that arrive without a title, an https link or a body point to a broken feed, so they keep the alert (ADR-0048, "Dropped counts"). Only onclive, targetedonc and prnewswire-health (`FILTERED_INFO_SOURCES`) can become info; for every other source, including cancernetwork and journals-online-first, an all-filtered streak stays a stale alert.
- A `filtered` finding is logged at info level and never mailed. It is not stored in `app.newsroom_alert_mail`, not counted in `sources_flagged`, and has no line in the mail; the log line holds the source id and numbers only. `send_source_health_alerts` returns its source ids under `info`, next to `flagged`. When real alerts exist, their mail is the same as it would be without the info findings. There is no low-priority mail (Paul's decision).
- Everything else follows the rules above: fewer than three listings, any of the three that is not all filtered, raw 0, NULL counts or rows from before #551, counts that do not add up, any invalid item. A fetch failure streak still alerts. A stale alert that was only info at the same time the day before is marked 【新】, since it was not mailed then.

## Consequences
- A source that breaks is named the next morning with its own line, instead of hiding behind the other sources' items.
- No new table, counter or secret. The streak and the "since" dates come from rows the pipeline already writes. The cost is a query over every summary row's sources once a day, about 30 view rows per day of history (ten sources, three runs).
- A source that is flagged stays in the mail every day until it recovers, marked 【續】. That is deliberate (a daily reminder while it is broken), but a threshold set too tight turns into daily noise. The intervals above are guesses until there is history to check them against.
- `new` is the only signal of fresh data. A source whose items are all matched to stories another source brought first (`known`) looks quiet. With three trade news sites covering the same stories, the later ones may be flagged even though they work. If that happens, raise their interval or count `known` as well.
- History starts on 2026-12-08, when summary rows began. Until a source has had its interval since then, it can only be flagged for failing, and a source that had new data before that date is reported as "since records began".
- A failure streak longer than 60 days is counted from the window's start, so the count in the mail is a lower bound. Such a source would have been mailed every day since its third failure.
- Runs without per-source entries do not count toward a streak, so a source can fail at 07:30, sit through two setup failures and fail again at 07:30 the next day, and the streak is 2, not 4. `no_source_items` covers the setup failures.
- "Once per Taipei day" has the same edge as ADR-0048: a manual rerun after midnight but before 07:30 can mail a second time about 17 hours after the first.
- The migration drops a constraint and re-creates it with one more allowed value. Nothing else in `app.newsroom_alert_mail` changes, but because it contains a DROP, it waits for the maintainer's OK before it runs in production.
- The view runs with its owner's rights. A key added to the summary row's per-source object stays private unless someone adds it to the view.
- A feed that is still fetched but whose colorectal items the filter stops recognising looks the same as a feed with no colorectal news: after 21 days it is only logged, not mailed. The info log line is the only trace, and nobody is paged for it.
- The 21 days also apply when those three feeds break in ways the counts do not show (for example, items that are all `known`). Such a stale alert now comes after 21 days instead of 3. Fetch failures are still mailed after three listings.
