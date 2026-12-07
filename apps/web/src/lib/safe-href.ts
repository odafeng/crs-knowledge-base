// The one check for hrefs built from API data (corrections log, home page lead and ticker).

// A site-relative path only: one leading slash, then unencoded URL-safe characters and no "//" anywhere. Rules out
// "//host", "\\", "javascript:", "data:", and percent-encoded tricks like "/%2F%2Fhost" (site paths never need "%").
export const SITE_PATH = /^(?!.*\/\/)\/[A-Za-z0-9._~/-]*$/;

/** The path when it is a plain same-site path, else null. */
export function safeSitePath(path: unknown): string | null {
  return typeof path === "string" && SITE_PATH.test(path) ? path : null;
}
