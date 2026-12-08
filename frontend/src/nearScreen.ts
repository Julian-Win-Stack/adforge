import { useEffect, useState, type RefObject } from "react";

/** How far outside the screen a video still counts as near it: about one screen. */
const NEAR = "100% 0px";

/** The `preload` for a video that shows its first frame because no picture of it exists:
 * "none" until it is on screen or close to it, then "metadata" for good. A chat holds many
 * of these; loading them all when the chat opens takes the speed the watched video needs
 * (spec #1404). Where the browser has no IntersectionObserver it loads at once, as before. */
export function usePreloadWhenNear(video: RefObject<HTMLVideoElement | null>): "none" | "metadata" {
  const [near, setNear] = useState(() => typeof IntersectionObserver === "undefined");
  useEffect(() => {
    const element = video.current;
    if (near || !element) return;
    const watcher = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) setNear(true);
      },
      { rootMargin: NEAR },
    );
    watcher.observe(element);
    return () => watcher.disconnect();
  }, [near, video]);
  return near ? "metadata" : "none";
}
