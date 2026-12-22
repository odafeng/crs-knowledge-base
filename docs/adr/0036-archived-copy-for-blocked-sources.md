# ADR-0036: Verify a source that blocks cloud egress from its Wayback Machine copy

## Status
Accepted (2026-11-30). Amends ADR-0031 (primary-source verification). Tracked in N14 (#339).

- Update 2026-12-22: papers with a DOI try open bibliographic APIs before the archived copy, and are retried daily instead of rejected (ADR-0059).

## Context
Before drafting, the Newsroom re-fetches each candidate's `canonical_url` and checks that the text is there and on topic (ADR-0031). On 2026-11-30 an FDA approval announcement submitted through the inbox was rejected with `HTTP 401` from fda.gov. The same URL returns 200 with the pipeline's User-Agent from a home connection, so FDA refuses the Cloud Run egress address, not the request. Every fda.gov candidate would fail the same way, and FDA is one of the six direct sources.

There is no FDA API that carries the text of these announcements. The Wayback Machine had captured the page the day after it went up and serves the capture as originally fetched (`id_` mode).

## Decision
- When the primary source answers 401 or 403, fetch the latest Wayback capture of the exact URL (`https://web.archive.org/web/29991231235959id_/<url>`, which redirects to the newest capture) through the same SSRF-checked fetcher, and verify that text instead.
- The candidate keeps its original `canonical_url`. Readers are sent to the original site; only the verification text comes from the archive.
- Other errors (404, timeouts, 5xx) are not retried through the archive. A missing page is a reason to reject.
- If no capture exists the rejection reason names both failures. The pipeline does not ask the archive to capture a page.
- A gzip body from the archive is decompressed under the 2 MiB response cap.

## Consequences
- fda.gov candidates can be verified from Cloud Run, as long as someone has archived the page. New pages are often captured within a day, but not always; an uncaptured page is still rejected, now with a reason that says so.
- The text verified may be older than the live page. An announcement that was corrected after capture is checked against the earlier version.
- Verification now depends on a third party that has outages and rate limits. An archive outage only affects sources that were already blocked.
- We have not confirmed that web.archive.org accepts Cloud Run egress. The first run after deploy shows it; if it is also blocked, this fallback does nothing and the rejection reason will say so.
- The candidate is still marked as coming from the original site, which matches what the reader sees but hides that the text was checked against a copy. The run log carries the reason only on rejection.
