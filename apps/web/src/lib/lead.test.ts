import { describe, expect, it } from "vitest";
import type { DailyPick } from "./daily";
import { chooseLead, loadPick, moreNews, type Pick } from "./lead";
import type { News } from "./site";

const story = (id: string, publishedAt = "2026-12-01"): News => ({
  id,
  paperId: `${id}-paper`,
  publishedAt,
  headline: [`${id} 標題`],
  dek: `${id} 摘要`,
  key: { label: "HR", value: "0.62" },
  figures: [],
  body: [],
  review: { status: "auto" },
});

const news = [story("verdict"), story("older", "2026-11-20")];

const pick = (overrides: Partial<Pick>): Pick => ({
  kind: "news",
  title: "今日頭條",
  conclusion: "一兩句的重點。",
  url: "/news/events/nccn-update/",
  date: "2026-12-08",
  display_title: null,
  journal: null,
  ...overrides,
});

const daily = (p: Pick | null): DailyPick => ({ date: "2026-12-08", pick: p });

describe("chooseLead", () => {
  it("labels a Newsroom item 消息", () => {
    expect(chooseLead(news, pick({}))).toEqual({
      type: "plain",
      label: "消息",
      event: true,
      title: "今日頭條",
      conclusion: "一兩句的重點。",
      url: "/news/events/nccn-update/",
      date: "2026-12-08",
    });
  });

  it("labels a regulatory or safety item 給付·安全性", () => {
    const lead = chooseLead(
      news,
      pick({ kind: "regulatory", url: "/news/events/nhi-cap/" }),
    );
    expect(lead).toMatchObject({ type: "plain", label: "給付·安全性" });
  });

  it("labels a paper 文獻", () => {
    const lead = chooseLead(
      news,
      pick({ kind: "paper", url: "/papers/verdict-lancet/" }),
    );
    expect(lead).toMatchObject({
      type: "plain",
      label: "文獻",
      event: false,
      url: "/papers/verdict-lancet/",
    });
  });

  it("uses the press release itself for a /news/ pick, so its figures card renders", () => {
    const lead = chooseLead(news, pick({ url: "/news/older/" }));
    expect(lead).toEqual({ type: "press", item: news[1] });
  });

  it("shows a press release missing from the list as a plain lead", () => {
    expect(chooseLead(news, pick({ url: "/news/gone/" }))).toMatchObject({
      type: "plain",
      label: "消息",
      event: false,
    });
  });

  it("falls back to the newest press release without a pick", () => {
    expect(chooseLead(news, null)).toEqual({ type: "press", item: news[0] });
    expect(chooseLead(news, undefined)).toEqual({
      type: "press",
      item: news[0],
    });
  });

  it.each([
    "//evil.example/",
    "/%2F%2Fevil.example/",
    "javascript:alert(1)",
    "https://evil.example/",
    "",
  ])(
    "falls back to the newest press release when the pick url is %j",
    (url) => {
      expect(chooseLead(news, pick({ url }))).toEqual({
        type: "press",
        item: news[0],
      });
      expect(chooseLead([], pick({ url }))).toBeNull();
    },
  );

  it("has no lead when there is neither a pick nor a press release", () => {
    expect(chooseLead([], null)).toBeNull();
  });
});

describe("moreNews", () => {
  it("leaves out the press release shown as the lead", () => {
    const lead = chooseLead(news, pick({ url: "/news/older/" }));
    expect(moreNews(news, lead).map((n) => n.id)).toEqual(["verdict"]);
  });

  it("keeps every press release when the lead is something else", () => {
    const lead = chooseLead(news, pick({}));
    expect(moreNews(news, lead).map((n) => n.id)).toEqual(["verdict", "older"]);
  });
});

describe("loadPick", () => {
  it("returns the pick", async () => {
    const value = daily(pick({}));
    await expect(loadPick(async () => value)).resolves.toBe(value);
  });

  it("returns null when the call fails", async () => {
    await expect(
      loadPick(() => Promise.reject(new Error("API down"))),
    ).resolves.toBeNull();
  });

  it("returns null when the call takes too long", async () => {
    const never = () => new Promise<DailyPick | null>(() => {});
    await expect(loadPick(never, 10)).resolves.toBeNull();
  });

  it("falls back to news[0] after a failed or slow call", async () => {
    for (const load of [
      () => Promise.reject(new Error("API down")),
      () => new Promise<DailyPick | null>(() => {}),
    ]) {
      const result = await loadPick(load, 10);
      expect(chooseLead(news, result?.pick)).toEqual({
        type: "press",
        item: news[0],
      });
    }
  });
});
