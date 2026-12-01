// Home-page feedback (G15 #350): a reader's message to the maintainer, with an optional email for a reply. No sign-in
// is needed and none is sent, so the message is not tied to an account.
import { apiUrl } from "./auth";

export const MESSAGE_MAX = 2000;
export const CONTACT_EMAIL = "privacy@guthub.tw";
// Same rule as the API: no characters that could add mailto parameters.
const EMAIL =
  /^[A-Za-z0-9._+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$/;

export type FeedbackDraft = { message: string; email: string; website: string };
export type FeedbackOutcome =
  { kind: "sent" } | { kind: "error"; message: string };

/** The first problem with a draft, worded for the reader, or null when it can be sent. */
export function draftError(
  draft: Pick<FeedbackDraft, "message" | "email">,
): string | null {
  const message = draft.message.trim();
  if (!message) return "請先寫下你的意見。";
  if (message.length > MESSAGE_MAX) return `意見最多 ${MESSAGE_MAX} 字。`;
  const email = draft.email.trim();
  if (email && (email.length > 254 || !EMAIL.test(email)))
    return "電子信箱格式不正確；不需要回覆可以留空。";
  return null;
}

export function outcomeOf(status: number | null): FeedbackOutcome {
  if (status === 201) return { kind: "sent" };
  const message =
    status === 429
      ? "送出太多次了，請稍後再試，或直接寄信給我們。"
      : status === 422
        ? "內容無法送出，請檢查字數與信箱格式。"
        : status === null
          ? "送出失敗，請檢查網路後再試一次。"
          : "暫時無法送出，請稍後再試，或直接寄信給我們。";
  return { kind: "error", message };
}

export async function sendFeedback(
  draft: FeedbackDraft,
  page: string,
): Promise<FeedbackOutcome> {
  const email = draft.email.trim();
  const response = await fetch(apiUrl("/feedback"), {
    method: "POST",
    credentials: "omit",
    cache: "no-store",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      message: draft.message.trim(),
      email: email || null,
      page: page.startsWith("/") ? page.slice(0, 200) : null,
      website: draft.website,
    }),
    signal: AbortSignal.timeout(15_000),
  }).catch(() => null);
  return outcomeOf(response?.status ?? null);
}
