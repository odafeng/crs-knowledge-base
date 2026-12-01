"use client";

// Choose, replace or remove the reader's picture (D6 #354). The API checks every picture before it is stored; until
// one is set, the initials badge shows as before.
import { useRef, useState } from "react";
import { setAvatar, type Account } from "@/components/account";
import { Avatar } from "@/components/avatar";
import {
  AVATAR_TYPES,
  removeAvatar,
  uploadAvatar,
  chooseGoogleAvatar,
  type AvatarOutcome,
} from "@/lib/avatar";

type SignedIn = Extract<Account, { status: "signed-in" }>;

export function AvatarSettings({ account }: { account: SignedIn }) {
  const input = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  async function apply(work: Promise<AvatarOutcome>) {
    setBusy(true);
    setMessage(null);
    const outcome = await work;
    setBusy(false);
    if (outcome.kind === "set") {
      setAvatar(outcome.avatar);
      setMessage("頭像已更新。");
    } else {
      setMessage(outcome.message);
    }
  }

  async function remove() {
    setBusy(true);
    const ok = await removeAvatar(account.token);
    setBusy(false);
    if (ok) setAvatar(null);
    setMessage(
      ok ? "已移除頭像，改回名字縮寫。" : "暫時無法移除，請稍後再試。",
    );
  }

  return (
    <section
      className="avatar-settings"
      aria-labelledby="avatar-settings-title"
    >
      <h2 id="avatar-settings-title">頭像</h2>
      <div className="avatar-settings__row">
        <Avatar name={account.displayName} picture={account.avatar} size="lg" />
        <div className="avatar-settings__actions">
          <input
            ref={input}
            id="avatar-file"
            type="file"
            aria-label="選擇頭像圖片"
            accept={AVATAR_TYPES.join(",")}
            className="visually-hidden"
            onChange={(event) => {
              const file = event.target.files?.[0];
              event.target.value = "";
              if (file) void apply(uploadAvatar(file, account.token));
            }}
          />
          <button
            className="btn"
            type="button"
            disabled={busy}
            onClick={() => input.current?.click()}
          >
            {account.avatar ? "換一張圖片" : "上傳圖片"}
          </button>
          {account.google && (
            <button
              className="btn"
              type="button"
              disabled={busy}
              onClick={() => void apply(chooseGoogleAvatar(account.token))}
            >
              使用 Google 大頭貼
            </button>
          )}
          {account.avatar && (
            <button
              className="btn"
              type="button"
              disabled={busy}
              onClick={() => void remove()}
            >
              移除頭像
            </button>
          )}
        </div>
      </div>
      <p className="note">
        JPEG、PNG 或 WebP，最大 2
        MB。圖片會裁成正方形並去除拍攝地點等資訊；不適合專業論壇的圖片會被拒收。
        匿名發文永遠不會顯示頭像。
      </p>
      <p aria-live="polite">{busy ? "處理中…" : message}</p>
    </section>
  );
}
