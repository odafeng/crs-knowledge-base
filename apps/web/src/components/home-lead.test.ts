import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { chooseLead, type Lead, type Pick } from "@/lib/lead";
import type { News } from "@/lib/site";
import { HomeLead } from "./home-lead";

const pressRelease: News = {
  id: "verdict",
  paperId: "verdict-paper",
  publishedAt: "2026-12-01",
  headline: ["VERDICT 標題"],
  dek: "VERDICT 摘要",
  key: { label: "HR", value: "0.62" },
  figures: [
    {
      kind: "numbers",
      stats: [{ label: "三年 DFS", value: "88", unit: "%" }],
    },
  ],
  body: [],
  review: { status: "auto" },
};

// next/link drops the trailing slash here: tests run without next.config.ts (trailingSlash).
const hasLink = (html: string, url: string) =>
  html.includes(`href="${url}"`) || html.includes(`href="${url.slice(0, -1)}"`);

const render = (lead: Lead) =>
  renderToStaticMarkup(
    createElement(HomeLead, {
      lead,
      papers: [],
      topics: [],
      lastUpdated: "2026-12-08",
      weekSummary: "本週新增 3 篇",
    }),
  );

const plain = (overrides: Partial<Pick>) =>
  render(
    chooseLead([pressRelease], {
      kind: "news",
      title: "<b>今日頭條</b>",
      conclusion: "一兩句的重點。",
      url: "/news/events/nccn-update/",
      date: "2026-12-08",
      display_title: null,
      journal: null,
      ...overrides,
    })!,
  );

