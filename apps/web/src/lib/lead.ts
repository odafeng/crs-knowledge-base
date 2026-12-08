// Home page lead story: the backend's daily pick decides it; the frontend only maps it to a layout.
import type { DailyPick } from "./daily";
import { safeSitePath } from "./safe-href";
import { newsPath, type News } from "./site";

export type Pick = NonNullable<DailyPick["pick"]>;
/** The pick with Newsroom's short Chinese headline, which newer APIs add and older ones leave out. */
export type PickWithDisplayTitle = Pick & { display_title?: string | null };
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

/** Longest headline taken from a conclusion, counting the closing "…". */
export const HEADLINE_MAX = 40;

const chars = (text: string) => Array.from(text);
// A run of these is one word: "panitumumab", "69.7%", "RAS-wt". A cut never falls inside one.
const WORD_CHAR = /[A-Za-z0-9.%+\-]/;

/** Cuts `text` to at most `max` characters, ellipsis included, without splitting a word. */
function shorten(text: string, max = HEADLINE_MAX): string {
  const all = chars(text);
  if (all.length <= max) return text;
  let cut = max - 1;
  while (cut > 0 && WORD_CHAR.test(all[cut - 1]) && WORD_CHAR.test(all[cut]))
    cut--;
  if (cut === 0) cut = max - 1;
  return `${all
    .slice(0, cut)
    .join("")
    .replace(/[\s、，,：:（(]+$/, "")}…`;
}

/**
 * The large headline of a plain lead, for every kind of pick: Newsroom's `display_title` when there is one, else
 * the conclusion's first sentence (the part after its first "：" when the sentence is too long), cut to
 * HEADLINE_MAX; the pick's title only when the conclusion is empty.
 */
export function leadHeadline(pick: {
  title: string;
  conclusion: string;
  display_title?: unknown;
}): string {
  const display =
    typeof pick.display_title === "string" ? pick.display_title.trim() : "";
  if (display) return display;
  const sentence = (pick.conclusion.split(/[；。！？]/)[0] ?? "").trim();
  if (!sentence) return pick.title;
  if (chars(sentence).length <= HEADLINE_MAX) return sentence;
  const colon = sentence.indexOf("：");
  const afterColon = colon >= 0 ? sentence.slice(colon + 1).trim() : "";
  return shorten(afterColon || sentence);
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
  pick: PickWithDisplayTitle | null | undefined,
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
