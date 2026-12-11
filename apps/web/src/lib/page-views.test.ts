import { afterEach, describe, expect, it, vi } from "vitest";
import { pageViewPath, recordPageView } from "./page-views";

const ORIGIN = "https://guthub.tw";

describe("pageViewPath", () => {
  it("counts public pages by path only", () => {
    expect(pageViewPath(ORIGIN, "/")).toBe("/");
    expect(pageViewPath(ORIGIN, "/papers/keynote-177/")).toBe(
      "/papers/keynote-177/",
    );
    expect(pageViewPath(ORIGIN, "/authors/")).toBe("/authors/");
  });

  it("counts nothing on pages that handle tokens or private data", () => {
    for (const path of [
      "/auth/callback/",
      "/unsubscribe/",
      "/account/",
      "/admin",
    ]) {
      expect(pageViewPath(ORIGIN, path)).toBeNull();
    }
  });

  it("keeps long paths within the API's limit", () => {
    const path = pageViewPath(ORIGIN, `/topics/${"大腸".repeat(40)}/`);
    expect(path?.length).toBe(200);
    expect(path).toMatch(/^\/[^\s?#]*$/);
  });
});

describe("recordPageView", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("posts the path without credentials and survives leaving the page", () => {
    const fetch = vi
      .fn()
      .mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetch);
    recordPageView("/updates/");
    const [url, init] = fetch.mock.calls[0];
    expect(String(url)).toMatch(/\/page-views$/);
    expect(init.credentials).toBe("omit");
    expect(init.keepalive).toBe(true);
    expect(init.headers).not.toHaveProperty("Authorization");
    expect(JSON.parse(init.body)).toEqual({ path: "/updates/" });
  });

  it("ignores a failed request", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    expect(() => recordPageView("/")).not.toThrow();
    await Promise.resolve();
  });
});
