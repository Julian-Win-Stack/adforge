import { useEffect, useState, type RefObject } from "react";

/** A pause counts once it lasted this long: dragging the video's own time bar pauses it too. */
const SETTLE_MS = 400;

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
