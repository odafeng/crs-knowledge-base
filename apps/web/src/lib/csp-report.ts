// CSP violation reports (K20 #401, phase 1). Browsers POST them to /api/csp-report/ while the full policy is
// Report-Only. Only the directive name leaves this module: blocked-uri, document-uri, referrer, source-file,
// script-sample, line/column and status-code can carry reader URLs, tokens or emails and are never read.

/** Bodies over this are refused before parsing; a real report is well under 2 KB. */
export const MAX_BODY_BYTES = 8192;
/** A reports+json batch can hold many reports; more than this is noise or abuse. */
export const MAX_REPORTS = 20;

const REPORT_TYPES = ["application/csp-report", "application/reports+json"];

const DIRECTIVES = new Set([
  "default-src",
  "script-src",
  "style-src",
  "img-src",
  "font-src",
  "connect-src",
  "media-src",
  "frame-src",
  "worker-src",
  "manifest-src",
  "form-action",
  "frame-ancestors",
  "base-uri",
  "object-src",
]);

type Json = Record<string, unknown>;
const isObject = (value: unknown): value is Json =>
  typeof value === "object" && value !== null && !Array.isArray(value);

const mediaType = (contentType: string) =>
  contentType.split(";")[0].trim().toLowerCase();

/** application/csp-report (report-uri) or application/reports+json (report-to). */
export function isCspReportType(contentType: string): boolean {
  return REPORT_TYPES.includes(mediaType(contentType));
}

/** Folds -elem/-attr into their parent directive; anything off the allowlist becomes "other". */
function normalize(name: string): string {
  const directive = name
    .trim()
    .toLowerCase()
    .replace(/^(script|style)-src-(elem|attr)$/, "$1-src");
  return DIRECTIVES.has(directive) ? directive : "other";
}

function directiveNames(contentType: string, data: unknown): unknown[] {
  if (mediaType(contentType) === "application/csp-report") {
    const report = isObject(data) ? data["csp-report"] : undefined;
    if (!isObject(report)) return [];
    const effective = report["effective-directive"];
    if (typeof effective === "string") return [effective];
    const violated = report["violated-directive"];
    // CSP2 browsers send the whole directive ("script-src 'self' ..."); its first word is the name.
    return typeof violated === "string"
      ? [violated.trim().split(/\s+/)[0]]
      : [];
  }
  if (mediaType(contentType) === "application/reports+json") {
    if (!Array.isArray(data)) return [];
    return data
      .filter((r) => isObject(r) && r.type === "csp-violation")
      .map((r) => (isObject(r.body) ? r.body.effectiveDirective : undefined));
  }
  return [];
}

/** Normalised directive names, 0 to MAX_REPORTS of them. Never throws. */
export function parseCspReports(contentType: string, body: string): string[] {
  let data: unknown;
  try {
    data = JSON.parse(body);
  } catch {
    return [];
  }
  return directiveNames(contentType, data)
    .filter((name): name is string => typeof name === "string" && name !== "")
    .slice(0, MAX_REPORTS)
    .map(normalize);
}

/**
 * Lets each directive through at most once per window, so a flood of fake reports cannot flood the logs.
 * The map lives as long as one serverless instance and each instance throttles on its own, so the log count
 * means "minutes in which a violation was seen", not an exact number of violations. This in-memory throttle is
 * best effort only (many instances, reset on cold start); the real flood guard is the Vercel Firewall rate limit.
 * Keys are folded to the allowlist plus "other", so the map never holds more than 15 entries.
 */
export function createThrottle(windowMs = 60_000, now = Date.now) {
  const lastRecorded = new Map<string, number>();
  const shouldRecord = (directive: string): boolean => {
    const key = DIRECTIVES.has(directive) ? directive : "other";
    const time = now();
    const last = lastRecorded.get(key);
    if (last !== undefined && time - last < windowMs) return false;
    lastRecorded.set(key, time);
    return true;
  };
  return Object.assign(shouldRecord, { size: () => lastRecorded.size });
}
