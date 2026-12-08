import { describe, expect, it } from "vitest";
import type { DailyPick } from "./daily";
import {
  chooseLead,
  HEADLINE_MAX,
  leadHeadline,
  loadPick,
  moreNews,
  type Pick,
  type PickWithDisplayTitle,
} from "./lead";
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

const pick = (
  overrides: Partial<PickWithDisplayTitle>,
): PickWithDisplayTitle => ({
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
      headline: "一兩句的重點",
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

// The 12/8 paper pick whose English title ran to six lines on a phone.
const PANITUMUMAB = {
  title:
    "First-line chemotherapy + panitumumab (n=76) vs cetuximab (n=80) vs bevacizumab (n=85), RAS-wt mCRC, 2016-2024（Oncol Res 2026）",
  conclusion:
    "回溯性 241 位 RAS-wt mCRC：一線 panitumumab 組 ORR 69.7%、轉化手術率 34.2% 最高；僅肝轉移者轉化手術率 50.0% vs bevacizumab 19.4%，但 PFS、OS 三組相近",
};
const length = (text: string) => Array.from(text).length;

describe("leadHeadline", () => {
  it("makes a short Chinese headline from the conclusion when there is no display_title", () => {
    const headline = leadHeadline(PANITUMUMAB);
    expect(headline).not.toContain("n=");
    expect(headline).not.toContain("2016");
    expect(headline).not.toContain("Oncol Res");
    expect(length(headline)).toBeLessThanOrEqual(HEADLINE_MAX);
    expect(headline).toBe("一線 panitumumab 組 ORR 69.7%、轉化手術率 34.2%…");
  });

  it("uses display_title when there is one", () => {
    expect(
      leadHeadline({
        ...PANITUMUMAB,
        display_title: "  一線 panitumumab 轉化手術率最高  ",
      }),
    ).toBe("一線 panitumumab 轉化手術率最高");
  });

  it.each(["", "   ", null, undefined, 42])(
    "falls back to the conclusion when display_title is %j",
    (display_title) => {
      expect(leadHeadline({ ...PANITUMUMAB, display_title })).toBe(
        leadHeadline(PANITUMUMAB),
      );
    },
  );

  it.each(["", "   ", "；後面才有字"])(
    "falls back to the title when the conclusion is %j",
    (conclusion) => {
      expect(leadHeadline({ ...PANITUMUMAB, conclusion })).toBe(
        PANITUMUMAB.title,
      );
    },
  );

  it("keeps a short first sentence whole, colon and all", () => {
    expect(
      leadHeadline({
        title: "t",
        conclusion: "NCCN 更新：新增 KRAS G12C 用藥。其餘不變",
      }),
    ).toBe("NCCN 更新：新增 KRAS G12C 用藥");
  });

  it("keeps a long sentence without a colon and cuts it between words", () => {
    const headline = leadHeadline({
      title: "t",
      conclusion:
        "健保自明年一月起給付 trifluridine/tipiracil 合併 bevacizumab 用於三線轉移性大腸直腸癌病人！",
    });
    expect(length(headline)).toBeLessThanOrEqual(HEADLINE_MAX);
    expect(headline.endsWith("…")).toBe(true);
    // Not in the middle of "bevacizumab".
    expect(headline).toMatch(/(bevacizumab|合併)…$/);
  });

  it.each([
    ["news", "/news/events/nccn-update/"],
    ["regulatory", "/news/events/nhi-cap/"],
    ["paper", "/papers/panitumumab-oncol-res/"],
  ] as const)("applies the same rule to a %s lead", (kind, url) => {
    const withoutDisplay = chooseLead(
      news,
      pick({ kind, url, ...PANITUMUMAB }),
    );
    expect(withoutDisplay).toMatchObject({
      type: "plain",
      headline: leadHeadline(PANITUMUMAB),
      title: PANITUMUMAB.title,
    });
    const withDisplay = chooseLead(
      news,
      pick({ kind, url, ...PANITUMUMAB, display_title: "短標題" }),
    );
    expect(withDisplay).toMatchObject({ headline: "短標題" });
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
