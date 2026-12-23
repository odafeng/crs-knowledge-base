# ADR-0038: Poll the direct sources in the Newsroom run, starting each from a baseline

## Status
Accepted (2026-12-01). Carries out ADR-0031 §3 (six direct sources beside the ChatGPT inbox), which was built in N2 (#287) but never called. Tracked in N15 (#345).

## Context
ADR-0031 set up six direct sources so the Newsroom would not depend on ChatGPT News Radar alone. N2 built the fetcher, the parsers and `collect_sources`, but `newsroom/pipeline.py` only ingested inbox issues, so every candidate in production came from the inbox. A live poll on 2026-12-01 found the following:
- The ASCRS guideline page returned 404.
- The TSCRS list page draws its items with script, so the HTML had no item links.
- The ClinicalTrials.gov query returned any study edited recently. Most of those studies were routine edits, and some were not colorectal.
- The society pages list every old item and their menus. Treating all of that as new would fill the queue on the first run. The daily cap is three drafts, and the monthly cap is USD 20.
- The inbox and the direct sources build different dedup keys (`intake:` and `evt:`), so the same page from both would be two candidates.
- The coverage watch (ADR-0037) now changes cards itself. A coverage change was still never news.

## Decision
- The pipeline polls the five fetchable sources (FDA, ASCRS news, ClinicalTrials.gov, TSCRS, ERAS) after the inbox intake, behind the existing `NEWSROOM_COLLECT_ENABLED`. Each source is fault-isolated. Its health goes into the run summary and `app.news_source_registry`, and a failure is reported, never an empty list.
- Until a source has had one successful poll, whatever it lists is stored as `rejected` with a baseline reason. Only items that appear after that become `new`. A first poll that listed nothing still counts, so an FDA colorectal approval that arrives after an empty first poll is news.
- A direct-source event whose canonical URL is already a candidate is skipped. The comparison uses canonical forms, because the inbox stores URLs the way the producer wrote them.
- Trials are kept only for posted results, or for a study stopped early that is named after a colorectal condition. TSCRS items are read from the array in the page's script and filtered by title. Relayed government notices and job posts are left out.
- Direct-source candidates carry an evidence status by type (trial: registry, regulatory: approved, guideline: guideline, otherwise press release). The event gate caps risk from that status.
- NHI/TFDA is not polled by the Newsroom. When the coverage watch applies a new chapter version that changes a row's coverage or clause, it inserts one candidate pointing at the chapter PDF. The pipeline reads PDF sources as text for both the draft and the gate. A failure to queue the news does not undo the card update.

## Consequences
- The Newsroom gets items the inbox never sent, and their volume is bounded by the baseline, the trial filter and the existing caps.
- The baseline hides anything already listed when a source is first polled, including anything new that morning. Changing a source's URL resets nothing. A source that moves to a new list page will see the old items as new once.
- Society pages are parsed from their anchors, so menus that change will produce a few junk candidates. The editorial ranking and the event gate are the only filter after that.
- Trials that open recruitment or complete without results are no longer news from the registry poll. They still come in if the inbox sends them (until ADR-0060, which drops trials without a conclusion from every source).
- fda.gov refuses many cloud requests (ADR-0036). If its RSS is refused, the FDA source shows as failed in every run summary until it is allowed or replaced.
- Only coverage changes the watch applies become news. A new colorectal clause in a chapter no card cites is still unseen (ADR-0037).
- For an NHI chapter, the draft sees the first 12000 characters of the PDF text. For 9.69 the colorectal clause sits near character 6400. A chapter where it sits later would be drafted without it, and the gate would reject the claims.
