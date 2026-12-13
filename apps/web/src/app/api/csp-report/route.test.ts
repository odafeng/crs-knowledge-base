import { readFileSync } from "node:fs";
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  type MockInstance,
  vi,
} from "vitest";

type Route = typeof import("./route");
let route: Route;
let info: MockInstance<typeof console.info>;

const ENDPOINT = "https://guthub.tw/api/csp-report/";

const post = (body: BodyInit | null, headers: Record<string, string> = {}) =>
  route.POST(
    new Request(ENDPOINT, {
      method: "POST",
      body,
      headers,
      ...(body instanceof ReadableStream ? { duplex: "half" } : {}),
    } as RequestInit),
  );

const report = (directive: string) =>
  JSON.stringify({
    "csp-report": {
      "effective-directive": directive,
      "blocked-uri": "https://evil.example/?email=a@b.c",
      "document-uri": "https://guthub.tw/account/",
    },
  });
const LEGACY = { "content-type": "application/csp-report" };

beforeEach(async () => {
  // A fresh module per test, so the module-level throttle starts empty.
  vi.resetModules();
  route = await import("./route");
  info = vi.spyOn(console, "info").mockImplementation(() => {});
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("POST /api/csp-report/", () => {
  it("refuses other content types with 415", async () => {
    for (const type of ["application/json", "text/plain", ""]) {
      const res = await post(report("img-src"), { "content-type": type });
      expect(res.status).toBe(415);
    }
    expect(info).not.toHaveBeenCalled();
  });

  it("refuses a declared content-length over 8192 with 413", async () => {
    const res = await post(report("img-src"), {
      ...LEGACY,
      "content-length": "9000",
    });
    expect(res.status).toBe(413);
    expect(info).not.toHaveBeenCalled();
  });

  it("refuses a body over 8192 bytes with 413 even without content-length", async () => {
    let pulls = 0;
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        pulls++;
        controller.enqueue(new Uint8Array(1024).fill(0x20));
        if (pulls > 100) controller.close();
      },
    });
    const res = await post(stream, LEGACY);
    expect(res.status).toBe(413);
    // Stopped reading soon after the cap instead of draining all 100 KB.
    expect(pulls).toBeLessThan(20);
    expect(info).not.toHaveBeenCalled();
  });

  it("answers 204 no-store without logging when the body read fails", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    const log = vi.spyOn(console, "log").mockImplementation(() => {});
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        controller.error(new Error("aborted"));
      },
    });
    const res = await post(stream, LEGACY);
    expect(res.status).toBe(204);
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(info).not.toHaveBeenCalled();
    expect(warn).not.toHaveBeenCalled();
    expect(error).not.toHaveBeenCalled();
    expect(log).not.toHaveBeenCalled();
  });

  it("answers 204 no-store without logging when the body breaks after the first chunk (#510)", async () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const error = vi.spyOn(console, "error").mockImplementation(() => {});
    const log = vi.spyOn(console, "log").mockImplementation(() => {});
    const json = report("img-src");
    let pulls = 0;
    const stream = new ReadableStream<Uint8Array>({
      pull(controller) {
        pulls++;
        // First half of a valid report, then the client hangs up.
        if (pulls === 1)
          controller.enqueue(
            new TextEncoder().encode(json.slice(0, json.length / 2)),
          );
        else controller.error(new Error("aborted"));
      },
    });
    const res = await post(stream, LEGACY);
    expect(pulls).toBe(2);
    expect(res.status).toBe(204);
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(info).not.toHaveBeenCalled();
    expect(warn).not.toHaveBeenCalled();
    expect(error).not.toHaveBeenCalled();
    expect(log).not.toHaveBeenCalled();
  });

  it("logs the directive only and answers 204 no-store", async () => {
    const res = await post(report("script-src-elem"), LEGACY);
    expect(res.status).toBe(204);
    expect(res.headers.get("cache-control")).toBe("no-store");
    expect(await res.text()).toBe("");
    expect(info).toHaveBeenCalledTimes(1);
    const line = info.mock.calls[0][0] as string;
    expect(JSON.parse(line)).toEqual({
      event: "csp_violation",
      directive: "script-src",
    });
    expect(Object.keys(JSON.parse(line)).sort()).toEqual([
      "directive",
      "event",
    ]);
    expect(line).not.toContain("evil");
  });

  it("answers 204 to broken JSON without logging", async () => {
    const log = vi.spyOn(console, "log").mockImplementation(() => {});
    const res = await post("{oops", LEGACY);
    expect(res.status).toBe(204);
    expect(info).not.toHaveBeenCalled();
    expect(log).not.toHaveBeenCalled();
  });

  it("logs a directive once a minute but answers every report with 204", async () => {
    for (let i = 0; i < 50; i++) {
      const res = await post(report("img-src"), LEGACY);
      expect(res.status).toBe(204);
    }
    expect(info).toHaveBeenCalledTimes(1);
  });

  it("reads reports+json batches", async () => {
    const body = JSON.stringify([
      { type: "csp-violation", body: { effectiveDirective: "font-src" } },
      { type: "csp-violation", body: { effectiveDirective: "connect-src" } },
    ]);
    const res = await post(body, {
      "content-type": "application/reports+json",
    });
    expect(res.status).toBe(204);
    expect(info.mock.calls.map((c) => JSON.parse(c[0] as string))).toEqual([
      { event: "csp_violation", directive: "font-src" },
      { event: "csp_violation", directive: "connect-src" },
    ]);
  });

  it("exports POST only and never imports Vercel Analytics", () => {
    expect(Object.keys(route)).toEqual(["POST"]);
    const source = readFileSync(new URL("./route.ts", import.meta.url), "utf8");
    expect(source).not.toContain("@vercel/analytics");
  });
});
