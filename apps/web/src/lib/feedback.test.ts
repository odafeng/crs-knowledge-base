import { afterEach, describe, expect, it, vi } from "vitest";
import { draftError, MESSAGE_MAX, outcomeOf, sendFeedback } from "./feedback";

describe("draftError", () => {
  it("needs a message and accepts an empty email", () => {
    expect(draftError({ message: "  ", email: "" })).toBe("請先寫下你的意見。");
    expect(draftError({ message: "表格被切掉", email: "" })).toBeNull();
    expect(
      draftError({ message: "x".repeat(MESSAGE_MAX + 1), email: "" }),
    ).toContain("2000");
  });

  it("checks an email only when one is given", () => {
    expect(draftError({ message: "ok", email: "nope" })).toContain(
      "格式不正確",
    );
    expect(draftError({ message: "ok", email: "a@b.tw?cc=x@y.tw" })).toContain(
      "格式不正確",
    );
    expect(draftError({ message: "ok", email: " a@b.tw " })).toBeNull();
  });
});

describe("outcomeOf", () => {
  it("words each failure for the reader", () => {
    expect(outcomeOf(201)).toEqual({ kind: "sent" });
    expect(outcomeOf(429)).toMatchObject({
      kind: "error",
      message: expect.stringContaining("稍後"),
    });
    expect(outcomeOf(null)).toMatchObject({
      message: expect.stringContaining("網路"),
    });
  });
});

describe("sendFeedback", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("sends no credentials and blanks an empty email", async () => {
    const fetch = vi
      .fn()
      .mockResolvedValue(new Response("{}", { status: 201 }));
    vi.stubGlobal("fetch", fetch);
    const outcome = await sendFeedback(
      { message: " 建議 ", email: " ", website: "" },
      "/",
    );
    expect(outcome).toEqual({ kind: "sent" });
    const [url, init] = fetch.mock.calls[0];
    expect(String(url)).toMatch(/\/feedback$/);
    expect(init.credentials).toBe("omit");
    expect(init.headers).not.toHaveProperty("Authorization");
    expect(JSON.parse(init.body)).toEqual({
      message: "建議",
      email: null,
      page: "/",
      website: "",
    });
  });

  it("reports a network failure", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("offline")));
    expect(
      await sendFeedback({ message: "x", email: "", website: "" }, "/"),
    ).toMatchObject({ kind: "error" });
  });
});
