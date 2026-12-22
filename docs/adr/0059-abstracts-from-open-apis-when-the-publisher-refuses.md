# ADR-0059: Read the abstract from open bibliographic APIs when the publisher refuses, and retry daily

## Status
Proposed (2026-12-22). Amends ADR-0036 (archived copy for blocked sources) and ADR-0031 (primary-source verification) for papers with a DOI.

## Context
The Newsroom re-fetches each candidate's page and checks every number and quote of the draft against it. Most publishers answer 403 to that request. ADR-0036 falls back to the Wayback Machine, but a paper published hours ago has no capture, so the candidate was rejected, and a rejected candidate is never looked at again.

On 2026-12-21 this rejected 11 Annals of Oncology items in one run (ESMO Asia Congress abstracts, 186P to 236eP). A JAMA Oncology paper on 2026-12-17 and an Oncologist (OUP) paper on 2026-12-07 went the same way. The 11 were also labelled `peer_reviewed`, because Crossref types congress abstracts as journal articles.

What open sources held on 2026-12-22 (a sample of the 11 DOIs was read from each):

| Source | JAMA Oncology paper | Annals supplement abstracts |
|---|---|---|
| Crossref | abstract | record without abstract |
| Europe PMC (all of PubMed) | abstract | no record |
| OpenAlex | not checked | lookup failed, inconclusive; last year's 235eP has a record with no abstract |
| Semantic Scholar | not checked | lookup failed, inconclusive; last year's 235eP has a record with no abstract |

Elsevier's own API needs a key and a verified institutional entitlement ("An API key alone does not grant access"), and its text mining terms cover non-commercial academic research, not a public site. ESMO's OncologyPRO conditions forbid extracting content "programmatically or automatically".

## Decision
- `newsroom/abstract_sources.py` handles a candidate whose URL carries a DOI: `doi.org`, or the `/doi/` path of a short list of publishers. Every other candidate keeps the ADR-0036 path.
- The publisher's page is asked first. When it answers 401 or 403, or does not answer, the abstract is read from Crossref, then Europe PMC, then the Wayback Machine is asked for the page. A refusal is not worked around: no other client identity, address or route to the publisher.
- A record counts only when its DOI is the one asked for and its abstract has at least 200 characters. One source is used whole and never mixed with another. The text goes through the same gate as a page: every number and quote must be in it.
- The source is recorded in the candidate's `raw_metadata.text_origin` (`crossref`, `europepmc` or `archive`). The reader is still sent to the DOI. The draft prompt is told it has only an abstract and must say so in the limitations.
- When none of them has a text, the candidate is `source_pending`: it stays `new`, `raw_metadata.source_retry` holds the first and last try, and it is tried again once per Taipei day. After 14 days it is rejected as before, with every source's answer in the reason. The run summary counts these in `draft.source_pending`; they are in neither `held` nor `rejected`.
- ESMO abstracts in Annals of Oncology (recognised by the poster number in the title) and ASCO abstracts (`_suppl.` in the DOI) are labelled `conference`.

## Consequences
- Papers whose publisher deposits abstracts with Crossref, or that PubMed indexes within two weeks, no longer need anyone to paste text.
- **This does not make Annals of Oncology supplement abstracts available.** Crossref and Europe PMC did not have the ones we could read, and last year's 235eP still has no abstract in OpenAlex or Semantic Scholar a year later. They will wait 14 days and then be rejected. Getting them takes Elsevier's or ESMO's permission, which is the maintainer's to ask for. With it, one more entry in `ABSTRACT_SOURCES` is enough.
- A draft from an abstract knows less than one from the full page. That is now stated in the draft instead of hidden.
- Candidates rejected before this change are not retried. Putting them back to `new` is a separate production write.
- Press releases on GlobeNewswire are refused the same way but carry no DOI, so nothing changes for them.
- No migration: the retry note lives in the existing `raw_metadata` column.
