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

## Addendum (2026-12-08, #439): hardening after the #435 review
Quincy's review of #435 found four low-severity gaps. Each one is closed below. Where this section disagrees with the Decision above, this section wins. No migration was needed, and `apps/web` is unchanged: the home page still renders `display_title` as plain text.

### 1. Rewritten numbers, synonyms and split keywords
Before this change, the rules compared text after NFKC only. Chinese numerals, synonyms, Simplified forms, `n:` and a space or zero-width character inside a keyword all got through. `problems()` now normalises the candidate and the source text the same way before it compares them:
- Folding. NFKC, casefold, format characters (Unicode Cf: zero-width, bidi) removed, and controls and line breaks turned into spaces, so the lines of the source text stay apart.
- Chinese numerals become Arabic before rules (a) and (d) run. A run of two or more numerals (四十三, 二〇二六, 兩千, read digit by digit when it has no 十/百/千/萬), 百分之… and …點… count as numbers. So do X成 and 2成, which become X×10, so 兩成 is 20. A single numeral counts only before a counting word (成, 位, 例, 人, 名, 年, 月, 倍, 次, 歲, 週, 天, 組, 項, %, 趴 and a few more). That keeps 一線, 一致, 進一步, 單一, 第一 and 三期 as words. 十二指腸, 萬一, 千萬 and 一一 are masked so they never count as numbers.
- A number matches by value, whichever form the candidate or the source uses. 四十三% in a title is allowed when the source has 43%, and the reverse also holds. This follows the existing `spelled()` rule, which already lets "Twenty-eight" in an abstract allow 28.
- Rule (b) also covers 推薦, 優先, 第一選擇 and 應使用, plus the Simplified forms 建议使用, 首选, 优于所有, 推荐, 优先, 第一选择 and 应使用 (最佳 and 必用 are written the same in both scripts). Chinese phrases are compared after all whitespace has been removed from both sides, so 最 佳 and 建議　使用 are caught. English phrases keep their spaces, so "lab estimate" does not contain "best". A phrase is still allowed when the source has the same phrase after the same normalisation. A Simplified phrase needs the Simplified phrase in the source: the title should be Traditional Chinese anyway.
- Rule (c) is checked on text with all whitespace removed and also catches `n:` and `n：`. A new rule refuses a sample-size label followed by a number: 收案(人)數, 收案, 納入, 樣本數, 病例數, 個案數, 受試者 and 例數 (and their Simplified forms), as in 收案數 241 位 or 納入兩百四十一位. A count that has only a unit, such as "8 位 irAE", is still allowed when its number is in the source. It is as often a result as a sample size, and a deterministic rule cannot tell the two apart.

Trade-offs. A false conversion only makes a candidate fail; the page then shows the original title. In the other direction, a false conversion in the source can allow a number. That is the same kind of looseness `numbers()` already has, where "CA19-9" in a source allows 19 and 9. The numeral and counting-word lists are hand-written and will miss some forms, such as financial numerals (壹, 貳) and 七成五, which is read as 70 followed by a lone 五. Refusing 納入 + number also refused "納入 3 項試驗"; since the #447 item 8 addendum below, a count of trials or studies passes when its number is in the source.

### 2. Markup, links and hidden characters
`problems()` refuses `<`, `>`, `://` and `www.` (after NFKC, so full-width ＜ and ｗｗｗ． are caught). It also refuses any character in Unicode categories Cc and Cf (newline, tab, zero-width characters, bidi controls such as U+202E), and the line and paragraph separators Zl and Zp, since those also break a line. A full-width space (Zs) is still allowed. The prompt now tells the model to write one plain line.

### 3. Race between reading an event and writing its title
The backfill reads `r.id as revision_id` with the event. `store()` adds `and current_revision_id = %s` for events and raises if an event is written without a revision. A revise in between moves `current_revision_id` and clears `display_title`, so the title written for the old text no longer matches the WHERE clause. The row is reported as skipped and picked up on the next run.

The Newsroom hook (`write_display_title`) had the same race. Between `store_event` and the title write there is one model call, and a maintainer can revise the event in that window. The hook now pins the write to the event's revision 1, the revision `store_event` wrote from this draft, so a revise in between also leaves it null.

