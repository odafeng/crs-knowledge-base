import { readFileSync } from "node:fs";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { chooseLead, type Lead, type PickWithDisplayTitle } from "@/lib/lead";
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

const plain = (overrides: Partial<PickWithDisplayTitle>) =>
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

  it("renders the title as text, not markup", () => {
    const html = plain({});
    expect(html).toContain("&lt;b&gt;今日頭條&lt;/b&gt;");
    expect(html).not.toContain("<b>今日頭條</b>");
  });

  const PAPER_TITLE =
    "First-line chemotherapy + panitumumab (n=76) vs cetuximab (n=80) vs bevacizumab (n=85), RAS-wt mCRC, 2016-2024（Oncol Res 2026）";
  const PAPER_CONCLUSION =
    "回溯性 241 位 RAS-wt mCRC：一線 panitumumab 組 ORR 69.7%、轉化手術率 34.2% 最高；但 PFS、OS 三組相近";

  it.each([
    [
      "the conclusion's first sentence",
      undefined,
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

  it("clamps the text lead's headline to two lines and dek to three, never the small title", () => {
    const css = readFileSync(
      new URL("../styles/layout.css", import.meta.url),
      "utf8",
    );
    const rule = (selector: string) =>
      css.match(
        new RegExp(`\n${selector.replace(/\./g, "\\.")} \\{([^}]*)\\}`),
      )?.[1] ?? "";
    for (const [selector, lines] of [
      [".lead__grid--text .lead__headline", 2],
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
