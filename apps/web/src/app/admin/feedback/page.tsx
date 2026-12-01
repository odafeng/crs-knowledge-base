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
          讀者從首頁送來的意見，未處理的排在前面。刪除會連同信箱一起永久刪除。
        </p>
      </header>
      <div className="page__narrow">
        <FeedbackAdmin />
      </div>
    </div>
  );
}
