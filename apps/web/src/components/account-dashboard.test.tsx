import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Account } from "@/components/account";
import { AccountDashboard } from "./account-dashboard";

// The server snapshot of useAccount is always "loading" and authEnabled depends on env vars,
// so both are pinned here to render the signed-in dashboard.
const mocks = vi.hoisted(() => ({ account: null as unknown as Account }));

vi.mock("@/components/account", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/components/account")>()),
  useAccount: () => mocks.account,
}));

vi.mock("@/lib/auth", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/auth")>()),
  authEnabled: true,
}));

// AccountSettings calls useRouter, which needs a mounted app router outside of Next.
vi.mock("next/navigation", async (importOriginal) => ({
  ...(await importOriginal<typeof import("next/navigation")>()),
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), refresh: vi.fn() }),
}));

function signedIn(isAdmin: boolean): Account {
  return {
    status: "signed-in",
    userId: "user-1",
    email: null,
    token: "token",
    displayName: "測試讀者",
    isAdmin,
    avatar: null,
    google: false,
  };
}

function render() {
  return renderToStaticMarkup(<AccountDashboard topics={[]} papers={[]} />);
}

// The admin row's links as [href, label] pairs, or null when the row is absent.
function adminRow(html: string): [string, string][] | null {
  const nav = html.match(
    /<nav[^>]*aria-label="維護者捷徑"[^>]*>([\s\S]*?)<\/nav>/,
  );
  if (!nav) return null;
  return [...nav[1].matchAll(/<a[^>]*href="([^"]+)"[^>]*>([^<]*)<\/a>/g)].map(
    (m) => [m[1], m[2]],
  );
}

describe("AccountDashboard admin shortcut row", () => {
  beforeEach(() => {
    mocks.account = signedIn(false);
    // next.config sets trailingSlash: true; Next injects this at build time and next/link reads it per render.
    vi.stubEnv("__NEXT_TRAILING_SLASH", "true");
  });

  afterEach(() => {
    vi.unstubAllEnvs();
  });

  it("is not rendered for a signed-in non-admin", () => {
    const html = render();

    expect(html).toContain("測試讀者");
    expect(adminRow(html)).toBeNull();
    expect(html).not.toContain("管理工具");
    expect(html).not.toContain("新聞待審");
    expect(html).not.toMatch(/href="\/admin\//);
  });

  it("shows the five existing admin links plus the news review queue to an admin", () => {
    mocks.account = signedIn(true);

    expect(adminRow(render())).toEqual([
      ["/admin/comments/", "留言審核"],
      ["/admin/forum/", "論壇審核"],
      ["/admin/surgeons/", "醫師審核"],
      ["/admin/stats/", "每週活動"],
      ["/admin/newsroom/", "Newsroom 未上架"],
      ["/admin/news-events/", "新聞待審"],
    ]);
  });
});
