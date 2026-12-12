import {
  DESCRIPTION,
  pageJsonLd,
  pageMetadata,
  SITE_NAME,
  TAGLINE,
} from "@/lib/seo";
import { Metadata } from "next";
import Link from "next/link";
import { AskSite } from "@/components/ask-site";
import { FeedbackForm } from "@/components/feedback-form";
import { FollowedUpdates } from "@/components/followed-topics";
import {
  ClinicalInsightCard,
  UpcomingConferences,
} from "@/components/home-today";
import { HomeLead } from "@/components/home-lead";
import { RecentNewsTicker } from "@/components/recent-news-ticker";
import { TopicMap } from "@/components/topic-map";
import { Alerts, Entry, NewsCard, Status, JsonLd } from "@/components/reading";
import { pickDailyClinicalInsight } from "@/lib/clinical-insight";
import {
  getDailyPick,
  listNews,
  listNewsEvents,
  listPapers,
  listTopics,
  publicList,
} from "@/lib/content";
import { dateRange, loadConferences, upcoming } from "@/lib/conferences";
import { buildRecentTicker } from "@/lib/daily";
import {
  chooseLead,
  leadRef,
  loadPick,
  moreNews,
  withoutLead,
} from "@/lib/lead";
import { dayAfter, taipeiToday } from "@/lib/today";
import { longDate } from "@/lib/dates";
import { drugCounts, drugPath } from "@/lib/drugs";
import {
  byDomain,
  byTopic,
  domainsOfPaper,
  formatWeekSummary,
  latestCoverage,
  paperPath,
  ROBOTIC_PAGES,
  specialtyPath,
  topicPath,
  updates,
  weekStats,
  HOME,
} from "@/lib/site";
import { TAXONOMY_DOMAINS } from "@/lib/taxonomy.generated";

export const metadata: Metadata = {
  ...pageMetadata(TAGLINE, DESCRIPTION, "/"),
  title: `${SITE_NAME}｜${TAGLINE}`,
};

// Cached for five minutes (ISR, #402); content writes purge it sooner through /api/revalidate.
export const revalidate = 300;

