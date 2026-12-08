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

/**
 * The large headline of a plain lead, for every kind of pick: Newsroom's `display_title` when there is one, else
 * the conclusion's first sentence (up to its first "；", "。", "！" or "？"); the pick's title only when that is empty.
 * Length is left to the CSS line clamp, never cut here.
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
  return sentence || pick.title;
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
