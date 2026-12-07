import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { safeExternalUrl, safeSitePath, SITE_PATH } from "./safe-href";

describe("safeSitePath", () => {
  it.each(["/news/x/", "/papers/concur/", "/news/events/2026-12-05-abc/"])(
    "keeps the site path %s",
    (path) => {
      expect(safeSitePath(path)).toBe(path);
      expect(SITE_PATH.test(path)).toBe(true);
    },
  );

  it.each([
    "//evil.example/",
    "/%2F%2Fevil.example/",
    "/%5Cevil.example/",
    "/%09//evil.example/",
    "/\\evil",
    "/\t/evil",
    "javascript:alert(1)",
    "JavaScript:alert(1)",
    "vbscript:msgbox(1)",
    "VBScript:msgbox(1)",
    "VBSCRIPT:msgbox(1)",
    " /news/x/",
    "\n/news/x/",
    "\t/news/x/",
    "\tjavascript:alert(1)",
    " javascript:alert(1)",
    "\nvbscript:msgbox(1)",
    "/news/x/\n",
    "/news/x/\t",
    "/news/x/ ",
    "data:text/html,x",
    "https://evil.example/",
    "",
  ])("rejects %j", (path) => {
    expect(safeSitePath(path)).toBeNull();
  });

  it.each([null, undefined, 42, {}])("rejects the non-string %j", (value) => {
    expect(safeSitePath(value)).toBeNull();
  });
  it("matches the DailyPick.url pattern in the API contract", () => {
    const spec = readFileSync(
      new URL("../../../../contracts/openapi.yaml", import.meta.url),
      "utf8",
    );
    const dailyPick = spec.slice(spec.indexOf("\n    DailyPick:"));
    const pattern = /\n {16}pattern: '([^']+)'/.exec(dailyPick)?.[1];
    expect(pattern && new RegExp(pattern).source).toBe(SITE_PATH.source);
  });
});

describe("safeExternalUrl", () => {
  it.each([
    "https://www.fda.gov/drugs",
    "https://info.nhi.gov.tw/INAE5000/INAE5001S01?DurgFileName=9.69",
    "https://example.org/a%20b?x=1#y",
  ])("keeps the https URL %s", (url) => {
    expect(safeExternalUrl(url)).toBe(url);
  });

  it.each([
    "http://www.fda.gov/drugs",
    "javascript:alert(1)",
    "JavaScript:alert(1)",
    "vbscript:msgbox(1)",
    "data:text/html,x",
    " https://example.org/",
    "\thttps://example.org/",
    "\nhttps://example.org/",
    "https://example.org/\n",
    "https://exa mple.org/",
    "https://",
    "//example.org/",
    "/news/x/",
    "HTTPS://example.org/",
    "",
  ])("rejects %j", (url) => {
    expect(safeExternalUrl(url)).toBeNull();
  });

  it.each([null, undefined, 42, {}])("rejects the non-string %j", (value) => {
    expect(safeExternalUrl(value)).toBeNull();
  });
});
