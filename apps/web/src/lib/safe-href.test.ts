import { describe, expect, it } from "vitest";
import { safeSitePath, SITE_PATH } from "./safe-href";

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
});
