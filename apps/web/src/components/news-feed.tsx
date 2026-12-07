"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import { AiChip, Icon, KeyStat, Phrases } from "@/components/reading";
import type { NewsRow } from "@/lib/news-rows";
import {
  domainBySlug,
  EVENT_CATEGORY_LABELS,
  EVENT_EVIDENCE_LABELS,
  EVENT_GEOGRAPHY_LABELS,
  EVENT_REVIEW_LABELS,
  specialtyPath,
  type NewsEvent,
} from "@/lib/site";
import { TAXONOMY_DOMAINS } from "@/lib/taxonomy.generated";
import { useTaipeiToday } from "@/lib/use-taipei-today";
import styles from "./news-feed.module.css";

type TimeWindow = "all" | "7d" | "30d";
type TypeFilter = "all" | "paper_story" | NewsEvent["category"];

function cutoffIso(referenceIso: string, days: number): string {
  const base = new Date(`${referenceIso}T00:00:00Z`);
  base.setUTCDate(base.getUTCDate() - days);
  return base.toISOString().slice(0, 10);
}

/** Rows shown at first and added by each 顯示更多, so a long feed does not lay out hundreds of rows on load. */
const PAGE_SIZE = 30;

const EVENT_CATEGORIES: ReadonlyArray<NewsEvent["category"]> = [
  "regulatory",
  "safety",
  "guideline",
  "trial",
  "society",
  "device",
  "clinical",
];

/**
 * Unified Newsroom feed on /news/ combining event briefs (/news/events/[id]/)
 * and legacy paper-based news stories (/news/[id]/), filterable by 8 specialties,
 * event type, and time window.
 */
