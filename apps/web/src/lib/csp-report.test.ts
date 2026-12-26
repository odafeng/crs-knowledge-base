import { describe, expect, it } from "vitest";
import { createThrottle, isCspReportType, parseCspReports } from "./csp-report";

const LEGACY = "application/csp-report";
const REPORTS = "application/reports+json";

const legacy = (report: Record<string, unknown>) =>
  JSON.stringify({ "csp-report": report });
const violation = (effectiveDirective: string, extra = {}) => ({
  type: "csp-violation",
  url: "https://guthub.tw/account/?token=secret",
  body: { effectiveDirective, ...extra },
});

describe("isCspReportType", () => {
  it("accepts both report formats, with parameters", () => {
    expect(isCspReportType(LEGACY)).toBe(true);
    expect(isCspReportType("application/reports+json; charset=utf-8")).toBe(
      true,
    );
    expect(isCspReportType("application/json")).toBe(false);
    expect(isCspReportType("")).toBe(false);
  });
});

describe("parseCspReports", () => {
  it("reads effective-directive from application/csp-report", () => {
    expect(
      parseCspReports(LEGACY, legacy({ "effective-directive": "img-src" })),
    ).toEqual(["img-src"]);
  });

  it("falls back to the first word of violated-directive", () => {
    expect(
      parseCspReports(
        LEGACY,
        legacy({ "violated-directive": "connect-src 'self' https://x.test" }),
      ),
    ).toEqual(["connect-src"]);
  });

  it("reads csp-violation entries from application/reports+json only", () => {
    const body = JSON.stringify([
      violation("font-src"),
      { type: "deprecation", body: { effectiveDirective: "img-src" } },
      violation("frame-src"),
    ]);
    expect(parseCspReports(REPORTS, body)).toEqual(["font-src", "frame-src"]);
  });

  it("folds -elem and -attr into script-src and style-src", () => {
    const body = JSON.stringify(
      [
        "script-src-elem",
        "script-src-attr",
        "style-src-elem",
        "style-src-attr",
      ].map((d) => violation(d)),
    );
    expect(parseCspReports(REPORTS, body)).toEqual([
      "script-src",
      "script-src",
      "style-src",
      "style-src",
    ]);
  });

  it("records directives off the allowlist as other", () => {
    const body = JSON.stringify([
      violation("trusted-types"),
      violation("<script>alert(1)</script>"),
      violation("prefetch-src"),
    ]);
    expect(parseCspReports(REPORTS, body)).toEqual(["other", "other", "other"]);
  });

  it("returns [] for broken JSON or the wrong shape, without throwing", () => {
    for (const [type, body] of [
      [LEGACY, "{not json"],
      [LEGACY, ""],
      [LEGACY, "null"],
      [LEGACY, JSON.stringify({ "csp-report": "img-src" })],
      [LEGACY, legacy({ "effective-directive": 42 })],
      [LEGACY, JSON.stringify([violation("img-src")])],
      [REPORTS, JSON.stringify({ type: "csp-violation" })],
      [REPORTS, JSON.stringify([{ type: "csp-violation", body: null }])],
      [REPORTS, JSON.stringify([null, 1, "x"])],
      ["application/json", legacy({ "effective-directive": "img-src" })],
    ])
      expect(parseCspReports(type, body)).toEqual([]);
  });

  it("keeps at most 20 reports", () => {
    const body = JSON.stringify(
      Array.from({ length: 50 }, () => violation("img-src")),
    );
    expect(parseCspReports(REPORTS, body)).toHaveLength(20);
  });

  it("returns nothing from the report but the directive name", () => {
    const leaky = {
      "blocked-uri": "https://evil.example/?email=a@b.c",
      "document-uri": "https://guthub.tw/account/?email=a@b.c",
      referrer: "https://evil.example/",
      "source-file": "https://evil.example/x.js",
      "script-sample": "fetch('https://evil.example')",
      "line-number": 12,
      "status-code": 200,
    };
    const results = [
      parseCspReports(
        LEGACY,
        legacy({ ...leaky, "effective-directive": "script-src-elem" }),
      ),
      parseCspReports(
        LEGACY,
        legacy({ ...leaky, "effective-directive": "https://evil.example/" }),
      ),
      parseCspReports(
        REPORTS,
        JSON.stringify([
          violation("img-src", {
            blockedURL: leaky["blocked-uri"],
            documentURL: leaky["document-uri"],
            sample: leaky["script-sample"],
          }),
        ]),
      ),
    ];
    expect(results).toEqual([["script-src"], ["other"], ["img-src"]]);
    const serialized = JSON.stringify(results);
    for (const fragment of ["evil", "@", "http"])
      expect(serialized).not.toContain(fragment);
  });
});

describe("createThrottle", () => {
  const clock = () => {
    let time = 1_000_000;
    return {
      now: () => time,
      advance: (ms: number) => {
        time += ms;
      },
    };
  };

  it("lets a directive through once per 60 seconds", () => {
    const { now, advance } = clock();
    const shouldRecord = createThrottle(60_000, now);
    expect(shouldRecord("img-src")).toBe(true);
    advance(59_999);
    expect(shouldRecord("img-src")).toBe(false);
    advance(1);
    expect(shouldRecord("img-src")).toBe(true);
    expect(shouldRecord("img-src")).toBe(false);
  });

  it("throttles each directive on its own", () => {
    const { now } = clock();
    const shouldRecord = createThrottle(60_000, now);
    expect(shouldRecord("img-src")).toBe(true);
    expect(shouldRecord("script-src")).toBe(true);
    expect(shouldRecord("img-src")).toBe(false);
    expect(shouldRecord("other")).toBe(true);
  });

  it("stays bounded under a flood of junk directives", () => {
    const { now, advance } = clock();
    const shouldRecord = createThrottle(60_000, now);
    for (let i = 0; i < 1000; i++) {
      shouldRecord(Math.random().toString(36).slice(2));
      advance(Math.floor(Math.random() * 120_000));
    }
    for (const d of ["img-src", "script-src", "form-action"]) shouldRecord(d);
    // 14 allowlisted directives + "other" = 15 keys max (#459 / #443).
    expect(shouldRecord.size()).toBeLessThanOrEqual(15);
  });
});
