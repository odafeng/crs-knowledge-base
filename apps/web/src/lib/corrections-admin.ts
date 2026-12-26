// Admin corrections helpers (Q2 #397, ADR-0045): validation, page-path target inference,
// and API calls for POST /admin/corrections, DELETE /admin/corrections/{id}, and GET /corrections.
import type { components } from "./api.generated";
import { apiFetch, apiUrl } from "./auth";
import type { Correction } from "./corrections";

export type CorrectionTargetKind =
  components["schemas"]["CorrectionTargetKind"];
export type CorrectionKind = Correction["kind"];
export type CorrectionRequest = components["schemas"]["CorrectionRequest"];
export type CorrectionCreated = components["schemas"]["CorrectionCreated"];

export const TARGET_ID_MAX = 200;
export const SUMMARY_MAX = 280;

const CONTROL_CHARS = /[\u0000-\u001f\u007f]/;
const TARGET_KINDS = new Set<CorrectionTargetKind>(["paper", "news", "event"]);
const CORRECTION_KINDS = new Set<CorrectionKind>(["corrected", "withdrawn"]);

export type CorrectionDraft = {
  targetKind: CorrectionTargetKind;
  targetId: string;
  kind: CorrectionKind;
  summary: string;
  feedbackId: string | null;
};

export type InferredTarget = {
  targetKind: CorrectionTargetKind;
  targetId: string;
  /** True when targetId came from a /papers/<slug>/ URL and may differ from Paper.id. */
  isPaperSlug: boolean;
};

export type CreateCorrectionOutcome =
  | { kind: "created"; item: CorrectionCreated }
  | { kind: "error"; message: string };

export type DeleteCorrectionOutcome =
  { kind: "deleted" } | { kind: "error"; message: string };

/**
 * Infers a correction target from a feedback row's page path, or null when the page is not a
 * paper, news or event page (e.g. "/" or "/about/").
 */
