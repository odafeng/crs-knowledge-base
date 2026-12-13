import { describe, expect, it } from "vitest";
import { longDate } from "./dates";

describe("longDate", () => {
  it.each([
    ["2026-12-08", "2026 年 12 月 8 日"],
    ["2026-01-31", "2026 年 1 月 31 日"],
    ["2028-02-29", "2028 年 2 月 29 日"],
    ["2026-12-08T10:30:00+08:00", "2026 年 12 月 8 日"],
    ["2026-12-08 10:30", "2026 年 12 月 8 日"],
    // The first year shown (#510).
    ["1900-01-01", "1900 年 1 月 1 日"],
    // Leap years: divisible by 400 is a leap year, otherwise by 4 (#510).
    ["2000-02-29", "2000 年 2 月 29 日"],
    ["2024-02-29", "2024 年 2 月 29 日"],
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
    // Before 1900 counts as unknown (#510).
    ["a year before 1900", "1899-12-31"],
    // A century not divisible by 400 has no 29 February (#510).
    ["29 February 1900", "1900-02-29"],
    ["29 February 2100", "2100-02-29"],
    // Month and day must be two digits each (#510).
    ["a one-digit month and day", "2026-1-5"],
    ["a one-digit day", "2026-01-5"],
    ["a one-digit month", "2026-1-05"],
  ])("returns null for %s", (_, iso) => {
    expect(longDate(iso)).toBeNull();
  });
});
