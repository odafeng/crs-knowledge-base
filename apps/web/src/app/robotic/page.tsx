import type { Metadata } from "next";
import { pageJsonLd, pageMetadata } from "@/lib/seo";
import { JsonLd } from "@/components/reading";
import { TopicIndex } from "@/components/topic-index";
import { ROBOTIC } from "@/lib/site";

export const metadata: Metadata = pageMetadata(
  "機器手臂手術",
  "機器手臂 TME、吻合技術與微創大腸直腸外科試驗實證。",
  "/robotic/",
);

// Cached for five minutes (ISR, #402); content writes purge it sooner through /api/revalidate.
export const revalidate = 300;

export default async function Page() {
  return (
    <>
      <JsonLd
        data={pageJsonLd(
          "機器手臂手術",
          "機器手臂 TME、吻合技術與微創大腸直腸外科試驗實證。",
          "/robotic/",
          ROBOTIC,
        )}
      />
      <TopicIndex crumbs={ROBOTIC} groups={["robotic"]} />
    </>
  );
}
