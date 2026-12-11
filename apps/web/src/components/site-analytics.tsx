"use client";

// Vercel Web Analytics (G16) and GutHub's own page-view count (ADR-0053). The layout renders this only on the guthub.tw
// production site (lib/analytics.ts).
import { Analytics } from "@vercel/analytics/next";
import { usePathname } from "next/navigation";
import { useEffect } from "react";
import { analyticsUrl } from "@/lib/analytics";
import { pageViewPath, recordPageView } from "@/lib/page-views";

export function SiteAnalytics() {
  const pathname = usePathname();
  // GutHub's own count (ADR-0053), once per page, including pages reached by client-side navigation.
  useEffect(() => {
    const path = pageViewPath(window.location.origin, pathname);
    if (path !== null) recordPageView(path);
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
