// Home page lead story: the backend's daily pick decides it; the frontend only maps it to a layout.
import type { DailyPick } from "./daily";
import { safeSitePath } from "./safe-href";
import { newsPath, type News } from "./site";

export type Pick = NonNullable<DailyPick["pick"]>;
export type LeadLabel = "消息" | "給付·安全性" | "文獻";

/** A press release keeps the figures card; anything else is a plain text lead. */
export type Lead =
  | { type: "press"; item: News }
  | {
      type: "plain";
      label: LeadLabel;
      event: boolean;
      /** The large headline, from `leadHeadline`. */
      headline: string;
      /** The pick's own title (for a paper, the structured English one with the journal). */
      title: string;
      conclusion: string;
      url: string;
      date: string;
    };

/** How long the home page waits for the daily pick before falling back to the newest press release. */
export const PICK_TIMEOUT_MS = 5000;

/** The daily pick, or null when the call fails or takes longer than `timeoutMs`. */
export async function loadPick(
  load: () => Promise<DailyPick | null>,
  timeoutMs = PICK_TIMEOUT_MS,
): Promise<DailyPick | null> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<null>((resolve) => {
    timer = setTimeout(() => resolve(null), timeoutMs);
  });
  try {
    return await Promise.race([load().catch(() => null), timeout]);
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Aligned with `_fold` and `_HIDDEN` in scripts/display_title.py (#447): format characters (Unicode Cf: zero-width,
 * bidi controls, soft hyphen and the like) are removed; controls (Cc: newline, tab), line separators (Zl) and
 * paragraph separators (Zp) become spaces. A title made only of these would otherwise render a blank headline.
 * Unlike `_fold`, no NFKC or casefolding: that is for the backend's matching, not for display.
 *
 * Ahead of the backend: private-use (Co) and unassigned (Cn) code points are removed too, and a run of nonspacing
 * marks (Mn) is cut to `MAX_MARKS`, so a "Zalgo" title cannot spill over the lines above and below. Ben's next PR adds
 * Co, Cn and an Mn limit to `_HIDDEN`; `MAX_MARKS` = 2 is provisional, to be aligned with Ben's
 * display-title-coverage PR. Which code points count as Cn follows the JS engine's Unicode version, which may lag or
 * lead Python's.
 *
 * Also removed: characters that render blank but are not Cf, Co or Cn (#443 L1, aligned with `_BLANK` in #450): the
 * Hangul fillers U+115F, U+1160, U+3164 and U+FFA0, the blank Braille pattern U+2800 and the object replacement
 * character U+FFFC. Not `\p{Default_Ignorable_Code_Point}`: that would also strip VS16 (U+FE0F) from emoji.
 */
const INVISIBLE = /[\p{Cf}\p{Co}\p{Cn}\u115F\u1160\u2800\u3164\uFFA0\uFFFC]/gu;
const BREAKS = /[\p{Cc}\p{Zl}\p{Zp}]/gu;
const MAX_MARKS = 2;
const EXTRA_MARKS = new RegExp(`(\\p{Mn}{${MAX_MARKS}})\\p{Mn}+`, "gu");

/**
 * `text` as a reader sees it: format, private-use and unassigned characters removed, runs of combining marks cut to
 * `MAX_MARKS`, controls and line breaks made spaces, trimmed.
 */
export function cleanText(text: string): string {
  return text
    .replace(INVISIBLE, "")
    .replace(EXTRA_MARKS, "$1")
    .replace(BREAKS, " ")
    .trim();
}

/**
 * The large headline of a plain lead, for every kind of pick: Newsroom's `display_title` when it is not empty, else
 * the conclusion's first sentence (up to its first "；", "。", "！" or "？"); the pick's title only when that is empty.
 * All three go through `cleanText` first. No length check here: the backend owns the length, and the CSS line clamp
 * (three lines) handles whatever is left.
 */
export function leadHeadline(pick: Pick): string {
  const display = cleanText(pick.display_title ?? "");
  if (display) return display;
  const sentence = cleanText(pick.conclusion.split(/[；。！？]/)[0] ?? "");
  return sentence || cleanText(pick.title);
}

function labelOf(pick: Pick): LeadLabel {
  if (pick.kind === "regulatory") return "給付·安全性";
  if (pick.url.startsWith("/papers/")) return "文獻";
  return "消息";
}

/**
 * The lead for the home page; falls back to the newest press release when there is no pick, or when the pick's url
 * is not a plain site path (never render an href from the API that `safeSitePath` rejects).
 */
export function chooseLead(
  news: readonly News[],
  pick: Pick | null | undefined,
): Lead | null {
  const url = pick ? safeSitePath(pick.url) : null;
  if (pick && url) {
    const isPressRelease =
      url.startsWith("/news/") && !url.startsWith("/news/events/");
    const item = isPressRelease
      ? news.find((n) => newsPath(n) === url)
      : undefined;
    if (item) return { type: "press", item };
    return {
      type: "plain",
      label: labelOf(pick),
      event: url.startsWith("/news/events/"),
      headline: leadHeadline(pick),
      title: cleanText(pick.title),
      conclusion: pick.conclusion,
      url,
      date: pick.date,
    };
  }
  return news[0] ? { type: "press", item: news[0] } : null;
}

/** Press releases for "更多消息", without the one already shown as the lead. */
export function moreNews(news: readonly News[], lead: Lead | null): News[] {
  return lead?.type === "press"
    ? news.filter((n) => n.id !== lead.item.id)
    : [...news];
}

/** The lead's own page and date: the dateline never shows a day older than the lead, and the ticker leaves it out. */
export function leadRef(lead: Lead): { url: string; date: string } {
  return lead.type === "press"
    ? { url: newsPath(lead.item), date: lead.item.publishedAt }
    : { url: lead.url, date: lead.date };
}

/** Ticker items without the story already shown as the lead, at most `limit` of them. */
export function withoutLead<T extends { url: string }>(
  items: readonly T[],
  lead: Lead | null,
  limit: number,
): T[] {
  const url = lead ? leadRef(lead).url : null;
  return items.filter((item) => item.url !== url).slice(0, limit);
}
