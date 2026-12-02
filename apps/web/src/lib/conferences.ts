// International meetings for colorectal surgeons (H16 #372): dates and places as each society's own site states them,
// with the page they were read from. Past editions drop off by date; an edition whose dates are not out yet is listed
// apart, never with a guessed date. scripts/refresh_conferences.py keeps the file current every month, and the pages
// read it from GitHub (the repository is public) so its commits reach the site within the hour, without a deploy.
import data from "./conferences.json";

export type Conference = {
  key: string;
  name: string;
  society: string;
  /** ISO dates; null until the society announces them. */
  start: string | null;
  end: string | null;
  /** Where, in Chinese (e.g. 美國・西雅圖); null until announced. */
  place: string | null;
  url: string;
  /** The page the dates and place were read from. */
  source: string;
  /** When the dates were last checked against the source. */
  checked: string;
};

export const CONFERENCES: readonly Conference[] = data.conferences;

const LIVE_URL =
  "https://raw.githubusercontent.com/odafeng/crs-knowledge-base/main/apps/web/src/lib/conferences.json";
const ISO = /^\d{4}-\d{2}-\d{2}$/;
const isText = (v: unknown): v is string =>
  typeof v === "string" && v.trim() !== "";
const isHttps = (v: unknown) => isText(v) && v.startsWith("https://");

/** An entry the pages can show: an official source for every date, and dates in pairs. A place may lag the dates. */
export function wellFormed(value: unknown): value is Conference {
  if (typeof value !== "object" || value === null) return false;
  const c = value as Record<string, unknown>;
  if (![c.key, c.name, c.society].every(isText)) return false;
  if (!isHttps(c.url) || !isHttps(c.source)) return false;
  if (!isText(c.checked) || !ISO.test(c.checked)) return false;
  if (c.place !== null && !isText(c.place)) return false;
  if (c.start === null && c.end === null) return true;
  return (
    isText(c.start) &&
    isText(c.end) &&
    ISO.test(c.start) &&
    ISO.test(c.end) &&
    c.start <= c.end
  );
}

/** The current list from GitHub, cached for an hour; the copy built into the site when that cannot be read. */
export async function loadConferences(): Promise<readonly Conference[]> {
  try {
    const response = await fetch(LIVE_URL, {
      next: { revalidate: 3600 },
      signal: AbortSignal.timeout(5000),
    });
    if (response.ok) {
      const body = (await response.json()) as { conferences?: unknown };
      if (Array.isArray(body.conferences)) {
        const list = body.conferences.filter(wellFormed);
        if (list.length > 0) return list;
      }
    }
  } catch {
    // Fall through to the built-in copy.
  }
  return CONFERENCES;
}

/** Today in Taiwan, as YYYY-MM-DD, so a meeting drops off after its last day here rather than in UTC. */
export function taipeiToday(now = new Date()): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Taipei" }).format(
    now,
  );
}

/** Announced meetings that have not ended, soonest first. */
export function upcoming(
  list: readonly Conference[],
  today: string,
): Conference[] {
  return list
    .filter((c) => c.start && c.end && c.end >= today)
    .sort((a, b) => a.start!.localeCompare(b.start!));
}

/** Meetings whose next dates are not announced yet, including one that has ended until the next is found. */
export function unannounced(
  list: readonly Conference[],
  today: string,
): Conference[] {
  return list
    .filter((c) => !c.start || !c.end || c.end < today)
    .sort((a, b) => a.name.localeCompare(b.name));
}

export function ongoing(conference: Conference, today: string): boolean {
  return Boolean(
    conference.start &&
    conference.end &&
    conference.start <= today &&
    today <= conference.end,
  );
}

const parts = (iso: string) =>
  iso.split("-").map(Number) as [number, number, number];

/** 2027 年 4 月 24–27 日, 2027 年 6 月 30 日–7 月 3 日, or 2027 年 12 月 30 日–2028 年 1 月 2 日. */
export function dateRange(start: string, end: string): string {
  const [y1, m1, d1] = parts(start);
  const [y2, m2, d2] = parts(end);
  const first = `${y1} 年 ${m1} 月 ${d1}`;
  if (start === end) return `${first} 日`;
  if (y1 !== y2) return `${first} 日–${y2} 年 ${m2} 月 ${d2} 日`;
  if (m1 !== m2) return `${first} 日–${m2} 月 ${d2} 日`;
  return `${first}–${d2} 日`;
}

/** The month heading a meeting is listed under: 2027 年 4 月. */
export function monthOf(conference: Conference): string {
  const [year, month] = parts(conference.start!);
  return `${year} 年 ${month} 月`;
}

/** Upcoming meetings grouped under their starting month, in order. */
export function byMonth(
  list: readonly Conference[],
): Array<[month: string, conferences: Conference[]]> {
  const groups = new Map<string, Conference[]>();
  for (const conference of list) {
    const month = monthOf(conference);
    groups.set(month, [...(groups.get(month) ?? []), conference]);
  }
  return [...groups];
}