export default async function Home() {
  const conferences = await loadConferences();
  const [papers, news, topics, daily, events] = await Promise.all([
    publicList(() => listPapers()),
    publicList(() => listNews()),
    publicList(() => listTopics()),
    loadPick(() => getDailyPick()),
    publicList(async () => (await listNewsEvents()).items),
  ]);
  const pick = daily?.pick;
  const topicOf = (paperId: string) =>
    topics.find((t) => t.key === papers.find((p) => p.id === paperId)?.topic);
  const lead = chooseLead(news, pick);
  const rest = moreNews(news, lead);
  const stats = weekStats(papers, news, events);
  const mcrc = topics.filter((t) => t.roboticSections.length === 0);
  const sections = topics.flatMap((t) => t.roboticSections);
  const allUpdates = updates(papers);
  // Avoid repeating the daily pick verbatim as the first row of "新收錄文獻" right below.
  const recentUpdates =
    pick && allUpdates.length > 1
      ? allUpdates.filter(
          (u) => !(u.kind === "paper" && paperPath(u.paper) === pick.url),
        )
      : allUpdates;
  const allDrugs = drugCounts(papers);
  const topDrugs = allDrugs.slice(0, 12);
  // One more than shown, so the ticker still has five after the lead's own story is left out.
  const tickerItems = withoutLead(
    buildRecentTicker(news, papers, topics, daily, 6, events),
    lead,
    5,
  );
  // The browser picks the insight and the meetings for its own date; the cached page may be from yesterday.
  const today = taipeiToday();
  const insights = [today, dayAfter(today)]
    .map((day) => pickDailyClinicalInsight(papers, topics, day))
    .filter((insight) => insight !== null);
  const railConferences = upcoming(conferences, today)
    .slice(0, 6)
    .map((c) => ({
      key: c.key,
      name: c.name,
      url: c.url,
      end: c.end!,
      when: `${dateRange(c.start!, c.end!)}${c.place ? ` · ${c.place}` : ""}`,
    }));

  return (
    <>
      <JsonLd data={pageJsonLd(SITE_NAME, DESCRIPTION, "/", HOME)} />
      <h1 className="visually-hidden">GutHub：大腸直腸外科實證更新</h1>
      <RecentNewsTicker items={tickerItems} />
      {lead && (
        <HomeLead
          lead={lead}
          papers={papers}
          topics={topics}
          lastUpdated={
            [stats.lastUpdated, leadRef(lead).date].sort().at(-1) ??
            stats.lastUpdated
          }
          weekSummary={formatWeekSummary(stats)}
          week={{ papers: stats.weekPapers, news: stats.weekNews }}
        />
      )}
      <AskSite />
      <div className="container">
        {rest.length > 0 && (
          <section className="band" aria-labelledby="more-title">
            <div className="section-head">
              <h2 id="more-title">更多消息</h2>
              <Link href="/news/">全部消息</Link>
            </div>
            <ul className="news-grid">
              {rest.slice(0, 3).map((item) => (
                <NewsCard
                  item={item}
                  topic={topicOf(item.paperId)}
                  key={item.id}
                />
              ))}
            </ul>
          </section>
        )}
        <FollowedUpdates
          rows={allUpdates.slice(0, 60).map((update) => {
            const topic = topicOf(update.paper.id);
            return {
              path: `/papers/${update.paper.slug}/`,
              title: update.title,
              date: update.date,
              topic: update.paper.topic,
              topicLabel: topic?.label ?? "",
              domains: domainsOfPaper(update.paper),
            };
          })}
        />
        <div className="band home-split">
          <section className="home-main" aria-labelledby="log-title">
            <div className="section-head">
              <h2 id="log-title">新收錄文獻</h2>
              <Link href="/updates/">全部 {papers.length} 篇</Link>
            </div>
            <ol className="entries">
              {recentUpdates.slice(0, 6).map((update) => (
                <Entry
                  update={update}
                  topic={topicOf(update.paper.id)}
                  key={update.id}
                />
              ))}
            </ol>
            <p className="page__more">
              <Link href="/updates/">
                瀏覽全部 {papers.length} 篇文獻與評論
              </Link>
            </p>
            <ClinicalInsightCard insights={insights} rendered={today} />
          </section>
          <aside className="home-rail" aria-label="訂閱、主題、最新給付與藥物">
            <Alerts />
            <section className="rail-section" aria-labelledby="topics-title">
              <div className="rail-head">
                <h2 className="rail-title" id="topics-title">
                  依專科瀏覽
                </h2>
                <Link href="/topics/">全部主題</Link>
              </div>
              <TopicMap
                label="八大專科"
                unit="篇"
                rows={TAXONOMY_DOMAINS.map((domain) => ({
                  key: domain.slug,
                  href: specialtyPath(domain.slug),
                  name: domain.labelZh,
                  count: byDomain(papers, domain.slug).length,
                }))}
              />
              <TopicMap
                label="mCRC 治療"
                unit="篇"
                rows={mcrc.map((topic) => ({
                  key: topic.key,
                  href: topicPath(topic),
                  name: topic.label,
                  count: byTopic(papers, topic.key).length,
                }))}
              />
              <TopicMap
                label="機器手臂手術"
                unit="則"
                rows={sections.map((section) => ({
                  key: section.slug,
                  href: `/robotic/${section.slug}/`,
                  name: ROBOTIC_PAGES[section.slug] ?? section.slug,
                  count: section.cards.length,
                }))}
              />
            </section>
            <section
              className="rail-section"
              aria-labelledby="conferences-title"
            >
              <div className="rail-head">
                <h2 className="rail-title" id="conferences-title">
                  近期研討會
                </h2>
                <Link href="/conferences/">全部研討會</Link>
              </div>
              <UpcomingConferences
                conferences={railConferences}
                rendered={today}
              />
            </section>
            <section className="rail-section" aria-labelledby="board-title">
              <h2 className="rail-title" id="board-title">
                最新核准給付資訊
              </h2>
              <ul className="board">
                {latestCoverage(mcrc).map((row) => {
                  const effective = longDate(row.effective);
                  return (
                    <li key={`${row.topic.key}/${row.regimen}`}>
                      <Link href={topicPath(row.topic)}>{row.regimen}</Link>
                      <span className="board__states">
                        <Status
                          regulator="nhi"
                          value={row.nhi}
                          prefix="健保 "
                        />
                        {effective && (
                          <span>
                            <time dateTime={row.effective}>{effective}</time>
                            生效
                          </span>
                        )}
                      </span>
                      {row.rule ? (
                        <a
                          className="board__rule"
                          href={row.rule}
                          rel="noopener noreferrer"
                        >
                          給付規定 {row.clause}
                        </a>
                      ) : (
                        <span className="board__rule">
                          給付規定 {row.clause}
                        </span>
                      )}
                    </li>
                  );
                })}
              </ul>
              <p className="board__note">
                日期取自健保署藥品給付規定的條文，是現行規定的生效日。
              </p>
            </section>
            {topDrugs.length > 0 && (
              <section className="rail-section" aria-labelledby="drugs-title">
                <div className="rail-head">
                  <h2 className="rail-title" id="drugs-title">
                    常用藥物
                  </h2>
                  <Link href="/drugs/">全部 {allDrugs.length} 種</Link>
                </div>
                <ul className="drug-chips">
                  {topDrugs.map(({ drug, count }) => (
                    <li key={drug.slug}>
                      <Link className="drug-chip" href={drugPath(drug)}>
                        {drug.name}
                        <span className="drug-chip__count">
                          {count}
                          <span className="visually-hidden"> 篇</span>
                        </span>
                      </Link>
                    </li>
                  ))}
                </ul>
              </section>
            )}
          </aside>
          <section className="home-feedback" aria-labelledby="feedback-title">
            <h2 className="rail-title" id="feedback-title">
              意見反應
            </h2>
            <FeedbackForm />
          </section>
        </div>
      </div>
    </>
  );
}
