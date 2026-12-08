// The checks for hrefs built from API data: site paths (corrections log, home page lead and ticker, semantic search)
// and the few intentional links off the site (official sources).

// A site-relative path only: one leading slash, then unencoded URL-safe characters and no "//" anywhere. Rules out
// "//host", "\\", "javascript:", "data:", and percent-encoded tricks like "/%2F%2Fhost" (site paths never need "%").
// contracts/openapi.yaml uses the same pattern for DailyPick.url; the "no \n" lookahead is for Python's re there, whose
// "$" also matches before a trailing newline.
export const SITE_PATH = /^(?!.*\/\/)(?!.*\n)\/[A-Za-z0-9._~/-]*$/;

/** The path when it is a plain same-site path, else null. */
export function safeSitePath(path: unknown): string | null {
  return typeof path === "string" && SITE_PATH.test(path) ? path : null;
}

// An absolute https URL with no whitespace or control characters anywhere. http:, script schemes and anything the
// URL parser rejects get no link.
const HTTPS_URL = /^https:\/\/[^\s\p{Cc}]+$/u;

/** The URL when it is a plain absolute https URL, else null. Render these with rel="noopener noreferrer". */
export function safeExternalUrl(url: unknown): string | null {
  return typeof url === "string" && HTTPS_URL.test(url) && URL.canParse(url)
    ? url
    : null;
}
