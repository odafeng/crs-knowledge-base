import { afterEach, describe, expect, it, vi } from "vitest";
import type { SearchEntry } from "./search";
import type { SemanticHit } from "./semantic";

const entry = (path: string, text: string): SearchEntry => ({
  path,
  title: path,
  meta: "文獻",
  text,
});
const hit = (path: string): SemanticHit => ({
  kind: "paper",
  path,
  title: path,
  snippet: "s",
  score: 0.6,
});

describe("hybrid search (H14)", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.resetModules();
  });

  it("drops meaning hits the keyword list already shows", async () => {
    const { related } = await import("./hybrid");
    const shown = [entry("/papers/a/", "")];
    expect(
      related(shown, [hit("/papers/a/"), hit("/papers/b/")]).map((h) => h.path),
    ).toEqual(["/papers/b/"]);
  });

  it("finds keyword matches, synonyms included, from /search.json", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        Response.json([
          entry("/papers/fistula/", "anal fistula 肛瘻 surgery"),
          entry("/papers/piles/", "hemorrhoid"),
        ]),
      ),
    );
    const { keywordHits } = await import("./hybrid");
    expect((await keywordHits("肛門廔管")).map((e) => e.path)).toEqual([
      "/papers/fistula/",
    ]);
  });

  it("returns no keyword matches when the index cannot load, so meaning hits still show", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(null, { status: 503 })),
    );
    const { keywordHits } = await import("./hybrid");
    await expect(keywordHits("肛瘻")).resolves.toEqual([]);
  });

  it("does not search for a single character", async () => {
    const fetcher = vi.fn();
    vi.stubGlobal("fetch", fetcher);
    const { keywordHits } = await import("./hybrid");
    await expect(keywordHits("肛")).resolves.toEqual([]);
  });
});
