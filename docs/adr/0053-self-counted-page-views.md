# ADR-0053: Count page views in GutHub's own database, so the daily report can read them

## Status
Accepted (2026-12-11). Adds to ADR-0040 (Vercel Web Analytics), which stays on. Amended by ADR-0055 (per-visitor limit, counted drops, allowlist of public pages, hour-only time, daily salt purge, 13-month retention).

## Context
The maintainer gets a daily operations report from a scheduled job. It reads sign-ups from the database, but it cannot read page views: Vercel Web Analytics shows them in the dashboard, and its API answered "Web Analytics not found" for this project. A scheduled job cannot sign in to the dashboard either. The site had no page-view record of its own.

## Decision
- The production site posts one page view to `POST /api/v1/page-views` each time the path changes, from the same component that loads Vercel Web Analytics, so it runs only on guthub.tw production. The request carries the path alone, trimmed like Vercel's events: no query string or fragment, and no `/auth/`, `/unsubscribe/`, `/account/` or `/admin/` pages. The API checks those prefixes again.
- `app.page_views` stores the Taiwan day, the path and a visitor hash, and nothing else. The hash is SHA-256 of a random salt for that Taiwan day, the caller's address (per /64 for IPv6, as `client_key`) and the browser string, cut to 32 hex characters. Salts live in `app.page_view_salts`. The first view of a day creates that day's salt and deletes the earlier ones, so a hash cannot be recomputed later or linked across days. The address and browser string are never stored. No cookie or ID is kept in the browser.
- Requests with a crawler's browser string are dropped. Views are limited to 60 per client per minute on each API instance (429), and to 20,000 per Taiwan day across the site, counted under an advisory lock; beyond that they are dropped without an error, so a flood cannot fill the table.
- Only `guthub_api` can read or write the tables (RLS on, client roles revoked). The report reads them with a database connection.

## Consequences
- The report can count page views and unique visitors per day. Because hashes change every day, a visitor seen on three days counts three times in a 7-day figure; the 7-day "visitors" number is the sum of daily visitors, not distinct people.
- The numbers will differ from Vercel's: Vercel's script and this request can be blocked by different extensions, and the crawler filters differ.
- The count needs the API endpoint and the table in production. Merging deploys the web page at once, but the API and the migration reach production only with the manual Deploy production run. Until then the site's posts get an error, which readers do not see.
- Retention, the time stored and the limits were changed by ADR-0055: rows are kept for 13 months, `viewed_at` holds the hour only, and views dropped at a limit are counted for the report.
