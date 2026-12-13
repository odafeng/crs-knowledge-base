import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import type { Topic } from "@/lib/site";
import { CoverageRow } from "./coverage-row";

const PDF =
  "https://info.nhi.gov.tw/api/INAE3000/INAE3000S01/getPDF?DurgFileName=9.134._20260501.pdf";

const render = (effective: string, rule: string | null = PDF) =>
  renderToStaticMarkup(
    createElement(CoverageRow, {
      row: {
        topic: { key: "mCRC-BRAF-V600E", slug: "braf" } as Topic,
        regimen: "Encorafenib",
        nhi: "covered",
        clause: "9.134",
        effective,
        rule,
      },
    }),
  );

describe("CoverageRow (#510)", () => {
  it("shows a valid effective date in long form", () => {
    const html = render("2026-05-01");
    expect(html).toContain(
      '<span><time dateTime="2026-05-01">2026 年 5 月 1 日</time>生效</span>',
    );
  });

  it("opens the rule PDF with rel=noopener noreferrer", () => {
    const html = render("2026-05-01");
    expect(html).toContain(
      `<a class="board__rule" href="${PDF.replace(/&/g, "&amp;")}" rel="noopener noreferrer">給付規定 9.134</a>`,
    );
  });

  it("shows the clause without a link when there is no rule URL", () => {
    const html = render("2026-05-01", null);
    expect(html).not.toContain('<a class="board__rule"');
    expect(html).not.toContain("noopener");
    expect(html).toContain('<span class="board__rule">給付規定 9.134</span>');
  });

  it.each([
    ["an empty string", ""],
    ["a day that does not exist", "2026-02-30"],
    ["a year before 1900", "1899-12-31"],
    ["a one-digit month and day", "2026-1-5"],
  ])("drops only the date when the effective date is %s", (_, effective) => {
    const html = render(effective);
    expect(html).not.toContain("<time");
    expect(html).not.toContain("生效");
    expect(html).not.toContain("undefined");
    expect(html).not.toContain("0 年");
    // The rest of the row still renders.
    expect(html).toContain("Encorafenib");
    expect(html).toContain("健保 已給付");
    expect(html).toContain("給付規定 9.134");
    expect(html).toContain(`href="${PDF.replace(/&/g, "&amp;")}"`);
  });
});
