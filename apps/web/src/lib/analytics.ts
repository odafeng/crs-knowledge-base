// Vercel Web Analytics on guthub.tw (G16): page views in aggregate, without cookies. Every URL is trimmed before it
// leaves the browser: query strings and fragments can carry one-time tokens (sign-in codes, unsubscribe tokens) or
// search terms, and pages that exist only to handle those tokens or private account data are not counted at all.
const NOT_COUNTED = ["/auth/", "/unsubscribe/", "/account/", "/admin/"];

/** The URL to report for a page view, or null to send nothing. */
export function analyticsUrl(raw: string): string | null {
  let url: URL;
  try {
    url = new URL(raw);
  } catch {
    return null;
  }
  const path = url.pathname.endsWith("/") ? url.pathname : `${url.pathname}/`;
  if (NOT_COUNTED.some((prefix) => path.startsWith(prefix))) return null;
  return `${url.origin}${url.pathname}`;
}

/** Only the production site on guthub.tw loads the script; staging, previews and CI have no analytics endpoint. */
export function analyticsEnabled(
  env: Record<string, string | undefined> = process.env,
): boolean {
  const domain = env.VERCEL_PROJECT_PRODUCTION_URL ?? "";
  return (
    env.VERCEL_ENV === "production" &&
    (domain === "guthub.tw" || domain.endsWith(".guthub.tw"))
  );
}
