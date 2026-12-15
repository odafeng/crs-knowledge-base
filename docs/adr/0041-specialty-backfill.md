# ADR-0041: Fill thin specialties with older papers that are listed but not announced

## Status
Accepted (2026-12-01). Tracked in K19 (#357). Builds on ADR-0030 (specialty domains), ADR-0032 (auto-publish threshold) and ADR-0033 (AI-only review).

## Context
Paper Watch only looks at papers entered in PubMed over the last 14 days. The seven specialties added in ADR-0030 started almost empty and fill slowly. On 2026-12-01, colorectal oncology had 69 primary papers and the other seven had 1 to 8 each. The maintainer asked to fill them, and said the added papers must not be published as news.

Nothing on the site marks a paper as new except its listing date, `coalesce(review_published_at, added_at, reviewed_at)`. Publishing always sets that date to today. A plain catch-up run would therefore put every older paper in the places that announce new content: the daily pick, the LINE broadcast, the home page's new papers, the week's count, followed-topic updates, /updates/, and the feeds. It would also give major trials an automatic news story dated today.

## Decision
- **A flag on the paper.** Add `app.papers.backfill` (boolean, default false), exposed in `public_papers`, in the API (`backfill: true` only when set) and in the papers.json round trip (ADR-0021). The listing date stays honest: it is the day the paper was added.
- **Every "new" surface filters on it.**
  - API: the daily pick, `latest_day` and the daily brief exclude it. Since the LINE broadcast is built from the daily pick, this covers LINE too.
  - Web: `updates()` excludes it by default, which covers the new-papers list, the week's count, followed-topic updates and the feeds. The literature page (/updates/) still lists it, after every dated row and labelled 補收錄 instead of a date. It is part of the library, just not the newest part of it.
  - The news writer's database state excludes it, so no run, whatever its arguments, writes a story for it.
  - Paper, topic and specialty pages, the literature page, search and the sitemap keep it. Later commentary on a backfilled paper is new, and still counts.
- **A backfill mode in Paper Watch**, run on demand rather than on a schedule: `main.py --backfill N --topic <pack> [--since YEAR] [--max-candidates M]`.
  - The search uses the pack's PubMed query, limited to guidelines, consensus statements, RCTs, meta-analyses and systematic reviews. It covers papers published from `since` (default: five years back) to today.
  - Papers go through the same classifier, threshold and provenance gate as the daily scan.
  - Candidates are classified 10 at a time, and the run stops once N are published. Cost therefore follows the papers needed, not the size of the search.
  - It writes no news story and sends no LINE message. It summarises the papers, fills their specialty domains at once and records tracking.

## Consequences
- The specialties can be filled to a useful size in one paid run each. The papers it adds never reach readers as new.
- Readers who follow a specialty get no notice that it grew. The papers appear on the specialty page without any announcement.
- The listing date of a backfilled paper is the day it was added. The page's year and journal say when it was actually published.
- The flag is one more rule each future "new" surface must respect. A new list built on `publishedAt()` without `updates()` would show backfilled papers as new.
- Each run costs money (about USD 0.08 per model call at 2026-12 prices). It needs the maintainer's go-ahead and a Cloud Run job execution with the backfill arguments.

### Note (#566)
Paper Watch's publish path (`scripts/publish.py`, `build_entry`) writes `reviewedAt` and `review.publishedAt` as today and never writes `addedAt`. So `app.papers.added_at` is only filled for papers added by hand, where `import_content.py` maps `addedAt` to `added_at`. For Paper Watch papers the listing date above therefore comes from `review_published_at`, the first term of the coalesce. `added_at` is not deprecated: `daily.py` and `content.py` in apps/api, `publishedAt` in apps/web `site.ts`, the `public_papers` view and the OpenAPI contract still read it.
