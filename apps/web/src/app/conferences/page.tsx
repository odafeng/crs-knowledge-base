import type { Metadata } from "next";
import { connection } from "next/server";
import { Breadcrumb, JsonLd } from "@/components/reading";
import {
  byMonth,
  dateRange,
  loadConferences,
  ongoing,
  taipeiToday,
  unannounced,
  upcoming,
} from "@/lib/conferences";
import { pageJsonLd, pageMetadata } from "@/lib/seo";
import { HOME } from "@/lib/site";

const TITLE = "研討會";
const LEAD =
  "大腸直腸外科相關的國際研討會，依日期排列。日期與地點以各學會官網為準，每筆都附上來源。";

export const metadata: Metadata = pageMetadata(TITLE, LEAD, "/conferences/");

export default async function ConferencesPage() {
  // Rendered per request so a meeting drops off the day after it ends.
  await connection();
  const today = taipeiToday();
  const conferences = await loadConferences();
  const next = upcoming(conferences, today);
  const pending = unannounced(conferences, today);
  return (
    <div className="container page">
      <JsonLd
        data={pageJsonLd(TITLE, LEAD, "/conferences/", [
          ...HOME,
          [TITLE, "/conferences/"],
        ])}
      />
      <Breadcrumb crumbs={[...HOME, [TITLE, "/conferences/"]]} />
      <header className="page-head">
        <h1>{TITLE}</h1>
        <p className="page-head__lead">{LEAD}</p>
      </header>
      {byMonth(next).map(([month, conferences]) => (
        <section className="conf-month" key={month} aria-label={month}>
          <h2>{month}</h2>
          <ul className="conf-list">
            {conferences.map((c) => (
              <li key={c.key}>
                <p className="conf-list__when">
                  {dateRange(c.start!, c.end!)}
                  {ongoing(c, today) && (
                    <span className="conf-list__now">進行中</span>
                  )}
                </p>
                <h3>
                  <a href={c.url} target="_blank" rel="noopener">
                    {c.name}
                  </a>
                </h3>
                <p className="conf-list__meta">
                  {c.place ?? "地點未公布"} · {c.society}
                </p>
              </li>
            ))}
          </ul>
        </section>
      ))}
      {pending.length > 0 && (
        <section className="conf-month" aria-label="日期未公布">
          <h2>下一屆日期未公布</h2>
          <ul className="conf-list">
            {pending.map((c) => (
              <li key={c.key}>
                <h3>
                  <a href={c.url} target="_blank" rel="noopener">
                    {c.name}
                  </a>
                </h3>
                <p className="conf-list__meta">
                  {!c.start && c.place ? `${c.place} · ` : ""}
                  {c.society}
                </p>
              </li>
            ))}
          </ul>
        </section>
      )}
      <p className="conf-note">
        資料每月自動對照官網更新。出發前請以大會官網的最新公告為準。
      </p>
    </div>
  );
}
