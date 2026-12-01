import { describe, expect, it } from "vitest";
import { analyticsEnabled, analyticsUrl } from "./analytics";

describe("analyticsUrl", () => {
  it("drops query strings and fragments", () => {
    expect(analyticsUrl("https://guthub.tw/updates/?q=ctDNA#q")).toBe(
      "https://guthub.tw/updates/",
    );
    expect(analyticsUrl("https://guthub.tw/papers/x/?utm_source=line")).toBe(
      "https://guthub.tw/papers/x/",
    );
  });

  it("sends nothing for pages that handle tokens or private data", () => {
    for (const path of [
      "/auth/callback?code=abc",
      "/unsubscribe/?token=t",
      "/account/",
      "/admin/feedback/",
      "/admin",
    ]) {
      expect(analyticsUrl(`https://guthub.tw${path}`)).toBeNull();
    }
    expect(analyticsUrl("not a url")).toBeNull();
  });

  it("still counts pages that only start with the same letters", () => {
    expect(analyticsUrl("https://guthub.tw/authors/")).toBe(
      "https://guthub.tw/authors/",
    );
  });
});

describe("analyticsEnabled", () => {
  it("is on only for the production deployment of guthub.tw", () => {
    expect(
      analyticsEnabled({
        VERCEL_ENV: "production",
        VERCEL_PROJECT_PRODUCTION_URL: "guthub.tw",
      }),
    ).toBe(true);
    expect(
      analyticsEnabled({
        VERCEL_ENV: "production",
        VERCEL_PROJECT_PRODUCTION_URL: "www.guthub.tw",
      }),
    ).toBe(true);
    expect(
      analyticsEnabled({
        VERCEL_ENV: "preview",
        VERCEL_PROJECT_PRODUCTION_URL: "guthub.tw",
      }),
    ).toBe(false);
    expect(
      analyticsEnabled({
        VERCEL_ENV: "production",
        VERCEL_PROJECT_PRODUCTION_URL: "guthub-lyart.vercel.app",
      }),
    ).toBe(false);
    expect(analyticsEnabled({})).toBe(false);
  });
});
