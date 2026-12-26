import type { Metadata } from "next";
import { FeedbackAdmin } from "@/components/feedback-admin";
import { SITE_NAME } from "@/lib/seo";

export const metadata: Metadata = {
  title: `意見反應｜${SITE_NAME}`,
  robots: { index: false, follow: false },
};

export default function FeedbackPage() {
  return (
    <div className="container page">
      <header className="page-head">
        <h1>意見反應</h1>
        <p className="page-head__lead">
          讀者送來的意見與公開更正管理，未處理的意見排在前面。刪除意見會連同信箱一起永久刪除，已建立的更正紀錄會保留。
        </p>
      </header>
      <div className="page__narrow">
        <FeedbackAdmin />
      </div>
    </div>
  );
}
