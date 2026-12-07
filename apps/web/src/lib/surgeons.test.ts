import { describe, expect, it } from "vitest";
import {
  acceptedMessage,
  asciiDigits,
  formProblem,
  isMember,
  submitMessage,
} from "./surgeons";

const form = {
  realName: "王小明",
  hospital: "某醫學中心",
  certificateDigits: "042",
};

describe("surgeon application form", () => {
  it("turns full-width digits into the ASCII ones the API takes", () => {
    expect(asciiDigits("０４２")).toBe("042");
    expect(formProblem({ ...form, certificateDigits: "０４２" })).toBeNull();
  });

  it("names the first missing or malformed field", () => {
    expect(formProblem(form)).toBeNull();
    expect(formProblem({ ...form, realName: "  " })).toBe("請填寫真實姓名。");
    expect(formProblem({ ...form, certificateDigits: "42" })).toBe(
      "證書字號後三碼請填三個數字。",
    );
    expect(formProblem({ ...form, certificateDigits: "4a2" })).not.toBeNull();
  });

  it("explains each answer from the API", () => {
    expect(submitMessage(202, null)).toContain("已送出");
    expect(acceptedMessage({ status: "pending", since: null })).toContain(
      "已送出",
    );
    expect(
      acceptedMessage({ status: "verified", since: "2026-11-17T00:00:00Z" }),
    ).toContain("已開通");
    const granted = acceptedMessage({
      status: "provisional",
      since: "2026-12-08T00:00:00Z",
    });
    expect(granted).toContain("臨時會員");
    expect(granted).toContain("管理者核對");
    expect(submitMessage(403, null)).toBe("請先設定顯示名稱。");
    expect(submitMessage(409, null)).toContain("已經是");
    expect(submitMessage(503, 600)).toContain("維護中");
    expect(submitMessage(null, null)).toContain("網路");
  });
});

describe("membership", () => {
  it("opens the forum for full and provisional members alike", () => {
    const since = "2026-12-08T00:00:00Z";
    expect(isMember({ status: "verified", since })).toBe(true);
    expect(isMember({ status: "provisional", since })).toBe(true);
    expect(isMember({ status: "pending", since: null })).toBe(false);
    expect(isMember({ status: "none", since: null })).toBe(false);
    expect(isMember(null)).toBe(false);
  });
});
