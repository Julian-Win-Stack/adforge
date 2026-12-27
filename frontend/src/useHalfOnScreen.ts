import { useEffect, useRef, type RefObject } from "react";

/** Every tenth, so one taller than the screen is heard from as more of it comes on. */
export const HALF_STEPS = [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1];

/** Half of it is on screen, or, for one taller than the screen, it fills half the screen. */
export function halfOn(entry: IntersectionObserverEntry): boolean {
  if (!entry.isIntersecting) return false;
  const screen = entry.rootBounds?.height ?? 0;
  return (
    entry.intersectionRatio >= 0.5 || (screen > 0 && entry.intersectionRect.height >= screen / 2)
  );
}

/** While `watching`, calls `seen` when at least half of `element` is on screen. It may call it
 * again each time that happens. */
export function useHalfOnScreen(
  element: RefObject<HTMLElement | null>,
  watching: boolean,
  seen: () => void,
) {
  const latest = useRef(seen);
  useEffect(() => {
    latest.current = seen;
  });

  useEffect(() => {
    const target = element.current;
    if (!watching || !target || typeof IntersectionObserver === "undefined") return;
    const watcher = new IntersectionObserver(
      (entries) => {
        if (entries.some(halfOn)) latest.current();
      },
      { threshold: HALF_STEPS },
    );
    watcher.observe(target);
    return () => watcher.disconnect();
  }, [element, watching]);
}
