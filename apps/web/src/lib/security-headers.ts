// Site-wide security headers (K20 #401). next.config.ts applies them to every path.
// Pages carry dozens of inline Next.js scripts (the RSC payload); a nonce would force every page to render per request
// and give up ISR. So only the directives that cannot block a resource are enforced; the full allowlist runs as
// Report-Only. Phase 1: Report-Only with reporting to /api/csp-report/; Paul decides when it switches to enforced.

type Origins = {
  /** NEXT_PUBLIC_GUTHUB_API_URL: comments, sign-in, push, avatars. */
  apiUrl?: string;
  /** NEXT_PUBLIC_SUPABASE_URL: sign-in sessions. */
  supabaseUrl?: string;
  /** Vercel preview builds inject the vercel.live toolbar. */
  preview?: boolean;
};

const originOf = (url?: string) => (url ? new URL(url).origin : null);

// Trailing slash: next.config.ts sets trailingSlash, and a POST to /api/csp-report gets a 308 that browsers may
// not follow when sending reports.
const REPORT_URL = "/api/csp-report/";

/** Directives that hold whatever the page loads. */
const ENFORCED = [
  "frame-ancestors 'none'",
  "base-uri 'self'",
  "object-src 'none'",
];

export function contentSecurityPolicyReportOnly({
  apiUrl,
  supabaseUrl,
  preview = false,
}: Origins): string {
  const api = originOf(apiUrl);
  const supabase = originOf(supabaseUrl);
  const live = preview ? ["https://vercel.live"] : [];
  const list = (...sources: (string | null)[]) =>
    sources.filter((s): s is string => Boolean(s)).join(" ");
  return [
    "default-src 'self'",
    `script-src ${list("'self'", "'unsafe-inline'", ...live)}`,
    // React style props and Next.js style tags are inline.
    "style-src 'self' 'unsafe-inline'",
    `img-src ${list("'self'", "data:", "blob:", api, ...live)}`,
    "font-src 'self' data:",
    `connect-src ${list("'self'", api, supabase, ...live)}`,
    `frame-src ${list(...live) || "'none'"}`,
    "worker-src 'self'",
    "manifest-src 'self'",
    "form-action 'self'",
    ...ENFORCED,
    // report-uri for Firefox and Safari; browsers that support report-to use it and ignore report-uri.
    `report-uri ${REPORT_URL}`,
    "report-to csp",
  ].join("; ");
}

export function securityHeaders(origins: Origins) {
  return [
    {
      key: "Strict-Transport-Security",
      value: "max-age=63072000; includeSubDomains",
    },
    { key: "X-Content-Type-Options", value: "nosniff" },
    { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
    {
      key: "Permissions-Policy",
      value:
        "camera=(), microphone=(), geolocation=(), payment=(), usb=(), browsing-topics=()",
    },
    { key: "X-Frame-Options", value: "DENY" },
    { key: "Content-Security-Policy", value: ENFORCED.join("; ") },
    {
      key: "Content-Security-Policy-Report-Only",
      value: contentSecurityPolicyReportOnly(origins),
    },
    { key: "Reporting-Endpoints", value: `csp="${REPORT_URL}"` },
  ];
}
