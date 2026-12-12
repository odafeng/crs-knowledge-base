# ADR-0056: Page views that came from LINE

## Status
Accepted (2026-12-12). Amends ADR-0053 and ADR-0055.

## Context
The maintainer sends the morning LINE broadcast every day (ADR-0022, `line-daily`) and wants the daily operations report to say how many page views those messages bring. The self-counted page views (ADR-0053, ADR-0055) keep the path only, and Vercel Web Analytics cannot be read by a scheduled report, so nothing told a view from LINE apart from any other. Referrers do not help: LINE's in-app browser usually sends none.

## Decision
- **Links in LINE messages carry `?src=`.** `site_link` in `daily.py` builds them. The morning broadcast, including the conference roundup and its `/updates/` link, uses `src=line` (`PUSH_SOURCE` in `line.py`); the reply to 今日 / 今天 / 摘要 uses `src=line-reply` (`REPLY_SOURCE`), so the report can tell the push apart. The paths recorded as sent (`app.line_broadcasts.url`, `app.line_broadcast_items.path`) stay plain, so the "already pushed" check is unchanged. Maintainer messages and other channels are not tagged.
- **Only the landing view carries the source.** `SiteAnalytics` reads `src` once per page load, sends it with that page's view, then removes it from the address bar with `history.replaceState` (Next.js integrates native history calls into the router). A reload, a bookmark or a copied link therefore does not count as LINE again, and later pages in the same visit carry no source.
- **A coarse label, nothing else.** `POST /page-views` takes an optional `source` matching `^[a-z][a-z0-9-]{0,19}$` (422 otherwise). The API keeps it only when it is in `SOURCES` in `page_views.py`; any other well-formed label is stored as null and the view still counts. No referrer, other query string, message id or LINE user id is sent or stored.
- **Database.** `app.page_views.source text` (nullable) with a check on the same format, not on a list, as ADR-0055 keeps page lists out of the database: a new label needs no migration. Existing rows have no source. The migration only adds a nullable column without default, a catalog change; it bounds its lock wait at 10 seconds like the hardening migration.
- **Deploy order.** Vercel deploys the web app on merge, before the API is deployed by hand. An API without the field answers 422 to a view that carries `source`, so the web app sends that view again without it: the view counts, without its source, until the API is deployed.

The daily report reads yesterday's numbers in Taiwan like this. `line_landings` is the number of times a LINE link opened a page; `line_visitor_views` adds the pages those visitors went on to read that day (by visitor hash, so readers sharing one address and browser are counted together):

```sql
with report as (select (now() at time zone 'Asia/Taipei')::date - 1 as day),
line_visitors as (
  select distinct v.visitor from app.page_views v, report r where v.day = r.day and v.source in ('line', 'line-reply')
)
select r.day,
       (select count(*) from app.page_views v where v.day = r.day) as views,
       (select count(*) from app.page_views v where v.day = r.day and v.source = 'line') as line_landings,
       (select count(*) from app.page_views v where v.day = r.day and v.source = 'line-reply') as line_reply_landings,
       (select count(*) from line_visitors) as line_visitors,
       (select count(*) from app.page_views v where v.day = r.day and v.visitor in (select visitor from line_visitors))
         as line_visitor_views
from report r;
```

## Consequences
- A reader who opens a LINE link in a browser that blocks the page-view request, or leaves before it is sent, is not counted, as for any other view.
- Opening the same LINE link twice counts twice: each opening is a landing.
- Links shared onward from a LINE message keep `?src=line` until opened once; a friend who opens a forwarded link is counted as LINE.
- Views from links the maintainer sets by hand in LINE Official Account Manager (rich menu, profile) carry no source unless he adds one; adding `?src=line` there would mix them with the broadcast.
- Until the API is deployed, a LINE landing costs a second request.
