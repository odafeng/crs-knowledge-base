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
 * Zero-width and bidi control characters (U+200B–U+200F, U+202A–U+202E, U+2060, U+2066–U+2069, U+061C, U+FEFF).
 * Invisible, so a title made only of them would render a blank headline. #439 has no merged rule for these yet, so
 * this is the set #446 names; every one of them is a Unicode format character (Cf).
 */
const INVISIBLE =
  /[\u200b-\u200f\u202a-\u202e\u2060\u2066-\u2069\u061c\ufeff]/g;

/** `text` without zero-width or bidi control characters, trimmed. */
export function cleanText(text: string): string {
  return text.replace(INVISIBLE, "").trim();
}

/** The most characters (code points, after `cleanText`) a `display_title` may have to be used as the headline. */
const DISPLAY_TITLE_MAX = 30;

/**
 * The large headline of a plain lead, for every kind of pick: Newsroom's `display_title` when it has 1 to 30
 * characters, else the conclusion's first sentence (up to its first "；", "。", "！" or "？"); the pick's title only
 * when that is empty. All three go through `cleanText` first. Length only decides whether `display_title` is used;
 * nothing is cut here, the CSS line clamp handles the rest.
 */
export function leadHeadline(pick: Pick): string {
  const display = cleanText(pick.display_title ?? "");
  const length = [...display].length;
  if (length >= 1 && length <= DISPLAY_TITLE_MAX) return display;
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
      title: pick.title,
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
