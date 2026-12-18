"use client";

// The 研討會 page's year map, field filters and list (H16 #372). The map is the page's one bold element: the next
// twelve months on the masthead's navy, each meeting placed at its dates in its field's lane, so a surgeon planning
// leave sees the season at a glance. Choosing a field dims the other lanes and narrows the list below.
import { useState } from "react";
import {
  byMonth,
  dayRange,
  daysUntil,
  FIELDS,
  googleCalendarUrl,
  mapMonths,
  mapPoint,
  mapSpan,
  ongoing,
  weekday,
  type Conference,
  type Field,
} from "@/lib/conferences";
import { safeExternalUrl } from "@/lib/safe-href";
import { useTaipeiToday } from "@/lib/use-taipei-today";

const LANES = Object.keys(FIELDS) as Field[];

function countdown(c: Conference, today: string): string {
  if (ongoing(c, today)) return "進行中";
  const days = daysUntil(c.start!, today);
  return days === 1 ? "明天開始" : `還有 ${days} 天`;
}

function YearMap({
  conferences,
  today,
  field,
}: {
  conferences: readonly Conference[];
  today: string;
  field: Field | null;
}) {
  return (
    <figure className="conf-map" aria-labelledby="conf-map-caption">
      <figcaption id="conf-map-caption" className="conf-map__caption">
        未來 12 個月
      </figcaption>
      <div className="conf-map__grid">
        <div className="conf-map__months" aria-hidden="true">
          {mapMonths(today).map((label, i) => (
            <span key={i}>
              <span className="conf-map__month-long">{label}</span>
              <span className="conf-map__month-short">
                {label.replace(/^\d+年/, "").replace("月", "")}
              </span>
            </span>
          ))}
        </div>
        {LANES.map((lane) => (
          <div
            className="conf-map__lane"
            data-field={lane}
            data-dim={field !== null && field !== lane ? "" : undefined}
            key={lane}
          >
            <span className="conf-map__label">{FIELDS[lane]}</span>
            <div className="conf-map__track">
              {conferences
                .filter((c) => c.field === lane)
                .map((c) => {
                  const span = mapSpan(c, today);
                  if (!span) return null;
                  return (
                    <a
                      className="conf-map__bar"
                      href={`#${c.key}`}
                      key={c.key}
                      style={{ left: `${span.left}%`, width: `${span.width}%` }}
                      title={`${c.name}，${dayRange(c.start!, c.end!)}`}
                    >
                      <span className="visually-hidden">{c.name}</span>
                    </a>
                  );
                })}
            </div>
          </div>
        ))}
        <span
          className="conf-map__now"
          style={
            { "--at": mapPoint(today, today) / 100 } as React.CSSProperties
          }
          aria-hidden="true"
        >
          今天
        </span>
      </div>
    </figure>
  );
}

export function ConferenceBrowser({
  conferences: rendered,
  today: renderedToday,
}: {
  conferences: Conference[];
  today: string;
}) {
  const [field, setField] = useState<Field | null>(null);
  // The page is cached (ISR), so a meeting that ended since it was rendered drops off here.
  const today = useTaipeiToday(renderedToday);
  const conferences = rendered.filter((c) => c.end! >= today);
  const shown = field
    ? conferences.filter((c) => c.field === field)
    : conferences;
  const count = (lane: Field) =>
    conferences.filter((c) => c.field === lane).length;
  return (
    <>
      {conferences.length > 0 && (
        <YearMap conferences={conferences} today={today} field={field} />
      )}
      <div className="conf-filter" role="group" aria-label="依領域篩選">
        <button
          type="button"
          aria-pressed={field === null}
          onClick={() => setField(null)}
        >
          全部<span>{conferences.length}</span>
        </button>
        {LANES.filter((lane) => count(lane) > 0).map((lane) => (
          <button
            type="button"
            data-field={lane}
            aria-pressed={field === lane}
            onClick={() => setField(field === lane ? null : lane)}
            key={lane}
          >
            {FIELDS[lane]}
            <span>{count(lane)}</span>
          </button>
        ))}
      </div>
      {byMonth(shown).map(([month, list]) => (
        <section className="conf-month" key={month} aria-label={month}>
          <h2 className="conf-month__title">{month}</h2>
          <ol className="conf-cards">
            {list.map((c) => {
              const calendar = googleCalendarUrl(c);
              const site = safeExternalUrl(c.url); // official sites only as plain https links (#432)
              const live = ongoing(c, today);
              return (
                <li
                  className="conf-card"
                  data-field={c.field}
                  id={c.key}
                  key={c.key}
                >
                  <p className="conf-card__date">
                    <span className="conf-card__days">
                      {dayRange(c.start!, c.end!)}
                    </span>
                    <span className="conf-card__weekday">
                      {weekday(c.start!)}起
                    </span>
                  </p>
                  <div className="conf-card__body">
                    <p className="conf-card__field">{FIELDS[c.field]}</p>
                    <h3 className="conf-card__name">
                      {site ? (
                        <a
                          href={site}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          {c.name}
                        </a>
                      ) : (
                        c.name
                      )}
                    </h3>
                    <p className="conf-card__society">{c.society}</p>
                    <p className="conf-card__place">
                      {c.place ?? "地點未公布"}
                    </p>
                  </div>
                  <div className="conf-card__side">
                    <p
                      className="conf-card__countdown"
                      data-live={live ? "" : undefined}
                    >
                      {countdown(c, today)}
                    </p>
                    <p className="conf-card__actions">
                      {site && (
                        <a
                          href={site}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          官網
                        </a>
                      )}
                      {calendar && (
                        <a
                          href={calendar}
                          target="_blank"
                          rel="noopener noreferrer"
                        >
                          加入 Google 日曆
                        </a>
                      )}
                    </p>
                  </div>
                </li>
              );
            })}
          </ol>
        </section>
      ))}
    </>
  );
}
