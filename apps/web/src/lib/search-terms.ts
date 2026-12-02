// Synonyms and variant characters for keyword search (H13 #364). The table is a copy of contracts/search-terms.json;
// apps/api/src/guthub_api/search_terms.py applies the same rules to the API's search.
import terms from "./search-terms.json";

const VARIANTS = Object.entries(terms.variants);
const GROUPS: readonly string[][] = terms.groups;

/** Lowercase, with variant characters replaced by the form the site's text uses (廔 → 瘻). */
export function fold(text: string): string {
  let out = text.toLowerCase();
  for (const [variant, canonical] of VARIANTS)
    out = out.replaceAll(variant, canonical);
  return out;
}

function alternatives(term: string): string[] {
  return GROUPS.find((group) => group.includes(term)) ?? [term];
}

/** The query as terms that must all appear, each satisfied by any of its alternatives. A query that is a whole group
 * member ("anal fistula") stays one term; otherwise it splits on whitespace. */
export function expandQuery(query: string): string[][] {
  const folded = fold(query).trim().replace(/\s+/g, " ");
  if (!folded) return [];
  if (GROUPS.some((group) => group.includes(folded)))
    return [alternatives(folded)];
  return folded.split(" ").map(alternatives);
}
