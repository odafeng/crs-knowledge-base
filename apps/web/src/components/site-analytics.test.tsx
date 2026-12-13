import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SiteAnalytics } from "./site-analytics";

// The vitest environment is node, with no DOM and no renderer, so the hooks are replaced: useEffect records its
// dependency list and, like React, queues its callback only on the first render, when an item of that list changed
// (Object.is) or when there is no list; useRef keeps one object per hook call across renders of the one instance; and
// usePathname reads a path the test sets. SiteAnalytics is then called as a plain function.
const hooks = vi.hoisted(() => ({
  pathname: "/",
  deps: [] as (readonly unknown[] | undefined)[],
  lastDeps: [] as (readonly unknown[] | undefined)[],
  pending: [] as (() => void)[],
  effectCalls: 0,
  refs: [] as { current: unknown }[],
  refCalls: 0,
}));

vi.mock("react", async (importOriginal) => ({
  ...(await importOriginal<typeof import("react")>()),
  useEffect: (effect: () => void, deps?: readonly unknown[]) => {
    const index = hooks.effectCalls++;
    const last = hooks.lastDeps[index];
    hooks.deps.push(deps);
    const changed =
      deps === undefined ||
      last === undefined ||
      deps.length !== last.length ||
      deps.some((dep, i) => !Object.is(dep, last[i]));
    if (!changed) return;
    hooks.lastDeps[index] = deps;
    hooks.pending.push(effect);
  },
  useRef: (initial: unknown) => {
    const index = hooks.refCalls++;
    hooks.refs[index] ??= { current: initial };
    return hooks.refs[index];
  },
}));

vi.mock("next/navigation", async (importOriginal) => ({
  ...(await importOriginal<typeof import("next/navigation")>()),
  usePathname: () => hooks.pathname,
}));

vi.mock("@vercel/analytics/next", () => ({ Analytics: () => null }));

const ORIGIN = "https://guthub.tw";
let replaceState: ReturnType<typeof vi.fn>;
let fetchMock: ReturnType<typeof vi.fn>;
const location = { href: "", origin: ORIGIN };

/** Renders SiteAnalytics at `href` (path `pathname`) and runs the effects that render queued. */
function visit(pathname: string, href = `${ORIGIN}${pathname}`): void {
  hooks.pathname = pathname;
  location.href = href;
  hooks.refCalls = 0;
  hooks.effectCalls = 0;
  hooks.deps = [];
  SiteAnalytics();
  expect(hooks.deps).toHaveLength(1);
  const pending = hooks.pending;
  hooks.pending = [];
  for (const effect of pending) effect();
}

function sent(): unknown[] {
  return fetchMock.mock.calls.map(([, init]) =>
    JSON.parse((init as RequestInit).body as string),
  );
}

beforeEach(() => {
  hooks.refs = [];
  hooks.lastDeps = [];
  hooks.pending = [];
  replaceState = vi.fn();
  fetchMock = vi.fn(() => Promise.resolve(new Response(null, { status: 204 })));
  vi.stubGlobal("window", { location, history: { replaceState } });
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("SiteAnalytics", () => {
  it("counts the landing view with its ?src= label and takes the label out of the address bar", () => {
    visit("/topics/mCRC", `${ORIGIN}/topics/mCRC?src=line&q=1#top`);
    expect(replaceState).toHaveBeenCalledTimes(1);
    expect(replaceState).toHaveBeenCalledWith(null, "", "/topics/mCRC?q=1#top");
    expect(sent()).toEqual([{ path: "/topics/mCRC", source: "line" }]);
  });

  it("keeps a path that starts with // on this site", () => {
    visit("//evil.com/x", `${ORIGIN}//evil.com/x?src=line`);
    expect(replaceState).toHaveBeenCalledWith(null, "", "/evil.com/x");
    // The count keeps the path as the page has it: only the address bar needs the single slash.
    expect(sent()).toEqual([{ path: "//evil.com/x", source: "line" }]);
  });

  it("runs the count with the pathname as its only dependency", () => {
    visit("/topics/mCRC");
    expect(hooks.deps).toEqual([["/topics/mCRC"]]);
  });

  it("does not count again when it renders again on the same pathname", () => {
    visit("/topics/mCRC", `${ORIGIN}/topics/mCRC?src=line`);
    visit("/topics/mCRC", `${ORIGIN}/topics/mCRC?src=line`);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(replaceState).toHaveBeenCalledTimes(1);
    expect(sent()).toEqual([{ path: "/topics/mCRC", source: "line" }]);
  });

  it("counts again with the new path when the pathname changes", () => {
    visit("/topics/mCRC");
    visit("/papers");
    expect(hooks.deps).toEqual([["/papers"]]);
    expect(sent()).toEqual([{ path: "/topics/mCRC" }, { path: "/papers" }]);
  });

  it("still counts the view when the address bar cannot be changed", () => {
    replaceState.mockImplementation(() => {
      throw new DOMException("blocked", "SecurityError");
    });
    expect(() =>
      visit("/topics/mCRC", `${ORIGIN}/topics/mCRC?src=line`),
    ).not.toThrow();
    expect(replaceState).toHaveBeenCalledTimes(1);
    expect(sent()).toEqual([{ path: "/topics/mCRC", source: "line" }]);
  });

  it("sends the label and changes the address bar only for the first view of a page load", () => {
    visit("/topics/mCRC", `${ORIGIN}/topics/mCRC?src=line`);
    // A client-side navigation: same instance, new pathname; the address still carries a label.
    visit("/papers", `${ORIGIN}/papers?src=line`);
    expect(replaceState).toHaveBeenCalledTimes(1);
    expect(sent()).toEqual([
      { path: "/topics/mCRC", source: "line" },
      { path: "/papers" },
    ]);
  });

  it("leaves the address bar alone when there is no ?src=", () => {
    visit("/topics/mCRC", `${ORIGIN}/topics/mCRC?q=1`);
    expect(replaceState).not.toHaveBeenCalled();
    expect(sent()).toEqual([{ path: "/topics/mCRC" }]);
  });
});
