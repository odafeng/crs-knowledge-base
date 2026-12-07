import type { Metadata } from "next";
import { ConferenceBrowser } from "@/components/conference-browser";
import { Breadcrumb, JsonLd } from "@/components/reading";
import {
  FIELDS,
  loadConferences,
  taipeiToday,
  unannounced,
  upcoming,
} from "@/lib/conferences";
import { pageJsonLd, pageMetadata } from "@/lib/seo";
import { HOME } from "@/lib/site";

const TITLE = "研討會";
const LEAD =
  "大腸直腸外科相關的國際研討會，一眼看完整年的會議季。日期與地點以各學會官網為準，每筆都連到來源。";

export const metadata: Metadata = pageMetadata(TITLE, LEAD, "/conferences/");

// Cached for five minutes (ISR, #402); the list drops a meeting the day after it ends in the reader's browser.
export const revalidate = 300;

export default async function ConferencesPage() {
  const today = taipeiToday();
  const conferences = await loadConferences();
  const next = upcoming(conferences, today);
  const pending = unannounced(conferences, today);
  return (
    <div className="container page conf-page">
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
      <ConferenceBrowser conferences={next} today={today} />
      {pending.length > 0 && (
        <section className="conf-pending" aria-labelledby="conf-pending-title">
          <h2 id="conf-pending-title">下一屆還沒公布日期</h2>
          <p className="conf-pending__lead">
            學會公布後，每月的自動更新會把它排進上面的時間表。
          </p>
          <ul>
            {pending.map((c) => (
              <li key={c.key} data-field={c.field}>
                <a href={c.url} target="_blank" rel="noopener">
                  {c.name}
                </a>
                <span>{c.society}</span>
                <span>
                  {FIELDS[c.field]}
                  {!c.start && c.place ? `，已知在${c.place}` : ""}
                </span>
              </li>
            ))}
          </ul>
        </section>
      )}
      <aside className="conf-subscribe" aria-labelledby="conf-subscribe-title">
        <h2 id="conf-subscribe-title">把整份時間表放進行事曆</h2>
        <p>
          用 Apple、Google 或 Outlook 行事曆訂閱，日期公布或更動時會自動同步。
        </p>
        <a className="btn btn--primary" href="/conferences.ics">
          訂閱研討會行事曆
        </a>
        <p className="conf-subscribe__note">
          資料每月自動對照官網更新。出發前請以大會官網的最新公告為準。
        </p>
      </aside>
    </div>
  );
}
