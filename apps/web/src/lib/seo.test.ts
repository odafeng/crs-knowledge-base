import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";
import { JsonLd } from "@/components/reading";
import {
  feeds,
  FEED_TAG,
  newsJsonLd,
  pageMetadata,
  paperJsonLd,
  robots,
  sitemapPages,
  stream,
  toAtom,
  toJsonFeed,
  toRss,
} from "./seo";
import {
  headline,
  type News,
  type NewsEvent,
  type Paper,
  type Topic,
} from "./site";

const paper = (id: string, review?: "auto" | "accepted"): Paper => ({
  id,
  slug: id.toLowerCase().replace(/_/g, "-"),
  topic: "mCRC-MSI-H",
  year: 2025,
  journal: "NEJM",
  studyType: "Phase 3 RCT",
  regimen: "Pembro & chemo",
  endpoint: "OS",
  result: "HR 0.5",
  bottomLine: "Better <now>",
  relations: [],
  source: "curated",
  reviewedAt: "2026-03-01",
  detailHtml: "",
  ...(review ? { review: { status: review, publishedAt: "2026-02-01" } } : {}),
  commentary: [
    {
      doi: "10.1/x",
      title: "Editorial",
      journal: "Lancet",
      year: 2026,
      type: "Editorial",
      summary: "A view",
      critique: false,
      newData: false,
      addedAt: "2026-02-15",
    },
  ],
});
const story: News = {
  id: "keynote",
  paperId: "KEYNOTE_177",
  publishedAt: "2026-02-15",
  headline: ["KEYNOTE：", "OS 延長"],
  dek: "摘要",
  key: { label: "OS", value: "1", unit: "" },
  figures: [],
  body: [],
  review: { status: "auto" },
};
const topics = [
  {
    key: "mCRC-MSI-H",
    slug: "msi-h",
    label: "MSI-H / dMMR",
    title: "MSI-H",
    roboticSections: [],
  },
] as unknown as Topic[];

afterEach(() => vi.unstubAllEnvs());

describe("feeds keep the current site's identifiers", () => {
  it("never changes the GUID prefix or the item IDs", () => {
    expect(FEED_TAG).toBe("tag:odafeng.github.io,2026");
    expect(stream([paper("KEYNOTE_177")], [story]).map((u) => u.id)).toEqual([
      "paper/keynote-177", // dated by its review, 2026-03-01
      "news/keynote", // same day as the commentary: news comes first, as in sitegen
      "commentary/keynote-177/10.1/x",
    ]);
  });

  it("writes RSS, Atom and JSON Feed with the same IDs, links and UTC dates", () => {
    const [all] = feeds([paper("KEYNOTE_177")], [story], topics);
    const rss = toRss(all, topics);
    expect(rss).toContain(
      '<guid isPermaLink="false">tag:odafeng.github.io,2026:paper/keynote-177</guid>',
    );
    expect(rss).toContain(
      "<link>https://odafeng.github.io/crs-knowledge-base/news/keynote/</link>",
    );
    expect(rss).toContain("<pubDate>Sun, 15 Feb 2026 00:00:00 GMT</pubDate>");
    expect(rss).toContain("<title>Pembro &amp; chemo（NEJM 2025）</title>");
    expect(rss).toContain(
      "<description>HR 0.5。Better &lt;now&gt;</description>",
    );
    expect(rss).toContain("<category>Phase 3 RCT</category>");
    const atom = toAtom({ ...all, path: "/atom.xml" }, topics);
    expect(atom).toContain("<id>tag:odafeng.github.io,2026:feed/atom.xml</id>");
    expect(atom).toContain("<updated>2026-03-01T00:00:00+00:00</updated>"); // paper re-reviewed after publishing
    const json = JSON.parse(toJsonFeed({ ...all, path: "/feed.json" }, topics));
    expect(json.items.map((i: { id: string }) => i.id)).toEqual(
      rss.match(/tag:odafeng\.github\.io,2026:[^<]+(?=<\/guid>)/g),
    );
  });

  it("publishes the news feed and one feed per topic with content, at most 30 items", () => {
    const many = Array.from({ length: 40 }, (_, i) => ({
      ...paper(`P${i}`),
      commentary: [],
    }));
    const list = feeds(many, [], topics);
    expect(list.map((f) => f.path)).toEqual(["/rss.xml", "/feed/msi-h.xml"]);
    expect(list[0].items).toHaveLength(30);

    const roboticTopic = {
      key: "robotic-surgery",
      slug: "robotic",
      label: "機器手臂手術",
      title: "機器手臂手術",
      roboticSections: [{ slug: "tme" }],
    } as unknown as Topic;
    const roboticPaper: Paper = {
      ...paper("REAL_2026"),
      topic: "robotic-surgery",
      commentary: [],
    };
    const withSurgery = feeds([roboticPaper], [], [...topics, roboticTopic]);
    expect(withSurgery.map((f) => f.path)).toEqual([
      "/rss.xml",
      "/feed/robotic.xml",
    ]);
    const pages = sitemapPages([roboticPaper], [], [...topics, roboticTopic]);
    expect(pages).toContainEqual(["/robotic/", "2026-03-01"]);
  });

  it("follows the configured origin for links but not for IDs", () => {
    vi.stubEnv("GUTHUB_SITE_ORIGIN", "https://guthub.example/");
    const rss = toRss(feeds([paper("KEYNOTE_177")], [], topics)[0], topics);
    expect(rss).toContain(
      "<link>https://guthub.example/papers/keynote-177/</link>",
    );
    expect(rss).toContain("tag:odafeng.github.io,2026:paper/keynote-177");
  });
});

