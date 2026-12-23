# ADR-0061: Two trials that share a partner drug are two stories

## Status
Proposed (2026-12-23). Amends the fallback of ADR-0049.

## Context
When a story key is missing on either side, ADR-0049 holds a candidate that shares any drug with a recent event of the same category. Pembrolizumab is in many unrelated colorectal trials, so two different trials were held as duplicates:

- 2026-12-19: STELLAR-316 (NCT07750158, zanzalintinib with pembrolizumab) against SIRIUS (NCT07975266, S-531011 with pembrolizumab). SIRIUS had no story key, and `S-531011` is not recognised as a drug code, so pembrolizumab was its only drug.
- 2026-12-22: porustobart with pembrolizumab against STELLAR-316. `porustobart` has the newer antibody stem `-bart` and was not recognised, so pembrolizumab was again the only drug.

Nothing releases a wrong hold except a data migration.

## Decision
Both rules apply only when both stories have the category `trial`.

- **Different NCT numbers.** When both sides name NCT numbers and none is shared, they are different trials and are not compared further. The numbers come from the story key, URL, title, headline and text of each side. The candidate's draft is read for its number only, because a press release often gives it in the text.
- **Each has a drug of its own.** Unless they share a number, the shared drug does not count as an overlap when each names a drug the other lacks and everything they share is in `PARTNER_DRUGS` (checkpoint inhibitors, anti-EGFR and anti-VEGF antibodies, chemotherapy backbones). Sharing the drug under test, such as fruquintinib, is still held, and so are near-identical titles.

The stems `-bart`, `-tug` and `-mig` are now recognised as drug names.

Unchanged: the same story key, the same drug set, one drug set inside the other (unless the numbers differ), and every rule for regulatory and other categories.

## Consequences
- A paper that pools two trials, or a follow-up that cites only its extension study's number, can be published within 14 days of the first story. Both are news of their own.
- Two reports of one trial that give no number, and where each names a drug the other leaves out, are no longer held if they share only partner drugs and their titles differ.
- Events already held are not released by this change.

## References
- ADR-0049, ADR-0060
- `newsroom/duplicates.py`, `tests/test_newsroom_duplicates.py`
