"use client";

// Vercel Web Analytics (G16) and GutHub's own page-view count (ADR-0053). The layout renders this only on the guthub.tw
// production site (lib/analytics.ts).
import { Analytics } from "@vercel/analytics/next";
import { usePathname } from "next/navigation";
import { useEffect, useRef } from "react";
import { analyticsUrl } from "@/lib/analytics";
import {
  dropSourceFromAddressBar,
  landingSource,
  pageViewPath,
  recordPageView,
} from "@/lib/page-views";

export function SiteAnalytics() {
  const pathname = usePathname();
  // Only the first view of a page load can carry where the reader came from (ADR-0056).
  const landed = useRef(false);
  // GutHub's own count (ADR-0053), once per page, including pages reached by client-side navigation.
  useEffect(() => {
    let source: string | null = null;
    if (!landed.current) {
      landed.current = true;
      source = landingSource(window.location.href);
      dropSourceFromAddressBar(
        (url) => window.history.replaceState(null, "", url),
        window.location.href,
      );
    }
    const path = pageViewPath(window.location.origin, pathname);
    if (path !== null) recordPageView(path, source);
  }, [pathname]);
  return (
    <Analytics
      beforeSend={(event) => {
        const url = analyticsUrl(event.url);
        return url === null ? null : { ...event, url };
      }}
    />
  );
}
