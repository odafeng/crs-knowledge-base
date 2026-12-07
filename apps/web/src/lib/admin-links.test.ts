import { describe, expect, it } from "vitest";
import { ADMIN_LINKS } from "./admin-links";

describe("ADMIN_LINKS", () => {
  it("links admins to the news review queue", () => {
    expect(ADMIN_LINKS).toContainEqual({
      href: "/admin/news-events/",
      label: "新聞待審",
    });
  });

  it("keeps every shortcut a unique /admin/ route with a trailing slash", () => {
    const hrefs = ADMIN_LINKS.map((link) => link.href);
    expect(new Set(hrefs).size).toBe(hrefs.length);
    for (const href of hrefs) expect(href).toMatch(/^\/admin\/[a-z-]+\/$/);
  });
});
