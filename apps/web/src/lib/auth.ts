// Sign-in for readers (D1 #67, ADR-0020). The Supabase session lives only in this browser (localStorage); pages are
// rendered without it, so shared HTML, the CDN and the service worker never hold anyone's identity. The FastAPI
// service receives the access token as a bearer header and never reads cookies.
import type { SupabaseClient } from "@supabase/supabase-js";

const SUPABASE_URL = process.env.NEXT_PUBLIC_SUPABASE_URL;
const SUPABASE_KEY = process.env.NEXT_PUBLIC_SUPABASE_PUBLISHABLE_KEY;

/** Sign-in is offered only when the build knows the Supabase project and the API. */
export const authEnabled = Boolean(
  SUPABASE_URL && SUPABASE_KEY && process.env.NEXT_PUBLIC_GUTHUB_API_URL,
);
/** Google needs an OAuth client (F1 #75); until then only the email link is shown. */
export const googleEnabled =
  authEnabled && process.env.NEXT_PUBLIC_AUTH_GOOGLE === "1";

let client: Promise<SupabaseClient> | null = null;

/** The Supabase client, loaded on first use: the library is a quarter of a page's script, and most visits never sign in (#402). */
export function supabase(): Promise<SupabaseClient> {
  if (!authEnabled)
    return Promise.reject(new Error("Sign-in is not configured"));
  client ??= import("@supabase/supabase-js").then(({ createClient }) =>
    createClient(SUPABASE_URL!, SUPABASE_KEY!, {
      auth: {
        flowType: "pkce",
        persistSession: true,
        autoRefreshToken: true,
        // /auth/callback/ and /auth/confirm/ finish sign-in explicitly; other pages never read tokens from the URL.
        detectSessionInUrl: false,
      },
    }),
  );
  return client;
}

/** The GutHub API URL for `path`, as the browser reaches it. */
export function apiUrl(path: string): string {
  const base = process.env.NEXT_PUBLIC_GUTHUB_API_URL ?? "";
  return `${base.replace(/\/$/, "")}${path}`;
}

/** Calls the GutHub API as the signed-in reader. */
export function apiFetch(
  path: string,
  token: string,
  init: RequestInit = {},
): Promise<Response> {
  return fetch(apiUrl(path), {
    ...init,
    credentials: "omit",
    cache: "no-store",
    headers: {
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
    },
  });
}

const NO_RETURN = /^\/(auth|login)(\/|$)/;

const PARSE_BASE = "https://guthub.invalid";

/**
 * Where to go after signing in: a path on this site, never another origin or the sign-in pages themselves.
 * Parsed the way the browser will parse it (which drops tabs and newlines, so "/\t/evil" means "//evil").
 */
export function safeNext(next: string | null | undefined): string {
  if (!next?.startsWith("/")) return "/";
  let url: URL;
  try {
    url = new URL(next, PARSE_BASE);
  } catch {
    return "/";
  }
  // Check the result too: dot segments can normalize "/.//evil" into the protocol-relative "//evil".
  if (
    url.origin !== PARSE_BASE ||
    /^\/[/\\]/.test(url.pathname) ||
    NO_RETURN.test(url.pathname)
  )
    return "/";
  return `${url.pathname}${url.search}${url.hash}`;
}

/**
 * The current page as a sign-in return target. Site URLs end with a slash (next.config trailingSlash), but
 * usePathname() drops it on pages Vercel prerendered, which would cost an extra redirect after signing in.
 */
export function returnPath(pathname: string): string {
  return pathname.endsWith("/") ? pathname : `${pathname}/`;
}

/** Same rules as the API's AccountUpdate (1-80 characters after trimming, no control characters). */
export function displayNameError(name: string): string | null {
  const trimmed = name.trim();
  if (!trimmed) return "請填寫顯示名稱";
  if (/[\u0000-\u001f\u007f]/.test(trimmed))
    return "顯示名稱不能包含換行或控制字元";
  if ([...trimmed].length > 80) return "顯示名稱最多 80 個字";
  return null;
}

/** Remembers where the reader was, for the email link that may open in a new tab or on another device. */
export const AFTER_LOGIN_KEY = "guthub:after-login";

/**
 * What went wrong when Supabase sent the reader back with an error instead of a code (H12 #185), or null when it did
 * not. Linking a Google account reports its errors this way, in the query or, for some flows, the fragment.
 */
export function callbackError(search: string, hash: string): string | null {
  const query = new URLSearchParams(search);
  const fragment = new URLSearchParams(hash.replace(/^#/, ""));
  const code =
    query.get("error_code") ??
    fragment.get("error_code") ??
    query.get("error") ??
    fragment.get("error");
  if (!code) return null;
  if (code === "identity_already_exists")
    return "這個 Google 帳號已經是另一個 GutHub 帳號，不能再連結。請來信請我們刪除那個帳號後再連結一次。";
  if (code === "manual_linking_disabled")
    return "目前還不能連結 Google 帳號，請稍後再試。";
  if (code === "access_denied") return "你取消了 Google 授權，沒有做任何變更。";
  return "沒有完成，請再試一次。";
}
