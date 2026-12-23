# ADR-0060: No news for trials without a conclusion

## Status
Accepted (2026-12-23). The rule is the owner's. Amends ADR-0038 ("They still come in if the inbox sends them").

## Context
The registry poll already kept only posted results and early stops (ADR-0038), but the same trials came in by other ways. Of the trial candidates collected between 2026-11-30 and 2026-12-22:

- The ChatGPT inbox sent ClinicalTrials.gov pages of trials not yet recruiting (NCT07975266, NCT08003619, both published) or recruiting (NCT07750158, held).
- The inbox and PR Newswire sent "first patient dosed" and trial-launch press releases. They carry the milestone `announcement`, not `recruitment`, so that field does not find them.
- The registry poll and the inbox sent trials that stopped for money or accrual (NCT06006923, NCT03087071, NCT04486378, all published).

Each of these took one of the day's three drafts. On 2026-12-22 a first-patient release took the last one and a JAMA Oncology paper waited until the next day.

The owner decided on 2026-12-23 that trials without a conclusion are not posted, with two edges: a recruiting phase 3 trial with a site in Taiwan stays, because readers can refer patients to it, and a trial stopped early without results goes too, unless it stopped for futility or safety.

## Decision
`newsroom/trial_conclusion.py` holds the rule. `run_editorial_batch` applies it before the source is verified and before anything is drafted.

| Trial | News? |
|---|---|
| Results posted | yes |
| Not yet recruiting, recruiting, by invitation, active but not recruiting, unknown status | no |
| Recruiting, phase 3 (or 2/3), with a site in Taiwan marked recruiting | yes |
| Terminated, withdrawn or suspended for futility or safety | yes |
| Terminated, withdrawn or suspended for any other or no stated reason | no, unless results were posted and at least 10 people were enrolled |
| Completed without results | unchanged: left to the other checks |

- **A ClinicalTrials.gov page** is judged by the record's own fields (`overallStatus`, `hasResults`, `whyStopped`, `phases`, enrollment, `locations`).
- **A press release** is recognised by its title (first patient dosed, trial launched, enrolment completed, IND cleared, and the Chinese forms). A title that also reports findings or a regulator's decision is left alone. The trial is then looked up by the NCT number in the title, the metadata or, failing those, the text. Only the Taiwan exception keeps it.
- **A paper** is recognised only as a study protocol or a trial-in-progress abstract.
- **What a title hides**, the draft model reports in a new required field, `trial_news`. It is not asked to overrule the registry.
- **No site found means no exception.** A trial without an NCT number, one the registry does not have, or one with no recruiting site in Taiwan listed is dropped. When the registry does not answer, or the abstract that would give the number is not out yet, the candidate waits and is tried again the next day, like a paper without an abstract (ADR-0059).
- **A kept Taiwan trial names its sites.** The sentence is built from the registry's fields and added to the clinical relevance paragraph, and the registry page is added as a source.
- The enrolment floor of 10 is there because sponsors must post results even when one patient was enrolled: NCT06006923 has a results section and no usable outcome.

A dropped candidate is `rejected` with a reason that starts with `no trial conclusion`, and has no gate route, so it raises no alert mail. The run summary counts it in `draft.no_conclusion`. It takes no draft and does not count toward the day's candidate cap. A trial caught by the model has cost a draft, so it is an ordinary `editorial_reject`.

A dropped trial does not block its own results later: `collect_direct` no longer treats the page of a dropped trial as already seen.

## Consequences
- Replayed on the 55 candidates collected up to 2026-12-22 that were not baseline, the rule drops 12: six registry pages (five of them published, one held) and six press releases (one held, five whose page could not be fetched). `tests/test_newsroom_trial_conclusion.py` keeps their titles, statuses and stop reasons.
- NCT07750158 (STELLAR-316, phase 3, recruiting) listed 26 sites on 2026-12-23, all in the United States, so the Taiwan exception does not keep it.
- A phase 3 trial that opens its Taiwan sites later is news only if a source brings it again then. The registry poll still does not report recruitment, because without a memory of earlier states every edited record would look new.
- Trials registered only outside ClinicalTrials.gov (UMIN, jRCT, ChiCTR) cannot use the Taiwan exception.
- The stop reason is free text. "Business decision, not related to safety" is read as not conclusive, but an unusual wording can be misread either way.
- `trial_news` is the model's reading and has not been measured on live drafts.
- Paper Watch news (`scripts/news_writer.py`) is unchanged. Every story there since October 2026 reports results.
- The rule itself changes no stored event. The five published and two held events it would have dropped are hidden and rejected by a separate data migration, `20261223020000_hide_trials_without_conclusion.sql`, on the owner's decision of 2026-12-23.
