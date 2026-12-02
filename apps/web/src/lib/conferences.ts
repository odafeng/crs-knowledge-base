// International meetings for colorectal surgeons (H16 #372): dates and places as each society's own site states them,
// with the page they were read from. Past editions drop off by date; an edition whose dates are not out yet is listed
// apart, never with a guessed date. scripts/refresh_conferences.py keeps the file current every month, and the pages
// read it from GitHub (the repository is public) so its commits reach the site within the hour, without a deploy.
import data from "./conferences.json";

/** The lanes of the year map and the page's filters, in the order a colorectal surgeon reads them. */
export const FIELDS = {
  colorectal: "大腸直腸外科",
  oncology: "腫瘤",
  gi: "消化與內視鏡",
  mis: "微創與機器人",
  surgery: "外科綜合",
} as const;
export type Field = keyof typeof FIELDS;

export type Conference = {
  key: string;
  name: string;
  society: string;
  field: Field;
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

export const CONFERENCES: readonly Conference[] =
  data.conferences as Conference[];

const LIVE_URL =
  "https://raw.githubusercontent.com/odafeng/crs-knowledge-base/main/apps/web/src/lib/conferences.json";
const ISO = /^\d{4}-\d{2}-\d{2}$/;
const CONTROL = /[\u0000-\u001f\u007f]/g;
const isText = (v: unknown): v is string =>
  typeof v === "string" && v.trim() !== "" && !v.match(CONTROL);
const isHttps = (v: unknown) => isText(v) && v.startsWith("https://");

/** An entry the pages can show: an official source for every date, and dates in pairs. A place may lag the dates. */
export function wellFormed(value: unknown): value is Conference {
  if (typeof value !== "object" || value === null) return false;
  const c = value as Record<string, unknown>;
  if (![c.key, c.name, c.society].every(isText)) return false;
  if (typeof c.field !== "string" || !(c.field in FIELDS)) return false;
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

const DAY = 86_400_000;
const utc = (iso: string) => Date.parse(`${iso}T00:00:00Z`);
const compact = (iso: string) => iso.replaceAll("-", "");
const nextDay = (iso: string) =>
  new Date(utc(iso) + DAY).toISOString().slice(0, 10);

/** Whole days from today to the first day; 0 on the day itself. */
export function daysUntil(start: string, today: string): number {
  return Math.round((utc(start) - utc(today)) / DAY);
}

const WEEKDAYS = ["日", "一", "二", "三", "四", "五", "六"];

/** 週四 for 2027-01-21. */
export function weekday(iso: string): string {
  return `週${WEEKDAYS[new Date(utc(iso)).getUTCDay()]}`;
}

/** The day numbers on a card under its starting month: 21–23, or 30–7/3 when the meeting runs into the next month. */
export function dayRange(start: string, end: string): string {
  const [, m1, d1] = parts(start);
  const [, m2, d2] = parts(end);
  if (start === end) return `${d1}`;
  return m1 === m2 ? `${d1}–${d2}` : `${d1}–${m2}/${d2}`;
}

/** Where a meeting sits on a year map that starts on the first day of `from`'s month and runs twelve months. */
export function mapSpan(
  conference: Conference,
  from: string,
): { left: number; width: number } | null {
  if (!conference.start || !conference.end) return null;
  const [year, month] = parts(from);
  const begin = Date.UTC(year, month - 1, 1);
  const finish = Date.UTC(year, month + 11, 1);
  const start = utc(conference.start);
  const end = utc(conference.end) + DAY;
  if (end <= begin || start >= finish) return null;
  const total = finish - begin;
  const left = ((Math.max(start, begin) - begin) / total) * 100;
  const right = ((Math.min(end, finish) - begin) / total) * 100;
  return { left, width: right - left };
}

/** Where a day sits on the year map, in percent: today's marker. */
export function mapPoint(day: string, from: string): number {
  const [year, month] = parts(from);
  const begin = Date.UTC(year, month - 1, 1);
  return ((utc(day) - begin) / (Date.UTC(year, month + 11, 1) - begin)) * 100;
}

/** The twelve month labels of the year map, starting at `from`'s month. */
export function mapMonths(from: string): string[] {
  const [year, month] = parts(from);
  return Array.from({ length: 12 }, (_, i) => {
    const m = ((month - 1 + i) % 12) + 1;
    return m === 1 || i === 0
      ? `${year + Math.floor((month - 1 + i) / 12)}年${m}月`
      : `${m}月`;
  });
}

/** A Google Calendar link that adds the meeting as an all-day event. */
export function googleCalendarUrl(conference: Conference): string | null {
  if (!conference.start || !conference.end) return null;
  const params = new URLSearchParams({
    action: "TEMPLATE",
    text: conference.name,
    dates: `${compact(conference.start)}/${compact(nextDay(conference.end))}`,
    details: `${conference.society}\n${conference.url}`,
  });
  if (conference.place) params.set("location", conference.place);
  return `https://calendar.google.com/calendar/render?${params}`;
}

/** iCalendar TEXT: every kind of line break becomes \n and other control characters go, so no value can start a
 * property of its own. */
const icsText = (value: string) =>
  value
    .replace(/[\\;,]/g, (c) => `\\${c}`)
    .replace(/\r\n|\r|\n/g, "\\n")
    .replace(CONTROL, "");

const encoder = new TextEncoder();

/** RFC 5545 folds lines longer than 75 bytes; Chinese text reaches that quickly. Never splits a character. */
function fold(line: string): string {
  const out: string[] = [];
  let current = "";
  for (const char of line) {
    const limit = out.length === 0 ? 75 : 74; // continuation lines start with a space
    if (encoder.encode(current + char).length > limit) {
      out.push(current);
      current = "";
    }
    current += char;
  }
  out.push(current);
  return out.join("\r\n ");
}

/** Every announced meeting as an iCalendar feed, for a reader's calendar to subscribe to. */
export function toIcs(list: readonly Conference[], stamp: string): string {
  const lines = [
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//GutHub//Conferences//ZH-TW",
    "CALSCALE:GREGORIAN",
    "X-WR-CALNAME:GutHub 國際研討會",
  ];
  for (const c of list) {
    if (!c.start || !c.end) continue;
    lines.push(
      "BEGIN:VEVENT",
      `UID:${c.key}-${c.start}@guthub.tw`,
      `DTSTAMP:${compact(stamp)}T000000Z`,
      `DTSTART;VALUE=DATE:${compact(c.start)}`,
      `DTEND;VALUE=DATE:${compact(nextDay(c.end))}`,
      `SUMMARY:${icsText(c.name)}`,
      ...(c.place ? [`LOCATION:${icsText(c.place)}`] : []),
      `DESCRIPTION:${icsText(`${c.society}\n${c.url}`)}`,
      `URL:${c.url}`,
      "END:VEVENT",
    );
  }
  lines.push("END:VCALENDAR");
  return lines.map(fold).join("\r\n") + "\r\n";
}
