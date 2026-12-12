const ISO_DATE = /^(\d{4})-(\d{2})-(\d{2})$/;

/** A `YYYY-MM-DD` date (any time after it is ignored) as "2026 年 12 月 8 日"; null when it is missing or not a real date. */
export function longDate(iso: string | null | undefined): string | null {
  const match = iso?.slice(0, 10).match(ISO_DATE);
  if (!match) return null;
  const [year, month, day] = match.slice(1).map(Number);
  const leap = year % 4 === 0 && (year % 100 !== 0 || year % 400 === 0);
  const days = [31, leap ? 29 : 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
  if (month < 1 || month > 12 || day < 1 || day > days[month - 1]) return null;
  return `${year} 年 ${month} 月 ${day} 日`;
}
