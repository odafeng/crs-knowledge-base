import type { Metadata } from "next";
import { CorrectionList } from "@/components/corrections";
import { Breadcrumb, JsonLd } from "@/components/reading";
import { listCorrections, publicList } from "@/lib/content";
import { CORRECTIONS_PATH } from "@/lib/corrections";
import { pageJsonLd, pageMetadata } from "@/lib/seo";
import { HOME } from "@/lib/site";

const TITLE = "更正紀錄";
const DESCRIPTION = "本站文獻條目、新聞稿與事件快訊的更正與撤下紀錄。";
const CRUMBS = [...HOME, [TITLE, CORRECTIONS_PATH]] as const;

export const metadata: Metadata = pageMetadata(
  TITLE,
  DESCRIPTION,
  CORRECTIONS_PATH,
);

// Cached for five minutes (ISR, #402); a correction written or removed purges it at once (ADR-0045).
export const revalidate = 300;

export default async function CorrectionsPage() {
  const items = await publicList(() => listCorrections());
  return (
    <div className="container page">
      <JsonLd data={pageJsonLd(TITLE, DESCRIPTION, CORRECTIONS_PATH, CRUMBS)} />
      <Breadcrumb crumbs={CRUMBS} />
      <header className="page-head">
        <h1>{TITLE}</h1>
        <p className="page-head__lead">
          內容發布後發現錯誤，修正或撤下時記在這裡，新的在前。看到錯誤可以從首頁的意見反應告訴我們。
        </p>
      </header>
      <div className="page__narrow">
        <CorrectionList items={items} />
      </div>
    </div>
  );
}
