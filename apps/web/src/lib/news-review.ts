// Newsroom events held for a human to look at (ADR-0049). The pipeline stores a duplicate it caught before
// publishing as a pending_review event with the code it was held for; nothing on this page can publish or approve
// one (ADR-0034 leaves approval to the event gate), so this is a list and nothing else.
import type { components } from "./api.generated";
import { apiFetch } from "./auth";

export type PendingNewsEvent = components["schemas"]["PendingNewsEvent"];
type HoldReason = PendingNewsEvent["holdReason"];

const REASONS: Record<string, string> = {
  duplicate_story_key: "同一則新聞（story key 相同）",
  duplicate_drug_event_type: "同一個藥物與同一類事件",
  ambiguous_duplicate: "疑似重複，無法確定",
};

/** The reason code worded for the maintainer; the code itself is shown next to it by the page. */
export function holdReasonLabel(reason: HoldReason): string {
  if (!reason) return "未記錄原因";
  return REASONS[reason] ?? reason;
}

export async function fetchPendingNewsEvents(
  token: string,
): Promise<PendingNewsEvent[]> {
  const response = await apiFetch("/admin/news-events", token);
  if (!response.ok) throw new Error(String(response.status));
  const body: { items?: PendingNewsEvent[] } = await response.json();
  return body.items ?? [];
}
