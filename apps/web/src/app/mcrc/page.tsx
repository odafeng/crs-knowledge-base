import type { Metadata } from "next";
import { pageJsonLd, pageMetadata } from "@/lib/seo";
import { JsonLd } from "@/components/reading";
import { TopicIndex } from "@/components/topic-index";
import { MCRC } from "@/lib/site";

export const metadata: Metadata = pageMetadata(
  "mCRC 治療",
  "轉移性大腸直腸癌依分子分型整理的試驗實證。",
  "/mcrc/",
);

// Cached for five minutes (ISR, #402); content writes purge it sooner through /api/revalidate.
export const revalidate = 300;

export default async function Page() {
  return (
    <>
      <JsonLd
        data={pageJsonLd(
          "mCRC 治療",
          "轉移性大腸直腸癌依分子分型整理的試驗實證。",
          "/mcrc/",
          MCRC,
        )}
      />
      <TopicIndex crumbs={MCRC} groups={["mcrc"]} />
    </>
  );
}
