import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchPendingNewsEvents, holdReasonLabel } from "./news-review";

describe("holdReasonLabel", () => {
  it("words every reason code the duplicate check can store", () => {
    expect(holdReasonLabel("duplicate_story_key")).toContain("story key");
    expect(holdReasonLabel("duplicate_drug_event_type")).toContain("藥物");
    expect(holdReasonLabel("ambiguous_duplicate")).toContain("疑似重複");
  });

  it("says so when an event carries no reason code", () => {
    expect(holdReasonLabel(null)).toBe("未記錄原因");
  });
});

describe("fetchPendingNewsEvents", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("sends the token and returns an empty list when nothing is held", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValue(new Response(JSON.stringify({ items: [] })));
    vi.stubGlobal("fetch", fetch);
    expect(await fetchPendingNewsEvents("tok")).toEqual([]);
    const [url, init] = fetch.mock.calls[0];
    expect(String(url)).toContain("/admin/news-events");
    expect(init.headers.Authorization).toBe("Bearer tok");
    expect(init.credentials).toBe("omit");
  });

  it("fails loudly instead of showing an empty queue", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response("{}", { status: 403 })),
    );
    await expect(fetchPendingNewsEvents("tok")).rejects.toThrow("403");
  });
});
