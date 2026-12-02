// The client-side search index (/search.json), built the way sitegen's _search_index builds it.
// Search stays in the browser so it also works offline from the service worker's copy.
import {
  domainBySlug,
  domainsOfPaper,
  EVENT_CATEGORY_LABELS,
  headline,
  newsEventPath,
  newsPath,
  paperPath,
  paperTitle,
  type News,
  type NewsEvent,
  type Paper,
  type Topic,
} from "./site";
import { expandQuery, fold } from "./search-terms";

export type SearchEntry = {
  path: string;
  title: string;
  meta: string;
  text: string;
};

function domainTerms(paper: Paper | undefined): string[] {
  if (!paper) return [];
  const terms: string[] = [];
  for (const slug of domainsOfPaper(paper)) {
    const domain = domainBySlug(slug);
    if (domain) {
      terms.push(domain.labelZh, domain.labelEn);
    }
  }
  return terms;
}

function eventDomainTerms(event: NewsEvent): string[] {
  const slugs = [
    ...(event.primaryDomain ? [event.primaryDomain] : []),
    ...event.secondaryDomains,
  ];
  const terms: string[] = [];
  for (const slug of slugs) {
    const domain = domainBySlug(slug);
    if (domain) {
      terms.push(domain.labelZh, domain.labelEn);
    }
  }
  return terms;
}

export function searchIndex(
  papers: readonly Paper[],
  news: readonly News[],
  topics: readonly Topic[],
  events: readonly NewsEvent[] = [],
): SearchEntry[] {
  const label = (key: string) => topics.find((t) => t.key === key)?.label;
  const paperById = (id: string) => papers.find((p) => p.id === id);
  // Papers filed by specialty alone have no topic label; their primary specialty names them instead.
  const placeOf = (paper: Paper | undefined) =>
    paper &&
    (label(paper.topic) ??
      domainBySlug(domainsOfPaper(paper)[0] ?? "")?.labelZh);
  const meta = (...parts: (string | undefined)[]) =>
    parts.filter(Boolean).join(" · ");
  return [
    ...events.map((event) => {
      const primary = event.primaryDomain
        ? domainBySlug(event.primaryDomain)?.labelZh
        : undefined;
      return {
        path: newsEventPath(event),
        title: event.headline,
        meta: `事件快訊 · ${primary ?? EVENT_CATEGORY_LABELS[event.category]}`,
        text: [
          event.headline,
          event.whatHappened,
          event.whyItMatters,
          event.clinicalRelevance,
          event.evidenceLimitations,
          ...eventDomainTerms(event),
        ]
          .join(" ")
          .toLowerCase(),
      };
    }),
    ...news.map((n) => ({
      path: newsPath(n),
      title: headline(n),
      meta: meta("最新消息", placeOf(paperById(n.paperId))),
      text: [
        headline(n),
        n.dek,
        ...domainTerms(paperById(n.paperId)),
        ...n.body.map((s) => s.text),
      ]
        .join(" ")
        .toLowerCase(),
    })),
    ...papers.map((p) => ({
      path: paperPath(p),
      title: paperTitle(p),
      meta: meta(placeOf(p), p.studyType),
      text: [
        p.id,
        p.regimen,
        p.journal,
        String(p.year),
        label(p.topic),
        ...domainTerms(p),
        p.studyType,
        p.endpoint,
        p.result,
        p.bottomLine,
      ]
        .filter(Boolean)
        .join(" ")
        .toLowerCase(),
    })),
  ];
}

/** Every whitespace-separated term must appear, as itself or a synonym (search-terms.ts). Returns null until the query
 * has two characters. */
export function findEntries(
  index: readonly SearchEntry[],
  query: string,
): SearchEntry[] | null {
  if (query.trim().replace(/\s+/g, "").length < 2) return null;
  const terms = expandQuery(query);
  return index.filter((entry) => {
    const text = fold(entry.text);
    return terms.every((alts) => alts.some((t) => text.includes(t)));
  });
}
