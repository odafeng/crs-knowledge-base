import { describe, expect, it } from "vitest";
import { buildNewsRows } from "./news-rows";
import type { News, NewsEvent, Paper, Topic } from "./site";

const event: NewsEvent = {
  id: "nhi-update-2026",
  category: "regulatory",
  geography: "taiwan",
  evidenceStatus: "approved",
  reviewStatus: "revised",
  eventDate: "2026-11-26",
  publishedAt: "2026-11-27",
  effectiveDate: "2026-12-01",
  firstPublishedAt: "2026-11-27T01:00:00Z",
  updatedAt: "2026-11-27T01:00:00Z",
  revisionNumber: 2,
  headline: "健保給付新制上路",
  whatHappened: "健保署擴大內視鏡處置給付",
  whyItMatters: "減輕病人負擔",
  clinicalRelevance: "適用門診大腸鏡瘜肉切除",
  evidenceLimitations: "限特定適應症",
  correctionNote: null,
  primaryDomain: "endoscopy",
  secondaryDomains: ["colorectal-oncology"],
  sources: [],
};
const paper = {
  id: "KEYNOTE_177",
  slug: "keynote-177",
  topic: "mCRC-MSI-H",
  journal: "NEJM",
  year: 2020,
  regimen: "Pembrolizumab",
  detailHtml: "<p>long detail</p>".repeat(100),
} as unknown as Paper;
const story: News = {
  id: "keynote",
  paperId: "KEYNOTE_177",
  publishedAt: "2026-11-28",
  headline: ["KEYNOTE：", "OS 延長"],
  dek: "摘要",
  key: { label: "OS", value: "1", unit: "月" },
  figures: [],
  body: [{ type: "p", text: "long body" }] as unknown as News["body"],
  review: { status: "auto" },
};
const topics = [
  { key: "mCRC-MSI-H", slug: "msi-h", label: "MSI-H / dMMR" },
] as unknown as Topic[];

describe("the /news/ list rows (#402)", () => {
  const rows = buildNewsRows([event], [story], [paper], topics);

  it("merges events and stories, newest first", () => {
    expect(rows.map((row) => row.key)).toEqual([
      "story:keynote",
      "event:nhi-update-2026",
    ]);
  });

  it("keeps only what a list row shows", () => {
    expect(rows[0]).toEqual({
      kind: "story",
      key: "story:keynote",
      href: "/news/keynote/",
      publishedAt: "2026-11-28",
      domains: expect.any(Array),
      category: "paper_story",
      headline: ["KEYNOTE：", "OS 延長"],
      dek: "摘要",
      stat: { label: "OS", value: "1", unit: "月" },
      topic: { label: "MSI-H / dMMR", href: "/mcrc/msi-h/" },
      source: "NEJM 2020",
    });
    expect(rows[1]).toMatchObject({
      kind: "event",
      href: "/news/events/nhi-update-2026/",
      domains: ["endoscopy", "colorectal-oncology"],
      dek: "健保署擴大內視鏡處置給付",
      revised: true,
      sourceCount: 0,
    });
    const sent = JSON.stringify(rows);
    expect(sent).not.toContain("long detail");
    expect(sent).not.toContain("long body");
    expect(sent).not.toContain("whyItMatters");
  });

  it("still lists a story whose paper is missing", () => {
    expect(buildNewsRows([], [story], [], topics)[0]).toMatchObject({
      topic: null,
      source: null,
      domains: [],
    });
  });
});
