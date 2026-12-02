import { describe, expect, it } from "vitest";
import {
  wellFormed,
  dayRange,
  daysUntil,
  googleCalendarUrl,
  mapMonths,
  mapPoint,
  mapSpan,
  toIcs,
  weekday,
  byMonth,
  CONFERENCES,
  dateRange,
  ongoing,
  taipeiToday,
  unannounced,
  upcoming,
  type Conference,
} from "./conferences";

const meeting = (
  key: string,
  start: string | null,
  end: string | null,
): Conference => ({
  key,
  name: key.toUpperCase(),
  society: "Society",
  field: "colorectal",
  start,
  end,
  place: start ? "美國・芝加哥" : null,
  url: `https://example.org/${key}`,
  source: `https://example.org/${key}/dates`,
  checked: "2026-12-02",
});

describe("conferences (H16)", () => {
  const list = [
    meeting("escp", "2027-09-22", "2027-09-24"),
    meeting("asco-gi", "2027-01-21", "2027-01-23"),
    meeting("past", "2026-10-01", "2026-10-03"),
    meeting("tripartite", null, null),
  ];

  it("lists meetings that have not ended, soonest first, until their last day", () => {
    expect(upcoming(list, "2026-12-02").map((c) => c.key)).toEqual([
      "asco-gi",
      "escp",
    ]);
    expect(upcoming(list, "2027-01-23").map((c) => c.key)).toContain("asco-gi");
    expect(upcoming(list, "2027-01-24").map((c) => c.key)).not.toContain(
      "asco-gi",
    );
  });

  it("keeps meetings without announced dates apart, never dated", () => {
    expect(unannounced(list, "2026-12-02").map((c) => c.key)).toEqual([
      "past",
      "tripartite",
    ]);
  });

  it("marks a meeting under way", () => {
    expect(ongoing(list[1], "2027-01-22")).toBe(true);
    expect(ongoing(list[1], "2027-01-24")).toBe(false);
  });

  it("writes date ranges the way Taiwanese readers do", () => {
    expect(dateRange("2027-04-24", "2027-04-27")).toBe("2027 年 4 月 24–27 日");
    expect(dateRange("2027-06-30", "2027-07-03")).toBe(
      "2027 年 6 月 30 日–7 月 3 日",
    );
    expect(dateRange("2027-12-30", "2028-01-02")).toBe(
      "2027 年 12 月 30 日–2028 年 1 月 2 日",
    );
    expect(dateRange("2027-05-01", "2027-05-01")).toBe("2027 年 5 月 1 日");
  });

  it("groups by starting month", () => {
    expect(
      byMonth(upcoming(list, "2026-12-02")).map(([month]) => month),
    ).toEqual(["2027 年 1 月", "2027 年 9 月"]);
  });

  it("takes today in Taiwan, not UTC", () => {
    // 2026-12-31 17:00 UTC is already 2027-01-01 in Taipei.
    expect(taipeiToday(new Date("2026-12-31T17:00:00Z"))).toBe("2027-01-01");
  });
});

describe("conference cards, year map and calendars", () => {
  const gi = meeting("asco-gi", "2027-01-21", "2027-01-23");

  it("shows the day numbers under the starting month", () => {
    expect(dayRange("2027-01-21", "2027-01-23")).toBe("21–23");
    expect(dayRange("2027-06-30", "2027-07-03")).toBe("30–7/3");
    expect(weekday("2027-01-21")).toBe("週四");
    expect(daysUntil("2027-01-21", "2026-12-02")).toBe(50);
  });

  it("places meetings on a twelve-month map from this month", () => {
    expect(mapMonths("2026-12-02")).toEqual([
      "2026年12月",
      "2027年1月",
      "2月",
      "3月",
      "4月",
      "5月",
      "6月",
      "7月",
      "8月",
      "9月",
      "10月",
      "11月",
    ]);
    const span = mapSpan(gi, "2026-12-02")!;
    expect(span.left).toBeGreaterThan(100 / 12);
    expect(span.left).toBeLessThan(200 / 12);
    expect(span.width).toBeGreaterThan(0);
    expect(
      mapSpan(meeting("far", "2028-03-01", "2028-03-03"), "2026-12-02"),
    ).toBeNull();
    expect(mapPoint("2026-12-01", "2026-12-02")).toBe(0);
  });

  it("adds an all-day event to Google Calendar, ending the day after the last day", () => {
    const url = new URL(googleCalendarUrl(gi)!);
    expect(url.searchParams.get("dates")).toBe("20270121/20270124");
    expect(url.searchParams.get("location")).toBe("美國・芝加哥");
    expect(googleCalendarUrl(meeting("tba", null, null))).toBeNull();
  });

  it("writes a valid iCalendar feed with escaped text and folded lines", () => {
    const long = {
      ...gi,
      name: "ESMO Gastrointestinal Cancers Congress; 胃腸道腫瘤年會, 巴塞隆納",
    };
    const ics = toIcs([long, meeting("tba", null, null)], "2026-12-02");
    expect(ics.startsWith("BEGIN:VCALENDAR\r\n")).toBe(true);
    expect(ics.match(/BEGIN:VEVENT/g)).toHaveLength(1);
    expect(ics).toContain("DTSTART;VALUE=DATE:20270121");
    expect(ics).toContain("DTEND;VALUE=DATE:20270124");
    const unfolded = ics.replace(/\r\n /g, "");
    const injected = toIcs(
      [{ ...gi, place: "台北\rDTSTART:19700101\r\nX:1" }],
      "2026-12-02",
    );
    expect(injected.replace(/\r\n /g, "")).toContain(
      "LOCATION:台北\\nDTSTART:19700101\\nX:1",
    );
    expect(injected.match(/^DTSTART/gm)).toHaveLength(1);
    expect(unfolded).toContain("Congress\\; 胃腸道腫瘤年會\\, 巴塞隆納");
    const encoder = new TextEncoder();
    for (const line of ics.split("\r\n")) {
      expect(encoder.encode(line).length).toBeLessThanOrEqual(75);
    }
  });
});

describe("conferences.json", () => {
  it("holds only well-formed entries, one per meeting series", () => {
    const keys = CONFERENCES.map((c) => c.key);
    expect(new Set(keys).size).toBe(keys.length);
    for (const c of CONFERENCES) expect(wellFormed(c), c.key).toBe(true);
  });

  it("refuses entries the pages could not show honestly", () => {
    const good = meeting("ok", "2027-01-21", "2027-01-23");
    expect(wellFormed(good)).toBe(true);
    expect(wellFormed({ ...good, source: "http://x" })).toBe(false);
    expect(wellFormed({ ...good, end: null })).toBe(false);
    expect(wellFormed({ ...good, end: "2027-01-20" })).toBe(false);
    expect(wellFormed({ ...good, place: null })).toBe(true);
    expect(wellFormed({ ...good, place: "" })).toBe(false);
    expect(wellFormed({ ...good, start: "Jan 21" })).toBe(false);
    expect(wellFormed(meeting("tba", null, null))).toBe(true);
    expect(wellFormed({ ...good, field: "dermatology" })).toBe(false);
    expect(wellFormed({ ...good, place: "台北\r\nDTSTART:19700101" })).toBe(
      false,
    );
    expect(wellFormed({ ...good, name: "A\u0007B" })).toBe(false);
  });
});
