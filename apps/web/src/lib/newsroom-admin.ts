// What the Newsroom's checks stopped (ADR-0048). Nothing on this list waits for approval (ADR-0034); it shows what did
// not go out and why. Title, URL and reason come from outside the site and are only ever shown as text.
import type { components } from "./api.generated";

export type GateFailure = components["schemas"]["NewsroomGateFailure"];
export type GateRoute = GateFailure["route"];

const ROUTE_LABELS: Record<GateRoute, string> = {
  editorial_reject: "來源或草稿未通過",
  classification_hold: "專科分類待定",
  gate_hold: "事實查核未通過",
  gate_reject: "安全檢查擋下",
};

export function routeLabel(route: GateRoute): string {
  return ROUTE_LABELS[route];
}

/** Counts per route for the summary line, in the order the labels are listed. */
export function countByRoute(
  items: Pick<GateFailure, "route">[],
): { route: GateRoute; label: string; count: number }[] {
  return (Object.keys(ROUTE_LABELS) as GateRoute[])
    .map((route) => ({
      route,
      label: ROUTE_LABELS[route],
      count: items.filter((item) => item.route === route).length,
    }))
    .filter((entry) => entry.count > 0);
}
