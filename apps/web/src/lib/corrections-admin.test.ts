import { afterEach, describe, expect, it, vi } from "vitest";
import {
  SUMMARY_MAX,
  TARGET_ID_MAX,
  correctionDraftError,
  createCorrection,
  createErrorMessage,
  deleteCorrection,
  deleteErrorMessage,
  inferTargetFromPage,
  listPublicCorrections,
  resolvePaperId,
  type CorrectionCreated,
  type CorrectionDraft,
} from "./corrections-admin";

const VALID_DRAFT: CorrectionDraft = {
  targetKind: "paper",
  targetId: "BEACON_2019",
  kind: "corrected",
  summary: "OS 中位數由 9.3 改為 9.0 個月。",
  feedbackId: null,
};

const CREATED: CorrectionCreated = {
  id: "00000000-0000-4000-8000-000000000010",
  targetKind: "paper",
  targetId: "BEACON_2019",
  path: "/papers/beacon/",
  kind: "corrected",
  summary: "OS 中位數由 9.3 改為 9.0 個月。",
  correctedOn: "2026-12-26",
  feedbackId: "00000000-0000-4000-8000-000000000020",
  createdAt: "2026-12-26T05:00:00Z",
};

describe("inferTargetFromPage", () => {
  it("infers paper, news, and event targets from site paths", () => {
    expect(inferTargetFromPage("/papers/beacon-2019/")).toEqual({
      targetKind: "paper",
      targetId: "beacon-2019",
      isPaperSlug: true,
    });
    expect(inferTargetFromPage("/papers/beacon-2019?from=home#top")).toEqual({
      targetKind: "paper",
      targetId: "beacon-2019",
      isPaperSlug: true,
    });
    expect(inferTargetFromPage("/news/fda-2026-01/")).toEqual({
      targetKind: "news",
      targetId: "fda-2026-01",
      isPaperSlug: false,
    });
    expect(inferTargetFromPage("/news/events/evt-1/")).toEqual({
      targetKind: "event",
      targetId: "evt-1",
      isPaperSlug: false,
    });
  });

  it("returns null for non-content pages, malformed encodings, and control characters", () => {
    for (const page of [
      null,
      undefined,
      "",
      "/",
      "/about/",
      "/news/",
      "/news/events/",
      "/papers/",
      "/papers/%E0%A4%A/",
      "/news/bad%0Aid/",
    ]) {
      expect(inferTargetFromPage(page), String(page)).toBeNull();
    }
  });
});

describe("correctionDraftError", () => {
  it("accepts a valid single-line draft up to the exact character limits", () => {
    expect(correctionDraftError(VALID_DRAFT)).toBeNull();
    expect(
      correctionDraftError({
        ...VALID_DRAFT,
        targetId: "a".repeat(TARGET_ID_MAX),
        summary: "更".repeat(SUMMARY_MAX),
      }),
    ).toBeNull();
  });

  it("rejects blank, overlong, or control-character targetId and summary", () => {
    expect(correctionDraftError({ ...VALID_DRAFT, targetId: "   " })).toContain(
      "目標項目 ID",
    );
    expect(
      correctionDraftError({ ...VALID_DRAFT, targetId: "a\nb" }),
    ).toContain("控制字元");
    expect(
      correctionDraftError({
        ...VALID_DRAFT,
        targetId: "x".repeat(TARGET_ID_MAX + 1),
      }),
    ).toContain(String(TARGET_ID_MAX));

    expect(correctionDraftError({ ...VALID_DRAFT, summary: "  " })).toContain(
      "更正說明",
    );
    expect(
      correctionDraftError({ ...VALID_DRAFT, summary: "第一行\n第二行" }),
    ).toContain("單行");
    expect(
      correctionDraftError({ ...VALID_DRAFT, summary: "第一行\t第二行" }),
    ).toContain("控制字元");
    expect(
      correctionDraftError({
        ...VALID_DRAFT,
        summary: "字".repeat(SUMMARY_MAX + 1),
      }),
    ).toContain(String(SUMMARY_MAX));
  });
});

