import { useEffect, useRef, useState, type RefObject } from "react";

/** How far outside the screen a video still counts as near it: about one screen. */
const NEAR = "100% 0px";

/** The box the element scrolls in (the chat, the ads panel), or null for the page. A margin
 * only looks ahead inside the observer's root: with the page as root, the scrolling box
 * cuts the element off first and the margin does nothing. */
function scrollBox(element: Element): Element | null {
  for (let box = element.parentElement; box; box = box.parentElement) {
    const { overflowY } = getComputedStyle(box);
    if (overflowY === "auto" || overflowY === "scroll") return box;
  }
  return null;
}

/** The `preload` for a video that shows its first frame because no picture of it exists:
 * "none" until it is on screen or close to it, then "metadata" for good. A chat holds many
 * of these; loading them all when the chat opens takes the speed the watched video needs
 * (spec #1404). Where the browser has no IntersectionObserver it loads at once, as before. */
export function usePreloadWhenNear(video: RefObject<HTMLVideoElement | null>): "none" | "metadata" {
  const [near, setNear] = useState(() => typeof IntersectionObserver === "undefined");
  const watching = useRef<{ element: Element; watcher: IntersectionObserver } | null>(null);
  // Runs after every render: the video may appear later (a picture that goes away).
  useEffect(() => {
    const element = near ? null : video.current;
    if (watching.current?.element === element) return;
    watching.current?.watcher.disconnect();
    watching.current = null;
    if (!element) return;
    const watcher = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) setNear(true);
      },
      { root: scrollBox(element), rootMargin: NEAR },
    );
    watcher.observe(element);
    watching.current = { element, watcher };
  });
  useEffect(
    () => () => {
      watching.current?.watcher.disconnect();
      watching.current = null;
    },
    [],
  );
  return near ? "metadata" : "none";
}
