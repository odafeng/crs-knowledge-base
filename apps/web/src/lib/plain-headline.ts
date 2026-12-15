/** True for one ASCII letter or digit, [A-Za-z0-9]. Fullwidth, accented and CJK characters do not count. */
const asciiAlnum = (char: string) =>
  (char >= "0" && char <= "9") ||
  (char >= "A" && char <= "Z") ||
  (char >= "a" && char <= "z");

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
    if (text && asciiAlnum(text[text.length - 1]) && asciiAlnum(segment[0]))
      text += " ";
    text += segment;
  }
  return text;
}
