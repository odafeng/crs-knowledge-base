import { isValidElement, type ReactElement } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { FeedbackForm } from "./feedback-form";
import {
  PAGE_ERROR_NOTE,
  PAGE_ERROR_SUMMARY,
  PageErrorReport,
} from "./page-error-report";
import { sendFeedback } from "@/lib/feedback";

type Props = { children?: unknown; note?: string };

// The vitest environment is node with no renderer, so the entry is read as the element tree it returns (#396).
describe("PageErrorReport", () => {
  it("is a collapsed entry titled 回報這頁的錯誤 that opens the existing feedback form", () => {
    const root = PageErrorReport() as ReactElement<Props & { open?: boolean }>;
    expect(root.type).toBe("details");
    expect(root.props.open).toBeUndefined(); // collapsed until the reader opens it
    const [summary, form] = root.props.children as ReactElement<Props>[];
    expect(summary.type).toBe("summary");
    expect(summary.props.children).toBe("回報這頁的錯誤");
    expect(PAGE_ERROR_SUMMARY).toBe("回報這頁的錯誤");
    expect(isValidElement(form) && form.type).toBe(FeedbackForm);
    expect(form.props.note).toBe(PAGE_ERROR_NOTE);
    expect(PAGE_ERROR_NOTE).toContain("不用登入");
  });
});

describe("a report from a page", () => {
  afterEach(() => vi.unstubAllGlobals());

  it.each([
    "/papers/some-paper/",
    "/news/some-story/",
    "/news/events/2026-12-14-09f12943a3/",
  ])("is sent to POST /feedback with %s as its page", async (path) => {
    const fetch = vi
      .fn()
      .mockResolvedValue(new Response(null, { status: 201 }));
    vi.stubGlobal("fetch", fetch);
    const outcome = await sendFeedback(
      { message: " 第二段的 HR 寫錯了 ", email: "", website: "" },
      path,
    );
    expect(outcome.kind).toBe("sent");
    const [url, init] = fetch.mock.calls[0] as [string, RequestInit];
    expect(url.endsWith("/feedback")).toBe(true);
    expect(init.method).toBe("POST");
    expect(JSON.parse(init.body as string)).toEqual({
      message: "第二段的 HR 寫錯了",
      email: null,
      page: path,
      website: "",
    });
  });
});
