import { describe, expect, it } from "vitest";
import { countByRoute, routeLabel } from "./newsroom-admin";

describe("routeLabel", () => {
  it("names every check that can stop a candidate", () => {
    expect(routeLabel("gate_hold")).toBe("事實查核未通過");
    expect(routeLabel("gate_reject")).toBe("安全檢查擋下");
    expect(routeLabel("classification_hold")).toBe("專科分類待定");
    expect(routeLabel("editorial_reject")).toBe("來源或草稿未通過");
  });
});

describe("countByRoute", () => {
  it("counts each route and leaves out the empty ones", () => {
    expect(
      countByRoute([
        { route: "gate_hold" },
        { route: "editorial_reject" },
        { route: "gate_hold" },
      ]),
    ).toEqual([
      { route: "editorial_reject", label: "來源或草稿未通過", count: 1 },
      { route: "gate_hold", label: "事實查核未通過", count: 2 },
    ]);
    expect(countByRoute([])).toEqual([]);
  });
});
