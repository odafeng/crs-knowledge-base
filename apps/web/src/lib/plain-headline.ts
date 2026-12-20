/** True for one ASCII letter or digit, [A-Za-z0-9]. Fullwidth, accented and CJK characters do not count. */
const asciiAlnum = (char: string) =>
  (char >= "0" && char <= "9") ||
  (char >= "A" && char <= "Z") ||
  (char >= "a" && char <= "z");

/**
 * True when two headline segments need one space between them: the first ends with an ASCII letter or digit and the
 * second starts with one ("後線 EC" + "mOS 9.0 個月"). The page h1 (Phrases) and plainHeadline both use this rule.
 */
export function segmentsNeedSpace(before: string, after: string): boolean {
  return (
    before.length > 0 &&
    after.length > 0 &&
    asciiAlnum(before[before.length - 1]) &&
    asciiAlnum(after[0])
  );
}

/**
 * A news headline's segments as plain text (#547), for <title>, Open Graph, JSON-LD and feeds. The page h1 breaks
 * between segments with <wbr/>; plain text instead gets one space where two Latin words or numbers would otherwise
 * run together ("oxaliplatin" + "grade 3-5"). Null and empty segments are skipped and nothing else changes, so a
 * Chinese headline reads exactly as before. The same rule runs in apps/api (headline.py and the search SQL in
 * content.py); contracts/plain-headline-cases.json holds the cases all three must pass.
 */
export function plainHeadline(
  segments: readonly (string | null | undefined)[],
): string {
  let text = "";
  for (const segment of segments) {
    if (!segment) continue;
    if (segmentsNeedSpace(text, segment)) text += " ";
    text += segment;
  }
  return text;
}
