import { useEffect, useRef, useState, type RefObject } from "react";

/** A pause counts once it lasted this long: dragging the video's own time bar pauses it too. */
const SETTLE_MS = 400;

/** A second press this soon, this close to the one that paused, was meant for the video. */
const SECOND_PRESS_MS = 3000;
const SAME_SPOT_PX = 12;
const POINTS = ["pointermove", "pointerdown", "pointerup", "gotpointercapture"] as const;

/** While `shrunk`, a press on the spot the pointer was at when the video shrank calls `press`
 * and nothing else: the page moved under a viewer who pressed again to play on, and an answer
 * or Download may be there now. A pointer left on the feedback box, which stays while the video
 * plays, was not on the video. */
export function useSecondPress(shrunk: boolean, press: () => void) {
  const point = useRef<{ x: number; y: number; on: EventTarget | null } | null>(null);
  const latest = useRef(press);
  useEffect(() => {
    latest.current = press;
  });

  useEffect(() => {
    const follow = (event: PointerEvent) => {
      point.current = { x: event.clientX, y: event.clientY, on: event.target };
    };
    for (const name of POINTS) window.addEventListener(name, follow, true);
    return () => {
      for (const name of POINTS) window.removeEventListener(name, follow, true);
    };
  }, []);

  useEffect(() => {
    const spot = point.current;
    if (!shrunk || !spot) return;
    if (spot.on instanceof Element && spot.on.closest(".watch-question-place")) return;
    const since = Date.now();
    const onClick = (event: MouseEvent) => {
      // A key's click has no place on the page.
      if (event.detail === 0 || Date.now() - since > SECOND_PRESS_MS) return;
      if (Math.hypot(event.clientX - spot.x, event.clientY - spot.y) > SAME_SPOT_PX) return;
      event.preventDefault();
      event.stopImmediatePropagation();
      latest.current();
    };
    window.addEventListener("click", onClick, true);
    return () => window.removeEventListener("click", onClick, true);
  }, [shrunk]);
}

/** Whether the viewer paused the video or it ended, and it has not played since. A pause while
 * a finger or the mouse is still down on the page, or while the viewer looks for a place in
 * the video, waits until that is over. `source` is the video's address. */
export function useResting(video: RefObject<HTMLVideoElement | null>, source: string): boolean {
  const [resting, setResting] = useState(false);

  useEffect(() => {
    const player = video.current;
    if (!player) return;
    let settle: ReturnType<typeof setTimeout> | undefined;
    let held = false;
    let paused = false;

    function wait() {
      clearTimeout(settle);
      if (paused && !held) settle = setTimeout(() => setResting(true), SETTLE_MS);
    }
    function onPause() {
      paused = true;
      wait();
    }
    function onPlay() {
      paused = false;
      clearTimeout(settle);
      setResting(false);
    }
    function onDown() {
      held = true;
      clearTimeout(settle);
    }
    function onUp() {
      held = false;
      wait();
    }

    const onPlayer: [string, () => void][] = [
      ["pause", onPause],
      ["ended", onPause],
      ["seeking", wait],
      ["seeked", wait],
      ["play", onPlay],
    ];
    // Chrome hides a press on its time bar from the page, but not that the bar holds the pointer.
    const onPage: [string, () => void][] = [
      ["pointerdown", onDown],
      ["pointerup", onUp],
      ["pointercancel", onUp],
      ["gotpointercapture", onDown],
      ["lostpointercapture", onUp],
    ];
    for (const [name, listener] of onPlayer) player.addEventListener(name, listener);
    for (const [name, listener] of onPage) window.addEventListener(name, listener, true);
    return () => {
      clearTimeout(settle);
      for (const [name, listener] of onPlayer) player.removeEventListener(name, listener);
      for (const [name, listener] of onPage) window.removeEventListener(name, listener, true);
      setResting(false);
    };
  }, [video, source]);

  return resting;
}
