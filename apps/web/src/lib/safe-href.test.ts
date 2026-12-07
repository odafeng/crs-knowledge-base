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
    "javascript:alert(1)",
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
