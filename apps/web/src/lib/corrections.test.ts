import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { CorrectionList, CorrectionNotice } from "@/components/corrections";
import { correctionHref, type Correction } from "./corrections";

const XSS = "<script>window.__xss=1</script><img src=x onerror=alert(1)>";

const correction = (over: Partial<Correction> = {}): Correction => ({
  id: "00000000-0000-4000-8000-000000000001",
  targetKind: "paper",
  targetId: "BEACON_2019",
  path: "/papers/beacon/",
  kind: "corrected",
  summary: "OS 中位數由 9.3 改為 9.0 個月。",
  correctedOn: "2026-12-07",
  ...over,
});

// What a browser shows for the markup's text: tags dropped, the entities React writes decoded.
const visibleText = (html: string) =>
  html
    .replace(/<[^>]*>/g, "")
    .replaceAll("&lt;", "<")
    .replaceAll("&gt;", ">")
    .replaceAll("&quot;", '"')
    .replaceAll("&#x27;", "'")
    .replaceAll("&amp;", "&");

describe("correctionHref", () => {
  it("links a corrected item to its own site path", () => {
    expect(correctionHref(correction())).toBe("/papers/beacon/");
    expect(
      correctionHref(
        correction({ targetKind: "event", path: "/news/events/e-1/" }),
      ),
    ).toBe("/news/events/e-1/");
  });

  it("does not link a withdrawn item, a missing path, or anything but a site path", () => {
    expect(correctionHref(correction({ kind: "withdrawn" }))).toBeNull();
    expect(correctionHref(correction({ path: null }))).toBeNull();
    for (const path of [
      "//evil.example/",
      "/\\evil.example/",
      "javascript:alert(1)",
      "https://evil.example/",
      '/papers/"onmouseover=alert(1)/',
    ]) {
      expect(correctionHref(correction({ path })), path).toBeNull();
    }
  });

  it("does not link a percent-encoded path, a data: URL, or a path with // anywhere", () => {
    for (const path of [
      "/%2F%2Fevil.example/",
      "/%2f%2fevil.example/",
      "/%5Cevil.example/",
      "/%5cevil.example/",
      "/%09//evil.example/",
      "/papers/%2e%2e/",
      "data:text/html,<script>alert(1)</script>",
      "data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg==",
      "DATA:text/html,alert(1)",
      " data:text/html,alert(1)",
      "/papers//evil.example/",
    ]) {
      expect(correctionHref(correction({ path })), path).toBeNull();
    }
  });
});

describe("CorrectionList", () => {
  it("shows the date, kind, target and summary, linking the corrected page", () => {
    const html = renderToStaticMarkup(
      createElement(CorrectionList, { items: [correction()] }),
    );
    expect(html).toContain('<ol class="entries">');
    expect(html).toContain('<time dateTime="2026-12-07">2026-12-07</time>');
    expect(html).toContain("<span>更正</span><span>文獻條目</span>");
    expect(html).toContain("OS 中位數由 9.3 改為 9.0 個月。");
    // next/link applies trailingSlash only inside Next.js; outside it the slash is dropped.
    expect(html).toMatch(
      /<a href="\/papers\/beacon\/?">\/papers\/beacon\/<\/a>/,
    );
  });

  it("names a withdrawn page without linking to it", () => {
    const html = renderToStaticMarkup(
      createElement(CorrectionList, {
        items: [correction({ kind: "withdrawn", targetKind: "news" })],
      }),
    );
    expect(html).toContain("<span>撤下</span><span>AI 新聞稿</span>");
    expect(visibleText(html)).toContain("已撤下，原網址 /papers/beacon/");
    expect(html).not.toContain("<a ");
  });

  it("shows a corrected item's unlinkable path as plain text without calling it withdrawn", () => {
    for (const path of ["/%2F%2Fevil.example/", "data:text/html,alert(1)"]) {
      const html = renderToStaticMarkup(
        createElement(CorrectionList, { items: [correction({ path })] }),
      );
      expect(html, path).toContain("<span>更正</span>");
      expect(visibleText(html), path).toContain(`無法連結的網址 ${path}`);
      expect(visibleText(html), path).not.toContain("已撤下");
      expect(html, path).not.toContain("<a ");
    }
  });

  it("says so when there are no corrections", () => {
    const html = renderToStaticMarkup(
      createElement(CorrectionList, { items: [] }),
    );
    expect(visibleText(html)).toBe("目前沒有更正紀錄。");
  });

  it("renders a summary carrying markup as literal text, creating no script or img element", () => {
    const html = renderToStaticMarkup(
      createElement(CorrectionList, {
        items: [correction({ summary: XSS, path: XSS })],
      }),
    );
    expect(html).not.toMatch(/<script/i);
    expect(html).not.toMatch(/<img/i);
    expect(html).toContain(
      "&lt;script&gt;window.__xss=1&lt;/script&gt;&lt;img src=x onerror=alert(1)&gt;",
    );
    expect(visibleText(html)).toContain(XSS);
  });
});

describe("CorrectionNotice", () => {
  it("renders nothing for an item without corrections", () => {
    expect(renderToStaticMarkup(createElement(CorrectionNotice, {}))).toBe("");
    expect(
      renderToStaticMarkup(
        createElement(CorrectionNotice, { corrections: [] }),
      ),
    ).toBe("");
  });

  it("says when the page was corrected and links the full log", () => {
    const html = renderToStaticMarkup(
      createElement(CorrectionNotice, { corrections: [correction()] }),
    );
    expect(html).toContain('role="note"');
    expect(visibleText(html)).toContain(
      "本頁於 2026-12-07 更正：OS 中位數由 9.3 改為 9.0 個月。",
    );
    expect(html).toMatch(/<a href="\/corrections\/?">全站更正紀錄<\/a>/);
  });

  it("renders a summary carrying markup as literal text, creating no script or img element", () => {
    const html = renderToStaticMarkup(
      createElement(CorrectionNotice, {
        corrections: [correction({ summary: XSS })],
      }),
    );
    expect(html).not.toMatch(/<script/i);
    expect(html).not.toMatch(/<img/i);
    expect(visibleText(html)).toContain(`更正：${XSS}`);
  });
});
