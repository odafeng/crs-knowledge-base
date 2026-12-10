import { describe, expect, it } from "vitest";
import type { DailyPick } from "./daily";
import {
  chooseLead,
  cleanText,
  leadHeadline,
  leadRef,
  loadPick,
  moreNews,
  type Pick,
  withoutLead,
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

describe("leadHeadline", () => {
  it("uses the conclusion's first sentence, uncut, when there is no display_title", () => {
    const headline = leadHeadline(pick(PANITUMUMAB));
    expect(headline).toBe(
      "回溯性 241 位 RAS-wt mCRC：一線 panitumumab 組 ORR 69.7%、轉化手術率 34.2% 最高",
    );
    expect(headline).not.toContain("n=");
    expect(headline).not.toContain("2016");
    expect(headline).not.toContain("Oncol Res");
  });

  it("uses display_title when there is one", () => {
    expect(
      leadHeadline(
        pick({
          ...PANITUMUMAB,
          display_title: "  一線 panitumumab 轉化手術率最高  ",
        }),
      ),
    ).toBe("一線 panitumumab 轉化手術率最高");
  });

  it.each(["", "   ", null])(
    "falls back to the conclusion when display_title is %j",
    (display_title) => {
      expect(leadHeadline(pick({ ...PANITUMUMAB, display_title }))).toBe(
        "回溯性 241 位 RAS-wt mCRC：一線 panitumumab 組 ORR 69.7%、轉化手術率 34.2% 最高",
      );
    },
  );

  const FALLBACK =
    "回溯性 241 位 RAS-wt mCRC：一線 panitumumab 組 ORR 69.7%、轉化手術率 34.2% 最高";

  it("uses a display_title of exactly 30 characters, counted by code point after cleaning", () => {
    // 29 BMP characters plus 𩸽 (outside the BMP, two UTF-16 units): 30 code points, .length 31.
    const thirty = `${"一".repeat(29)}𩸽`;
    expect([...thirty]).toHaveLength(30);
    expect(thirty.length).toBe(31);
    expect(leadHeadline(pick({ ...PANITUMUMAB, display_title: thirty }))).toBe(
      thirty,
    );
    // Zero-width and bidi characters do not count toward the 30.
    const padded = `\u200b${thirty.slice(0, 10)}\u200d\u202e${thirty.slice(10)}\ufeff`;
    expect(leadHeadline(pick({ ...PANITUMUMAB, display_title: padded }))).toBe(
      thirty,
    );
  });

  it("falls back to the conclusion, uncut, when display_title has 31 characters", () => {
    const display_title = "一".repeat(31);
    const headline = leadHeadline(pick({ ...PANITUMUMAB, display_title }));
    expect(headline).toBe(FALLBACK);
    expect(headline).not.toContain("一一");
  });

  it.each([
    "\u200b",
    "\u200b\u200c\u200d\u2060\ufeff",
    "\u200e\u200f\u202a\u202b\u202c\u202d\u202e",
    " \u2066\u2067\u2068\u2069\u061c　",
    "\u00ad\u{e0001}\u{e0041}",
    "\n\t\r\u2028\u2029\u0085",
    "\ue000\uf8ff\u{f0000}\u0378\uffff",
  ])(
    "falls back to the conclusion when display_title is only format, control, line-break, private-use or unassigned characters (%j)",
    (display_title) => {
      expect(leadHeadline(pick({ ...PANITUMUMAB, display_title }))).toBe(
        FALLBACK,
      );
    },
  );

  it("cleans the conclusion sentence and the title the same way", () => {
    expect(
      leadHeadline(
        pick({
          title: "t",
          conclusion: "\u200b新增\u202e KRAS\u2060 用藥。其餘",
        }),
      ),
    ).toBe("新增 KRAS 用藥");
    // A conclusion sentence that is only invisible characters falls through to the title, cleaned.
    expect(
      leadHeadline(
        pick({ title: "\ufeff 原題\u200d ", conclusion: "\u200b\u200f；其餘" }),
      ),
    ).toBe("原題");
  });

  it.each(["", "   ", "；後面才有字"])(
    "falls back to the title without display_title, when the conclusion is %j",
    (conclusion) => {
      expect(
        leadHeadline(
          pick({ title: PANITUMUMAB.title, conclusion, display_title: null }),
        ),
      ).toBe(PANITUMUMAB.title);
    },
  );

  it.each([
    [
      "。",
      "NCCN 更新：新增 KRAS G12C 用藥。其餘不變",
      "NCCN 更新：新增 KRAS G12C 用藥",
    ],
    [
      "！",
      "健保明年起給付 trifluridine/tipiracil 合併 bevacizumab！三線使用",
      "健保明年起給付 trifluridine/tipiracil 合併 bevacizumab",
    ],
    ["？", "術前放療還需要嗎？新試驗說不一定", "術前放療還需要嗎"],
    ["none", "  沒有句號的整段結論  ", "沒有句號的整段結論"],
  ])(
    "cuts the conclusion at its first sentence end (%s) and nowhere else",
    (_, conclusion, expected) => {
      expect(leadHeadline(pick({ title: "t", conclusion }))).toBe(expected);
    },
  );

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
      headline: leadHeadline(pick(PANITUMUMAB)),
      title: PANITUMUMAB.title,
    });
    const withDisplay = chooseLead(
      news,
      pick({ kind, url, ...PANITUMUMAB, display_title: "短標題" }),
    );
    expect(withDisplay).toMatchObject({ headline: "短標題" });
  });
});

