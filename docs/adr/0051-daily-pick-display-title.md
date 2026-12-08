# ADR-0051: A checked short Chinese display title for the daily pick headline

## Status
Proposed (2026-12-08). Extends ADR-0025 (paper summaries, numbers checked against the abstract), ADR-0031 (event-centric Newsroom) and ADR-0033/0034 (no manual review). The home page reads the daily pick since #415.

## Context
The big headline on the home page is the daily pick (`GET /daily-pick`, `apps/api/src/guthub_api/daily.py`). When the pick is a paper without a Chinese summary, its title is `regimen（journal year）`. On 2026-12-08 that was:

> First-line chemotherapy + panitumumab (n=76) vs cetuximab (n=80) vs bevacizumab (n=85), RAS-wt mCRC, 2016-2024（Oncol Res 2026）

This is raw English with three n counts, a year range and the journal, and it takes seven lines on a phone. The paper (`chiang-liver-limited`) has no `summary`, so the existing fallback to the summary title did not help. Legacy news stories and Newsroom events have Chinese headlines, but those can be long too.

A shorter title written by a model is a new place where a number, a recommendation or a journal name could appear that the item itself does not support. Entries are not reviewed by hand (ADR-0033), so the check has to be in code and has to run before anything is stored.

## Decision
- Column. `display_title text` on `app.papers`, `app.news` and `app.news_events`. It is nullable, with `check (display_title is null or char_length(display_title) between 1 and 30)`. Migration `20261208080000_display_title.sql` adds the columns and appends `display_title` as the last column of `app.public_papers`, `app.public_news` and `app.public_news_events` with `create or replace view`. Every existing column keeps its position, the filters and joins are copied from the latest definitions (`20261201030000_paper_backfill.sql`, `20261124010000_search_trgm.sql`, `20261208040000_news_event_hidden.sql`), and `security_invoker` stays where it was set. Nothing is dropped. Grants and RLS are unchanged.
- Rule check (`scripts/display_title.py`, `problems()`). A candidate is stored only if it passes all of these:
  - (a) every number in it appears in the item's own text, read as written with `paper_summary.numbers()` and `spelled()`, so 34.2 and 43.2 are different numbers;
  - (b) it contains none of 最佳, 建議使用, 首選, 優於所有, 必用, recommended or best, unless the item's text contains the same phrase (case-insensitive);
  - (c) no `n=` (case-insensitive, full-width `＝` and `Ｎ` included, via NFKC);
  - (d) no 19xx/20xx year, which also catches either end of a year range such as 2016-2024;
  - (e) not the item's journal, compared on letters and digits only and case-insensitively, so `ONCOL. RES.` matches `Oncol Res`;
  - (f) at most 30 code points after stripping;
  - (g) not empty, and it contains at least one Chinese character.
- Null on failure. If the model call fails, or any rule refuses the candidate, nothing is stored and `display_title` stays null. No deterministic shortening of the original title is ever stored. Each item gets one attempt; unlike the summaries, there is no second try that is told why the first was refused. The write is `update ... where id = %s and display_title is null`, so a stored title is never overwritten.
- What the model sees. Only public text: for a paper, its entry fields, its summary if present and its PubMed abstract; for a legacy story, its headline, dek, sections and the paper's bottom line; for an event, its current revision plus the evidence quotes of its claims and, in the pipeline, the re-fetched source text. The same text is what rule (a) and (b) check against. No patient data is involved.
- Where it is generated. Never at API request time.
  - Papers: `paper_summary.summarize_new`, which Paper Watch calls after publishing, now also calls `display_title.fill_new("paper", ids)` after the summaries, so a new summary is part of the input. It uses the same Claude call shape as the summary (`CLASSIFY_MODEL`, fallback beta, usage record).
  - Legacy news: `news_writer.write_news_for_new` calls `fill_new("news", ids)` for the stories it wrote.
  - Newsroom events: `draft_and_gate` takes an optional `title_caller`. In production `main()` passes the Anthropic draft caller with the same model. For every stored, non-held event it writes the title before the auto-publish step, so the revalidated page already has it. Its cost is added to the run's cost and the monthly budget, but it is not counted as a draft, so `MAX_DAILY_DRAFTS` still counts events.
  - Each hook catches its own failure. Publishing never waits on, or fails because of, a display title.
- Revisions. `apply_review_action(..., action="revise")` sets the event's `display_title` to null in the same update that switches the revision, because the old title was checked against the old text.
- Importer. `import_content.apply` upserts only the columns listed in `COLUMNS`. `display_title` is not listed, so the content writer neither overwrites nor clears it. Withdrawal sets only `withdrawn_at`.
- Backfill. The same migration sets `display_title = 'RAS 野生型肝轉移：panitumumab 轉化手術率最高'` for `chiang-liver-limited` where it is null. That title is exactly 30 characters, has no number, year, journal or listed phrase, and passes `problems()` (there is a test for it). For other existing rows, `python scripts/display_title.py [--kind paper news event] [--only ID ...] [--dry-run]` fills null titles with the same check. It has not been run against any database.
- API. `GET /daily-pick` keeps `pick.title` unchanged and adds two keys that are always present:
  - `display_title`: string or null, the stored checked title;
  - `journal`: string or null. For a paper this is its journal, for a legacy story its paper's journal, and for a Newsroom event the publisher of its first source (`sources->0->>'publisher'`, newest first, as the view orders them), which is a host name such as `www.nhi.gov.tw`.

  `contracts/openapi.yaml` lists both as required and nullable in `DailyPick`. The keys are snake_case as requested, while most other schemas use camelCase.

## Consequences
- The page can show a two-line Chinese headline without losing the original: `title` is still in every response, and the frontend falls back to it, truncated to two or three lines, when `display_title` is null.
- The check is deliberately blunt. A count such as "2000 位" is refused as a year. "best" is a substring match, so "best supportive care" in a candidate is refused unless the source has it. A journal named by a word that is not its stored abbreviation (for example "Lancet" for `Lancet Oncol`) is not caught by rule (e). Nothing checks that the characters are Traditional rather than Simplified.
- One attempt means some items stay null that a second try might have titled. That is the price of keeping it cheap and simple; the page still works.
- Each new paper, story and stored event costs one more short model call. In the Newsroom it is charged to the same monthly budget; in Paper Watch it is recorded by `USAGE` like the summaries.
- Events approved later by a maintainer, revised events and rows from before this change stay null until `scripts/display_title.py` is run for them. Nothing schedules that run.
- `journal` for events is a host name, not a journal. It is null when an event has no source.
- Adding two required keys to `DailyPick` changes the generated web types. `npm run contract:check` in `apps/web` fails until `api.generated.ts` is regenerated, and test fixtures that build a `DailyPick` by hand (`daily.test.ts`, `lead.test.ts`) need the two keys. That is left to the web change.
- None of the migrations has been run against a shared or production database. Locally they were applied to a separate, freshly migrated test database only.

## References
- ADR-0013 (numbers in the source), ADR-0025, ADR-0031, ADR-0033, ADR-0034, ADR-0049
- `scripts/display_title.py`, `scripts/paper_summary.py` (`summarize_new`), `scripts/news_writer.py` (`write_news_for_new`), `newsroom/pipeline.py` (`write_display_title`, `draft_and_gate`), `newsroom/publisher.py` (revise)
- `apps/api/src/guthub_api/daily.py`, `contracts/openapi.yaml` (`DailyPick`)
- `supabase/migrations/20261208080000_display_title.sql`
