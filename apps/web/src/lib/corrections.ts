// The public corrections log (Q2 #397, ADR-0045): labels and the one rule for linking to a corrected page.
import type { components } from "./api.generated";

export type Correction = components["schemas"]["Correction"];

export const CORRECTIONS_PATH = "/corrections/";

export const CORRECTION_KIND_LABELS: Record<Correction["kind"], string> = {
  corrected: "更正",
  withdrawn: "撤下",
};

export const CORRECTION_TARGET_LABELS: Record<
  Correction["targetKind"],
  string
> = {
  paper: "文獻條目",
  news: "AI 新聞稿",
  event: "事件快訊",
};

// A site-relative path only: one leading slash, then unencoded URL-safe characters and no "//" anywhere. Rules out
// "//host", "\\", "javascript:", "data:", and percent-encoded tricks like "/%2F%2Fhost" (site paths never need "%").
const SITE_PATH = /^(?!.*\/\/)\/[A-Za-z0-9._~/-]*$/;

/**
 * Where the log links for a correction, or null. A withdrawn item's page is gone, so it gets no link; nor does a
 * path that is not a plain site path (the database already checks it starts with "/", this is the page's own check).
 */
export function correctionHref(correction: Correction): string | null {
  if (correction.kind !== "corrected" || !correction.path) return null;
  return SITE_PATH.test(correction.path) ? correction.path : null;
}
