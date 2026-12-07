// The /news/ list as the browser needs it (#402): one small row per event brief or paper story, built on the server,
// so the page no longer sends every paper, news item and event in full to filter a list of short rows.
import {
  domainsOfPaper,
  newsEventPath,
  newsPath,
  topicPath,
  type News,
  type NewsEvent,
  type Paper,
  type Topic,
} from "./site";

export type NewsEventRow = {
  kind: "event";
  key: string;
  href: string;
  publishedAt: string;
  domains: string[];
  category: NewsEvent["category"];
  headline: string;
  dek: string;
  primaryDomain: string | null;
  geography: NewsEvent["geography"];
  revised: boolean;
  evidenceStatus: NewsEvent["evidenceStatus"];
  eventDate: string | null;
  effectiveDate: string | null;
  sourceCount: number;
};

export type NewsStoryRow = {
  kind: "story";
  key: string;
  href: string;
  publishedAt: string;
  domains: string[];
  category: "paper_story";
  headline: string[];
  dek: string;
  stat: News["key"];
  topic: { label: string; href: string } | null;
  source: string | null;
};

export type NewsRow = NewsEventRow | NewsStoryRow;

/** Event briefs and paper stories in one list, newest first. */
export function buildNewsRows(
  events: readonly NewsEvent[],
  news: readonly News[],
  papers: readonly Paper[],
  topics: readonly Topic[],
): NewsRow[] {
  const paperMap = new Map(papers.map((p) => [p.id, p]));
  const topicMap = new Map<string, Topic>(topics.map((t) => [t.key, t]));

  const eventRows: NewsRow[] = events.map((event) => ({
    kind: "event",
    key: `event:${event.id}`,
    href: newsEventPath(event),
    publishedAt: event.publishedAt,
    domains: [
      ...(event.primaryDomain ? [event.primaryDomain] : []),
      ...event.secondaryDomains,
    ],
    category: event.category,
    headline: event.headline,
    dek: event.whatHappened,
    primaryDomain: event.primaryDomain ?? null,
    geography: event.geography,
    revised: event.reviewStatus === "revised",
    evidenceStatus: event.evidenceStatus,
    eventDate: event.eventDate ?? null,
    effectiveDate: event.effectiveDate ?? null,
    sourceCount: event.sources.length,
  }));

  const storyRows: NewsRow[] = news.map((story) => {
    const paper = paperMap.get(story.paperId);
    const topic = paper ? topicMap.get(paper.topic) : undefined;
    return {
      kind: "story",
      key: `story:${story.id}`,
      href: newsPath(story),
      publishedAt: story.publishedAt,
      domains: paper ? domainsOfPaper(paper) : [],
      category: "paper_story",
      headline: story.headline,
      dek: story.dek,
      stat: story.key,
      topic: topic ? { label: topic.label, href: topicPath(topic) } : null,
      source: paper ? `${paper.journal} ${paper.year}` : null,
    };
  });

  return [...eventRows, ...storyRows].sort(
    (a, b) =>
      b.publishedAt.localeCompare(a.publishedAt) || a.key.localeCompare(b.key),
  );
}
