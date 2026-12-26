import { describe, expect, it, vi } from "vitest";
import { ApiError, getPaper, type Paper } from "./api";

const BASE_URL = "https://api.example.test/api/v1";

const paper: Paper = {
  id: "beacon-2019",
  slug: "beacon-2019",
  topic: "mCRC-BRAF-V600E",
  year: 2019,
  journal: "NEJM",
  studyType: "Phase 3 RCT",
  regimen: "EC ± binimetinib vs cetux+chemo",
  endpoint: "OS (co-primary)",
  result: "mOS 9.0 vs 5.4 mo, HR 0.52",
  bottomLine: "首次證實 BRAF+EGFR 雙阻斷在 2L+ BRAF V600E mCRC 的 OS 獲益",
  relations: [],
  source: "curated",
  reviewedAt: "2026-06-07",
  detailHtml: "",
};

describe("content API client", () => {
  it("reads the shared Paper contract without using a shared cache", async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValue(Response.json(paper));
    await expect(
      getPaper(paper.id, { baseUrl: BASE_URL, fetcher }),
    ).resolves.toEqual(paper);
    expect(fetcher).toHaveBeenCalledWith(`${BASE_URL}/papers/beacon-2019`, {
      cache: "no-store",
      headers: { accept: "application/json" },
    });
  });

  it("encodes IDs and strips a trailing slash on baseUrl", async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValue(Response.json(paper));
    await getPaper("id/with?query", {
      fetcher,
      baseUrl: `${BASE_URL}/`,
    });
    expect(fetcher.mock.calls[0][0]).toBe(
      `${BASE_URL}/papers/id%2Fwith%3Fquery`,
    );
  });

  it("rejects an empty or whitespace baseUrl without calling fetch (#443)", async () => {
    const fetcher = vi.fn<typeof fetch>();
    await expect(
      getPaper(paper.id, { baseUrl: "   ", fetcher }),
    ).rejects.toThrow("getPaper requires a non-empty baseUrl");
    expect(fetcher).not.toHaveBeenCalled();
  });

  it("preserves a structured API failure for the UI", async () => {
    const fetcher = vi.fn<typeof fetch>().mockResolvedValue(
      Response.json(
        {
          error: {
            code: "not_found",
            message: "找不到文獻",
            requestId: "test-request",
          },
        },
        { status: 404 },
      ),
    );
    await expect(
      getPaper("missing", { baseUrl: BASE_URL, fetcher }),
    ).rejects.toMatchObject({
      name: "ApiError",
      status: 404,
      code: "not_found",
      message: "找不到文獻",
    });
  });

  it("handles non-JSON failures without displaying a server's HTML", async () => {
    const fetcher = vi
      .fn<typeof fetch>()
      .mockResolvedValue(
        new Response("<h1>proxy unavailable</h1>", { status: 503 }),
      );
    const failure = getPaper("id", { baseUrl: BASE_URL, fetcher });
    await expect(failure).rejects.toBeInstanceOf(ApiError);
    await expect(failure).rejects.toMatchObject({
      status: 503,
      message: "無法載入文獻，請稍後再試。",
    });
  });

  it("lets the caller recover from a network failure", async () => {
    const failure = new TypeError("network unavailable");
    const fetcher = vi.fn<typeof fetch>().mockRejectedValue(failure);
    await expect(getPaper("id", { baseUrl: BASE_URL, fetcher })).rejects.toBe(
      failure,
    );
  });
});
