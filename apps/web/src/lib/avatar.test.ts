import { afterEach, describe, expect, it, vi } from "vitest";
import { avatarUrl, fileError, outcomeOf, uploadAvatar } from "./avatar";

describe("fileError", () => {
  it("accepts the three picture types up to 2 MB", () => {
    expect(fileError({ type: "image/png", size: 1000 })).toBeNull();
    expect(fileError({ type: "image/gif", size: 1000 })).toContain("JPEG");
    expect(
      fileError({ type: "image/jpeg", size: 2 * 1024 * 1024 + 1 }),
    ).toContain("2 MB");
  });
});

describe("outcomeOf", () => {
  it("words each refusal for the reader", () => {
    expect(outcomeOf(200, "k")).toEqual({ kind: "set", avatar: "k" });
    expect(outcomeOf(422)).toMatchObject({
      message: expect.stringContaining("不適合"),
    });
    expect(outcomeOf(409)).toMatchObject({
      message: expect.stringContaining("顯示名稱"),
    });
    expect(outcomeOf(null)).toMatchObject({
      message: expect.stringContaining("網路"),
    });
  });
});

describe("uploadAvatar", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("sends the file itself with its type and the session", async () => {
    const fetch = vi.fn().mockResolvedValue(Response.json({ avatar: "abc" }));
    vi.stubGlobal("fetch", fetch);
    const file = new File([new Uint8Array([1, 2, 3])], "me.png", {
      type: "image/png",
    });
    expect(await uploadAvatar(file, "token")).toEqual({
      kind: "set",
      avatar: "abc",
    });
    const [url, init] = fetch.mock.calls[0];
    expect(String(url)).toMatch(/\/me\/avatar$/);
    expect(init.method).toBe("PUT");
    expect(init.headers["Content-Type"]).toBe("image/png");
    expect(init.body).toBe(file);
  });

  it("never sends a file it can already tell is unusable", async () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    const file = new File(["x"], "me.gif", { type: "image/gif" });
    expect((await uploadAvatar(file, "token")).kind).toBe("error");
    expect(fetch).not.toHaveBeenCalled();
  });

  it("points at the API's picture route", () => {
    expect(avatarUrl("k1")).toMatch(/\/avatars\/k1\.webp$/);
  });
});
