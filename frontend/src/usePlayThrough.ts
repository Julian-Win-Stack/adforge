import { useEffect, useState, type RefObject } from "react";
import { playThrough } from "./playThrough";
import { isPreviewCopy, useAskAgain } from "./previewCopy";

/** How often a loading video checks how much has loaded. */
const TICK_MS = 250;
/** The loading speed is measured over about this much real time. */
const SPEED_WINDOW_MS = 2000;
/** A speed from less than this much real time is not known yet. */
const SPEED_MIN_MS = 1000;
/** A video that has not loaded anything more for this long plays anyway. */
const STALL_MS = 4000;
/** A press waits this long for a preview copy that isn't made yet; then the button is back. */
const MADE_WITHIN_MS = 180_000;
/** A video that runs dry while playing for longer than this waits again. */
const DRY_MS = 300;
/** A player whose browser paints no first picture shows its play button after this anyway
 * (iPhone Safari loads nothing before a press). */
const PICTURE_LATE_MS = 1000;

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

/** What a player shows while its video loads (spec #1413). */
export type PlayThroughState = {
  /** The video has played at least once; from then on the browser's own controls show. */
  started: boolean;
  /** A press waits for the video to be safe to play through, and it plays by itself then. */
  pending: boolean;
  /** Playing now will not run dry before the end. */
  safe: boolean;
  /** How much of what is needed to be safe has loaded, 0 to 1. */
  progress: number;
  /** Milliseconds the pending start has waited. */
  waited: number;
  /** How much of what was missing at the press has loaded since, 0 to 1. */
  lift: number;
  /** The player has a picture to show: its poster or the video's first frame. */
  pictured: boolean;
  /** The video itself is full screen, where the round button is not drawn. */
  fullscreen: boolean;
};

export type PlayThroughLook = PlayThroughState & {
  /** Whether the browser's own controls show: from the first start, and whenever the video
   * itself is full screen (the round button can't be pressed there). */
  controls: boolean;
  /** The round button's press: play (or wait to), or drop a pending start. */
  press: () => void;
};

const AT_REST: PlayThroughState = {
  started: false,
  pending: false,
  safe: false,
  progress: 0,
  waited: 0,
  lift: 0,
  pictured: false,
  fullscreen: false,
};

/** For each watched video, whether a start is waiting and the way to drop it. */
const pendings = new WeakMap<HTMLMediaElement, { waiting: () => boolean; drop: () => void }>();

/** Whether a start of this video waits until it can play through, for the page's record of its
 * plays: held like that it is paused, though nobody paused it. */
export function isPreparing(video: HTMLMediaElement): boolean {
  return pendings.get(video)?.waiting() ?? false;
}

/** Drops a video's pending start, for a control that takes the viewer away from it (Mark a
 * fix). A waiting video is already paused, so its `pause()` alone changes nothing. */
export function cancelPreparing(video: HTMLVideoElement | null) {
  if (video) pendings.get(video)?.drop();
}

/**
 * Watches a video from the moment it shows, and holds a press until the video can play to its
 * end without stopping to load; does the same if it runs dry in the middle (spec #1413). Every
 * way to start the video counts: the round button, its controls once shown, the keyboard, a
 * `play()` call or `autoPlay`. `source` is the video's address, so a new video is watched
 * afresh.
 */
