"use client";

// The two home-page blocks that depend on the date (#402). The page is cached by ISR, so the server renders a few
// candidates and the reader's browser picks the ones for its Taipei date.
import Link from "next/link";
import insightStyles from "@/components/clinical-insight.module.css";
import type { ClinicalInsight } from "@/lib/clinical-insight";
import { forDay } from "@/lib/today";
import { useTaipeiToday } from "@/lib/use-taipei-today";
import { specialtyPath } from "@/lib/site";

export function ClinicalInsightCard({
  insights,
  rendered,
}: {
  insights: ClinicalInsight[];
  rendered: string;
}) {
  const insight = forDay(insights, useTaipeiToday(rendered));
  if (!insight) return null;
  return (
    <section className="page__section" aria-labelledby="clinical-insight-title">
      <div className={insightStyles.card}>
        <p className={insightStyles.head}>
          <span className={insightStyles.tag}>{insight.label}</span>
          {insight.domainSlug ? (
            <Link
              className="eyebrow__topic"
              href={specialtyPath(insight.domainSlug)}
            >
              {insight.domainLabel}
            </Link>
          ) : (
            <span>{insight.domainLabel}</span>
          )}
          <span>
            {insight.journal} {insight.year}
          </span>
        </p>
        <h2 className={insightStyles.title} id="clinical-insight-title">
          <Link href={insight.path}>{insight.title}</Link>
        </h2>
        <p className={insightStyles.takeaway}>{insight.takeaway}</p>
        <p className={insightStyles.note}>{insight.clinicalNote}</p>
        <p className={insightStyles.meta}>
          知識回顧輪播自本站既有實證，不計入當日新事件 · 收錄日期{" "}
          <time dateTime={insight.reviewedAt}>{insight.reviewedAt}</time>
        </p>
      </div>
    </section>
  );
}

/** A meeting on the home rail; `when` is its dates and place, already written out by the server. */
export type RailConference = {
  key: string;
  name: string;
  url: string;
  end: string;
  when: string;
};

export function UpcomingConferences({
  conferences,
  rendered,
}: {
  conferences: RailConference[];
  rendered: string;
}) {
  const today = useTaipeiToday(rendered);
  return (
    <ul className="conf-rail">
      {conferences
        .filter((c) => c.end >= today)
        .slice(0, 3)
        .map((c) => (
          <li key={c.key}>
            <a href={c.url} target="_blank" rel="noopener">
              {c.name}
            </a>
            <span>{c.when}</span>
          </li>
        ))}
    </ul>
  );
}
