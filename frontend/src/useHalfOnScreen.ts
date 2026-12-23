import { useEffect, useRef, type RefObject } from "react";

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
        if (entries.some((entry) => entry.isIntersecting && entry.intersectionRatio >= 0.5))
          latest.current();
      },
      { threshold: 0.5 },
    );
    watcher.observe(target);
    return () => watcher.disconnect();
  }, [element, watching]);
}