export function usePlayThrough(
  video: RefObject<HTMLVideoElement | null>,
  source: string,
): PlayThroughLook {
  const [state, setState] = useState<PlayThroughState>(AT_REST);
  useAskAgain(video, source);

  useEffect(() => {
    const player = video.current;
    if (!player) return;
    let shown: PlayThroughState = AT_REST;
    let started = false;
    let pending = false;
    let pendingSince = 0;
    let progressAtPress = 0;
    let ringHigh = 0;
    let pictured = Boolean(player.getAttribute("poster"));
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

    function show(verdict: { safe: boolean; progress: number }) {
      // The ring never runs backwards on screen while the speed estimate settles; it starts
      // afresh only when a played video waits again.
      ringHigh = Math.max(ringHigh, verdict.progress);
      const lift =
        pending && progressAtPress < 1
          ? Math.min(1, Math.max(0, (verdict.progress - progressAtPress) / (1 - progressAtPress)))
          : 0;
      const next: PlayThroughState = {
        started,
        pending,
        safe: verdict.safe,
        progress: verdict.safe ? 1 : ringHigh,
        waited: pending ? Date.now() - pendingSince : 0,
        lift,
        pictured,
        fullscreen: document.fullscreenElement === player,
      };
      if (
        Object.entries(next).some(([key, value]) => shown[key as keyof PlayThroughState] !== value)
      ) {
        shown = next;
        setState(next);
      }
    }

    /** Before the first start the ring fills as the video loads by itself; while a start is
     * pending the video is checked until it is safe. */
    function needsTick(verdict: { safe: boolean }) {
      return pending || (!started && !verdict.safe && player!.preload === "auto");
    }

    function refresh() {
      const verdict = check();
      if (pending) {
        if (verdict.safe) return resume();
        if (isPreviewCopy(source) && player!.readyState === HTMLMediaElement.HAVE_NOTHING) {
          if (Date.now() - pendingSince >= MADE_WITHIN_MS) return stop();
          // The line isn't stalled: there is no file yet.
          lastGrowth = Date.now();
        } else if (Date.now() - lastGrowth >= STALL_MS) {
          letBrowser = true;
          return resume();
        }
      }
      show(verdict);
      if (needsTick(verdict)) {
        tick ??= setInterval(refresh, TICK_MS);
      } else {
        clearInterval(tick);
        tick = undefined;
      }
    }

    function stop() {
      pending = false;
      refresh();
    }

    function resume() {
      pending = false;
      started = true;
      refresh();
      // Chrome and iOS Safari count the viewer's earlier press, so this starts with sound.
      void player!.play()?.catch(() => undefined);
    }

    function wait(progress: number) {
      // A start that is already waiting keeps its time and its starting point.
      if (!pending) {
        if (started) ringHigh = 0;
        pendingSince = Date.now();
        progressAtPress = progress;
        lastGrowth = pendingSince;
        mostLoaded = totalLoaded(player!);
      }
      pending = true;
      // A pressed video shows that it is coming, picture or not.
      pictured = true;
      if (!player!.paused) {
        ownPause = true;
        player!.pause();
      }
      refresh();
    }

    function onPlay() {
      // A video that loads only when played (a chat clip) starts loading with the press.
      if (player!.getAttribute("preload") !== "auto") player!.setAttribute("preload", "auto");
      if (letBrowser) return;
      const verdict = check();
      if (!verdict.safe) return wait(verdict.progress);
      pending = false;
      started = true;
      refresh();
    }

    function onPause() {
      clearTimeout(dry);
      if (ownPause) {
        ownPause = false;
        return;
      }
      letBrowser = false;
      if (pending) stop();
    }

    function onWaiting() {
      if (pending || letBrowser || player!.paused) return;
      clearTimeout(dry);
      dry = setTimeout(() => {
        if (player!.paused || player!.readyState >= HTMLMediaElement.HAVE_FUTURE_DATA) return;
        const verdict = check();
        if (!verdict.safe) wait(verdict.progress);
      }, DRY_MS);
    }

    function onPlaying() {
      clearTimeout(dry);
    }

    function onEnded() {
      letBrowser = false;
    }

    function onPicture() {
      if (pictured) return;
      pictured = true;
      refresh();
    }

    pendings.set(player, {
      waiting: () => pending,
      drop: () => {
        if (pending) stop();
      },
    });
    if (player.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA) pictured = true;
    document.addEventListener("fullscreenchange", refresh);
    const late = setTimeout(onPicture, PICTURE_LATE_MS);
    const listeners: [string, () => void][] = [
      ["play", onPlay],
      ["pause", onPause],
      ["waiting", onWaiting],
      ["playing", onPlaying],
      ["progress", refresh],
      ["durationchange", refresh],
      ["loadeddata", onPicture],
      ["ended", onEnded],
    ];
    for (const [name, listener] of listeners) player.addEventListener(name, listener);
    // `autoPlay` counts as a press: the button shows waiting at once, before the browser starts.
    if (player.autoplay && !player.paused) onPlay();
    else if (player.autoplay) {
      const verdict = check();
      if (!verdict.safe) wait(verdict.progress);
    }
    refresh();
    return () => {
      for (const [name, listener] of listeners) player.removeEventListener(name, listener);
      document.removeEventListener("fullscreenchange", refresh);
      clearInterval(tick);
      clearTimeout(dry);
      clearTimeout(late);
      pendings.delete(player);
      samples = [];
      setState(AT_REST);
    };
  }, [video, source]);

  return {
    ...state,
    controls: state.started || state.fullscreen,
    press: () => {
      const player = video.current;
      if (!player) return;
      if (state.pending) cancelPreparing(player);
      else {
        // A video that failed to load plays only once it is asked for again.
        if (player.error) player.load();
        void player.play()?.catch(() => undefined);
      }
    },
  };
}
