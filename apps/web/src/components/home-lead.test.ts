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

  it("renders the title as text, not markup", () => {
    const html = plain({});
    expect(html).toContain("&lt;b&gt;今日頭條&lt;/b&gt;");
    expect(html).not.toContain("<b>今日頭條</b>");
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
