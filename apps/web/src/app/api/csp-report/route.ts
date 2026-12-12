import {
  createThrottle,
  isCspReportType,
  MAX_BODY_BYTES,
  parseCspReports,
} from "@/lib/csp-report";

// Module level: one throttle per serverless instance (see createThrottle). No Origin/Referer check: browsers do
// not always send them on reports, so the check would drop real ones. Flood protection is the Vercel Firewall
// rate limit, configured on the platform, not here.
const shouldRecord = createThrottle();

const reply = (status: number) =>
  new Response(null, { status, headers: { "Cache-Control": "no-store" } });

/** Reads at most `limit` bytes; null once the body goes over, without buffering the rest. */
async function readCapped(
  stream: ReadableStream<Uint8Array> | null,
  limit: number,
): Promise<string | null> {
  if (!stream) return "";
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  let size = 0;
  let text = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) return text + decoder.decode();
    size += value.byteLength;
    if (size > limit) {
      await reader.cancel();
      return null;
    }
    text += decoder.decode(value, { stream: true });
  }
}

export async function POST(request: Request) {
  const contentType = request.headers.get("content-type") ?? "";
  if (!isCspReportType(contentType)) return reply(415);
  if (Number(request.headers.get("content-length")) > MAX_BODY_BYTES)
    return reply(413);
  let body: string | null;
  try {
    body = await readCapped(request.body, MAX_BODY_BYTES);
  } catch {
    // Client hung up or the stream broke mid-read: nothing to record, and logging it would only add noise.
    return reply(204);
  }
  if (body === null) return reply(413);
  for (const directive of parseCspReports(contentType, body))
    if (shouldRecord(directive))
      console.info(JSON.stringify({ event: "csp_violation", directive }));
  // Throttled reports get the same 204, so a sender cannot tell they were dropped.
  return reply(204);
}
