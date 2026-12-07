# ADR-0048: Check Newsroom events for duplicates before publishing, and soft-hide events

## Status
Proposed (2026-12-08). Extends ADR-0031 (event-centric Newsroom) and ADR-0034 (AI-only approval). Builds on the story keys from #390.

## Context
Two events about the same story were published on 2026-12-05 (`2026-12-05-e84096b661` and `2026-12-05-5b083cef3a`). Reading the code turned up three gaps:

- Deduplication happened only at collection. `newsroom.story` folds two outlets into one candidate when both carry the same story key (DOI, NCT number, FDA application or drug code) or near-identical titles. `draft_and_gate` had no check of its own, so two candidates that collection did not tie together each became a published event.
- Story keys were often null. Since #390, `store_event` writes the candidate's key to `app.news_events.story_key`, and intake computes one with `event_story_key`, the same function the direct sources use. But `story_key()` returns `None` when a title has no DOI, NCT number, application number or code-shaped drug name (`ARR-217`). A generic drug name such as zanzalintinib gives no key. The production finding that all four published events have null keys fits this. It does not show that the write path was missing. Production was not queried for this change.
- Nothing could take an event off the site without withdrawing it. A withdrawal means "this was wrong" and appears in the corrections record (ADR-0045). A duplicate is not wrong, there is just one too many of it.

## Decision
- Pre-publish check. After an event passes the gate and before its row is written, `newsroom.duplicates.check_before_publish` compares the candidate with every event that is a draft, pending review or published (hidden or not, but not withdrawn) and whose published, first-published or created date falls within 14 days:
  - Same story key on both sides: `duplicate_story_key`.
  - A key missing on either side: the same drug set and the same category gives `duplicate_drug_event_type`. A partial drug overlap, more than one matching event, or a headline that `titles_similar` matches to one of the event's source titles gives `ambiguous_duplicate`. Two different keys are two different stories, and the fallback is not applied to them.
  - Drugs are code-shaped names (`extract_drug_codes`) plus generic names with common INN stems (-mab, -nib, -platin, -tecan, …). Brand names are not recognised.
  - Every match marks the candidate `held` with the reason code and the matched event ids. No event row is created and nothing is published. main has no admin review screen; `held` is the existing review state (also used for `held_classification`), and `app.admin_news_review_queue` stays as it is. The run summary logs the candidate's dedup key, the reason code and event ids, never titles or URLs.
  - `story_key()` itself is unchanged. Adding INN names to the key would merge two different trials of the same drug at collection without anyone seeing it. The coarser drug-and-category rule lives only in this check, where a match is held rather than merged.
- Story key on events. `store_event` takes the key from the same helper the check uses (`candidate_story_key`), so the next candidate of the story matches by key. A backfill migration copies the key from each event's candidate (joined on `dedup_key`) where the event's key is null. `story_key()` is Python and is not rewritten in SQL; events whose candidate has no key keep a null key, and the fallback covers them.
- Soft-hide. `app.news_events.hidden_at timestamptz` (null means shown). `app.public_news_events` adds `hidden_at is null`. `guthub_api` reads events only through that view (ADR-0021), so the one filter covers the API list and detail (404), search, the daily brief and pick (including `recent=true` and `latest_day`), LINE, push and semantic search. The web list, event pages, sitemap, RSS/Atom/JSON feeds and `search.json` read the API. The pipeline reads the table directly, so the duplicate check still sees hidden events. No admin UI is added. Hiding is done by migration or by SQL from the maintainer.
- The two duplicates. A separate data-only migration sets `hidden_at` on the two ids above. Nothing is deleted.

## Consequences
- A real follow-up story inside 14 days (an approval a week after a Fast Track for the same drug, both `regulatory`) is held when either side lacks a key, because the fallback compares drug and category, not milestone. Nothing publishes a held candidate later. Setting it back to `new` within the 14 days only gets it held again, so a wrong hold needs the maintainer. With ADR-0034 there is no reviewer on duty, so a wrong hold can sit unnoticed. The run summary's `held_duplicate` count is the only signal.
- The draft for a held candidate has already been paid for and is discarded. At `MAX_DAILY_DRAFTS = 3` this is at most a few cents a day.
- Title similarity in the fallback is English token overlap (`titles_similar`). Two outlets that word the same story differently and name no recognisable drug still get through, as before.
- `correction_target_path` still resolves a hidden event's path, as it does for withdrawn ones. A correction pointing at a hidden event links to a page that now returns 404.
- The hide migration hides both ids. If one of them was the original rather than the copy, that story disappears from the site until one row is set back to `hidden_at = null`. This should be confirmed against production before the migration is applied.
- Three migration files (`20261208030000_news_event_hidden.sql`, `20261208030100_news_event_story_key_backfill.sql`, `20261208030200_hide_duplicate_events_20261205.sql`). None has been run against any database; CI applies them to its own test database.

## References
- ADR-0021 (single content writer, API reads only public views), ADR-0031, ADR-0034, ADR-0045
- `newsroom/duplicates.py`, `newsroom/pipeline.py` (`draft_and_gate`, `store_event`), `newsroom/story.py`
