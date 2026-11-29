import { describe, expect, it } from "vitest";
import { reviewMessage } from "./review";

describe("reviewMessage", () => {
  it("says when the unpublish will show", () => {
    expect(reviewMessage(202, true)).toEqual({
      ok: true,
      message: "已送出撤下，約一分鐘後生效；頁面最多 5 分鐘後消失。",
    });
  });

  it("is honest when the job could not be started", () => {
    expect(reviewMessage(202, false).message).toContain("下次執行時處理");
  });

  it("explains failures", () => {
    expect(reviewMessage(null, false).ok).toBe(false);
    expect(reviewMessage(403, false).message).toBe("需要管理者權限。");
    expect(reviewMessage(401, false).message).toContain("重新登入");
    expect(reviewMessage(503, false, "600").message).toContain("維護中");
    expect(reviewMessage(503, false).message).not.toContain("維護中");
  });
});
