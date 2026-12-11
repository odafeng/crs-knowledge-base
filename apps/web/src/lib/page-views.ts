// Page views counted by GutHub itself (ADR-0053), so the maintainer's daily report can read them from the database.
// Same trimming as Vercel Web Analytics (analytics.ts): the path only, and no pages that handle tokens or private
// data. The API stores the path with a visitor hash that changes every Taiwan day; no cookie or ID is kept here.
import { analyticsUrl } from "./analytics";
import { apiUrl } from "./auth";

const PATH_MAX = 200;

/** The path to count for a page, or null when the page is not counted. */
export function pageViewPath(origin: string, pathname: string): string | null {
  const url = analyticsUrl(`${origin}${pathname}`);
  return url === null ? null : new URL(url).pathname.slice(0, PATH_MAX);
}

/** Sends one page view and forgets it: a failed count must never disturb the reader. */
export function recordPageView(path: string): void {
  void fetch(apiUrl("/page-views"), {
    method: "POST",
    credentials: "omit",
    cache: "no-store",
    keepalive: true,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ path }),
  }).catch(() => undefined);
}
