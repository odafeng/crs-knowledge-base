import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { plainHeadline } from "./plain-headline";

type Case = { name: string; segments: (string | null)[]; expected: string };

// The same file the API's pytest and SQL tests read, so the three implementations cannot drift apart.
const fixture = JSON.parse(
  readFileSync(
    fileURLToPath(
      new URL(
        "../../../../contracts/plain-headline-cases.json",
        import.meta.url,
      ),
    ),
    "utf8",
  ),
) as { cases: Case[] };

const REQUIRED = [
  "adage",
  "latin-latin",
  "cjk-cjk",
  "cjk-latin",
  "latin-cjk",
  "digit-letter",
  "digit-digit",
  "letter-digit",
  "trailing-space",
  "leading-space",
  "trailing-newline",
  "paren-no-space",
  "percent-no-space",
  "punctuation-no-space",
  "hyphen-end-no-space",
  "fullwidth-digit",
  "accented",
  "empty-segment-skipped",
  "null-segment-skipped",
  "all-empty",
  "all-null-or-empty",
  "single",
  "three-latin",
  "empty-between-cjk",
  "inner-space-segment",
];

describe("plainHeadline", () => {
  it("has every required shared case, so a truncated fixture fails", () => {
    const names = fixture.cases.map((c) => c.name);
    expect(names).toEqual(expect.arrayContaining(REQUIRED));
    expect(new Set(names).size).toBe(names.length);
  });

  it.each(fixture.cases.map((c) => [c.name, c] as const))(
    "%s",
    (_name, { segments, expected }) => {
      expect(plainHeadline(segments)).toBe(expected);
    },
  );

  it("never throws on undefined or null segments", () => {
    expect(plainHeadline([undefined, "oxaliplatin", null, "grade"])).toBe(
      "oxaliplatin grade",
    );
    expect(plainHeadline([undefined, null, undefined])).toBe("");
  });
});
