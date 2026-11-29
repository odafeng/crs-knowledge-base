# ADR-0033: Drop human review; label AI content once, site-wide

## Status
Accepted (2026-11-29). Supersedes the human-review parts of ADR-0013 and ADR-0032. Leaves the Newsroom pilot approval in ADR-0031 in place until N8 (#293). Tracked in K17 (#318).

## Context
ADR-0013 published gate-passing papers automatically as `review.status = "auto"` and left them for a maintainer to mark as reviewed. ADR-0029 and ADR-0032 removed every remaining step that waited on a person. Nobody marks entries as reviewed, though, so almost every new paper and story keeps the "AI 未審" chip, carries a "尚未經人工審核" note, and is `noindex` and left out of the sitemap. The label describes a review step that will never happen, and the content it marks cannot be found through search.

The maintainer decided on 2026-11-29 that automated checks are the review: the provenance gate (every number traced to the abstract, studyType checks) plus bounded self-repair. The site should say once, everywhere, that its content is AI-written.

## Decision
- Remove the "AI 未審" chip, the "尚未經人工審核" wording, and the 【AI 未審】 prefix in LINE and push copy. The footer and the about page carry one site-wide statement: most entries and all news stories are AI-written, numbers are machine-checked against the source, and interpretation can still be wrong.
- Keep AI attribution on pages that are AI-written ("AI 新聞稿", "AI 快訊", and the paper-page note that the summary was written from the abstract). These now describe authorship, not review status.
- Remove the "標為已審" action and the paper and story review queue. Keep "撤下" on every published paper and story page for admins, as an after-the-fact takedown.
- Index everything that is published. Pages no longer get `noindex` for being unreviewed, and the sitemap lists all published papers, stories and events.
- Treat all published papers alike in selections. The daily clinical-insight card and the daily pick no longer prefer or exclude content by review status, and AI summaries show whether or not anyone reviewed them.
- Drop `unreviewed` from the `DailyPick` API response.
- Keep `review_status`, `reviewed_at` and the summary `reviewedAt` columns as they are. No migration: the data stays, nothing reads it for display.
- Newsroom events: the risk-tier rule in ADR-0031 still sends medium- and high-risk events to an admin during the pilot, so `/admin/review/` stays as the Newsroom event queue only. (Superseded the same day by ADR-0034: Newsroom is AI-approved too and the queue is gone.)

## Consequences
- Every auto-published page becomes indexable. Search engines now see the AI-written medical content, mistakes included. Google weighs medical pages (YMYL) strictly, and a large share of AI pages could hurt how the whole domain ranks.
- Readers lose the per-item signal that a page was not checked by a person. The site-wide statement and the remaining AI-authorship labels have to carry that warning.
- An error now stays live until someone notices it and presses "撤下". Nothing prompts anyone to look.
- `review_status`, the `review` content-request action in the API, and the summary review fields remain in the schema without a UI. They can be removed in a later migration if they stay unused.
- Copy on the about page that was already out of date (scan schedule, news writing) was corrected in the same change.
