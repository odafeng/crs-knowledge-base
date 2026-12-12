// Page views counted by GutHub itself (ADR-0053), so the maintainer's daily report can read them from the database.
// Same trimming as Vercel Web Analytics (analytics.ts): the path only, and no pages that handle tokens or private
// data. The API stores the path with a visitor hash that changes every Taiwan day; no cookie or ID is kept here.
//
// Links in GutHub's LINE messages end in ?src=line or ?src=line-reply (ADR-0056). The page a reader lands on sends
// that label with its view, once, and the label is then taken out of the address bar, so a reload, a bookmark or a
// shared link does not count as LINE again. The API keeps only the labels it knows.
import { analyticsUrl } from "./analytics";
import { apiUrl } from "./auth";

const PATH_MAX = 200;
const SOURCE_PARAM = "src";
// The API's format for a source (SOURCE_PATTERN in page_views.py); anything else is not sent at all.
const SOURCE = /^[a-z][a-z0-9-]{0,19}$/;

/** The path to count for a page, or null when the page is not counted. */
export function pageViewPath(origin: string, pathname: string): string | null {
  const url = analyticsUrl(`${origin}${pathname}`);
  return url === null ? null : new URL(url).pathname.slice(0, PATH_MAX);
}

/** The ?src= label of the address a reader landed on, or null when it has none or not in the API's format. */
export function landingSource(href: string): string | null {
  const source = new URL(href).searchParams.get(SOURCE_PARAM);
  return source !== null && SOURCE.test(source) ? source : null;
}

/** The address without ?src=, keeping any other query and the fragment, or null when there is nothing to take out. */
export function withoutSource(href: string): string | null {
  const url = new URL(href);
  if (!url.searchParams.has(SOURCE_PARAM)) return null;
  url.searchParams.delete(SOURCE_PARAM);
  // A path starting with // would be read as another host (a protocol-relative URL), so keep a single slash.
  return `${url.pathname.replace(/^\/{2,}/, "/")}${url.search}${url.hash}`;
}

/** Takes ?src= out of the address bar with `replace` (history.replaceState); if that throws, the page goes on as is. */
export function dropSourceFromAddressBar(
  replace: (url: string) => void,
  href: string,
): void {
  const clean = withoutSource(href);
  if (clean === null) return;
  try {
    replace(clean);
  } catch {
    // The label stays in the address; the view is still counted, and a reload may count LINE once more.
  }
}

function send(body: { path: string; source?: string }): Promise<Response> {
  return fetch(apiUrl("/page-views"), {
    method: "POST",
    credentials: "omit",
    cache: "no-store",
    keepalive: true,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

/** Sends one page view and forgets it: a failed count must never disturb the reader. */
export function recordPageView(path: string, source?: string | null): void {
  if (!source) {
    void send({ path }).catch(() => undefined);
    return;
  }
  void send({ path, source })
    .then((response) =>
      // An API deployed before ADR-0056 refuses the field (422); the view still counts without it.
      response.status === 422 ? send({ path }) : response,
    )
    .catch(() => undefined);
}
