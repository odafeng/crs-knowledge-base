# ADR-0034: Newsroom events are approved by the event gate, not a person

## Status
Accepted (2026-11-29). Amends ADR-0031 (risk-tier routing, pilot human review, admin review queue) and completes ADR-0033 for Newsroom. Tracked in N10 (#320).

## Context
ADR-0033 removed human review for papers and stories but left the Newsroom pilot rule from ADR-0031 in place: every event during the pilot, and every medium- or high-risk event afterwards, went to an admin queue at `/admin/review/`. The maintainer decided on 2026-11-29 that Newsroom follows the same rule as the rest of the site. Nobody has time to approve events, so a human step would only stall the pipeline.

The Newsroom pipeline is not wired up in production yet. `evaluate_event_gate` is called only from tests, and the intake adapter (N1 #286) is open. This decision sets the rule the pipeline will run under once it is connected.

## Decision
- An event that passes every event-gate check (traceability, numbers, arm integrity, jurisdiction, evidence ceiling, dates, security) routes to `allow_auto_candidate` whatever its risk tier. The `human_review` route and the `pilot_mode` parameter are removed.
- An event that fails a check is held, or rejected when security is flagged, as before. Held events wait for nobody: they are not published.
- `NEWSROOM_AUTO_PUBLISH_ENABLED` stays, and now acts only as the kill switch. While it is off, passing events route to `hold`.
- The publisher's `auto_publish` action accepts any risk tier. The tier is still computed and stored on the event.
- The `/admin/review/` page and its links are removed. Event pages get the same admin "撤下" button as papers and stories, which sends a `withdraw` through the existing content-request path.

## Consequences
- High-risk events (regulatory, safety, anything about Taiwan) can reach readers with no person in the loop. The gate checks that every claim quotes a verified primary source and that numbers, dates and jurisdiction match. It cannot judge whether an event matters, or catch a misreading that keeps the numbers right.
- An approval budget is no longer needed. ADR-0031's target of 30 minutes of human review a week no longer applies.
- Mistakes are corrected after publication, through "撤下" or a `revise` revision. Nothing prompts anyone to look.
- The API still exposes `GET /admin/news-events` and accepts `approve` and `reject` for `news_event`, though nothing in the site calls them. They can be removed later if they stay unused.
- N8 (#293) no longer needs a human-approval shadow period. Its remaining work is wiring the pipeline, the shadow run and the kill-switch drill.
- Update 2026-11-29: the pipeline is wired as the `newsroom-pipeline` Cloud Run job (`newsroom/pipeline.py`, N1 #286). It runs three times a day and covers inbox intake, source re-fetch, draft, the event gate, stored event and, only with the flag on, auto-publish. Because isolation now comes from `NEWSROOM_AUTO_PUBLISH_ENABLED`, a shadow run has to send `test_mode: false, publish_allowed: true` with the flag off. A batch that still says `test_mode: true` is isolated at intake, so it never reaches the gate.
- Update 2026-11-29 (cleanup): the admin queue `GET /admin/news-events` and the `approve`/`reject` content requests for `news_event` are removed from the API, since nothing on the site called them once the gate decided. An admin can still `withdraw` (the button on each event page) or `revise` an event. The `app.admin_news_review_queue` view and the database action constraints are left in place; dropping them needs a migration and gains nothing yet.
- Update 2026-12-08: [ADR-0048](0048-newsroom-run-counts-and-staleness-alerts.md) adds `/admin/newsroom/`, a read-only list of what the editorial check and the event gate stopped, and mails the admins when the pipeline stalls. It has no approve button: held events still wait for nobody.
- Update 2026-12-08 (ADR-0049): `GET /admin/news-events` is back, read-only and filtered to `status = 'pending_review'`, and `/admin/news-events/` on the site lists what it returns as text. The pre-publish duplicate check stores what it held as a `pending_review` event, and nothing else would show it to a human. Approval is still the event gate's: `approve` and `reject` stay out of the API, nothing on this path auto-publishes a `pending_review` event, and publishing one is the maintainer's own SQL.
