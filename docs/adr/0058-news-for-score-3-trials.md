# ADR-0058: Score-3 trials and guidelines get an automatic news story

## Status
Accepted (2026-12-13). Amends ADR-0032 ("Automatic news keeps its own bar") and the news remark in ADR-0035.

## Context
The home page's 「更多消息」 list comes from `app.news`, which only `scripts/news_writer.py` fills after Paper Watch publishes. Under ADR-0032 a paper got a story only at score 4 or more with a major design (Phase 2/3, RCT, meta-analysis, guideline, pooled analysis), or at score 5.

From 2026-12-02 to 2026-12-12 every paper Paper Watch scanned scored 3 or less, so no story was written after 2026-12-01 although papers kept publishing every day. Among the score-3 papers in that window were a Phase 2 trial, an RCT, a JCOG pooled analysis and a national guideline: the kind of paper a reader of the news list expects to hear about. The owner chose to open news to these designs at score 3, but not to score-3 meta-analyses, which were about twice as many in the same window.

## Decision
- `news_writer.is_newsworthy` accepts a score-3 paper whose `studyType` contains one of `SCORE3_STUDY_TYPES`: `Phase 3`, `Phase 2`, `RCT`, `Guideline`, `Pooled analysis`. It is a substring match, as for `MAJOR_STUDY_TYPES`, so `Phase 2/3` and `Pooled analysis of RCTs` count and `Phase 1-2` does not. `Phase 2a (basket)` also counts, because it contains `Phase 2`; `Phase 1-2` has no `Phase 2` substring, which is why it stays out.
- Score-3 meta-analyses, cohorts and every other design still get no story. Score 4 still needs a major design (meta-analysis included); score 5 still gets a story whatever the design. Below 3 nothing changes.
- `MAX_STORIES_PER_RUN` stays 2 and `select_candidates` still orders by score first, so on a day with score-4 or score-5 papers a score-3 trial only gets a story if a slot is left.
- Stories are still written by the same prompt and pass the same `validate_story` checks; nothing about their review status changes.

## Consequences
- The news list moves on days when the best paper is a moderate-score trial. In the 2026-12-02 to 12-12 window this would have produced four stories instead of none.
- A story can now rest on a trial the classifier rated moderate (often small, single-centre or surrogate-endpoint). The story text says what the study is; it does not raise the paper's score.
- Papers already published before this change are not backfilled. Writing their stories means running `news_writer.py --only <id>` against production, which is a separate decision.
- `--only <id> ...` skips `is_newsworthy` for the named papers, because an operator naming a paper has already decided it deserves a story. An empty `--only` (no ids, or a blank id) is refused with exit code 2 instead of falling back to a scan of every paper (#517). A backfill therefore runs `--dry-run` with an explicit id list first, and writes only after a person has checked the drafted stories.
- `--dry-run` writes nothing, but it still reads the database and calls the LLM for every paper it drafts, so it costs money. That is another reason a backfill dry run names its ids instead of scanning.
- Withdrawn and backfill papers are never loaded, so `--only` cannot reach them. When an `--only` id matches no loaded paper (missing, withdrawn, backfill, or with leading or trailing spaces), `run()` lists it in the report's `unprocessed` key and prints a warning to stderr. The exit code stays 0 (#521).
