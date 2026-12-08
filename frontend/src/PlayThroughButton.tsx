import { useEffect, useRef, useState, type CSSProperties } from "react";
import type { PlayThroughLook } from "./usePlayThrough";

/** The button's size on a big player; it scales down with a smaller one. */
const FULL = 96;
/** It never gets smaller than this. */
const SMALLEST = 48;
/** "Starting…" or "Loading…" shows only once a pending start has waited this long. */
const WORDS_AFTER_MS = 2000;

/** How the video's own picture looks while it waits to start (spec #1413): dimmed a little
 * under the button, then brightening and slowly pushing in once pressed. */
export function pictureLook(look: PlayThroughLook): { className: string; style: CSSProperties } {
  const classes = ["play-through-picture"];
  if (!look.pictured) classes.push("play-through-blank");
  if (look.started) return { className: classes.join(" "), style: {} };
  if (!look.pending) {
    return {
      className: classes.join(" "),
      style: look.pictured ? { filter: "brightness(0.84)" } : {},
    };
  }
  const push = 1 + 0.045 * (1 - Math.exp(-look.waited / 3500));
  return {
    className: [...classes, "play-through-waiting"].join(" "),
    style: {
      filter: `brightness(${(0.84 + 0.16 * look.lift).toFixed(3)})`,
      transform: `scale(${push.toFixed(4)})`,
    },
  };
}

/** The round play button over a video that has not started, or that waits to carry on. Its
 * ring fills as the video gets closer to playing through without stopping (spec #1413). */
export function PlayThroughButton({ look }: { look: PlayThroughLook }) {
  const place = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState(FULL);

  useEffect(() => {
    const element = place.current;
    if (!element || typeof ResizeObserver === "undefined") return;
    const watcher = new ResizeObserver(([entry]) => {
      const { width, height } = entry.contentRect;
      setSize(Math.max(SMALLEST, Math.min(FULL, Math.min(width, height) / 4)));
    });
    watcher.observe(element);
    return () => watcher.disconnect();
    // The place appears with the picture.
  }, [look.pictured]);

  if (!look.pictured) return null;
  const showing = !look.started || look.pending;
  const fill = Math.pow(Math.min(1, Math.max(0, look.progress)), 1.25);
  const words =
    look.pending && look.waited >= WORDS_AFTER_MS
      ? look.started
        ? "Loading…"
        : "Starting…"
      : null;
  const face = (
    <>
      <svg
        className="video-play-ring"
        viewBox="0 0 96 96"
        aria-hidden="true"
        data-done={look.safe && !look.pending ? "true" : undefined}
      >
        <circle className="video-play-track" cx="48" cy="48" r="45.5" />
        <circle
          className="video-play-fill"
          cx="48"
          cy="48"
          r="45.5"
          pathLength={100}
          strokeDasharray="100"
          strokeDashoffset={(100 * (1 - fill)).toFixed(2)}
          transform="rotate(-90 48 48)"
          data-progress={look.progress.toFixed(3)}
        />
      </svg>
      <span className="video-play-disc" aria-hidden="true">
        <svg width="26" height="26" viewBox="0 0 26 26" aria-hidden="true">
          <path
            d="M6 3.6v18.8a1.2 1.2 0 0 0 1.83 1.02l15.2-9.4a1.2 1.2 0 0 0 0-2.04L7.83 2.58A1.2 1.2 0 0 0 6 3.6z"
            fill="currentColor"
          />
        </svg>
      </span>
    </>
  );
  const scale = { "--play-scale": (size / FULL).toFixed(3) } as CSSProperties;

  return (
    <div className="video-play-place" ref={place} style={scale}>
      {showing ? (
        <button
          type="button"
          className="video-play"
          aria-label="Play video"
          data-state={look.pending ? "waiting" : "rest"}
          onClick={look.press}
        >
          {face}
        </button>
      ) : (
        <span className="video-play" data-state="gone" aria-hidden="true">
          {face}
        </span>
      )}
      {words && (
        <span className="video-play-words" role="status">
          {words}
        </span>
      )}
    </div>
  );
}
