import Link from "next/link";
import { NewsFigure } from "@/components/news-figure";
import { AiChip, Icon, Phrases } from "@/components/reading";
import { longDate } from "@/lib/dates";
import type { Lead } from "@/lib/lead";
import {
  newsPath,
  plateKicker,
  topicPath,
  type Paper,
  type Topic,
} from "@/lib/site";

// A title without Chinese characters (a paper's structured English title) is read out as English.
const HAN = /\p{Script=Han}/u;

/** The home page's top story: the daily pick, with the figures card when it is a paper press release. */
export function HomeLead({
  lead,
  papers,
  topics,
  lastUpdated,
  weekSummary,
  week,
}: {
  lead: Lead;
  papers: readonly Paper[];
  topics: readonly Topic[];
  lastUpdated: string;
  weekSummary: string;
  /** This week's new papers and news; a text lead shows them beside the story on a desktop. */
  week?: { papers: number; news: number };
}) {
  const showWeek =
    lead.type === "plain" && week !== undefined && week.papers + week.news > 0;
  // An unknown date drops the whole dateline, weekSummary included (never "0 年 undefined 月").
  const updated = longDate(lastUpdated);
  return (
    <section className="lead on-field" aria-labelledby="lead-title">
      <svg
        className="lead__motif"
        viewBox="0 0 800 60"
        preserveAspectRatio="none"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        aria-hidden="true"
      >
        <path d="M0 8h120v8h90v7h140v9h110v6h150v8h190" />
        <path d="M0 8h70v14h80v12h110v10h140v8h400" />
      </svg>
      <div className="container">
        {updated && (
          <p
            className={
              showWeek
                ? "lead__dateline lead__dateline--week"
                : "lead__dateline"
            }
          >
            <span>
              更新於 <time dateTime={lastUpdated}>{updated}</time>
            </span>
            <span>{weekSummary}</span>
          </p>
        )}
        {lead.type === "press" ? (
          <PressLead item={lead.item} papers={papers} topics={topics} />
        ) : (
          <div
            className={
              showWeek
                ? "lead__grid lead__grid--text lead__grid--week"
                : "lead__grid lead__grid--text"
            }
          >
            <div>
              <p className="eyebrow">
                <span className="eyebrow__flag">頭條</span>
                <span>{lead.label}</span>
                <time dateTime={lead.date}>{lead.date}</time>
              </p>
              <h2 className="lead__headline" id="lead-title">
                <Link href={lead.url}>{lead.headline}</Link>
              </h2>
              <p className="lead__dek">{lead.conclusion}</p>
              {/* A paper's structured English title names the study and journal; a news title only restates the headline. */}
              {lead.label === "文獻" && lead.title !== lead.headline && (
                <p
                  className="lead__source"
                  lang={HAN.test(lead.title) ? undefined : "en"}
                >
                  {lead.title}
                </p>
              )}
              <div className="lead__actions">
                <Link className="btn btn--primary" href={lead.url}>
                  {lead.label === "文獻" ? "讀這篇文獻" : "讀這則消息"}
                  <Icon name="arrow" />
                </Link>
                {lead.event && <AiChip label="AI 快訊" />}
              </div>
            </div>
            {showWeek && week && <WeekPlate week={week} />}
          </div>
        )}
      </div>
    </section>
  );
}

function PressLead({
  item,
  papers,
  topics,
}: {
  item: Extract<Lead, { type: "press" }>["item"];
  papers: readonly Paper[];
  topics: readonly Topic[];
}) {
  const paper = papers.find((p) => p.id === item.paperId);
  const topic = paper && topics.find((t) => t.key === paper.topic);
  return (
    <div
      className={
        item.figures.length > 0 ? "lead__grid" : "lead__grid lead__grid--plate"
      }
    >
      <div>
        <p className="eyebrow">
          <span className="eyebrow__flag">頭條</span>
          {topic && (
            <Link className="eyebrow__topic" href={topicPath(topic)}>
              {topic.label}
            </Link>
          )}
          <time dateTime={item.publishedAt}>{item.publishedAt}</time>
          {paper && (
            <span>
              {paper.journal} {paper.year}
            </span>
          )}
        </p>
        <h2 className="lead__headline" id="lead-title">
          <Link href={newsPath(item)}>
            <Phrases item={item} />
          </Link>
        </h2>
        <p className="lead__dek">{item.dek}</p>
        <div className="lead__actions">
          <Link className="btn btn--primary" href={newsPath(item)}>
            讀這則消息
            <Icon name="arrow" />
          </Link>
          <AiChip label="AI 新聞稿" />
        </div>
      </div>
      {item.figures.length > 0 ? (
        <NewsFigure item={item} />
      ) : (
        <div className="lead__plate">
          <span className="lead__plate-kicker">
            {plateKicker(item.key.value)}
          </span>
          <p className="lead__plate-value num">
            {item.key.value}
            {item.key.unit && (
              <span className="stat__unit">{item.key.unit}</span>
            )}
          </p>
          <p className="lead__plate-label">{item.key.label}</p>
        </div>
      )}
    </div>
  );
}

/** What arrived this week, as a figure beside a text lead: papers lead, news follow. */
function WeekPlate({ week }: { week: { papers: number; news: number } }) {
  const [value, unit, rest] =
    week.papers > 0
      ? [week.papers, "篇文獻", week.news > 0 ? `另有 ${week.news} 則消息` : ""]
      : [week.news, "則消息", ""];
  return (
    <div className="lead__plate lead__week">
      <span className="lead__plate-kicker">本週新增</span>
      <p className="lead__plate-value num">
        {value}
        <span className="stat__unit">{unit}</span>
      </p>
      {rest && <p className="lead__plate-label">{rest}</p>}
    </div>
  );
}
