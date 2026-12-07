"use client";

// The held-Newsroom-events list (ADR-0048). The API decides who may read it (app.accounts.is_admin); this page only
// hides itself from everyone else. Read-only on purpose: every field is rendered as text, there is no publish,
// approve or reject button, and a held event stays out of the public site until the maintainer acts in the database.
import Link from "next/link";
import { useEffect, useState } from "react";
import { useAccount, type Account } from "@/components/account";
import { authEnabled } from "@/lib/auth";
import { errorMessage } from "@/lib/comments";
import {
  fetchPendingNewsEvents,
  holdReasonLabel,
  type PendingNewsEvent,
} from "@/lib/news-review";

type SignedIn = Extract<Account, { status: "signed-in" }>;

const when = (iso: string) =>
  new Intl.DateTimeFormat("zh-TW", {
    timeZone: "Asia/Taipei",
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(iso));

export function NewsReviewQueue() {
  const account = useAccount();
  if (!authEnabled) return <p>登入功能尚未開放。</p>;
  if (account.status === "loading") return <p aria-live="polite">載入中…</p>;
  if (account.status === "unavailable")
    return <p role="alert">目前無法連線到帳號服務，請稍後再試。</p>;
  if (account.status === "signed-out") {
    return (
      <p>
        請先
        <Link href="/login/?next=%2Fadmin%2Fnews-events%2F">登入</Link>。
      </p>
    );
  }
  if (!account.isAdmin) return <p role="alert">需要管理者權限。</p>;
  return <List account={account} />;
}

function List({ account }: { account: SignedIn }) {
  const [items, setItems] = useState<PendingNewsEvent[] | null>(null);
  const [failed, setFailed] = useState(false);
  const token = account.token;

  useEffect(() => {
    let live = true;
    fetchPendingNewsEvents(token).then(
      (pending) => live && setItems(pending),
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
  if (items.length === 0) return <p>目前沒有待看的事件。</p>;
  return (
    <ol className="page__narrow">
      {items.map((item) => (
        <li key={item.id}>
          <h2>{item.headline}</h2>
          <p>
            {holdReasonLabel(item.holdReason)}
            {item.holdReason ? `（${item.holdReason}）` : ""}
          </p>
          <dl>
            <dt>事件 id</dt>
            <dd>{item.id}</dd>
            <dt>建立時間</dt>
            <dd>
              <time dateTime={item.createdAt}>{when(item.createdAt)}</time>
            </dd>
            <dt>分類</dt>
            <dd>
              {item.category}／{item.primaryDomain ?? "未指定領域"}／風險{" "}
              {item.riskTier}
            </dd>
            <dt>來源</dt>
            <dd>
              {item.sources.length === 0
                ? "（無）"
                : item.sources
                    .map((source) => String(source.url ?? ""))
                    .filter(Boolean)
                    .join("　")}
            </dd>
          </dl>
        </li>
      ))}
    </ol>
  );
}
