import { loadConferences, taipeiToday, toIcs } from "@/lib/conferences";

/** Every announced meeting as a calendar a reader can subscribe to (H16 #372). */
export async function GET() {
  const body = toIcs(await loadConferences(), taipeiToday());
  return new Response(body, {
    headers: {
      "Content-Type": "text/calendar; charset=utf-8",
      "Cache-Control": "public, max-age=3600",
    },
  });
}
