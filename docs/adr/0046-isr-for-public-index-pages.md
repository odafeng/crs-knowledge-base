# ADR-0046: Cache the public index pages with ISR

## Status
Proposed (2026-12-07). Tracked in #402.

## Context
`/`, `/news/`, `/mcrc/`, `/robotic/` and `/conferences/` called `await connection()`. Next.js rendered them on every request, and Vercel answered `Cache-Control: private, no-cache, no-store`, so the CDN never kept a copy. The API reads under them were already cached for an hour (K3 #253) and purged by tag through `POST /api/revalidate`. Only the HTML was rebuilt each time. None of these pages holds anything specific to the reader: sign-in state lives in the browser (ADR-0020).

`connection()` was there so `next build` would not call the API. CI's `web` and `e2e` jobs build without `GUTHUB_API_URL`, and the smoke test serves its own mock API to `next start`.

## Decision
- The five pages export `revalidate = 300` and no longer call `connection()`. `/forum/`, `/account/` and the admin pages stay dynamic. `/updates/`, `/topics/`, `/drugs/` and `/subscribe/` are not changed here.
- Page reads go through `publicList()` in `lib/content.ts`:
  - An empty list lowers the page's revalidate to 60 s. It calls `unstable_cache` with `revalidate: 60`, and Next.js uses the lowest revalidate any cached read reports.
  - At run time an API error is thrown. ISR then keeps serving the last page that rendered and tries again on the next request.
  - At build time an API error makes the page call `connection()`. For that deployment the route is dynamic again, as it was before. We do not ship an empty page. A build that cannot reach the API (CI, or an outage during a deploy) still succeeds and shows live content.
- What depends on the date is decided in the browser: the home page's 知識回顧 card, the home conference rail, the conference list and the 近 7 天 / 近 30 天 filters on `/news/`. The server renders the candidates (for the insight, today's and tomorrow's) and a client hook picks the reader's Taipei date after hydration.
- `next.config.ts` no longer sets `Cache-Control` on the five pages, so Next.js's `s-maxage=300, stale-while-revalidate` reaches Vercel. They keep `X-GutHub-Public: 1` so the service worker still stores them when a build leaves them dynamic.

## Consequences
- Repeat requests are served by the CDN instead of a function. HTML can be up to five minutes older than the API, and older than that after a quiet period, because the first request after expiry gets the stale page while it regenerates. Content writes that call `/api/revalidate` still purge immediately.
- A deployment built while the API was unreachable has no CDN caching for these pages until the next deploy. We accepted that over the alternative, an empty page cached after the deploy.
- A day can turn over between render and reading. The date-dependent blocks may change once after hydration (around midnight, or on a page cached overnight). Server-only parts, such as the "下一屆還沒公布日期" list, follow the render date until the next regeneration.
- The empty-list rule relies on `unstable_cache` lowering a route's revalidate. That is documented behaviour in Next.js 16, but `unstable_cache` is marked for replacement by `use cache`. A move to Cache Components has to redo this with `cacheLife`.
- CI never exercises the ISR path, because its builds have no API. It was checked by local builds against the read API and an empty mock, and on the Vercel preview.
