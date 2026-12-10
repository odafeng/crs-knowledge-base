"use client";

// Animated plain-language "近期新聞" ticker above the home hero: rotates gently every 6 s, pauses on hover/focus
// or user toggle, and respects prefers-reduced-motion (WCAG 2.2.2).
import Link from "next/link";
import { useEffect, useState } from "react";
import { shortDate, type TickerItem } from "@/lib/daily";
import styles from "./recent-news-ticker.module.css";

const INTERVAL_MS = 6000;

export function RecentNewsTicker({ items }: { items: readonly TickerItem[] }) {
  const [index, setIndex] = useState(0);
  const [animated, setAnimated] = useState(false);
  const [paused, setPaused] = useState(false);
  const [interacting, setInteracting] = useState(false);
  const [reducedMotion, setReducedMotion] = useState(false);

  const count = items.length;
  const safeIndex = count > 0 ? index % count : 0;
  const active = items[safeIndex];
  const canRotate = count > 1 && !paused && !interacting && !reducedMotion;

  useEffect(() => {
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const sync = () => setReducedMotion(mq.matches);
    sync();
    mq.addEventListener("change", sync);
    return () => mq.removeEventListener("change", sync);
  }, []);

  useEffect(() => {
    if (!canRotate) return;
    const timer = window.setInterval(() => {
      setAnimated(true);
      setIndex((prev) => (prev + 1) % count);
    }, INTERVAL_MS);
    return () => window.clearInterval(timer);
  }, [canRotate, count]);

  if (!active) return null;

  const step = (delta: number) => {
    setAnimated(true);
    setIndex((prev) => (prev + delta + count) % count);
  };

  return (
    <section
      className={`daily ${styles.daily}`}
      aria-labelledby="daily-title"
      onMouseEnter={() => setInteracting(true)}
      onMouseLeave={() => setInteracting(false)}
      onFocus={() => setInteracting(true)}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget as Node | null)) {
          setInteracting(false);
        }
      }}
    >
      <div className={`container ${styles.inner}`}>
        <h2 className={styles.label} id="daily-title">
          <span className={styles.dot} aria-hidden="true" />
          近期新聞
        </h2>

        <div className={styles.stage}>
          <div
            className={
              animated ? `${styles.main} ${styles.mainEnter}` : styles.main
            }
            key={active.id}
          >
            <p className={styles.title}>
              <time className={styles.date} dateTime={active.date}>
                {shortDate(active.date)}
              </time>
              {active.topicLabel && (
                <span className={styles.topic}>{active.topicLabel}</span>
              )}
              <Link href={active.url}>{active.title}</Link>
            </p>
            {active.summary && (
              <p className={styles.conclusion}>{active.summary}</p>
            )}
          </div>
        </div>

        {count > 1 && (
          <div
            className={styles.controls}
            role="group"
            aria-label="切換近期新聞"
          >
            <button
              type="button"
              className={styles.ctrl}
              aria-label="上一則近期新聞"
              onClick={() => step(-1)}
            >
              <CtrlIcon d="m14.5 6-6 6 6 6" />
            </button>
            <span className={styles.counter} aria-hidden="true">
              {safeIndex + 1}/{count}
            </span>
            <button
              type="button"
              className={styles.ctrl}
              aria-label="下一則近期新聞"
              onClick={() => step(1)}
            >
              <CtrlIcon d="m9.5 6 6 6-6 6" />
            </button>
            <button
              type="button"
              className={styles.ctrl}
              aria-label={paused ? "繼續輪播" : "暫停輪播"}
              aria-pressed={paused}
              onClick={() => setPaused((p) => !p)}
            >
              <CtrlIcon d={paused ? "M8 5.5v13l10-6.5z" : "M9 6v12M15 6v12"} />
            </button>
          </div>
        )}
      </div>
    </section>
  );
}

/** Line icons for the controls; text glyphs like ▶ turn into colour emoji on some phones. */
function CtrlIcon({ d }: { d: string }) {
  return (
    <svg className={styles.ctrlIcon} viewBox="0 0 24 24" aria-hidden="true">
      <path d={d} />
    </svg>
  );
}
