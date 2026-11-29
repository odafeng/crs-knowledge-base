import type { Metadata } from "next";
import Link from "next/link";
import { ReviewQueue } from "@/components/review-queue";
import { SITE_NAME } from "@/lib/seo";

export const metadata: Metadata = {
  title: `Newsroom 事件｜${SITE_NAME}`,
  robots: { index: false, follow: false },
};

export default function ReviewPage() {
  return (
    <div className="container page">
      <header className="page-head">
        <h1>Newsroom 事件</h1>
        <p className="page-head__lead">
          Newsroom
          試行期間的事件佇列。文獻與新聞稿不再人工審核，有錯時在該頁按「撤下」。
          結果約一分鐘後套用，頁面最多 5 分鐘內更新。留言在
          <Link href="/admin/comments/">留言審核</Link>。
        </p>
      </header>
      <div className="page__narrow">
        <ReviewQueue />
      </div>
    </div>
  );
}
