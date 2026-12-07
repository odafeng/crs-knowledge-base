import type { Metadata } from "next";
import Link from "next/link";
import { pageJsonLd, pageMetadata } from "@/lib/seo";
import { Breadcrumb, JsonLd } from "@/components/reading";
import { HOME } from "@/lib/site";

export const metadata: Metadata = pageMetadata(
  "關於本站",
  "本站的定位、內容怎麼產生、AI 用在哪裡。",
  "/about/",
);

// Copied from templates/about.html.j2; the site name follows A3 (display name GutHub).
export default function AboutPage() {
  return (
    <div className="container page">
      <JsonLd
        data={pageJsonLd(
          "關於本站",
          "本站的定位、內容怎麼產生、AI 用在哪裡。",
          "/about/",
          [...HOME, ["關於本站", "/about/"]],
        )}
      />
      <Breadcrumb crumbs={[...HOME, ["關於本站", "/about/"]]} />
      <div className="prose">
        <h1>關於本站</h1>
        <p>
          GutHub 是給大腸直腸外科醫師的實證更新站，整理 mCRC
          治療與機器手臂手術的臨床試驗、指引與給付異動。本站不提供病人衛教，也不提供門診或預約資訊。
        </p>
        <h2>內容怎麼產生</h2>
        <ul>
          <li>每天由程式掃描 PubMed 與主要期刊。</li>
          <li>AI 依摘要評分並整理成文獻條目，每個數字都要能在摘要原文找到。</li>
          <li>
            通過自動檢核的條目直接發布，沒通過的不發布。本站不做逐篇人工審核。
          </li>
          <li>早期人工整理的條目標示「來源：人工整理」。</li>
        </ul>
        <h2>AI 新聞稿</h2>
        <p>
          新聞稿由 AI 依本站文獻條目撰寫，標示「AI
          新聞稿」。發布前會比對稿件中的數字是否出現在對應條目；這項檢查不能確認數字的用法或文字解讀是否正確。
        </p>
        <h2>錯誤與更正</h2>
        <p>
          看到錯誤，可以從首頁的意見反應告訴我們。內容修正或撤下後，會公開記在
          <Link href="/corrections/">更正紀錄</Link>。
        </p>
        <h2>使用限制</h2>
        <p>
          內容供醫療專業人員教育與臨床參考，不構成醫療建議。臨床決策請以原始文獻與現行指引為準。
        </p>
        <h2>編輯者</h2>
        <p>黃士峯（Shih-Feng Huang, MD），高雄榮民總醫院大腸直腸外科醫師。</p>
        <p>
          <a href="https://shihfenghuang.com">個人網站</a> ·{" "}
          <a href="https://orcid.org/0000-0002-8037-4074">ORCID</a>
        </p>
      </div>
    </div>
  );
}
