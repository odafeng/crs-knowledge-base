import type { Metadata } from "next";
import { LineFollowers } from "@/components/line-followers";
import { SITE_NAME } from "@/lib/seo";

export const metadata: Metadata = {
  title: `LINE 好友｜${SITE_NAME}`,
  robots: { index: false, follow: false },
};

export default function LineFollowersPage() {
  return (
    <div className="container page">
      <header className="page-head">
        <h1>LINE 好友</h1>
        <p className="page-head__lead">
          加入 GutHub
          官方帳號的人與加入時間，新的在前。對方封鎖或刪除好友後，這筆紀錄就會刪除。
          有設定 LINE
          權杖時，上方還有每週的好友、推播與用量，跟週一寄給維護者的是同一份。
        </p>
      </header>
      <div className="page__narrow">
        <LineFollowers />
      </div>
    </div>
  );
}
