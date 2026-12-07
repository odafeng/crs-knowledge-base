"use client";

// What the Newsroom's editorial check and event gate stopped (ADR-0048). Read only: nothing here is waiting for
// approval (ADR-0034). The API decides who may read it (app.accounts.is_admin); this page only hides itself from
// everyone else. Every field from the candidate is rendered as text, never as a link or HTML.
import Link from "next/link";
import { useEffect, useState } from "react";
import { useAccount, type Account } from "@/components/account";
import { apiFetch, authEnabled } from "@/lib/auth";
import { errorMessage } from "@/lib/comments";
import {
  countByRoute,
  routeLabel,
  type GateFailure,
} from "@/lib/newsroom-admin";
import styles from "./feedback.module.css";

type SignedIn = Extract<Account, { status: "signed-in" }>;

const when = (iso: string) =>
  new Intl.DateTimeFormat("zh-TW", {
    timeZone: "Asia/Taipei",
    dateStyle: "short",
    timeStyle: "short",
  }).format(new Date(iso));

export function NewsroomAdmin() {
  const account = useAccount();
  if (!authEnabled) return <p>登入功能尚未開放。</p>;
  if (account.status === "loading") return <p aria-live="polite">載入中…</p>;
  if (account.status === "unavailable")
    return <p role="alert">目前無法連線到帳號服務，請稍後再試。</p>;
  if (account.status === "signed-out") {
    return (
      <p>
        請先<Link href="/login/?next=%2Fadmin%2Fnewsroom%2F">登入</Link>。
      </p>
    );
  }
  if (!account.isAdmin) return <p role="alert">需要管理者權限。</p>;
  return <GateFailures account={account} />;
}

function GateFailures({ account }: { account: SignedIn }) {
  const [items, setItems] = useState<GateFailure[] | null>(null);
  const [failed, setFailed] = useState(false);
  const token = account.token;

  useEffect(() => {
    let live = true;
    apiFetch("/admin/newsroom/gate-failures", token)
      .then((response) => {
        if (!response.ok) throw new Error(String(response.status));
        return response.json();
      })
      .then(
        (data: { items: GateFailure[] }) => live && setItems(data.items),
        () => live && setFailed(true),
      );
    return () => {
      live = false;
    };
    // Load once; hourly token refreshes do not change the list.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (failed) return <p role="alert">{errorMessage(null, "load")}</p>;
  if (items === null) return <p aria-live="polite">載入中…</p>;
  if (items.length === 0) return <p>目前沒有被擋下的項目。</p>;
  return (
    <>
      <p>
        最近 {items.length} 筆：
        {countByRoute(items)
          .map((entry) => `${entry.label} ${entry.count}`)
          .join("、")}
        。
      </p>
      <ul className={styles.list}>
        {items.map((item) => (
          <li key={item.id} className={styles.item}>
            <p className={styles.meta}>
              <time dateTime={item.updatedAt}>{when(item.updatedAt)}</time>
              <span>{routeLabel(item.route)}</span>
              <span>{item.sourceId ?? "inbox"}</span>
              <span>{item.eventType}</span>
            </p>
            <p className={styles.message}>{item.title}</p>
            <p className={`${styles.meta} ${styles.message}`}>{item.url}</p>
            {item.reason && <p className={styles.message}>{item.reason}</p>}
          </li>
        ))}
      </ul>
    </>
  );
}
