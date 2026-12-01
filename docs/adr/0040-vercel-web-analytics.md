# ADR-0040: Count page views with Vercel Web Analytics, trimmed before they leave the browser

## Status
Accepted (2026-12-01). Tracked in G16 (#355). Changes the privacy policy, which promised no analytics tool.

## Context
On 2026-12-01 production had one account, the maintainer's. Reading needs no account, so the account count says nothing about whether anyone reads the site. The only measure the site had was the weekly activity page (G10), which counts comments, likes and reports. The site is served by Vercel, and Cloudflare only hosts its DNS. Some URLs carry one-time tokens or private terms: the sign-in callback's `?code=`, the unsubscribe link's token, and search words in query strings.

## Decision
- Load Vercel Web Analytics (`@vercel/analytics`) only on the production deployment of guthub.tw. The gate is `VERCEL_ENV=production` and a guthub.tw production domain. Staging, previews and CI load nothing and request no script.
- `beforeSend` keeps only the origin and path of each page view. It drops page views under `/auth/`, `/unsubscribe/`, `/account/` and `/admin/` entirely.
- The maintainer enables Analytics on the guthub-prod project in the Vercel dashboard. The API has no setting for it.
- The privacy policy now names Vercel Web Analytics and lists what it records: page, referrer, country, and device, OS and browser type. It also states what is trimmed and what is not counted.

## Consequences
- The maintainer sees aggregate page views per page, referrer and country, without cookies or accounts.
- The privacy policy no longer says the site has no analytics. Readers who trusted that line now share aggregate visit data with Vercel. Under Vercel's own description, visitors are told apart by a request hash that is kept for 24 hours.
- Ad blockers commonly block `/_vercel/insights`, so the numbers undercount.
- Web Analytics counts toward the Vercel plan's event allowance. A traffic spike could reach the limit, or cost money on a paid plan.
- Pages that are never counted (account, admin, auth, unsubscribe) cannot be measured.
