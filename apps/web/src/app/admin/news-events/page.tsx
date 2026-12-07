import type { Metadata } from "next";
import { NewsReviewQueue } from "@/components/news-review-queue";
import { SITE_NAME } from "@/lib/seo";

export const metadata: Metadata = {
  title: `待看的新聞事件｜${SITE_NAME}`,
  robots: { index: false, follow: false },
};

export default function PendingNewsEventsPage() {
  return (
    <div className="container page">
      <header className="page-head">
        <h1>待看的新聞事件</h1>
        <p className="page-head__lead">
          自動流程在發布前判斷為重複、因此沒有上站的事件。這裡只列出來讓人看，沒有核准或發布的按鈕；要讓其中一則上站，或確認這個攔截是錯的，都要由維護者直接在資料庫處理。
        </p>
      </header>
      <NewsReviewQueue />
    </div>
  );
}