describe("indexing", () => {
  it("keeps everything out of search engines until the site is public", () => {
    expect(robots(true)).toEqual({ index: false, follow: false });
    vi.stubEnv("GUTHUB_SITE_PUBLIC", "1");
    expect(robots(true)).toEqual({ index: true, follow: true });
    expect(robots(false)).toEqual({ index: false, follow: true });
  });

  it("lists auto-published papers, news, and events in the sitemap (ADR-0033)", () => {
    const reviewedEvent: NewsEvent = {
      id: "tfda-reviewed",
      category: "regulatory",
      geography: "taiwan",
      evidenceStatus: "approved",
      reviewStatus: "reviewed",
      eventDate: "2026-11-26",
      publishedAt: "2026-11-27",
      effectiveDate: "2026-12-01",
      firstPublishedAt: "2026-11-27T01:00:00Z",
      updatedAt: "2026-11-27T01:00:00Z",
      revisionNumber: 1,
      headline: "TFDA 核准公告",
      whatHappened: "核准新適應症",
      whyItMatters: "擴大治療選擇",
      clinicalRelevance: "臨床適用",
      evidenceLimitations: "需自費",
      correctionNote: null,
      primaryDomain: "colorectal-oncology",
      secondaryDomains: [],
      sources: [],
    };
    const autoEvent: NewsEvent = {
      ...reviewedEvent,
      id: "auto-draft-event",
      reviewStatus: "auto",
    };
    const pages = sitemapPages(
      [paper("A", "auto"), paper("B", "accepted")],
      [story],
      topics,
      [reviewedEvent, autoEvent],
    ).map(([path]) => path);
    expect(pages).toContain("/papers/b/");
    expect(pages).toContain("/papers/a/");
    expect(pages).toContain("/news/keynote/");
    expect(pages).toContain("/news/events/tfda-reviewed/");
    expect(pages).toContain("/news/events/auto-draft-event/");
    expect(pages).toContain("/specialties/colorectal-oncology/");
    expect(pages).toContain("/specialties/endoscopy/");
    expect(pages).toContain("/corrections/");
    expect(pages.slice(0, 3)).toEqual(["/", "/news/", "/updates/"]);

    const [allFeed, newsFeed] = feeds([paper("KEYNOTE_177")], [story], topics, [
      reviewedEvent,
    ]);
    const rss = toRss(allFeed, topics);
    expect(rss).toContain(
      '<guid isPermaLink="false">tag:odafeng.github.io,2026:news-event/tfda-reviewed</guid>',
    );
    expect(rss).toContain(
      "<link>https://odafeng.github.io/crs-knowledge-base/news/events/tfda-reviewed/</link>",
    );
    expect(newsFeed.items.map((i) => i.id)).toContain(
      "news-event/tfda-reviewed",
    );
  });
});

describe("paper pages", () => {
  it("name the page with its h1, not the regimen sentence (#402)", () => {
    const summarised = {
      ...paper("KEYNOTE_177"),
      summary: {
        title: "KEYNOTE-177：一線 pembrolizumab",
        takeaway: "PFS 延長",
      },
    } as Paper;
    const graph = paperJsonLd(summarised, topics[0], []);
    expect(graph["@graph"][1]).toMatchObject({
      name: "KEYNOTE-177：一線 pembrolizumab",
    });
    expect(paperJsonLd(paper("X"), topics[0], [])["@graph"][1]).toMatchObject({
      name: "Pembro & chemo",
    });
  });
});

