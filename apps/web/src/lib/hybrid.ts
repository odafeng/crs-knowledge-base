// Both search boxes search both ways (H14 #367): words the site contains, from /search.json in the browser, and
// meaning, from the API's embeddings. Words come first because a trial or drug name the reader typed exactly is the
// best answer; the meaning search then adds what the words missed, such as a disease written another way.
import { findEntries, type SearchEntry } from "./search";
import type { SemanticHit } from "./semantic";

/** How many keyword matches a box lists before the related ones. */
export const KEYWORD_SHOWN = 8;

let indexRequest: Promise<SearchEntry[]> | null = null;

export function loadIndex(): Promise<SearchEntry[]> {
  if (!indexRequest) {
    indexRequest = fetch("/search.json").then((response) => {
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return response.json() as Promise<SearchEntry[]>;
    });
    // A failed load may succeed later (back online), so it is not remembered.
    indexRequest.catch(() => {
      indexRequest = null;
    });
  }
  return indexRequest;
}

/** Keyword matches for a query, or an empty list when the index cannot be loaded or the query is too short. */
export async function keywordHits(query: string): Promise<SearchEntry[]> {
  try {
    return findEntries(await loadIndex(), query) ?? [];
  } catch {
    return [];
  }
}

/** Meaning hits the keyword list does not already show, so no page is listed twice. */
export function related(
  shown: readonly SearchEntry[],
  hits: readonly SemanticHit[],
): SemanticHit[] {
  const paths = new Set(shown.map((entry) => entry.path));
  return hits.filter((hit) => !paths.has(hit.path));
}
