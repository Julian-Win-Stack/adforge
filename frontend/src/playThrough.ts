/** When a video may start and play to its end without stopping to load (spec #1413). */

/** A margin on the measured loading speed, for a line that slows down. */
const MARGIN = 0.8;
/** Seconds that must be loaded ahead on a line faster than the video. */
const FAST_AHEAD = 2;

export type PlayThrough = {
  /** True when playing now will not run dry before the end. */
  safe: boolean;
  /** How much of what is needed has loaded, 0 to 1. */
  progress: number;
};

/**
 * `duration` is the video's length, `time` the play position, `loadedTo` the end of the loaded
 * stretch that holds `time` (0 when none holds it), `speed` the loading speed in seconds of video
 * per second of real time, or null before it is known. All in seconds.
 */
export function playThrough({
  duration,
  time,
  loadedTo,
  speed,
}: {
  duration: number;
  time: number;
  loadedTo: number;
  speed: number | null;
}): PlayThrough {
  const ahead = Math.max(0, loadedTo - time);
  const left = Math.max(0, duration - time);
  // Loaded to within a second of the end: nothing more needs to arrive.
  const toEnd = Math.max(0, left - 1);
  let need = toEnd;
  if (speed !== null && speed > 0) {
    const kept = MARGIN * speed;
    need = Math.min(need, kept >= 1 ? FAST_AHEAD : left * (1 - kept));
  }
  if (loadedTo >= duration - 1 || ahead >= need) return { safe: true, progress: 1 };
  return { safe: false, progress: need > 0 ? Math.min(1, ahead / need) : 1 };
}
