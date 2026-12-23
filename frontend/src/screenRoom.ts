import { useCallback, useSyncExternalStore } from "react";

/** Zooming in narrows the window the same way a smaller window does, so these are also what a
 * zoomed-in page gets. */

/** Room for one thing only: the chat list and the right panel each cover the chat, and show
 * only when asked for (styles.css says the same). */
export const NARROW = "(max-width: 720px)";

/** Room for the chat and a right panel, but not the chat list beside them. */
export const TIGHT = "(max-width: 1039.98px)";

/** Room for one right panel, the ads or the staff notes, not both. */
export const ONE_PANEL = "(max-width: 1099.98px)";

export function screenIs(query: string): boolean {
  return window.matchMedia?.(query).matches ?? false;
}

/** `screenIs`, kept up as the window is resized or zoomed. */
export function useScreenIs(query: string): boolean {
  const listen = useCallback(
    (changed: () => void) => {
      const list = window.matchMedia?.(query);
      list?.addEventListener?.("change", changed);
      return () => list?.removeEventListener?.("change", changed);
    },
    [query],
  );
  return useSyncExternalStore(listen, () => screenIs(query));
}
