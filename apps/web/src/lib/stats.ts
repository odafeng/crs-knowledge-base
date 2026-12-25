// Weekly activity for the maintainer (G10 #121). The API sends counts only; this turns them into table rows.
import type { components } from "./api.generated";

export type Activity = components["schemas"]["WeeklyActivity"];
export type Week = Activity["weeks"][number];

/** Oldest first, as the API sends them; `bar` is the active readers as a share of the busiest week. */
export function activityRows(weeks: Week[]) {
  const most = Math.max(0, ...weeks.map((w) => w.activeReaders));
  return weeks.map((w, index) => {
    const [, month, day] = w.week.split("-").map(Number);
    const current = index === weeks.length - 1;
    return {
      ...w,
      label: `${month}/${day} 起${current ? "（本週）" : ""}`,
      bar: most ? Math.round((w.activeReaders / most) * 100) : 0,
      current,
    };
  });
}

export function activitySummary(weeks: Week[]): string {
  const [last, now] = weeks.slice(-2);
  return `本週到目前有 ${now.activeReaders} 位讀者留言、按讚或檢舉；上週 ${last.activeReaders} 位。`;
}

/** `oldestDays` is null only when nothing is pending; 0 means less than one full day. */
export function pendingSummary(
  pending: number,
  oldestDays: number | null,
): string {
  if (oldestDays === null) return "目前沒有待審申請。";
  const wait = oldestDays === 0 ? "未滿 1 天" : `已等 ${oldestDays} 天`;
  return `待審申請 ${pending} 件，最舊一件${wait}。`;
}
