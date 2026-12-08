import { useCallback, useEffect, useRef, useState, type RefObject } from "react";
import { playThrough } from "./playThrough";

/** How often a preparing video checks how much has loaded. */
const TICK_MS = 250;
/** The loading speed is measured over about this much real time. */
const SPEED_WINDOW_MS = 2000;
/** A speed from less than this much real time is not known yet. */
const SPEED_MIN_MS = 1000;
/** A video that has not loaded anything more for this long plays anyway. */
const STALL_MS = 4000;
/** A video that runs dry while playing for longer than this is prepared again. */
const DRY_MS = 300;

/** Seconds of the video loaded in all. Its growth is the loading speed, wherever the viewer
 * has seeked to. */
function totalLoaded(video: HTMLVideoElement): number {
  let total = 0;
  for (let index = 0; index < video.buffered.length; index++)
    total += video.buffered.end(index) - video.buffered.start(index);
  return total;
}

/** The end of the loaded stretch that holds the play position, or 0 when none does. */
function loadedTo(video: HTMLVideoElement): number {
  const time = video.currentTime;
  for (let index = 0; index < video.buffered.length; index++) {
    const start = video.buffered.start(index);
    const end = video.buffered.end(index);
    if (start <= time + 0.05 && end >= time) return end;
  }
  return 0;
}

export type Preparing = {
  /** True while the video waits to be safe to play through; show `PreparingVideo`. */
  preparing: boolean;
  /** How much of what is needed has loaded, 0 to 1. */
  progress: number;
  /** Drop a pending start, for a caller that takes the viewer away from the video. */
  cancel: () => void;
};

/**
 * Holds a pressed play until the video can play to its end without stopping to load, and does
 * the same if it runs dry in the middle (spec #1413). Every way to start the video counts: its
 * controls, the keyboard, a `play()` call or `autoPlay`. `source` is the video's address, so a
 * new video is watched afresh.
 */
export function usePlayThrough(
  video: RefObject<HTMLVideoElement | null>,
  source: string,
): Preparing {
  const [state, setState] = useState({ preparing: false, progress: 0 });
  const cancelRef = useRef<() => void>(() => undefined);

  useEffect(() => {
    const player = video.current;
    if (!player) return;
    let preparing = false;
    // Set while this hook pauses the video, so the pause it causes is not the viewer's.
    let ownPause = false;
    // Set after a stall: the browser plays as it would without this hook until the next pause.
    let letBrowser = false;
    let samples: { at: number; loaded: number }[] = [];
    let lastGrowth = Date.now();
    let mostLoaded = totalLoaded(player);
    let tick: ReturnType<typeof setInterval> | undefined;
    let dry: ReturnType<typeof setTimeout> | undefined;

    function sample() {
      const at = Date.now();
      const loaded = totalLoaded(player!);
      if (loaded > mostLoaded + 0.01) {
        mostLoaded = loaded;
        lastGrowth = at;
      }
      samples.push({ at, loaded });
      while (samples.length > 1 && samples[1].at <= at - SPEED_WINDOW_MS) samples.shift();
    }

    function speed(): number | null {
      const first = samples[0];
      const last = samples.at(-1);
      if (!first || !last || last.at - first.at < SPEED_MIN_MS) return null;
      return Math.max(0, last.loaded - first.loaded) / ((last.at - first.at) / 1000);
    }

    function check() {
      sample();
      const duration = player!.duration;
      if (!Number.isFinite(duration) || duration <= 0) return { safe: false, progress: 0 };
      return playThrough({
        duration,
        time: player!.currentTime,
        loadedTo: loadedTo(player!),
        speed: speed(),
      });
    }

    function stop() {
      preparing = false;
      clearInterval(tick);
      tick = undefined;
      setState({ preparing: false, progress: 0 });
    }

    function resume() {
      stop();
      player!.play()?.catch((error: unknown) => {
        // A browser that does not count the earlier press for a start with sound still
        // allows one without; the sound comes back as soon as it plays.
        if (!(error instanceof DOMException) || error.name !== "NotAllowedError") return;
        player!.muted = true;
        void player!
          .play()
          ?.then(() => {
            player!.muted = false;
          })
          .catch(() => {
            player!.muted = false;
          });
      });
    }

    function prepare(progress: number) {
      preparing = true;
      lastGrowth = Date.now();
      mostLoaded = totalLoaded(player!);
      setState({ preparing: true, progress });
      if (!player!.paused) {
        ownPause = true;
        player!.pause();
      }
      clearInterval(tick);
      tick = setInterval(() => {
        const now = check();
        if (now.safe) return resume();
        if (Date.now() - lastGrowth >= STALL_MS) {
          letBrowser = true;
          return resume();
        }
        setState({ preparing: true, progress: now.progress });
      }, TICK_MS);
    }

    function onPlay() {
      // A video that loads only when played (a chat clip) starts loading with the press.
      if (player!.preload !== "auto") player!.preload = "auto";
      if (letBrowser) return;
      const now = check();
      if (!now.safe) prepare(now.progress);
      else if (preparing) stop();
    }

    function onPause() {
      clearTimeout(dry);
      if (ownPause) {
        ownPause = false;
        return;
      }
      letBrowser = false;
      if (preparing) stop();
    }

    function onWaiting() {
      if (preparing || letBrowser || player!.paused) return;
      clearTimeout(dry);
      dry = setTimeout(() => {
        if (player!.paused || player!.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA) return;
        const now = check();
        if (!now.safe) prepare(now.progress);
      }, DRY_MS);
    }

    function onPlaying() {
      clearTimeout(dry);
    }

    function onEnded() {
      letBrowser = false;
    }

    cancelRef.current = () => {
      if (preparing) stop();
    };
    sample();
    const listeners: [string, () => void][] = [
      ["play", onPlay],
      ["pause", onPause],
      ["waiting", onWaiting],
      ["playing", onPlaying],
      ["progress", sample],
      ["ended", onEnded],
    ];
    for (const [name, listener] of listeners) player.addEventListener(name, listener);
    return () => {
      for (const [name, listener] of listeners) player.removeEventListener(name, listener);
      clearInterval(tick);
      clearTimeout(dry);
      cancelRef.current = () => undefined;
      samples = [];
      if (preparing) setState({ preparing: false, progress: 0 });
    };
  }, [video, source]);

  const cancel = useCallback(() => cancelRef.current(), []);
  return { ...state, cancel };
}
