// Members' own pictures (D6 #354). The API crops, re-encodes and checks every picture; the browser only sends the file.
import { apiFetch, apiUrl } from "./auth";

export const AVATAR_TYPES = ["image/jpeg", "image/png", "image/webp"];
export const AVATAR_MAX_BYTES = 2 * 1024 * 1024;

export const avatarUrl = (key: string) => apiUrl(`/avatars/${key}.webp`);

export type AvatarOutcome =
  { kind: "set"; avatar: string } | { kind: "error"; message: string };

/** The first problem with a chosen file, worded for the reader, or null when it can be sent. */
export function fileError(file: Pick<File, "type" | "size">): string | null {
  if (!AVATAR_TYPES.includes(file.type)) return "請選 JPEG、PNG 或 WebP 圖片。";
  if (file.size > AVATAR_MAX_BYTES) return "圖片最大 2 MB。";
  return null;
}

export function outcomeOf(
  status: number | null,
  avatar?: string,
): AvatarOutcome {
  if (status === 200 && avatar) return { kind: "set", avatar };
  const message =
    status === 422
      ? "這張圖片無法使用：可能格式不支援，或不適合當作頭像。"
      : status === 409
        ? "請先設定顯示名稱，再設定頭像。"
        : status === 503
          ? "目前無法設定頭像，請稍後再試。"
          : status === null
            ? "上傳失敗，請檢查網路後再試一次。"
            : "暫時無法設定頭像，請稍後再試。";
  return { kind: "error", message };
}

async function answer(response: Response | null): Promise<AvatarOutcome> {
  if (response?.ok) {
    const body = (await response.json()) as { avatar: string };
    return outcomeOf(200, body.avatar);
  }
  return outcomeOf(response?.status ?? null);
}

export async function uploadAvatar(
  file: File,
  token: string,
): Promise<AvatarOutcome> {
  const problem = fileError(file);
  if (problem) return { kind: "error", message: problem };
  // Not apiFetch: it always sends JSON's Content-Type, and the API reads the picture's type from this header.
  return answer(
    await fetch(apiUrl("/me/avatar"), {
      method: "PUT",
      credentials: "omit",
      cache: "no-store",
      headers: { Authorization: `Bearer ${token}`, "Content-Type": file.type },
      body: file,
    }).catch(() => null),
  );
}

export async function chooseGoogleAvatar(
  token: string,
): Promise<AvatarOutcome> {
  return answer(
    await apiFetch("/me/avatar/google", token, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    }).catch(() => null),
  );
}

export async function removeAvatar(token: string): Promise<boolean> {
  const response = await apiFetch("/me/avatar", token, {
    method: "DELETE",
  }).catch(() => null);
  return response?.status === 204;
}