describe("a news headline in plain text (#547)", () => {
  const withHeadline = (id: string, segments: string[]): News => ({
    ...story,
    id,
    headline: segments,
  });
  const adage = withHeadline("adage", [
    "ADAGE：",
    "年長者輔助化療加 oxaliplatin",
    "grade 3-5 毒性 58.4%",
  ]);
  const ADAGE = "ADAGE：年長者輔助化療加 oxaliplatin grade 3-5 毒性 58.4%";
  const chinese = withHeadline("chinese", ["年長者：", "輔助化療", "毒性較高"]);
  const special = withHeadline("special", [
    "Dose <5 mg & ",
    "oxaliplatin",
    "grade 3-5",
  ]);

  // Every plain-text place a news headline reaches: page title, Open Graph, JSON-LD (as JsonLd renders it) and
  // the three feeds.
  function sites(item: News) {
    const meta = pageMetadata(headline(item), item.dek, `/news/${item.id}/`, {
      type: "article",
    });
    const graph = newsJsonLd(item, paper("KEYNOTE_177"), topics[0], []);
    const [all] = feeds([paper("KEYNOTE_177")], [item], topics);
    const feedTitle = (items: { id: string; title: string }[]) =>
      items.find((i) => i.id.endsWith(`news/${item.id}`))?.title;
    return {
      meta,
      jsonLd: graph["@graph"][1].headline,
      jsonLdHtml: renderToStaticMarkup(createElement(JsonLd, { data: graph })),
      rss: toRss(all, topics),
      atom: toAtom({ ...all, path: "/atom.xml" }, topics),
      jsonFeed: feedTitle(
        JSON.parse(toJsonFeed({ ...all, path: "/feed.json" }, topics)).items,
      ),
      stream: feedTitle(stream([paper("KEYNOTE_177")], [item])),
    };
  }

  it("keeps Latin segments apart in the title, Open Graph, JSON-LD and every feed", () => {
    const out = sites(adage);
    expect(out.meta.title).toBe(`${ADAGE}｜GutHub`);
    expect(out.meta.openGraph?.title).toBe(`${ADAGE}｜GutHub`);
    // pageMetadata sets no twitter title; Next.js fills twitter:title from openGraph.title, checked above.
    expect(out.meta.twitter).toEqual({ card: "summary_large_image" });
    expect(out.jsonLd).toBe(ADAGE);
    expect(out.jsonLdHtml).toContain(`"headline":"${ADAGE}"`);
    expect(out.rss).toContain(`<title>${ADAGE}</title>`);
    expect(out.atom).toContain(`<title>${ADAGE}</title>`);
    expect(out.jsonFeed).toBe(ADAGE);
    expect(out.stream).toBe(ADAGE);
    expect(out.rss).not.toContain("oxaliplatingrade");
  });

  it("escapes the joined headline exactly as before in RSS and in JSON-LD", () => {
    const out = sites(special);
    // The feed's XML escaper, as the existing feed test pins it ("Pembro &amp; chemo", "&lt;now&gt;").
    expect(out.rss).toContain(
      "<title>Dose &lt;5 mg &amp; oxaliplatin grade 3-5</title>",
    );
    expect(out.rss).not.toContain("Dose <5");
    // JsonLd: JSON.stringify, then every "<" becomes <; "&" stays as it is.
    expect(out.jsonLdHtml).toContain(
      '"headline":"Dose \\u003c5 mg & oxaliplatin grade 3-5"',
    );
    expect(out.jsonLdHtml).not.toContain("Dose <5");
    expect(out.meta.title).toBe("Dose <5 mg & oxaliplatin grade 3-5｜GutHub");
  });

  it("leaves a Chinese-only headline byte-identical to the old plain join", () => {
    const old = chinese.headline.join("");
    expect(headline(chinese)).toBe(old);
    const out = sites(chinese);
    expect(out.meta.title).toBe(`${old}｜GutHub`);
    expect(out.meta.openGraph?.title).toBe(`${old}｜GutHub`);
    expect(out.jsonLd).toBe(old);
    expect(out.jsonLdHtml).toContain(`"headline":"${old}"`);
    expect(out.rss).toContain(`<title>${old}</title>`);
    expect(out.atom).toContain(`<title>${old}</title>`);
    expect(out.jsonFeed).toBe(old);
    expect(out.stream).toBe(old);
  });
});
