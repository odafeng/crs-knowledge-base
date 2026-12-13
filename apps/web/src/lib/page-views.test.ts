import { afterEach, describe, expect, it, vi } from "vitest";
import {
  dropSourceFromAddressBar,
  landingSource,
  pageViewPath,
  recordPageView,
  withoutSource,
} from "./page-views";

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

  it("counts a path that starts with // as it is, on this site", () => {
    expect(pageViewPath(ORIGIN, "//evil.com/x")).toBe("//evil.com/x");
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

  it("sends the source with the landing view", () => {
    const fetch = vi
      .fn()
      .mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetch);
    recordPageView("/news/x/", "line");
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({
      path: "/news/x/",
      source: "line",
    });
  });

  it("counts the view without its source when the API does not take one yet", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValueOnce(new Response(null, { status: 422 }))
      .mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetch);
    recordPageView("/news/x/", "line");
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
    expect(JSON.parse(fetch.mock.calls[1][1].body)).toEqual({
      path: "/news/x/",
    });
  });

  it("sends a view without a source only once, whatever the answer", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValue(new Response(null, { status: 422 }));
    vi.stubGlobal("fetch", fetch);
    recordPageView("/news/x/");
    await Promise.resolve();
    await Promise.resolve();
    expect(fetch).toHaveBeenCalledTimes(1);
  });

  it("ignores a failed request", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    expect(() => recordPageView("/")).not.toThrow();
    await Promise.resolve();
  });
});

describe("landingSource", () => {
  it("reads the label LINE links carry", () => {
    expect(landingSource(`${ORIGIN}/news/x/?src=line`)).toBe("line");
    expect(landingSource(`${ORIGIN}/?src=line-reply`)).toBe("line-reply");
  });

  it("sends nothing without a label in the API's format", () => {
    for (const href of [
      `${ORIGIN}/news/x/`,
      `${ORIGIN}/news/x/?src=`,
      `${ORIGIN}/news/x/?src=LINE`,
      `${ORIGIN}/news/x/?src=https%3A%2F%2Fline.me%2F`,
      `${ORIGIN}/news/x/?src=${"a".repeat(21)}`,
    ]) {
      expect(landingSource(href)).toBeNull();
    }
  });
});

describe("withoutSource", () => {
  it("takes the label out and keeps the rest of the address", () => {
    expect(withoutSource(`${ORIGIN}/news/x/?src=line`)).toBe("/news/x/");
    expect(withoutSource(`${ORIGIN}/topics/?q=braf&src=line#top`)).toBe(
      "/topics/?q=braf#top",
    );
    expect(withoutSource(`${ORIGIN}/?src=LINE`)).toBe("/");
  });

  it("leaves an address without the label alone", () => {
    expect(withoutSource(`${ORIGIN}/news/x/?q=1`)).toBeNull();
  });

  it("keeps an address that starts with slashes on this origin", () => {
    const clean = withoutSource(`${ORIGIN}//evil.com/x?src=line`);
    expect(clean).toBe("/evil.com/x");
    expect(new URL(clean!, ORIGIN).origin).toBe(ORIGIN);
    expect(withoutSource(`${ORIGIN}///x?src=line`)).toBe("/x");
    expect(withoutSource(`${ORIGIN}//evil.com/x?q=1&src=line#top`)).toBe(
      "/evil.com/x?q=1#top",
    );
  });
});

describe("dropSourceFromAddressBar", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("replaces the address with the cleaned one", () => {
    const replace = vi.fn();
    dropSourceFromAddressBar(replace, `${ORIGIN}//evil.com/x?src=line#top`);
    expect(replace).toHaveBeenCalledExactlyOnceWith("/evil.com/x#top");
  });

  it("leaves an address without the label alone", () => {
    const replace = vi.fn();
    dropSourceFromAddressBar(replace, `${ORIGIN}/news/x/?q=1`);
    expect(replace).not.toHaveBeenCalled();
  });

  it("still lets the view be counted when the browser refuses the new address", () => {
    const fetch = vi
      .fn()
      .mockResolvedValue(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetch);
    const href = `${ORIGIN}/news/x/?src=line`;
    const replace = vi.fn(() => {
      throw new DOMException("refused", "SecurityError");
    });
    // The same order as SiteAnalytics: read the label, clean the address, then count.
    const source = landingSource(href);
    expect(() => dropSourceFromAddressBar(replace, href)).not.toThrow();
    recordPageView("/news/x/", source);
    expect(replace).toHaveBeenCalledOnce();
    expect(JSON.parse(fetch.mock.calls[0][1].body)).toEqual({
      path: "/news/x/",
      source: "line",
    });
  });
});
