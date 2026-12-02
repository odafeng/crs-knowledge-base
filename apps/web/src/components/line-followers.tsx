"use client";

// Who follows the GutHub LINE official account (G17). The API decides who may read it (app.accounts.is_admin) and never
// returns LINE user ids; this page only hides itself from everyone else. Weekly counts, when the channel token is
// set, are the same text the Monday job sends the maintainer.
import Link from "next/link";
import { useEffect, useState } from "react";
import { useAccount, type Account } from "@/components/account";
import type { components } from "@/lib/api.generated";
import { apiFetch, authEnabled } from "@/lib/auth";
import { errorMessage } from "@/lib/comments";

type SignedIn = Extract<Account, { status: "signed-in" }>;
type Followers = components["schemas"]["LineFollowers"];

const when = (iso: string) =>
  new Intl.DateTimeFormat("zh-TW", {
    timeZone: "Asia/Taipei",
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(iso));

export function LineFollowers() {
  const account = useAccount();
  if (!authEnabled) return <p>登入功能尚未開放。</p>;
  if (account.status === "loading") return <p aria-live="polite">載入中…</p>;
  if (account.status === "unavailable")
    return <p role="alert">目前無法連線到帳號服務，請稍後再試。</p>;
  if (account.status === "signed-out") {
    return (
      <p>
        請先<Link href="/login/?next=%2Fadmin%2Fline%2F">登入</Link>。
      </p>
    );
  }
  if (!account.isAdmin) return <p role="alert">需要管理者權限。</p>;
  return <List account={account} />;
}

function List({ account }: { account: SignedIn }) {
  const [data, setData] = useState<Followers | null>(null);
  const [failed, setFailed] = useState(false);
  const token = account.token;

  useEffect(() => {
    let live = true;
    apiFetch("/admin/line-followers", token)
      .then((response) => {
        if (!response.ok) throw new Error(String(response.status));
        return response.json();
      })
      .then(
        (body: Followers) => live && setData(body),
        () => live && setFailed(true),
      );
    return () => {
      live = false;
    };
    // Load once; hourly token refreshes do not change the list.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (failed) return <p role="alert">{errorMessage(null, "load")}</p>;
  if (data === null) return <p aria-live="polite">載入中…</p>;
  return (
    <>
      {data.stats ? (
        <section aria-labelledby="line-weekly-title">
          <h2 id="line-weekly-title">每週統計</h2>
          <p className="line-weekly">{data.stats.summary}</p>
        </section>
      ) : (
        <p>用量與每週統計要等 LINE 權杖設定好才會出現。</p>
      )}
      {data.total === 0 ? (
        <p>目前還沒有記錄到好友。</p>
      ) : (
        <>
          <p>
            目前共 {data.total} 位好友（只算開始記錄之後加入、而且還沒封鎖的）。
          </p>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th scope="col">LINE 名稱</th>
                  <th scope="col">加入時間</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((item) => (
                  <tr key={`${item.followedAt}-${item.displayName}`}>
                    <td>{item.displayName ?? "（LINE 未提供名稱）"}</td>
                    <td>
                      <time dateTime={item.followedAt}>
                        {when(item.followedAt)}
                      </time>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </>
  );
}