describe("HomeLead", () => {
  it.each([
    ["news", "/news/events/nccn-update/", "消息"],
    ["regulatory", "/news/events/nhi-cap/", "給付·安全性"],
    ["paper", "/papers/verdict-lancet/", "文獻"],
  ] as const)(
    "renders a %s pick with its label, date, title, conclusion and link",
    (kind, url, label) => {
      const html = plain({ kind, url });
      expect(html).toContain(`<span>${label}</span>`);
      expect(html).toContain('<time dateTime="2026-12-08">2026-12-08</time>');
      expect(html).toContain("一兩句的重點。");
      expect(hasLink(html, url)).toBe(true);
      // No figures card and no empty key-number plate for a text lead.
      expect(html).toContain("lead__grid--text");
      expect(html).not.toContain("lead__plate");
      expect(html).not.toContain("data-figure-kind");
    },
  );

  it("renders a paper's title as text, not markup", () => {
    const html = plain({ kind: "paper", url: "/papers/verdict-lancet/" });
    expect(html).toContain("&lt;b&gt;今日頭條&lt;/b&gt;");
    expect(html).not.toContain("<b>今日頭條</b>");
  });

  it.each(["news", "regulatory"] as const)(
    "does not repeat a %s pick's title under the dek (#466)",
    (kind) => {
      const html = plain({ kind, display_title: "短標題" });
      expect(html).not.toContain("lead__source");
      expect(html).not.toContain("今日頭條");
    },
  );

  it("labels the dateline as the last update (#466)", () => {
    const html = plain({});
    expect(html).toContain(
      '<span>更新於 <time dateTime="2026-12-08">2026 年 12 月 8 日</time></span>',
    );
  });

  it.each([
    ["a text lead", undefined],
    ["a text lead with this week's plate", { papers: 24, news: 6 }],
  ])("drops the whole dateline when the date is unknown (%s)", (_, week) => {
    const html = renderToStaticMarkup(
      createElement(HomeLead, {
        lead: chooseLead([], {
          kind: "news",
          title: "今日頭條",
          conclusion: "一兩句的重點。",
          url: "/news/events/nccn-update/",
          date: "",
          display_title: null,
          journal: null,
        })!,
        papers: [],
        topics: [],
        lastUpdated: "",
        weekSummary: "本週新增 24 篇文獻、6 則消息",
        week,
      }),
    );
    expect(html).not.toContain("lead__dateline");
    expect(html).not.toContain("更新於");
    expect(html).not.toContain("本週新增 24 篇文獻、6 則消息");
    expect(html).not.toContain("undefined");
    expect(html).not.toContain("0 年");
    // The story itself still renders.
    expect(html).toContain("一兩句的重點。");
  });

  it("still shows the dateline for a press release lead with a date", () => {
    const html = render(chooseLead([pressRelease], null)!);
    expect(html).toContain("更新於");
    expect(html).toContain("2026 年 12 月 8 日");
  });

  const withWeek = (week: { papers: number; news: number }, lead?: Lead) =>
    renderToStaticMarkup(
      createElement(HomeLead, {
        lead:
          lead ??
          chooseLead([], {
            kind: "news",
            title: "今日頭條",
            conclusion: "一兩句的重點。",
            url: "/news/events/nccn-update/",
            date: "2026-12-08",
            display_title: null,
            journal: null,
          })!,
        papers: [],
        topics: [],
        lastUpdated: "2026-12-08",
        weekSummary: "本週新增 24 篇文獻、6 則消息",
        week,
      }),
    );

  it("shows this week's papers and news beside a text lead (#467)", () => {
    const html = withWeek({ papers: 24, news: 6 });
    expect(html).toContain("lead__grid--week");
    expect(html).toContain("lead__dateline--week");
    expect(html).toMatch(
      /<div class="lead__plate lead__week"><span class="lead__plate-kicker">本週新增<\/span><p class="lead__plate-value num">24<span class="stat__unit">篇文獻<\/span><\/p><p class="lead__plate-label">另有 6 則消息<\/p><\/div>/,
    );
  });

  it("leads the week plate with news when no paper arrived (#467)", () => {
    const html = withWeek({ papers: 0, news: 3 });
    expect(html).toContain('3<span class="stat__unit">則消息</span>');
    expect(html).not.toContain("lead__plate-label");
  });

  it("leaves the text lead in one column when nothing arrived this week (#467)", () => {
    const html = withWeek({ papers: 0, news: 0 });
    expect(html).not.toContain("lead__week");
    expect(html).not.toContain("lead__dateline--week");
  });

  it("never adds the week plate to a press release lead (#467)", () => {
    const html = withWeek(
      { papers: 24, news: 6 },
      chooseLead([pressRelease], null)!,
    );
    expect(html).not.toContain("lead__week");
  });

  const PAPER_TITLE =
    "First-line chemotherapy + panitumumab (n=76) vs cetuximab (n=80) vs bevacizumab (n=85), RAS-wt mCRC, 2016-2024（Oncol Res 2026）";
  const PAPER_CONCLUSION =
    "回溯性 241 位 RAS-wt mCRC：一線 panitumumab 組 ORR 69.7%、轉化手術率 34.2% 最高；但 PFS、OS 三組相近";

  it.each([
    [
      "the conclusion's first sentence",
      null,
      "回溯性 241 位 RAS-wt mCRC：一線 panitumumab 組 ORR 69.7%、轉化手術率 34.2% 最高",
    ],
    [
      "display_title",
      "一線 panitumumab 轉化手術率最高",
      "一線 panitumumab 轉化手術率最高",
    ],
  ])(
    "headlines with %s and keeps the English title and journal in small type under the dek",
    (_, display_title, headline) => {
      const html = plain({
        kind: "paper",
        url: "/papers/panitumumab-oncol-res/",
        title: PAPER_TITLE,
        conclusion: PAPER_CONCLUSION,
        display_title,
      });
      expect(html).toMatch(
        new RegExp(`class="lead__headline"[^>]*><a [^>]*>${headline}</a>`),
      );
      // Small title after the dek, with the journal, marked as English.
      expect(html).toMatch(
        /<p class="lead__dek">[^<]*<\/p><p class="lead__source" lang="en">[^<]*<\/p>/,
      );
      expect(html).toContain(
        `<p class="lead__source" lang="en">${PAPER_TITLE}</p>`,
      );
      expect(html).toContain("Oncol Res 2026");
      // The dek keeps the whole conclusion, numbers included.
      expect(html).toContain(`<p class="lead__dek">${PAPER_CONCLUSION}</p>`);
    },
  );

  it("headlines with the title, shown once, without display_title or conclusion", () => {
    const html = plain({ title: PAPER_TITLE, conclusion: "" });
    expect(html).toMatch(
      new RegExp(
        `class="lead__headline"[^>]*><a [^>]*>${PAPER_TITLE.replace(/[()+]/g, "\\$&")}</a>`,
      ),
    );
    expect(html).not.toContain("lead__source");
  });

  it("renders display_title, title and conclusion as text, not markup", () => {
    const html = plain({
      kind: "paper",
      url: "/papers/verdict-lancet/",
      display_title: "<i>短標題</i>",
      conclusion: "<em>重點</em>",
    });
    expect(html).toContain("&lt;i&gt;短標題&lt;/i&gt;");
    expect(html).toContain("&lt;b&gt;今日頭條&lt;/b&gt;");
    expect(html).toContain("&lt;em&gt;重點&lt;/em&gt;");
    expect(html).not.toMatch(/<(i|b|em)>/);
    const source = readFileSync(
      new URL("./home-lead.tsx", import.meta.url),
      "utf8",
    );
    expect(source).not.toContain("dangerouslySetInnerHTML");
  });

  // The headline link: what a reader sees as the big title.
  const headlineOf = (html: string) =>
    html.match(/class="lead__headline"[^>]*><a [^>]*>([^<]*)<\/a>/)?.[1];

  it("renders a display_title with <script> as escaped text, not an element", () => {
    const html = plain({ display_title: "<script>alert(1)</script>" });
    expect(headlineOf(html)).toBe("&lt;script&gt;alert(1)&lt;/script&gt;");
    expect(html).toContain("&lt;script&gt;");
    expect(html).not.toMatch(/<script/i);
  });

  it("headlines with a display_title over 30 characters, as escaped text", () => {
    const display_title = `<b>${"長".repeat(28)}</b>`;
    const html = plain({ display_title, conclusion: "<em>重點</em>。其餘" });
    expect(headlineOf(html)).toBe(`&lt;b&gt;${"長".repeat(28)}&lt;/b&gt;`);
    expect(html).not.toMatch(/<(b|em)>/);
  });

  it("shows a title that only differs by invisible characters once (#443 L2)", () => {
    const html = plain({ title: "\u200b原題\u3164 ", conclusion: "" });
    expect(headlineOf(html)).toBe("原題");
    expect(html).not.toContain("lead__source");
  });

  it("renders a display_title with zero-width and bidi characters without them", () => {
    const html = plain({
      display_title: "\u200b短\u200c標\u200d題\u2060\u202e\u2066\ufeff\u00ad",
    });
    expect(headlineOf(html)).toBe("短標題");
    expect(html).not.toMatch(/[\p{Cf}\p{Cc}\p{Zl}\p{Zp}]/u);
  });

  it("renders a display_title with a newline or line separator as one line", () => {
    const html = plain({ display_title: "短\n標\u2028題" });
    expect(headlineOf(html)).toBe("短 標 題");
  });

  it("renders a Zalgo display_title with at most 2 combining marks per character", () => {
    const marks =
      "\u0301\u0300\u0302\u0303\u0308\u0304\u0306\u0307\u030a\u030b";
    const html = plain({ display_title: `短${marks}標題\ue000\u0378` });
    expect(headlineOf(html)).toBe("短\u0301\u0300標題");
    expect(html).not.toMatch(/\p{Mn}{3}/u);
    expect(html).not.toMatch(/[\p{Co}\p{Cn}]/u);
  });

  it("never renders a blank headline for a display_title of only invisible characters", () => {
    const html = plain({ display_title: "\u200b\u200d\u2060\u202e" });
    expect(headlineOf(html)).toBe("一兩句的重點");
  });

  it("clamps the text lead's headline and dek to three lines each, never the small title", () => {
    const css = readFileSync(
      new URL("../styles/layout.css", import.meta.url),
      "utf8",
    );
    const rule = (selector: string) =>
      css.match(
        new RegExp(`\n${selector.replace(/\./g, "\\.")} \\{([^}]*)\\}`),
      )?.[1] ?? "";
    for (const [selector, lines] of [
      [".lead__grid--text .lead__headline", 3],
      [".lead__grid--text .lead__dek", 3],
    ] as const) {
      const body = rule(selector);
      expect(body, selector).toContain("display: -webkit-box;");
      expect(body, selector).toContain("overflow: hidden;");
      expect(body, selector).toContain(`-webkit-line-clamp: ${lines};`);
      expect(body, selector).toContain(`line-clamp: ${lines};`);
    }
    expect(rule(".lead__grid--text .lead__headline")).toContain(
      "text-wrap: balance;",
    );
    // The small title carries the journal, which must stay visible on a phone.
    const source = rule(".lead__source");
    expect(source).toContain("font-size: var(--text-xs);");
    expect(source).not.toMatch(/line-clamp|-webkit-box|overflow/);
  });

  it("keeps the figures card for a press release pick", () => {
    const lead = chooseLead([pressRelease], {
      kind: "news",
      title: "VERDICT",
      conclusion: "VERDICT 摘要",
      url: "/news/verdict/",
      date: "2026-12-01",
      display_title: null,
      journal: null,
    })!;
    const html = render(lead);
    expect(html).toContain('data-figure-kind="numbers"');
    expect(html).toContain("三年 DFS");
    expect(hasLink(html, "/news/verdict/")).toBe(true);
    expect(html).toContain("AI 新聞稿");
    expect(html).not.toContain("lead__grid--text");
  });

  it("renders news[0] as before when there is no pick", () => {
    const html = render(chooseLead([pressRelease], null)!);
    expect(html).toContain("VERDICT 摘要");
    expect(html).toContain('data-figure-kind="numbers"');
  });
});
