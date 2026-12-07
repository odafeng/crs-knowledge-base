"use client";

import { useSyncExternalStore } from "react";
import { taipeiToday } from "./today";

const noSubscription = () => () => {};

/**
 * The reader's Taipei date (#402). Public pages are cached by ISR, so the date they were rendered on can be a day
 * old by the time someone reads them; the server's date is used for the first paint, then the browser's.
 */
export function useTaipeiToday(rendered: string): string {
  return useSyncExternalStore(
    noSubscription,
    () => taipeiToday(),
    () => rendered,
  );
}