Papers and legacy stories have no revision id. A backfill that reads a paper, then sees an import change it, can still write a title for the old text. This is left as it is: the backfill is run by hand, and Paper Watch runs `fill_new` in the same job, after its own import.

### 4. Stale titles after a content update
This replaces the Decision's "Importer" bullet. `import_content.DISPLAY_TITLE_SOURCES` lists the columns a title is written from, as read by `paper_text()` and `news_text()`:
- papers: regimen, study_type, n, endpoint, result, bottom_line, journal, year, summary and doi (the key the abstract is fetched by);
- news: paper_id, headline, dek, key and body.

The upsert adds `display_title = case when (old source columns) is distinct from (incoming ones) then null else display_title end` to its SET list. SET reads the old row, so the comparison is between the text the title was written from and the new text. The upsert's existing `where (...) is distinct from (...)` is unchanged, so an unchanged row is not touched. A change to some other column (detail_html, review status) keeps the title. A story's title also reads its paper's bottom line and journal. When either one changes, the same transaction clears the titles of that paper's stories. `sanitize_existing()`, the plain-text cleanup, does the same: it clears a paper's title when it rewrites one of the paper's source columns (not when it only cleans detail_html), and clears its stories' titles when it rewrites bottom_line or journal.

A test checks this list against `paper_text()` and `news_text()` field by field, so adding a field to either one without adding it here fails CI. The importer keeps its own copy because it runs from the repository root without `scripts/` on the path.

Not covered: writers outside `import_content.py`. No other code path updates these columns of an existing paper or story today. A database trigger would cover future writers too, but it would need a migration, and this change avoids one.

## Addendum (2026-12-08, #447 review items 2, 5 and 6): numeral characters, shares and odd characters
Quincy's review of #447 listed eight low-severity items, and Paul decided to handle all of them in one follow-up PR. This section covers items 2, 5 and 6. Where it disagrees with the sections above, this section wins. There is no migration, and `apps/web` is unchanged.

