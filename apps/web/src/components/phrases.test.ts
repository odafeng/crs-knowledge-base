import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { Phrases } from "./reading";

const render = (headline: string[]) =>
  renderToStaticMarkup(createElement(Phrases, { item: { headline } }));
// What a reader sees: the markup without its tags.
const visible = (html: string) => html.replace(/<[^>]*>/g, "");

describe("Phrases", () => {
  it("keeps two Latin words apart across a segment boundary (12/18 headline: ECmOS)", () => {
    const html = render(["歐洲真實世界彙整：", "後線 EC", "mOS 9.0 個月"]);
    expect(visible(html)).toBe("歐洲真實世界彙整：後線 EC mOS 9.0 個月");
  });

  it("keeps oxaliplatin and grade apart (12/14 ADAGE headline)", () => {
    const html = render([
      "ADAGE：",
      "年長者輔助化療加 oxaliplatin",
      "grade 3-5 毒性 58.4%",
    ]);
    expect(visible(html)).toBe(
      "ADAGE：年長者輔助化療加 oxaliplatin grade 3-5 毒性 58.4%",
    );
  });

  it("still breaks Chinese boundaries with <wbr> and adds no space", () => {
    const html = render(["ADAGE：", "年長者", "毒性"]);
    expect(html.match(/<wbr\/>/g)).toHaveLength(2);
    expect(visible(html)).toBe("ADAGE：年長者毒性");
  });

  it("adds no second space when the segment already ends with one", () => {
    expect(visible(render(["一線 EC ", "加 mFOLFOX6"]))).toBe(
      "一線 EC 加 mFOLFOX6",
    );
    expect(visible(render(["一線 EC ", "mOS 30.3"]))).toBe("一線 EC mOS 30.3");
  });

  it("puts nothing after the last segment", () => {
    expect(render(["後線 EC", "mOS"]).endsWith("mOS</span>")).toBe(true);
  });

  it("reads the same as the plain-text headline", async () => {
    const { plainHeadline } = await import("@/lib/plain-headline");
    for (const headline of [
      ["後線 EC", "mOS 9.0 個月"],
      ["oxaliplatin", "grade 3-5"],
      ["中文", "English"],
      ["58.4%", "grade"],
    ]) {
      expect(visible(render(headline))).toBe(plainHeadline(headline));
    }
  });
});
