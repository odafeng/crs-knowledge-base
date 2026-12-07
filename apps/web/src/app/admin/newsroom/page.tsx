import type { Metadata } from "next";
import { NewsroomAdmin } from "@/components/newsroom-admin";
import { SITE_NAME } from "@/lib/seo";

export const metadata: Metadata = {
  title: `Newsroom 未上架項目｜${SITE_NAME}`,
  robots: { index: false, follow: false },
};

export default function NewsroomAdminPage() {
  return (
    <div className="container page">
      <header className="page-head">
        <h1>Newsroom 未上架項目</h1>
        <p className="page-head__lead">
          被來源檢查、專科分類或事實查核擋下的項目，最新的排在前面。這裡不需要核准，只列出沒有上架的項目與原因。
        </p>
      </header>
      <div className="page__narrow">
        <NewsroomAdmin />
      </div>
    </div>
  );
}
