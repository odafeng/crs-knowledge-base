# ADR-0035: Scan colorectal specialty journals whole and accept their single-centre retrospective studies

## Status
Accepted (2026-11-30). Amends ADR-0030 (domain scoring notes) and ADR-0032 (what reaches score 3). Tracked in K18 (#329).

## Context
Paper Watch finds papers in two layers. The PubMed layer runs one search per topic across all of PubMed. The journal layer scans a short list of journals for anything colorectal. Until now that list held one colorectal specialty journal, Diseases of the Colon & Rectum, next to eleven general and oncology journals.

Colorectal Disease, the International Journal of Colorectal Disease and Techniques in Coloproctology were reached only through the topic searches. Those searches were written for oncology topics and ask for terms such as "metastatic". Over the 60 days to 2026-11-30 the three journals published 89 papers; the topic searches matched 16.

Papers that were found rarely got through. Every surgical domain note in `scripts/topic_agents.py` told the classifier to score single-centre retrospective studies at 2 or below, under the score-3 publishing threshold (ADR-0032). Most original work in these journals is of that kind.

The maintainer decided on 2026-11-30 that single-centre retrospective studies from these specialty journals should be included.

## Decision
- Add Colorectal Disease, International Journal of Colorectal Disease and Techniques in Coloproctology to `rss_feeds` in `scripts/queries.json`, and mark them and Diseases of the Colon & Rectum with `"specialty": true`.
- Query a specialty journal as a whole, without the colorectal/colon/rectal filter. Its anorectal papers (fistula, haemorrhoids, pilonidal disease) seldom use those words. A paper still has to match a topic's specific terms before it is classified.
- When a candidate comes from a specialty journal, the classifier and the self-repair prompt carry a note: original clinical data, including single-centre retrospective cohorts, scores at least 3 when on topic, and this overrides the domain note. Case reports, small case series, narrative reviews, letters and editorials are scored as before.
- A journal counts as specialty under its feed name or its PubMed abbreviation, because the two layers record the journal differently.
- Other journals keep the existing scoring.

## Consequences
- More papers reach the site. A dry run over the same 60 days found about 90 topic-matched candidates in the four journals, about 1.5 a day; how many publish depends on the classifier.
- The average entry is weaker evidence. Single-centre retrospective studies carry selection bias and are rarely practice-changing. They get no news story, since news needs score 4 or more, or score 3 for a trial or guideline (ADR-0032, ADR-0058).
- Classification spend rises roughly with the extra candidates. Letters and comments go to the cheaper commentary triage.
- The exception is keyed to a hand-kept journal list. A strong retrospective study elsewhere still scores 2, and adding a journal to the list is a judgement call with no automatic quality check while journal indexing (K15 #315) is blocked.
- The rule lives in a prompt, so it is the model, not code, that applies it. A paper can still land at 2 if the model reads it as a small case series.
- Papers from these journals that were already tracked are not revisited.