export function NewsFeed({
  rows: unified,
  hasEvents,
  degradedSources,
  todayIso: renderedToday,
}: {
  rows: NewsRow[];
  hasEvents: boolean;
  degradedSources: string[];
  todayIso: string;
}) {
  const [domainFilter, setDomain] = useState<string>("all");
  const [typeFilter, setType] = useState<TypeFilter>("all");
  const [windowFilter, setWindow] = useState<TimeWindow>("all");
  const [limit, setLimit] = useState(PAGE_SIZE);
  // The page is cached (ISR); "近 7 天" counts back from the reader's date, not the date it was rendered on.
  const todayIso = useTaipeiToday(renderedToday);
  const filterBy =
    <T,>(set: (value: T) => void) =>
    (value: T) => {
      set(value);
      setLimit(PAGE_SIZE);
    };
  const setDomainFilter = filterBy(setDomain);
  const setTypeFilter = filterBy(setType);
  const setWindowFilter = filterBy(setWindow);

  const domainCounts = useMemo(() => {
    const counts = new Map<string, number>();
    for (const item of unified) {
      for (const slug of new Set(item.domains)) {
        counts.set(slug, (counts.get(slug) ?? 0) + 1);
      }
    }
    return counts;
  }, [unified]);

  const visible = useMemo(() => {
    const since =
      windowFilter === "7d"
        ? cutoffIso(todayIso, 6)
        : windowFilter === "30d"
          ? cutoffIso(todayIso, 29)
          : null;
    return unified.filter((item) => {
      if (domainFilter !== "all" && !item.domains.includes(domainFilter))
        return false;
      if (typeFilter !== "all" && item.category !== typeFilter) return false;
      if (since && item.publishedAt < since) return false;
      return true;
    });
  }, [unified, domainFilter, typeFilter, windowFilter, todayIso]);

  const hasFilters =
    domainFilter !== "all" || typeFilter !== "all" || windowFilter !== "all";

  const resetFilters = () => {
    setDomainFilter("all");
    setTypeFilter("all");
    setWindowFilter("all");
  };

  return (
    <div>
      {degradedSources.length > 0 ? (
        <div
          className={`callout ${styles.notice}`}
          role="status"
          aria-live="polite"
        >
          <Icon name="info" />
          <p>
            部分來源更新延遲（
            {degradedSources.join("、")}
            ），待來源恢復後將自動補齊。
          </p>
        </div>
      ) : (
        !hasEvents && (
          <div className={`callout ${styles.notice}`} role="status">
            <Icon name="info" />
            <p>本日尚無符合發布標準的新事件快訊；下方為近期文獻整理新聞稿。</p>
          </div>
        )
      )}

      <div className={styles.controls}>
        <div className="filter-bar">
          <div
            className="filter-bar__track"
            role="group"
            aria-label="依八大專科篩選最新消息"
          >
            <button
              type="button"
              className="filter-tab"
              aria-pressed={domainFilter === "all"}
              onClick={() => setDomainFilter("all")}
            >
              <span>全部專科</span>
              <span className="filter-tab__count">{unified.length}</span>
            </button>
            {TAXONOMY_DOMAINS.map((domain) => (
              <button
                key={domain.slug}
                type="button"
                className="filter-tab"
                aria-pressed={domainFilter === domain.slug}
                onClick={() => setDomainFilter(domain.slug)}
              >
                <span>{domain.labelZh}</span>
                <span className="filter-tab__count">
                  {domainCounts.get(domain.slug) ?? 0}
                </span>
              </button>
            ))}
          </div>
        </div>

        <div className={styles.controlRow}>
          <label className={styles.selectGroup} htmlFor="news-type-filter">
            <span>事件類型</span>
            <select
              id="news-type-filter"
              className={styles.select}
              value={typeFilter}
              onChange={(e) => setTypeFilter(e.target.value as TypeFilter)}
            >
              <option value="all">全部類型</option>
              {EVENT_CATEGORIES.map((cat) => (
                <option key={cat} value={cat}>
                  {EVENT_CATEGORY_LABELS[cat]}
                </option>
              ))}
              <option value="paper_story">文獻新聞稿</option>
            </select>
          </label>

          <label className={styles.selectGroup} htmlFor="news-window-filter">
            <span>時間範圍</span>
            <select
              id="news-window-filter"
              className={styles.select}
              value={windowFilter}
              onChange={(e) => setWindowFilter(e.target.value as TimeWindow)}
            >
              <option value="all">全部時間</option>
              <option value="7d">近 7 天</option>
              <option value="30d">近 30 天</option>
            </select>
          </label>

          {hasFilters && (
            <p className="updates-index__status" aria-live="polite">
              顯示 {visible.length} 則（共 {unified.length} 則）
              <button
                type="button"
                className="updates-index__reset"
                onClick={resetFilters}
              >
                清除篩選
              </button>
            </p>
          )}
        </div>
      </div>

      {visible.length === 0 ? (
        <div className="empty-state">
          <p>
            {hasFilters
              ? "目前篩選條件下尚無符合的消息。"
              : "目前尚無已發布的消息。"}
          </p>
          {hasFilters && (
            <button
              type="button"
              className="btn btn--secondary"
              onClick={resetFilters}
            >
              顯示全部消息
            </button>
          )}
        </div>
      ) : (
        <ol className="news-list page__section">
          {visible.slice(0, limit).map((entry) => {
            if (entry.kind === "event") {
              const event = entry;
              const primary = event.primaryDomain
                ? domainBySlug(event.primaryDomain)
                : undefined;
              return (
                <li className={styles.eventRow} key={entry.key}>
                  <p className="eyebrow">
                    <time dateTime={event.publishedAt}>
                      {event.publishedAt}
                    </time>
                    {primary && (
                      <Link
                        className="eyebrow__topic"
                        href={specialtyPath(primary.slug)}
                      >
                        {primary.labelZh}
                      </Link>
                    )}
                    <span>{EVENT_CATEGORY_LABELS[event.category]}</span>
                    <span>{EVENT_GEOGRAPHY_LABELS[event.geography]}</span>
                    {event.revised && (
                      <span
                        className={`${styles.badge} ${styles.badgeRevised}`}
                      >
                        {EVENT_REVIEW_LABELS.revised}
                      </span>
                    )}
                  </p>
                  <h2>
                    <Link href={event.href}>{event.headline}</Link>
                  </h2>
                  <p className="news-row__dek">{event.dek}</p>
                  <p className={styles.eventRowMeta}>
                    <span className={styles.badge}>
                      {EVENT_EVIDENCE_LABELS[event.evidenceStatus]}
                    </span>
                    {event.eventDate && <span>事件日 {event.eventDate}</span>}
                    {event.effectiveDate && (
                      <span>生效日 {event.effectiveDate}</span>
                    )}
                    <span>來源 {event.sourceCount} 筆</span>
                  </p>
                </li>
              );
            }

            const story = entry;
            const { topic } = story;
            return (
              <li className="news-row" key={entry.key}>
                <p className="eyebrow">
                  <time dateTime={story.publishedAt}>{story.publishedAt}</time>
                  {topic && (
                    <Link className="eyebrow__topic" href={topic.href}>
                      {topic.label}
                    </Link>
                  )}
                  {story.source && <span>{story.source}</span>}
                  <AiChip label="AI 新聞稿" />
                </p>
                <h2 className="phrased">
                  <Link href={story.href}>
                    <Phrases item={story} />
                  </Link>
                </h2>
                <p className="news-row__dek">{story.dek}</p>
                <KeyStat
                  item={{ key: story.stat }}
                  className="news-row__stat"
                />
              </li>
            );
          })}
        </ol>
      )}
      {visible.length > limit && (
        <p className="page__more">
          <button
            type="button"
            className="btn btn--secondary"
            onClick={() => setLimit((shown) => shown + PAGE_SIZE)}
          >
            顯示更多
          </button>
        </p>
      )}
    </div>
  );
}
