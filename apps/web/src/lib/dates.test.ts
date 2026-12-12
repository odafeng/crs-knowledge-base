import { describe, expect, it } from "vitest";
import { longDate } from "./dates";

describe("longDate", () => {
  it.each([
    ["2026-12-08", "2026 年 12 月 8 日"],
    ["2026-01-31", "2026 年 1 月 31 日"],
    ["2028-02-29", "2028 年 2 月 29 日"],
    ["2026-12-08T10:30:00+08:00", "2026 年 12 月 8 日"],
    ["2026-12-08 10:30", "2026 年 12 月 8 日"],
  ])("formats %s", (iso, expected) => {
    expect(longDate(iso)).toBe(expected);
  });

  it.each([
    ["an empty string", ""],
    ["null", null],
    ["undefined", undefined],
    ['"undefined"', "undefined"],
    ["a day that does not exist", "2026-02-30"],
    ["a non-leap 29 February", "2026-02-29"],
    ["month 13", "2026-13-01"],
    ["day 0", "2026-12-00"],
    ["a year and month only", "2026-12"],
    ["a slash date", "2026/12/08"],
  ])("returns null for %s", (_, iso) => {
    expect(longDate(iso)).toBeNull();
  });
});
