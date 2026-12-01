"use client";

// Vercel Web Analytics (G16). The layout renders this only on the guthub.tw production site (lib/analytics.ts).
import { Analytics } from "@vercel/analytics/next";
import { analyticsUrl } from "@/lib/analytics";

export function SiteAnalytics() {
  return (
    <Analytics
      beforeSend={(event) => {
        const url = analyticsUrl(event.url);
        return url === null ? null : { ...event, url };
      }}
    />
  );
}