export function inferTargetFromPage(
  page: string | null | undefined,
): InferredTarget | null {
  if (!page) return null;
  const cleanPath = page.split(/[?#]/, 1)[0];
  const segments = cleanPath.split("/").filter(Boolean);
  if (segments.length === 2 && segments[0] === "papers") {
    const slug = safeDecode(segments[1]);
    return slug
      ? { targetKind: "paper", targetId: slug, isPaperSlug: true }
      : null;
  }
  if (
    segments.length === 3 &&
    segments[0] === "news" &&
    segments[1] === "events"
  ) {
    const id = safeDecode(segments[2]);
    return id
      ? { targetKind: "event", targetId: id, isPaperSlug: false }
      : null;
  }
  if (
    segments.length === 2 &&
    segments[0] === "news" &&
    segments[1] !== "events"
  ) {
    const id = safeDecode(segments[1]);
    return id ? { targetKind: "news", targetId: id, isPaperSlug: false } : null;
  }
  return null;
}

function safeDecode(segment: string): string | null {
  try {
    const decoded = decodeURIComponent(segment).trim();
    if (
      !decoded ||
      CONTROL_CHARS.test(decoded) ||
      [...decoded].length > TARGET_ID_MAX
    ) {
      return null;
    }
    return decoded;
  } catch {
    return null;
  }
}

/** Matches backend NewCorrection rules: non-empty targetId (<=200), single-line summary (1..280, no control chars). */
export function correctionDraftError(
  draft: Pick<CorrectionDraft, "targetKind" | "targetId" | "kind" | "summary">,
): string | null {
  if (!TARGET_KINDS.has(draft.targetKind)) return "請選擇正確的目標類型。";
  if (!CORRECTION_KINDS.has(draft.kind)) return "請選擇正確的處置類型。";

  const targetId = draft.targetId.trim();
  if (!targetId) return "請填寫目標項目 ID。";
  if (CONTROL_CHARS.test(targetId))
    return "目標項目 ID 不能包含換行或控制字元。";
  if ([...targetId].length > TARGET_ID_MAX) {
    return `目標項目 ID 最多 ${TARGET_ID_MAX} 個字。`;
  }

  const summary = draft.summary.trim();
  if (!summary) return "請填寫一句更正說明。";
  if (CONTROL_CHARS.test(summary))
    return "更正說明需為單行文字，不能包含換行或控制字元。";
  const summaryLen = [...summary].length;
  if (summaryLen > SUMMARY_MAX) {
    return `更正說明最多 ${SUMMARY_MAX} 個字，目前 ${summaryLen} 字。`;
  }
  return null;
}

/** Maps a POST /admin/corrections failure into a plain-text message for the admin without echoing input. */
export function createErrorMessage(
  status: number | null,
  detail?: string | null,
): string {
  if (status === null) return "送出失敗，請檢查網路後再試一次。";
  if (status === 401) return "登入已過期，請重新登入後再試。";
  if (status === 403) return "需要管理者權限。";
  if (status === 422) {
    if (detail === "Correction target not found") {
      return "找不到指定的目標項目，請確認類型與項目 ID（文獻請填 Paper.id）。";
    }
    if (detail === "Feedback not found") {
      return "找不到對應的意見反應（可能已被刪除），請取消連結後再試。";
    }
    return "無法送出更正，請檢查欄位格式，並確認更正說明不含病人個資。";
  }
  return "暫時無法送出更正，請稍後再試。";
}

/** Maps a DELETE /admin/corrections/{id} failure into a plain-text message for the admin. */
export function deleteErrorMessage(status: number | null): string {
  if (status === null) return "刪除失敗，請檢查網路後再試一次。";
  if (status === 401) return "登入已過期，請重新登入後再試。";
  if (status === 403) return "需要管理者權限。";
  return "暫時無法刪除這筆更正，請稍後再試。";
}

async function readErrorDetail(response: Response): Promise<string | null> {
  try {
    const data: unknown = await response.json();
    if (
      data &&
      typeof data === "object" &&
      "detail" in data &&
      typeof (data as { detail: unknown }).detail === "string"
    ) {
      return (data as { detail: string }).detail;
    }
  } catch {
    // Ignore non-JSON error bodies.
  }
  return null;
}

/** Loads the current public corrections log without caching so admin writes show up immediately. */
export async function listPublicCorrections(
  limit = 100,
): Promise<Correction[]> {
  const response = await fetch(apiUrl(`/corrections?limit=${limit}`), {
    credentials: "omit",
    cache: "no-store",
    headers: { accept: "application/json" },
  });
  if (!response.ok) throw new Error(String(response.status));
  const data: { items?: Correction[] } = await response.json();
  return Array.isArray(data.items) ? data.items : [];
}

/** Best-effort lookup of Paper.id from a /papers/<slug>/ URL; returns null when unavailable. */
export async function resolvePaperId(slug: string): Promise<string | null> {
  try {
    const response = await fetch(
      apiUrl(`/papers/${encodeURIComponent(slug)}`),
      {
        credentials: "omit",
        cache: "no-store",
        headers: { accept: "application/json" },
      },
    );
    if (!response.ok) return null;
    const data: unknown = await response.json();
    if (
      data &&
      typeof data === "object" &&
      "id" in data &&
      typeof (data as { id: unknown }).id === "string" &&
      (data as { id: string }).id.trim()
    ) {
      return (data as { id: string }).id.trim();
    }
  } catch {
    // Best-effort only: withdrawn or offline papers fall back to the slug in the form.
  }
  return null;
}

/** Calls POST /admin/corrections as the signed-in admin. */
export async function createCorrection(
  draft: CorrectionDraft,
  token: string,
): Promise<CreateCorrectionOutcome> {
  const payload: CorrectionRequest = {
    targetKind: draft.targetKind,
    targetId: draft.targetId.trim(),
    kind: draft.kind,
    summary: draft.summary.trim(),
    feedbackId: draft.feedbackId,
  };
  const response = await apiFetch("/admin/corrections", token, {
    method: "POST",
    body: JSON.stringify(payload),
  }).catch(() => null);
  if (!response) {
    return { kind: "error", message: createErrorMessage(null) };
  }
  if (response.status === 201) {
    const item: CorrectionCreated = await response.json();
    return { kind: "created", item };
  }
  const detail = await readErrorDetail(response);
  return {
    kind: "error",
    message: createErrorMessage(response.status, detail),
  };
}

/** Calls DELETE /admin/corrections/{correctionId} as the signed-in admin. */
export async function deleteCorrection(
  correctionId: string,
  token: string,
): Promise<DeleteCorrectionOutcome> {
  const response = await apiFetch(
    `/admin/corrections/${encodeURIComponent(correctionId)}`,
    token,
    { method: "DELETE" },
  ).catch(() => null);
  if (!response) {
    return { kind: "error", message: deleteErrorMessage(null) };
  }
  if (response.status === 204 || response.status === 404) {
    return { kind: "deleted" };
  }
  return { kind: "error", message: deleteErrorMessage(response.status) };
}
