/** Today in Taiwan, as YYYY-MM-DD, so a day turns over at midnight here rather than in UTC. */
export function taipeiToday(now = new Date()): string {
  return new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Taipei" }).format(
    now,
  );
}

/** The calendar day after `iso` (YYYY-MM-DD). */
export const dayAfter = (iso: string): string =>
  new Date(Date.parse(`${iso}T00:00:00Z`) + 86_400_000)
    .toISOString()
    .slice(0, 10);

/** The entry meant for `today`: the latest one dated on or before it, else the earliest. */
export function forDay<T extends { date: string }>(
  entries: readonly T[],
  today: string,
): T | undefined {
  const due = entries.filter((entry) => entry.date <= today);
  return due.length > 0 ? due[due.length - 1] : entries[0];
}