### Numeral characters the conversion does not read (item 2)
廿, 卅, 卌, the financial numerals (壹 貳 參 叁 肆 伍 陸 柒 捌 玖 拾 佰 仟), 億 and their Simplified forms got past both the numbers rule and the year rule: 貳零貳陸年, 壹拾參趴 and 共參位 were all accepted. The conversion table is not extended to cover them. Instead, a title is refused when it uses one of them as a quantity that the source text does not have. A numeral character is any character with a Unicode numeric value except a digit, so it also covers the Roman numerals Ⅰ to Ⅻ and ⅰ to ⅻ (see the PR #450 addendum below for how they survive NFKC). A title is refused in exactly two cases:
- a run of two or more numeral characters, at least one of them one the conversion does not read (壹拾參, 貳零貳陸, 三億), that is not also a run in the source text;
- one such character standing alone right before a unit (參位, 廿天, Ⅻ位), when the source does not have the same character and unit.

The units are the counting words below (成, 位, 例, 人, 名, 年, 月, 倍, 次, 歲, 週, 天, 項, 種, 級, 家, 所 …, %, 趴) plus 分, 個 (个) and the full-width ％. Before either check, whatever stands between a numeral and the numeral or unit after it is removed: whitespace (NBSP and the full-width space are spaces after NFKC), line breaks, the middle dots ·, ・ and ‧, and combining marks (Mn and Me, which include the variation selector U+FE0F and the grapheme joiner U+034F). Zero-width characters, the word joiner, the soft hyphen and bidi controls are format characters, which folding has already removed. So 參 位, 參·位 and 參 + U+FE0F + 位 are all 參位. The same removal happens before the conversion, so 三·成 is 30, and 兩 倍 and 十 例 are 2 and 10.

A numeral character alone and not before a unit is a word or a name, and passes: 北京, 陸續, 參與, 壹. Digits are left to rule (a), which compares them by value. The characters the conversion already reads (〇 零 一 二 兩 两 三 四 五 六 七 八 九 十 百 千 萬 万) are left to the conversion. After it they are either numbers or words such as 一線, 第一, 三期, 進一步 and 十二指腸, and those words still pass. The wider unit list does not apply to them, so 十分 ("very") and 一個 ("a") stay words.

An Arabic number followed by 萬 or 億 is multiplied out before the comparison, so 3萬 is 30000 and 1.2萬 is 12000. When the source has only 3, a title with 3萬 is refused. When the source has 30000 or 3萬, it passes. The same happens after a converted Chinese number, so 二十億 is 2000000000 and not 20 followed by a word.

Trade-offs. A numeral character used as a quantity before a word that is not in the unit list (壹元, 參篇) is not refused. A run is compared whole, so a source with 壹拾參 does not allow 壹拾, and a source that has 參 only in 參與 no longer allows 共參位. Grade written with a Roman numeral (Ⅲ級) is refused when the source writes "grade 3", and the page shows the original title. Roman numerals typed as letters (XII 位) are ordinary letters and pass.

### Shares and counts with no number in them (item 5)
一半, 過半 (过半), 近半 and any X分之Y such as 二分之一 or 三分之一 are refused unless the source has the same wording. They are compared with whitespace removed, and X分之Y after numeral conversion, so 十二分之一 in a title matches 十二分之一 in the source. 百分之… is still a percentage and is compared by value. A lone 半, as in 半年, is not refused.

The counting words now also include 種, 級, 隻, 家, 所, 條, 顆 and 件, plus the Simplified 种, 级, 条 and 颗, so 七種, 五級 and 七家 count as numbers. 只 (Simplified 隻) is left out because it also means "only".

Trade-offs. A single numeral before one of these words is now a number, so 三種藥物 needs 3 in the source. 一種 ("a kind of") and 一級預防, 二級預防 and 三級預防 (primary, secondary and tertiary prevention), with their Simplified forms, are masked like 十二指腸 and pass. 三級醫院 (tertiary hospital) and 二級併發症 are still refused when the source has neither that number nor the same Chinese wording, for example when the source is an English abstract. Roman numerals are covered by the numeral-character rule above; Ⅳ期 passes because 期 is not a unit.

### Private-use, unassigned and blank characters, and stacked marks (item 6)
The hidden-character rule now also covers Unicode categories Co (private use, such as U+E000) and Cn (unassigned, such as U+0378). They are reported under the same finding as control and format characters. A separate finding refuses characters that render as blank space: the Hangul fillers U+3164, U+FFA0, U+115F and U+1160, the braille blank U+2800 and the object replacement character U+FFFC. A run of more than two combining marks (category Mn) is refused as well. Twenty marks stacked on one letter fit in 30 code points but spill over the lines around them. The full-width space U+3000 is still allowed.

Trade-off. What counts as unassigned depends on the Unicode version of the Python that runs the check (CI uses Python 3.12). A character assigned in a later Unicode version is treated as unassigned and refused.

## Addendum (2026-12-08, #447 review items 3 and 4, Codex P2 on #447): split wording and sample-size labels
This section covers items 3 and 4 of Quincy's review of #447, plus a regression that Codex found in #447. Where it disagrees with the sections above, this section wins. There is no migration, and `apps/web` is unchanged.

### Recommendation wording split by punctuation or combining marks (item 3)
Rule (b) used to remove only whitespace from Chinese phrases. 推·薦, 推-薦, 推。薦 and 推_薦 got through, and so did 推 followed by U+FE0F (a variation selector) or U+0301 (a combining accent) and then 薦. The title and the source text are now prepared the same way. Each is folded and decomposed (NFD), combining marks (Unicode Mn and Me) are dropped, and every other run of non-alphanumeric characters becomes one space. Chinese phrases are then compared with those spaces removed, as `_compact()` does for journal names. English phrases keep the spaces, so lab-estimate and lab.estimate are still two words and do not contain "best". Because of the decomposition, b + e + U+0301 + st, which NFKC turns into "bést", is read as "best".

The list now also has 最優, 首要, 標準治療 and "preferred", plus the Simplified forms 最优 and 标准治疗 (首要 is written the same in both scripts).

Trade-offs. Removing punctuation can join the end of one clause to the start of the next. 安全性優，先前研究… reads as 優先 and is refused, and the same join in a source can allow a phrase. 首要 and 標準治療 were on the list here, but they are part of 首要終點 (primary endpoint) and 對比標準治療 (versus standard of care), which titles need, so the PR #450 addendum below removed them. The other synonyms the review listed (最好, 最理想, 宜使用, 應該使用, 建議採用, 金標準, optimal, superior) are refused since that addendum. Cyrillic or Greek look-alike letters (the Cyrillic о, е or а in "optimal", the е in bеst) still get through; that bypass is an observation item in #443 and is not handled here.

### Sample-size labels (item 4) and the boundary before n (Codex P2)
#439 checked rule (c) on text with all whitespace removed. That also removed the boundary in front of n. mCRC n=241 was read as mcrcn=241, the `(?<![a-z])` lookbehind saw the c, and the title passed, although it had been refused before #439. Rule (c) now runs on folded text with its whitespace kept, and the pattern allows whitespace inside the label: `(?<![a-z])n\s*[=:為为是]`. n = 241, n ＝ 241 and ｎ：241 are still caught (via NFKC), and n 為 241 and n 是 241 are now caught too. A word that ends in n, such as "regimen 為主" or "Conversion 是", is not the label.

The case-count rule also refuses 樣本 (样本) followed by a number, as in 樣本 241. 樣本 without a number, as in 樣本外驗證, is allowed.

The review also suggested adding n為 to the case-count list; it is not there. That list is matched with whitespace removed and has no boundary, so it would refuse "regimen 為 3". Rule (c) already refuses n 為 241, and it keeps the boundary.

Trade-off. Folding removes a zero-width character between a word and n, so mCRC + U+200B + n=241 becomes mcrcn=241, which rule (c) misses. The title is still refused, because the hidden-character rule catches the U+200B.

## Addendum (2026-12-08, #447 review items 7 and 8): store failures, the --redo gap and three false refusals
This section covers items 7 and 8 of Quincy's review of #447. Where it disagrees with the sections above, this section wins. There is no migration, and `apps/web` is unchanged.

### Store failures in the Newsroom hook (item 7)
`write_display_title` set `stored = False` on any exception from the revision lookup or the write and logged nothing, so a failed write looked the same as a refused candidate. It now prints `display title not stored: <exception type>`. Only the type is printed, because the message could quote the title or the row. One test makes the store raise and checks that the line has the type and nothing from the message. Another covers an event whose revision 1 cannot be found: `store()` is not called and nothing is printed. If the `revision is not None` guard is removed, `revision[0]` raises, the failure line is printed and that test fails. Before, the same mutation passed every test.

Papers and legacy stories still have no revision id, so the race described in section 3 of the #439 addendum stays open for them. It is tracked in #443.

### Operations: `paper_summary.py --redo` clears display titles (item 7)
`summary` is one of the columns a paper's title is written from (section 4 of the #439 addendum). `python scripts/paper_summary.py --redo` rewrites summaries through the importer, so it sets `display_title` to null for every paper whose summary it changes. Nothing writes the title again: `run()` does not call `fill_new`, and only `summarize_new` (Paper Watch) does. Until someone acts, the home page shows the original title for those papers. After a `--redo` run, run `python scripts/display_title.py --kind paper --only <the same IDs>`, with `--dry-run` first to see the candidates. The note is kept here because the repository has no runbook for Paper Watch or the summaries; `docs/runbook-cutover.md` covers only the cutover.

### Journal names that are also ordinary words (item 8)
Rule (e) compared the journal with the title on letters and digits only, as a substring. For a paper in `Cancer`, `Gut` or `Surgery`, every title that used that English word was refused, and `Gutenberg` counted as `Gut`. The journal's words are now matched whole. No letter may come right before or after them, and any punctuation, or none, may come between them. `ONCOL. RES.`, `Oncol-Res` and `OncolRes` still match `Oncol Res`; `Oncol Research` does not.

A journal whose name is one English word (Cancer, Gut, Surgery, Lancet, and acronyms such as JAMA) has one more condition. The word in a title counts as the journal only when either:
- the title marks it as a journal: 期刊, 雜誌, "journal", a 19xx/20xx year or a volume such as `75(3)` or `75:` follows it; 刊於, 刊登於, 發表於, 登上 or "published in" comes before it; or it is set in 《》; or
- the item's text never uses the word outside its `journal:` entry line.

For a paper in `Cancer` whose bottom line says "cancer screening", `Cancer 篩檢` passes, while `Cancer 期刊：…`, `《Cancer》：…` and `Gut 2026;75:123` are refused. A journal of several words, or one not written in Latin letters, is refused whenever its words appear, as before.

Trade-offs. When the source uses the word and the title names the journal without any of the markers (`Cancer 研究顯示…`), the title passes. We accept that: the rule exists to keep citations out of the headline, and a bare word that the source also uses as a word adds nothing the source does not say. The journal line is recognised by its `journal:` prefix, the format `paper_summary.entry_text()` writes. If that format changes, the line will count as ordinary use and the rule becomes looser for one-word journals. Legacy stories and events have no such line in their text.

### Best supportive care (item 8)
最佳支持療法, 最佳支持治療, 最佳支持性治療, 最佳支持照護, 最佳支持性照護, their Simplified forms and "best supportive care" name a comparator arm. They do not recommend anything. Both the title and the source have them masked before rule (b) runs. A title with one of them now passes, and a source with one of them no longer allows 最佳 or "best" on its own: 最佳治療 and 最佳選擇 are refused even when the source compares against best supportive care. This replaces the sentence in Consequences that says "best supportive care" is refused. 優先處理, also listed in item 8, is still refused.

### Trial counts after 納入 (item 8)
The case-count rule no longer refuses a number after a label when the number counts studies: the number, then optionally 項, 篇, 個 or 份, then optionally 隨機 and 對照, then 試驗, 研究, 文獻, trial(s), study, studies or RCT(s). 納入 3 項試驗的統合分析 and 納入三項試驗 pass when the source has 3, because rule (a) still checks the number. 納入 241 位病人, 納入 241 例 and 納入兩百四十一位 are still refused. The trade-off sentence in section 1 of the #439 addendum has been updated to match.

Trade-offs. The exception applies to every label in the list, not only 納入, so 收案 3 項研究 passes too. A count of studies with a word the list lacks, such as 納入 3 個資料庫, is still refused.

## Addendum (2026-12-08, display title coverage): one retry, and a count of items left without a title
On a 390px-wide phone the headline fits in two lines only when it has a `display_title`. Without one, the page falls back to the original title. Paul decided to raise how many items get a title without loosening the check. This section replaces "Each item gets one attempt" in the Decision's "Null on failure" bullet and the "One attempt" sentence in Consequences. There is no migration, and `apps/web` and the workflows are unchanged.

### One retry, told the rules
`generate()` now works like `paper_summary.draft()`. When `problems()` refuses the first candidate, or the check itself raises, the model is asked once more. The second prompt is the first prompt plus a list of the rules that refused it. The list carries rule names only, each finding cut at its first colon: `contains n=`, `numbers not in the source`, `control or format characters`. The journal finding becomes `contains the journal`. Neither the refused title nor the numbers, words, code points or journal name a finding quotes is sent back. The second candidate goes through the same `problems()` with the same sources. A third call never happens. A call that raises is not retried, because a model or network failure is not something the rule list can fix. When both candidates are refused, `generate()` returns None with the second candidate's findings.

Both paths get the retry, because both go through `generate()`: the backfill (`fill`, and `fill_new` through it, so Paper Watch too) and the Newsroom hook (`write_display_title`).

### Null and a counter on failure
When the retry is refused too, nothing changes for the item. The paper or story stays published, and the Newsroom event is stored and published or kept as a draft exactly as before. Its `display_title` stays null. A refused candidate is never stored.

The count is called `no_valid_short_title`:
- Newsroom: `draft_and_gate` adds 1 to `counts["no_valid_short_title"]` for each stored event that ends without a title, once per event however many calls it took. `run_summary()` writes it into the `draft` block, wrapped in `_count()`, so it reaches the log line and the `app.news_runs` summary row like the other ADR-0048 counts. It also counts the rare event whose title passed but was not written (a store failure, which is logged by type, or a revise during the call). So the number is how many events from this run have no short title, which is what matters for the headline.
- Backfill: `fill()` returns `no_valid_short_title` with its report, counting the rows whose candidate was refused after the retry or whose call failed. `fill_new` prints it with the report. `scripts/display_title.py` ends with one line holding only the total, `{"job": "display-title", "no_valid_short_title": N}`.

Neither path logs the title or the findings for this count. The backfill's `skipped` map keeps the findings per id, as it did before.

### How the daily check reads it
The daily check is the comment-digest job. `apps/api/src/guthub_api/newsroom_admin.py` reads `app.admin_news_run_summaries`, and that view (migration `20261208030000_newsroom_run_summary_alerts.sql`) names its columns one by one. The new key is in `app.news_runs.summary`, at `summary -> 'draft' ->> 'no_valid_short_title'`, but the view does not expose it yet and no alert uses it. Exposing it means replacing the view in a migration and adding a field to `Run`. That is left to a follow-up. Until then, the number is in the run's log line and can be read from the summary row directly.

Addendum (2026-12-26, #451): migration `20261226020000_admin_news_run_summaries_no_valid_short_title.sql` appends the count to the view as an integer column, and `Run` now has the field; still no alert uses it.

### Cost
At most one more call per item, and only when the first candidate is refused. The retry prompt is the first prompt plus a few short rule names. In the Newsroom both calls go through the charged title caller, so both count toward the run's cost and the monthly budget, and neither counts as a draft. `write_display_title` returns the cost of both. In Paper Watch both are recorded by `USAGE`.

Trade-offs. A refused first try now costs a second call, and some items still end up with no title. The retry prompt does not show the model what it wrote, only which rules it broke. A model that does not see its own mistake may repeat it, but nothing from the refused title goes back out. The count does not tell a refused candidate from a failed call or write. For that, the backfill's `skipped` map and the Newsroom's store-failure log line are still there.

### When there is no title caller
`draft_and_gate` writes a title, and counts `no_valid_short_title`, only when it is given a `title_caller`. When `title_caller is None` (tests and callers that do not ask for titles), no title is attempted and `no_valid_short_title` is not counted, so the key is absent from `counts` and `run_summary()` reports 0. The count means "a title was attempted and none was stored", not "this event has no title".

## Addendum (2026-12-08, PR #450 follow-up): narrower numeral rule, more recommendation words, display width
This section follows Quincy's offline probe of PR #450 and two decisions by Paul. Where it disagrees with the sections above, this section wins. There is no migration and no change to the database, `apps/web` or the workflows. Titles already stored are not touched; the next pipeline run writes new items under these rules.

### Numeral characters
The numeral-character rule from the #447 item 2 section refused any such character missing from the source, so 北京, 陸續 and 參與 were refused against an English abstract. It now refuses a run of two or more, or a single one before a unit. The rule, the unit list and the characters removed between a numeral and its unit are described in that section, which has been rewritten to match.

Roman numerals. NFKC turns Ⅻ into the letters XII, so "Ⅻ 位" passed. There were two possible fixes: run the same check on the source as well, or add Ⅰ to Ⅻ and ⅰ to ⅻ to the numeral characters. Paul chose the second. The first would not have caught this case: the title side never saw a numeral at all. The numeral check now folds the text with the Roman numerals cut out first and put back afterwards, so they reach it as single numeral characters. Every other rule still sees XII.

### Recommendation words
- Removed: 首要 and 標準治療 (and 标准治疗). 首要終點, 對比標準治療 and 標準治療 on its own now pass.
- Added: 最好, 最理想, 宜使用, 應該使用, 建議採用 and 金標準, the Simplified 应该使用, 建议采用 and 金标准, and the English optimal, optimally, superior and superiorly. Chinese phrases get the same treatment as the rest of the list: punctuation, NBSP and combining marks are removed before the comparison, so 最-好, 最·好, 最 + U+FE0F + 好, 最_好, 金-標準 and 建議—採用 are refused.
- English phrases are matched as whole words. NFKC, casefolding and dropping combining marks come first, then no Latin letter or digit may stand right before or after the phrase. Chinese next to it counts as a boundary, so 為optimal一線 is refused. suboptimal, bestow and bestseller pass. An English phrase is looked for twice: once with every run of non-alphanumeric characters made one space ("best option"), and once with punctuation removed but spaces kept, so "opti-mal" is "optimal" while "lab-estimate" becomes "labestimate", where "best" is not a whole word. Full-width ｏｐｔｉｍａｌ and opti + U+0301 + mal are refused too.
- optimally and superiorly are phrases of their own. Quincy's probe expected "optimal" to be refused inside "optimally". With whole-word matching it is not, but optimally is refused as itself, and suboptimal passes, as Paul asked.
- The best supportive care mask is unchanged and still applies to both forms of the text.

Trade-offs. 最好 is also part of 最好發 ("most often occurs in"), and "superior" is also anatomy (superior rectal artery). When the source does not use the same word, such a title is refused and the page shows the original title. Look-alike letters from other scripts are not handled (#443).

### Hidden characters and the backfill log
U+17B4 and U+17B5 (the Khmer inherent vowels) and U+034F (the combining grapheme joiner) render as nothing but are combining marks, not format characters. They are now refused under the same finding as control and format characters. `fill_new` printed the exception message when Paper Watch's title step failed. It now prints the type only, as the Newsroom hook does, because the message can quote a connection string or the item's text.

### Display width 22 and 30 code points
The length limit now lives in the backend only, which both generates and checks the title. A title must pass both of these limits:
- at most 30 code points, the same count as the column's `char_length` check;
- display width at most 22, which is two lines of the headline on a phone. `width()` drops the characters the hidden and blank rules refuse and measures every other character as written; it does not apply NFKC to the title first. A character counts 0 if it is Mn or Cf, 1 if its `unicodedata.east_asian_width` is W or F (CJK, full-width forms, most emoji), and 0.5 otherwise. NFKC is used only as an upper bound: when a character's NFKC expansion adds up to more, that sum is used, so ™ (TM) counts 1 and ㈱ ((株)) counts 2. There is no hand-kept table. A full-width colon, comma or parenthesis counts 1, and so does a full-width letter. An emoji that Unicode marks as narrow, such as ❤ (U+2764), counts 0.5 on its own. Followed by U+FE0F, as an emoji presentation sequence (❤️), the pair counts 1. (Changed in the PR #450 review; see the addendum below. Before that, `width()` applied NFKC first and a full-width colon counted 0.5.)

`problems()` checks the two limits first. A title over either one is refused for that alone, before any other rule reads it, so an overlong candidate never reaches the patterns. The quantifiers in the fraction pattern are capped at 20 as well. This replaces rule (f) of the Decision.

A title over either limit is not cut and gets no "…":
1. The candidate is rewritten once, the retry prompt naming the limit. This is the same single retry as for any other rule, not an extra one. The width finding goes into the prompt as the fixed name `display width more than 22`, without the measured width.
2. If the rewrite is still too long, the item's original title is used instead, the title the page shows when there is no display title. For a paper that is its summary title when it has a summary with a takeaway, otherwise "regimen（journal year）". For a legacy story or an event it is the headline. This mirrors `_paper_copy()` in `apps/api/src/guthub_api/daily.py`.
3. The original title goes through the same `problems()`, so both limits and every other rule apply. If it fails, nothing is stored and `no_valid_short_title` counts the item.

A rewrite refused for a different rule still leaves the title null; the original title stands in only for a length failure. An original title that is stored counts as a title: it is in `written` and not in `no_valid_short_title`.

Trade-offs. Running the whole check on the original title, not only the two limits, means a paper's "regimen（journal year）" is never stored, because it has a year. The page shows that same title when the column is null, so nothing visible is lost, and the column keeps holding only checked titles. An English candidate narrow enough for width 22 but over 30 code points takes the same path and is never written. The width counts what Unicode says, not what a given phone font draws, so a title of width 22 can still wrap onto a third line on some devices.

## Addendum (2026-12-08, PR #450 review): width per character, mixed-unit quantities

### Display width per original character
Quincy found that applying NFKC before counting made full-width punctuation 0.5 wide. A title of 21 CJK characters and two full-width commas measured 22 and passed, though it takes 23 on the page. `width()` now measures each character as written, as described in the display width section above. The change can only raise a width, never lower it. The two limits, the single rewrite, the fallback to the original title and the null when that fails are unchanged.

### Mixed-unit quantities (Codex P2)
An Arabic number before 萬 or 億 was expanded on its own, and the digits after it were left in place. 1萬2000 became 10000 followed by 2000, which reads as 100002000. A title with that invented number passed against a source that said 1萬2000, while the correct 12000 was refused. Now an Arabic number before 萬 or 億 is read together with any digits and numeral characters that follow it with nothing in between.

Read:
- after 萬, a section of four digits, or digits with 千, 百 and 十 in that order: 1萬2000 and 1萬2千 are 12000, 1萬0500 is 10500, 3萬5千 is 35000, 1萬5千5百 is 15500;
- after 億, a count of 萬 written as one to four digits or with 千, 百 and 十, then optionally a section as above: 1億2000萬 and 1億2千萬 are 120000000, 1億200萬 is 102000000, 1億2000萬3000 is 120003000.

3萬, 1.2萬, 2億 and 一萬二千 read as they did before.

Not read:
- a section of fewer than four digits with no unit after 萬. Speech uses 1萬2 and 3萬5 for 12000 and 35000, so 1萬200 is not read as 10200 either;
- a decimal followed by more digits (1.2萬3000);
- digits after 億 with no 萬 (1億2000);
- units out of order or repeated (2000萬1億, 1萬2萬);
- Arabic digits mixed with Chinese numerals (1萬二千).

The value of such a quantity is not guessed. In a title it is refused as "numbers not in the source", even when the source writes it the same way. In the source it supplies no number.

Trade-offs. A title that copies an unread quantity word for word from its source is refused, so the page shows the original title. A Chinese number before 億 followed by more (二十億五千萬) is not read either: the conversion makes it 20億 followed by 50000000. A space between 萬 and the digits (1萬 2000) still makes two numbers, 10000 and 2000. Each has to be in the source, so the space cannot produce an invented number. An Arabic digit right before 千 or 百 with no 萬 (2千人) was outside this change and was read as 2 followed by 1000; the #458 addendum below closes that gap.

## References
- ADR-0013 (numbers in the source), ADR-0025, ADR-0031, ADR-0033, ADR-0034, ADR-0049
- `scripts/display_title.py`, `scripts/paper_summary.py` (`summarize_new`), `scripts/news_writer.py` (`write_news_for_new`), `newsroom/pipeline.py` (`write_display_title`, `draft_and_gate`), `newsroom/publisher.py` (revise)
- `apps/api/src/guthub_api/daily.py`, `contracts/openapi.yaml` (`DailyPick`)
- `supabase/migrations/20261208080000_display_title.sql`

## Addendum (2026-12-19, #458): an Arabic digit before 千, 百 or 十 with no 萬 or 億
Before, "2千人" became 21000 and "3百人" 3100: the digit stayed as it was and the lone 千 or 百 was read as 1000 or 100. The
maintainer's decision on #458 is to read the plain forms by value and refuse the ambiguous ones.
- Read: one digit before each of 千, 百 and 十, in that order, with nothing after the last unit: 2千 is 2000, 3百 is 300,
  5千3百 is 5300, 2千3百5十 is 2350. It is read before the 千萬 ("by all means") word rule and before lone Chinese numerals.
  Forms with 萬 or 億 (1萬2千) keep the reading of the PR #450 addendum.
- Not read: 2千3 (2300 or 2003), 2.5千, 12千, a unit out of order (2百3千), and one followed by 萬 or 億 (2千萬). Like an
  unread 萬 or 億 quantity, it gives no number, and a title that holds one is refused whatever the source says.
- 2000 written as 2千 is refused as a count that looks like a year, as "2000人" and "兩千人" already were.
