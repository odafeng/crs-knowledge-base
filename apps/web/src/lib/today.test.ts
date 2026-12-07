import { describe, expect, it } from "vitest";
import { dayAfter, forDay, taipeiToday } from "./today";

describe("the reader's date on cached pages (#402)", () => {
  it("turns over at midnight in Taipei", () => {
    expect(taipeiToday(new Date("2026-12-07T15:59:00Z"))).toBe("2026-12-07");
    expect(taipeiToday(new Date("2026-12-07T16:00:00Z"))).toBe("2026-12-08");
  });

  it("steps to the next day across months and years", () => {
    expect(dayAfter("2026-12-31")).toBe("2027-01-01");
    expect(dayAfter("2028-02-28")).toBe("2028-02-29");
  });

  it("picks the entry for the reader's day, else the latest due, else the first", () => {
    const entries = [{ date: "2026-12-07" }, { date: "2026-12-08" }];
    expect(forDay(entries, "2026-12-07")).toBe(entries[0]);
    expect(forDay(entries, "2026-12-08")).toBe(entries[1]);
    // A page left in the cache over several quiet days still shows the newest pick.
    expect(forDay(entries, "2026-12-10")).toBe(entries[1]);
    // A browser clock behind the server's falls back to the first.
    expect(forDay(entries, "2026-12-06")).toBe(entries[0]);
    expect(forDay([], "2026-12-07")).toBeUndefined();
  });
});
