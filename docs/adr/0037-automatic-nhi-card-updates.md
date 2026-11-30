# ADR-0037: Apply a new NHI rule version to the treatment cards without a person

## Status
Accepted (2026-12-01). Amends ADR-0022 (coverage changes are confirmed by a person before a card changes). Applies ADR-0033 to coverage fields. Tracked in G14 (#344).

## Context
Treatment cards show FDA, TFDA and NHI status per regimen. The coverage watch (G5 #116) compares the NHI rule chapter each card cites with the newest PDF the NHI drug list links, and opens a review issue when a newer version appears. A person was meant to read the change and edit the card.

On 115/12/1 NHI rule 9.69 added item 2.(12), which covers ipilimumab with nivolumab for first-line MSI-H/dMMR colorectal cancer. The card kept saying "not covered" until the maintainer noticed it elsewhere (G13 #342). Three things went wrong:
- The watch job was never deployed in production.
- Its report re-read only clauses already named on a card. A clause that newly covers a regimen recorded as not covered was invisible, and the report said the revision was probably unrelated to colorectal cancer.
- Under ADR-0033 nobody reviews content by hand, so a review issue would not have changed the card anyway.

On 2026-12-01 the maintainer decided that the watch should change the card itself.

## Decision
- The watch runs daily at 09:00 Taipei time instead of weekly.
- A version is applied on the day it takes effect (the date in its PDF name), not before: NHI publishes some versions ahead, and a card must not show coverage that has not started. Until then the chapter raises nothing.
- For each cited chapter with a newer version, the clauses amended in that version are found by their amendment dates. Those that mention colorectal cancer or a drug of an affected regimen are relevant.
- With no relevant clause, and every row's own clause still carrying the same latest date, the rows move to the new PDF: source link, version label in the note, check date. No model is called.
- Otherwise the Paper Watch model (`CLASSIFY_MODEL` in `scripts/config.py`) reads the new chapter and the relevant clauses and returns each row's new state. An update is written only if code confirms all of these:
  - the quoted text is in the clause it names;
  - the clause exists in the new PDF;
  - every drug in the regimen's name appears in that clause;
  - the note starts with the new version label.
  The effective date is read from the PDF by code, not taken from the model.
- A row never loses coverage this way. A change to "not covered", a row the model skips, a row whose clause date moved but that the model calls unchanged, or a failed model call rejects the whole chapter. That chapter becomes a review issue, which now lists the relevant amended clauses and never calls the revision unrelated.
- Written rows keep the existing fields (the API contract allows no others). They carry the site-wide AI disclosure (ADR-0033). The job revalidates the site cache after a write.
- TFDA licence changes still open review issues.

## Consequences
- A coverage change reaches the card at the first daily run on or after its effective date, without anyone reading it. A version the NHI list links only after it took effect is applied the next morning.
- A chapter that falls back to an issue is retried every day, since the card still cites the old PDF; the issue is opened once.
- The model decides what the change means. The checks prove that the clause exists and covers the regimen's drugs, not that the note summarises it well. A wrong but well-quoted reading (for example, the wrong line of therapy) would be published.
- Only chapters already cited by a card are watched. A new chapter for a regimen no card cites, or a regimen with no card, is not found.
- Most 9.69 revisions touch clauses that mention pembrolizumab or nivolumab for other cancers, so the model is called on most new versions even when colorectal coverage is unchanged. That is about one call a month, at the Paper Watch model's price.
- A chapter the model cannot apply still waits for a person, and with no manual review that can mean waiting for someone to notice the issue.
- The watch needs the model key and revalidation secret in addition to its old secrets, and stays off until `REGULATORY_WATCH_ENABLED=true`.
- Coverage changes do not yet become news items; that depends on the Newsroom reading direct sources (N15 #345).
