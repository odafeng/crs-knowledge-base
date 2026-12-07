import type { Metadata } from "next";
import { NewsFeed } from "@/components/news-feed";
import { Alerts, Breadcrumb, JsonLd } from "@/components/reading";
import {
  listNews,
  listNewsEvents,
  listPapers,
  listTopics,
  publicList,
  revalidateSoon,
} from "@/lib/content";
import { buildNewsRows } from "@/lib/news-rows";
import { pageJsonLd, pageMetadata } from "@/lib/seo";
import { NEWS } from "@/lib/site";
import { taipeiToday } from "@/lib/today";

export const metadata: Metadata = pageMetadata(
  "最新消息",
  "大腸直腸外科與消化系臨床事件快訊，以及依本站文獻條目撰寫的新聞稿。",
  "/news/",
);

// Cached for five minutes (ISR, #402); content writes purge it sooner through /api/revalidate.
export const revalidate = 300;

export default async function NewsIndex() {
  const [eventPage, news, papers, topics] = await Promise.all([
    listNewsEvents(),
    publicList(() => listNews()),
    publicList(() => listPapers()),
    publicList(() => listTopics()),
  ]);
  // listNewsEvents answers an outage with an empty list; do not keep that for five minutes.
  if (eventPage.items.length === 0) await revalidateSoon();
  return (
    <div className="container page">
      <JsonLd
        data={pageJsonLd(
          "最新消息",
          "大腸直腸外科與消化系臨床事件快訊，以及依本站文獻條目撰寫的新聞稿。",
          "/news/",
          NEWS,
        )}
      />
      <Breadcrumb crumbs={NEWS} />
      <header className="page-head">
        <h1>最新消息</h1>
        <p className="page-head__lead">
          整理大腸直腸外科與消化系領域的監管給付、指引更新、臨床試驗快訊與文獻新聞稿；每則快訊均標註證據狀態、日期與原始來源。
        </p>
      </header>
      <div className="page__narrow">
        <Alerts />
      </div>
      <NewsFeed
        rows={buildNewsRows(eventPage.items, news, papers, topics)}
        hasEvents={eventPage.items.length > 0}
        degradedSources={eventPage.degradedSources.map((s) => s.name)}
        todayIso={taipeiToday()}
      />
    </div>
  );
}