describe("error message mapping", () => {
  it("maps POST /admin/corrections statuses cleanly without echoing raw input", () => {
    expect(createErrorMessage(null)).toContain("網路");
    expect(createErrorMessage(401)).toContain("登入已過期");
    expect(createErrorMessage(403)).toContain("管理者權限");
    expect(createErrorMessage(422, "Correction target not found")).toContain(
      "Paper.id",
    );
    expect(createErrorMessage(422, "Feedback not found")).toContain("意見反應");
    expect(createErrorMessage(422, "Potential patient identifier")).toContain(
      "病人個資",
    );
    expect(createErrorMessage(503)).toContain("稍後再試");
  });

  it("maps DELETE /admin/corrections statuses cleanly", () => {
    expect(deleteErrorMessage(null)).toContain("網路");
    expect(deleteErrorMessage(401)).toContain("登入已過期");
    expect(deleteErrorMessage(403)).toContain("管理者權限");
    expect(deleteErrorMessage(503)).toContain("稍後再試");
  });
});

describe("admin corrections API calls", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("POST /admin/corrections sends bearer auth and trimmed payload", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify(CREATED), {
        status: 201,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const outcome = await createCorrection(
      {
        targetKind: "paper",
        targetId: " BEACON_2019 ",
        kind: "corrected",
        summary: " OS 中位數由 9.3 改為 9.0 個月。 ",
        feedbackId: CREATED.feedbackId,
      },
      "admin-token",
    );

    expect(outcome).toEqual({ kind: "created", item: CREATED });
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toMatch(/\/admin\/corrections$/);
    expect(init.method).toBe("POST");
    expect(init.credentials).toBe("omit");
    expect(init.cache).toBe("no-store");
    expect(init.headers).toMatchObject({
      Authorization: "Bearer admin-token",
      "Content-Type": "application/json",
    });
    expect(JSON.parse(init.body)).toEqual({
      targetKind: "paper",
      targetId: "BEACON_2019",
      kind: "corrected",
      summary: "OS 中位數由 9.3 改為 9.0 個月。",
      feedbackId: CREATED.feedbackId,
    });
  });

  it("POST /admin/corrections maps 422 target-not-found and network errors", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({ detail: "Correction target not found" }),
          {
            status: 422,
            headers: { "Content-Type": "application/json" },
          },
        ),
      ),
    );
    expect(await createCorrection(VALID_DRAFT, "admin-token")).toEqual({
      kind: "error",
      message: expect.stringContaining("Paper.id"),
    });

    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    expect(await createCorrection(VALID_DRAFT, "admin-token")).toEqual({
      kind: "error",
      message: expect.stringContaining("網路"),
    });
  });

  it("DELETE /admin/corrections/{id} treats 204 and 404 as deleted and encodes the id", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      .mockResolvedValueOnce(new Response(null, { status: 404 }))
      .mockResolvedValueOnce(new Response(null, { status: 403 }));
    vi.stubGlobal("fetch", fetchMock);

    expect(await deleteCorrection(CREATED.id, "admin-token")).toEqual({
      kind: "deleted",
    });
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toMatch(
      new RegExp(`/admin/corrections/${CREATED.id}$`),
    );
    expect(init.method).toBe("DELETE");
    expect(init.headers).toMatchObject({ Authorization: "Bearer admin-token" });

    expect(await deleteCorrection(CREATED.id, "admin-token")).toEqual({
      kind: "deleted",
    });
    expect(await deleteCorrection(CREATED.id, "admin-token")).toEqual({
      kind: "error",
      message: expect.stringContaining("管理者權限"),
    });
  });

  it("listPublicCorrections fetches /corrections without credentials or cache", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ items: [CREATED], nextCursor: null }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const list = await listPublicCorrections();
    expect(list).toHaveLength(1);
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toMatch(/\/corrections\?limit=100$/);
    expect(init.credentials).toBe("omit");
    expect(init.cache).toBe("no-store");
    expect(init.headers).not.toHaveProperty("Authorization");
  });

  it("resolvePaperId returns Paper.id on 200 and null on failure", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ id: "BEACON_2019", slug: "beacon" }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(new Response(null, { status: 404 }));
    vi.stubGlobal("fetch", fetchMock);

    expect(await resolvePaperId("beacon")).toBe("BEACON_2019");
    expect(await resolvePaperId("missing")).toBeNull();
  });
});
