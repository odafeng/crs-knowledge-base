// The public corrections log (Q2 #397, ADR-0045). Every API string is rendered as a React text node: the summary is
// plain text written by an admin, never HTML or markdown, so nothing here may render it as HTML (no RichHtml).
import Link from "next/link";
import { Icon } from "@/components/reading";
import {
  CORRECTION_KIND_LABELS,
  CORRECTION_TARGET_LABELS,
  CORRECTIONS_PATH,
  correctionHref,
  type Correction,
} from "@/lib/corrections";

/** The /corrections/ list: date, what kind of change, which page, and the admin's one-line summary. */
export function CorrectionList({ items }: { items: readonly Correction[] }) {
  if (items.length === 0) {
    return <p className="empty-state">目前沒有更正紀錄。</p>;
  }
  return (
    <ol className="entries">
      {items.map((item) => {
        const href = correctionHref(item);
        return (
          <li className="entry" key={item.id}>
            <p className="eyebrow">
              <time dateTime={item.correctedOn}>{item.correctedOn}</time>
              <span>{CORRECTION_KIND_LABELS[item.kind]}</span>
              <span>{CORRECTION_TARGET_LABELS[item.targetKind]}</span>
            </p>
            <p className="entry__result">{item.summary}</p>
            {item.path && (
              <p className="entry__line">
                {href ? (
                  <Link href={href}>{item.path}</Link>
                ) : item.kind === "withdrawn" ? (
                  <>已撤下，原網址 {item.path}</>
                ) : (
                  <>無法連結的網址 {item.path}</>
                )}
              </p>
            )}
          </li>
        );
      })}
    </ol>
  );
}

/** "本頁於 YYYY-MM-DD 更正：…" on a paper, news or event page; nothing when the item has no corrections. */
export function CorrectionNotice({
  corrections,
}: {
  corrections?: readonly Correction[];
}) {
  if (!corrections?.length) return null;
  return (
    <div className="callout" role="note" aria-label="本頁更正紀錄">
      <Icon name="info" />
      <div>
        <ul>
          {corrections.map((item) => (
            <li key={item.id}>
              本頁於 <time dateTime={item.correctedOn}>{item.correctedOn}</time>{" "}
              {CORRECTION_KIND_LABELS[item.kind]}：{item.summary}
            </li>
          ))}
        </ul>
        <p>
          <Link href={CORRECTIONS_PATH}>全站更正紀錄</Link>
        </p>
      </div>
    </div>
  );
}
