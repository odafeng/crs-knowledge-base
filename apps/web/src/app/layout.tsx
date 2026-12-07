import type { Metadata, Viewport } from "next";
import Link from "next/link";
import { DisplaySettings } from "@/components/display-settings";
import { OfflineReading } from "@/components/offline-reading";
import { SiteAnalytics } from "@/components/site-analytics";
import { SiteHeader } from "@/components/site-header";
import { TabBar } from "@/components/site-nav";
import { analyticsEnabled } from "@/lib/analytics";
import { PREFS_SCRIPT } from "@/lib/prefs";
import { DESCRIPTION, robots, SITE_NAME, TAGLINE } from "@/lib/seo";
import "./globals.css";

export const metadata: Metadata = {
  title: `${SITE_NAME}｜${TAGLINE}`,
  description: DESCRIPTION,
  robots: robots(),
  alternates: {
    types: {
      "application/rss+xml": [
        { url: "/rss.xml", title: `${SITE_NAME}｜全部更新（RSS）` },
        { url: "/feed/news.xml", title: `${SITE_NAME}｜最新消息（RSS）` },
      ],
      "application/atom+xml": [
        { url: "/atom.xml", title: `${SITE_NAME}｜全部更新（Atom）` },
      ],
      "application/feed+json": [
        { url: "/feed.json", title: `${SITE_NAME}｜全部更新（JSON Feed）` },
      ],
    },
  },
  // The manifest link comes from app/manifest.ts.
  icons: { icon: "/favicon.png", apple: "/icons/icon-192.png" },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  themeColor: "#0F1F44",
  colorScheme: "light dark",
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    // PREFS_SCRIPT sets data-theme / data-font-size on <html> before hydration.
    <html lang="zh-Hant-TW" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: PREFS_SCRIPT }} />
      </head>
      <body>
        <a className="skip-link" href="#main">
          跳到主要內容
        </a>
        <SiteHeader />
        <main id="main">{children}</main>
        <footer className="site-footer">
          <div className="container site-footer__grid">
            <div>
              <p className="site-footer__disclaimer">
                本站供醫療專業人員教育與臨床參考，不構成醫療建議。新聞稿與多數文獻條目由
                AI
                整理撰寫，數字經程式比對原文，但解讀仍可能有誤；臨床決策請以原始文獻與現行指引為準。
              </p>
              <nav aria-label="頁尾導覽">
                <Link href="/about/">關於本站與 AI 使用說明</Link>
                <Link href="/forum/">醫師論壇</Link>
                <Link href="/conferences/">國際研討會</Link>
                <Link href="/subscribe/">推播與 RSS 訂閱</Link>
                <Link href="/updates/">全部文獻</Link>
                <Link href="/corrections/">更正紀錄</Link>
                <Link href="/privacy/">隱私權政策</Link>
              </nav>
            </div>
            <DisplaySettings />
          </div>
        </footer>
        <TabBar />
        <OfflineReading />
        {analyticsEnabled() && <SiteAnalytics />}
      </body>
    </html>
  );
}