describe("cleanText", () => {
  it("removes zero-width and bidi control characters (Unicode Cf), then trims", () => {
    expect(
      cleanText(
        " \u200b短\u200c標\u200d題\u2060\ufeff\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u061c ",
      ),
    ).toBe("短標題");
  });

  it("removes every other Cf character too, as scripts/display_title.py does", () => {
    // Soft hyphen, Arabic number sign, interlinear annotation anchor, and two tag characters outside the BMP.
    expect(cleanText("直\u00ad腸\u0600癌\ufff9\u{e0001}\u{e0041}")).toBe(
      "直腸癌",
    );
  });

  it("turns controls (Cc) and line or paragraph separators (Zl, Zp) into spaces, as scripts/display_title.py does", () => {
    expect(cleanText("上\n下\t左\r右\u2028前\u2029後\u0085中\u0007")).toBe(
      "上 下 左 右 前 後 中",
    );
    expect(cleanText("\n\t 標題 \u2028")).toBe("標題");
  });

  it("removes private-use characters (Co)", () => {
    // U+E000 and U+F8FF in the BMP, U+F0000 in plane 15.
    expect(cleanText("\ue000直腸\uf8ff癌\u{f0000}")).toBe("直腸癌");
  });

  it("removes unassigned code points (Cn)", () => {
    // U+0378 (a gap in the Greek block), U+FFFF and U+10FFFF (noncharacters).
    expect(cleanText("直\u0378腸\uffff癌\u{10ffff}")).toBe("直腸癌");
  });

  it("cuts a Zalgo run of 10 combining marks down to 2 per base character", () => {
    const marks =
      "\u0301\u0300\u0302\u0303\u0308\u0304\u0306\u0307\u030a\u030b";
    expect([...marks]).toHaveLength(10);
    expect(cleanText(`Z${marks}a${marks}`)).toBe("Z\u0301\u0300a\u0301\u0300");
    // A format character between the marks does not reset the count.
    expect(cleanText(`o\u0301\u200d\u0300\u0302`)).toBe("o\u0301\u0300");
  });

  it("leaves Chinese text, é (precomposed or with one combining accent) and two stacked marks alone", () => {
    expect(cleanText("一線 panitumumab 轉化手術率最高")).toBe(
      "一線 panitumumab 轉化手術率最高",
    );
    expect(cleanText("caf\u00e9")).toBe("caf\u00e9");
    expect(cleanText("cafe\u0301")).toBe("cafe\u0301");
    // Vietnamese ệ written as e + dot below + circumflex.
    expect(cleanText("Vi\u0065\u0323\u0302t")).toBe("Vi\u0065\u0323\u0302t");
  });

  it("keeps ordinary text, inner spaces and markup characters as they are", () => {
    expect(cleanText("KRAS G12C <b>用藥</b>")).toBe("KRAS G12C <b>用藥</b>");
    // Full-width forms stay full-width: no NFKC for display.
    expect(cleanText("ＲＡＳ（野生型）")).toBe("ＲＡＳ（野生型）");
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

describe("withoutLead (#466)", () => {
  const items = ["/a/", "/b/", "/c/", "/d/"].map((url) => ({ url }));

  it("leaves out the plain lead's own story and keeps the order", () => {
    const lead = chooseLead([], pick({ url: "/b/" }));
    expect(withoutLead(items, lead, 5).map((i) => i.url)).toEqual([
      "/a/",
      "/c/",
      "/d/",
    ]);
  });

  it("leaves out a press release lead by its news path", () => {
    const lead = chooseLead(news, null)!;
    const url = leadRef(lead).url;
    const withLead = [{ url }, ...items];
    expect(withoutLead(withLead, lead, 5)).toEqual(items);
    expect(leadRef(lead).date).toBe(news[0].publishedAt);
  });

  it("cuts to the limit after leaving the lead out", () => {
    expect(withoutLead(items, null, 2).map((i) => i.url)).toEqual([
      "/a/",
      "/b/",
    ]);
  });
});
