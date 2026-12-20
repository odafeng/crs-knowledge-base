// "回報這頁的錯誤" under a paper, news or event page (Q1 #396, ADR-0045). A collapsed entry that opens the home page's
// feedback form: no new form and no new endpoint. The form sends the current path as `page`, so the admin list and the
// notification mail show which page the report is about.
import { FeedbackForm } from "@/components/feedback-form";

export const PAGE_ERROR_SUMMARY = "回報這頁的錯誤";
export const PAGE_ERROR_NOTE =
  "這頁的數字、用詞或結論有錯？請告訴我們是哪裡，我們會核對並更正。不用登入。";

export function PageErrorReport() {
  return (
    <details className="page-error-report">
      <summary>{PAGE_ERROR_SUMMARY}</summary>
      <FeedbackForm note={PAGE_ERROR_NOTE} />
    </details>
  );
}
