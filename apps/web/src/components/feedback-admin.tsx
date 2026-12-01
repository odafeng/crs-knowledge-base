"use client";

// The maintainer's feedback inbox (G15 #350). The API decides who may read it (app.accounts.is_admin); this page only
// hides itself from everyone else.
import Link from "next/link";
import { useEffect, useState } from "react";
import { useAccount, type Account } from "@/components/account";
import { apiFetch, authEnabled } from "@/lib/auth";
import { errorMessage } from "@/lib/comments";
import styles from "./feedback.module.css";

type SignedIn = Extract<Account, { status: "signed-in" }>;
type Item = {
  id: string;
  message: string;
  email: string | null;
  page: string | null;
  createdAt: string;
  handledAt: string | null;
};

const when = (iso: string) =>
  new Intl.DateTimeFormat("zh-TW", {
    timeZone: "Asia/Taipei",
    dateStyle: "short",
    timeStyle: "short",
  }).format(new Date(iso));

export function FeedbackAdmin() {
  const account = useAccount();
  if (!authEnabled) return <p>登入功能尚未開放。</p>;
  if (account.status === "loading") return <p aria-live="polite">載入中…</p>;
  if (account.status === "unavailable")
    return <p role="alert">目前無法連線到帳號服務，請稍後再試。</p>;
  if (account.status === "signed-out") {
    return (
      <p>
        請先<Link href="/login/?next=%2Fadmin%2Ffeedback%2F">登入</Link>。
      </p>
    );
  }
  if (!account.isAdmin) return <p role="alert">需要管理者權限。</p>;
  return <Inbox account={account} />;
}

function Inbox({ account }: { account: SignedIn }) {
  const [items, setItems] = useState<Item[] | null>(null);
  const [failed, setFailed] = useState(false);
  const token = account.token;

  useEffect(() => {
    let live = true;
    apiFetch("/admin/feedback", token)
      .then((response) => {
        if (!response.ok) throw new Error(String(response.status));
        return response.json();
      })
      .then(
        (data: { items: Item[] }) => live && setItems(data.items),
        () => live && setFailed(true),
      );
    return () => {
      live = false;
    };
    // Load once; hourly token refreshes do not change the list.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function mark(item: Item, handled: boolean) {
    const response = await apiFetch(`/admin/feedback/${item.id}`, token, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ handled }),
    });
    if (!response.ok) return setFailed(true);
    const updated: Item = await response.json();
    setItems(
      (list) => list && list.map((x) => (x.id === item.id ? updated : x)),
    );
  }

  async function remove(item: Item) {
    const response = await apiFetch(`/admin/feedback/${item.id}`, token, {
      method: "DELETE",
    });
    if (!response.ok && response.status !== 404) return setFailed(true);
    setItems((list) => list && list.filter((x) => x.id !== item.id));
  }

  if (failed) return <p role="alert">{errorMessage(null, "load")}</p>;
  if (items === null) return <p aria-live="polite">載入中…</p>;
  if (items.length === 0) return <p>目前沒有意見反應。</p>;
  const open = items.filter((item) => !item.handledAt).length;
  return (
    <>
      <p>
        共 {items.length} 則，{open} 則未處理。
      </p>
      <ul className={styles.list}>
        {items.map((item) => (
          <li
            key={item.id}
            className={
              item.handledAt ? `${styles.item} ${styles.handled}` : styles.item
            }
          >
            <p className={styles.meta}>
              <time dateTime={item.createdAt}>{when(item.createdAt)}</time>
              <span>{item.page ?? "/"}</span>
              {item.email ? (
                <a href={`mailto:${encodeURIComponent(item.email)}`}>
                  {item.email}
                </a>
              ) : (
                <span>沒有留信箱</span>
              )}
            </p>
            <p className={styles.message}>{item.message}</p>
            <div className={styles.actions}>
              <button
                className="btn"
                type="button"
                onClick={() => mark(item, !item.handledAt)}
              >
                {item.handledAt ? "改回未處理" : "標記已處理"}
              </button>
              <button
                className="btn"
                type="button"
                onClick={() => remove(item)}
              >
                刪除
              </button>
            </div>
          </li>
        ))}
      </ul>
    </>
  );
}
