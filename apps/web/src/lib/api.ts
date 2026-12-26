import type { components } from "./api.generated";

export type Paper = components["schemas"]["Paper"];

export class ApiError extends Error {
  constructor(
    public readonly status: number,
    message: string,
    public readonly code?: string,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

type RequestOptions = { baseUrl: string; fetcher?: typeof fetch };

/**
 * Fetches one paper by ID from an explicitly provided API base URL (#443).
 * No relative "/api/v1" default: guthub.tw does not proxy /api/v1, and with trailingSlash
 * a relative path would 308 and then 404.
 */
export async function getPaper(
  paperId: string,
  { baseUrl, fetcher = fetch }: RequestOptions,
): Promise<Paper> {
  const trimmedBase = baseUrl.trim().replace(/\/$/, "");
  if (!trimmedBase) {
    throw new Error("getPaper requires a non-empty baseUrl");
  }
  const response = await fetcher(
    `${trimmedBase}/papers/${encodeURIComponent(paperId)}`,
    {
      cache: "no-store",
      headers: { accept: "application/json" },
    },
  );
  if (!response.ok) {
    throw await apiError(response, "無法載入文獻，請稍後再試。");
  }
  return response.json() as Promise<Paper>;
}

/** Turns a failed response into an ApiError, keeping the contract's error message when the body has one. */
export async function apiError(
  response: Response,
  fallback: string,
): Promise<ApiError> {
  let message = fallback;
  let code: string | undefined;
  try {
    const payload: unknown = await response.json();
    if (payload && typeof payload === "object" && "error" in payload) {
      const error = payload.error;
      if (
        error &&
        typeof error === "object" &&
        "message" in error &&
        typeof error.message === "string"
      ) {
        message = error.message;
        if ("code" in error && typeof error.code === "string")
          code = error.code;
      }
    }
  } catch {
    // A proxy or unavailable server may return HTML instead of the API error envelope.
  }
  return new ApiError(response.status, message, code);
}
