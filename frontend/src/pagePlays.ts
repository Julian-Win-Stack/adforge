/** Every play of a video or a sound, as it really went (spec #2138, "Plays"): how long it really
 * played, how far it got, how long it kept them waiting, and how it stopped. Page-wide listeners
 * do it all, so no player has to tell anything. `pageSeen.ts` starts it and sends its rows.
 *
 * One play is one stretch of one file in one player: until it ends, stays paused for a minute,
 * its player is given another file or leaves the page, or the page goes. */

import { withRealAddresses } from "./copyAddresses";
import { pageId } from "./lastTouch";
import { areaOf, cut, NAME_LIMIT, thingOf } from "./pageNames";
import { FOUNDER_VIDEO, queue, swallow } from "./pageSeen";
import { isPreparing } from "./usePlayThrough";

/** How often the plays going are looked at: a player that leaves the page, a waiting start that
 * is dropped and a new file all come with no event of their own. */
const LOOK_MS = 250;
/** How often a play going is told again. */
const TELL_MS = 5_000;
/** Paused this long, the play is over: playing on is a new one. */
const PAUSED_OVER_MS = 60_000;
/** Moves of one drag along the video come within this of each other, and are one seek. */
const ONE_DRAG_MS = 1_000;
/** A start this soon after a press is the press's. */
const PRESS_MS = 1_000;
/** A longer gap between two looks (a computer asleep) is no time spent waiting. */
const MOST_GAP_MS = 2_000;
/** A video that moved this many seconds has really started, not only been held at its start. */
const MOVED = 0.1;

type Play = {
  id: string;
  video: string;
  area: string;
  thing: string;
  began: number;
  auto: boolean;
  /** `waiting` before its first moving frame, `stalled` when it stops to load after that. */
  phase: "waiting" | "playing" | "stalled" | "paused";
  /** When it was last looked at, and where the video was then. */
  clock: number;
  time: number;
  from: number;
  furthest: number;
  length: number;
  started: boolean;
  ended: boolean;
  watched: number;
  starts: number;
  pauses: number;
  seeks: number;
  back: number;
  /** Milliseconds. */
  waited: number;
  stalled: number;
  sound: boolean;
  fullscreen: boolean;
  rate: number;
  pausedAt: number;
  /** The browser paused it because the page was hidden: nobody pressed pause. */
  leftPaused: boolean;
  drag: { at: number; from: number; back: boolean } | null;
  /** When it was last told, and whether it had started and how it had stopped then. */
  told: number;
  toldStarted: boolean;
  toldStopped: string;
};

type PhoneVideo = HTMLMediaElement & { webkitDisplayingFullscreen?: boolean };

const plays = new Map<HTMLMediaElement, Play>();
/** The last file each player played: starting that one again is somebody's doing. */
const playedLast = new WeakMap<HTMLMediaElement, string>();
/** Files already reported as failing to load this page load. */
const failed = new Set<string>();
let looking: ReturnType<typeof setInterval> | null = null;
let lastPress = -Infinity;

/** The address on this site, when it is a file of ours (`/media/` or `/shared/`). */
export function ownPath(raw: string | null | undefined): string | null {
  if (!raw) return null;
  let path = withRealAddresses(raw);
  try {
    const url = new URL(path, window.location.href);
    if (url.origin === window.location.origin) path = url.pathname;
  } catch {
    // Kept as written.
  }
  return path.startsWith("/media/") || path.startsWith("/shared/") ? path : null;
}

/** The real address of the file a player holds, also when it plays a saved `blob:` copy. */
export function ownFile(player: HTMLMediaElement): string | null {
  // Julian's own video in the offer's box is no ad: its looks say how far it played.
  if (player.hasAttribute(FOUNDER_VIDEO)) return null;
  return ownPath(
    player.getAttribute("data-video") ||
      // Before `currentSrc`, which still names the old file for a moment after a change.
      player.getAttribute("src") ||
      player.currentSrc ||
      player.querySelector("source")?.src,
  );
}

function tenths(value: number): number | null {
  return Number.isFinite(value) ? Math.round(value * 10) / 10 : null;
}

function hidden(): boolean {
  return document.visibilityState === "hidden";
}

/** How the play stands: blank while it plays, or waits to. */
function stoppedNow(play: Play): string {
  if (play.phase === "paused") return play.leftPaused ? "left" : "paused";
  return hidden() ? "left" : "";
}

function tell(play: Play, now: number, stopped = stoppedNow(play)) {
  play.told = now;
  play.toldStarted = play.started;
  play.toldStopped = stopped;
  queue(
    {
      kind: "play",
      id: play.id,
      video: play.video,
      area: play.area,
      thing: play.thing,
      from: tenths(play.from),
      furthest: tenths(play.furthest),
      length: tenths(play.length),
      ended: play.ended,
      started: play.started,
      auto: play.auto,
      watched: tenths(play.watched),
      starts: play.starts,
      pauses: play.pauses,
      seeks: play.seeks,
      back: play.back,
      waited: tenths(play.waited / 1000),
      stalled: tenths(play.stalled / 1000),
      sound: play.sound,
      fullscreen: play.fullscreen,
      ...(play.rate !== 1 && { rate: play.rate }),
      stopped,
    },
    play.began,
  );
}

function begin(player: HTMLMediaElement, now: number) {
  const video = ownFile(player);
  if (video === null) return;
  const from = player.currentTime || 0;
  const pressed = now - lastPress <= PRESS_MS;
  const play: Play = {
    id: pageId(),
    video,
    area: cut(areaOf(player), NAME_LIMIT),
    thing: thingOf(player),
    began: now,
    // The browser's own controls may keep a press to themselves, so a player that shows them
    // starts by itself only when it is told to.
    auto: !pressed && playedLast.get(player) !== video && (player.autoplay || !player.controls),
    phase: "waiting",
    clock: now,
    time: from,
    from,
    furthest: from,
    length: player.duration,
    started: false,
    ended: false,
    watched: 0,
    starts: 1,
    pauses: 0,
    seeks: 0,
    back: 0,
    waited: 0,
    stalled: 0,
    sound: false,
    fullscreen: false,
    rate: 1,
    pausedAt: 0,
    leftPaused: false,
    drag: null,
    told: now,
    toldStarted: false,
    toldStopped: "",
  };
  playedLast.set(player, video);
  plays.set(player, play);
  lookFullscreen(player, play);
  tell(play, now);
  looking ??= setInterval(swallow(lookAtAll), LOOK_MS);
}

function over(player: HTMLMediaElement, play: Play, now: number, stopped: string) {
  plays.delete(player);
  tell(play, now, stopped);
}

/** Counts what passed since the last look: the time it kept them waiting, and the seconds of
 * video that really played. A seek is no playing. */
function advance(player: HTMLMediaElement, play: Play, now: number) {
  const passed = Math.min(Math.max(0, now - play.clock), MOST_GAP_MS);
  play.clock = now;
  if (play.phase === "waiting") play.waited += passed;
  else if (play.phase === "stalled") play.stalled += passed;
  if (Number.isFinite(player.duration)) play.length = player.duration;
  if (player.seeking) return;
  const time = player.currentTime || 0;
  const moved = time - play.time;
  play.furthest = Math.max(play.furthest, time);
  if (play.phase === "paused") {
    play.time = time;
    return;
  }
  if (!play.started) {
    if (player.paused) {
      // Held until it can play through: a place given in the address is no playing.
      play.time = play.from = time;
      return;
    }
    // Its first moments may still be the hold's: they count once it moved for real.
    if (moved < MOVED) return;
    play.started = true;
  }
  play.time = time;
  if (moved <= 0) return;
  const rate = player.playbackRate || 1;
  const moving = (moved * 1000) / rate;
  if (play.phase === "waiting") play.waited = Math.max(0, play.waited - moving);
  else if (play.phase === "stalled") play.stalled = Math.max(0, play.stalled - moving);
  play.phase = "playing";
  play.watched += moved;
  if (rate !== 1) play.rate = rate;
  if (!player.muted && player.volume > 0) play.sound = true;
}

function lookFullscreen(player: HTMLMediaElement, play: Play) {
  const native = (player as PhoneVideo).webkitDisplayingFullscreen;
  if (native || document.fullscreenElement?.contains(player)) play.fullscreen = true;
}

function pause(play: Play, now: number) {
  play.phase = "paused";
  play.pausedAt = now;
  play.leftPaused = hidden();
  // A start dropped while it still waited is no pause of a video that played.
  if (play.started && !play.leftPaused) play.pauses += 1;
  tell(play, now);
}

/** Whether a player that stands still is still on its way to playing. */
function coming(player: HTMLMediaElement, play: Play): boolean {
  if (!player.paused || player.ended || isPreparing(player)) return true;
  return (
    player.autoplay &&
    !play.started &&
    !player.error &&
    player.readyState < HTMLMediaElement.HAVE_ENOUGH_DATA
  );
}

/** Looks at one play going. Ends it when its player left or holds another file. */
function look(player: HTMLMediaElement, play: Play, now: number) {
  // A player given another file already stands at that one's start: only what was known counts.
  if (ownFile(player) !== play.video) return over(player, play, now, "switched");
  advance(player, play, now);
  if (!player.isConnected) return over(player, play, now, "switched");
  lookFullscreen(player, play);
  if (play.phase === "paused") {
    if (now - play.pausedAt >= PAUSED_OVER_MS) over(player, play, now, stoppedNow(play));
    return;
  }
  // It can't go on: the failed load has its own row.
  if (player.error && !isPreparing(player)) return over(player, play, now, stoppedNow(play));
  if (!coming(player, play)) return pause(play, now);
  const changed = play.toldStarted !== play.started || play.toldStopped !== stoppedNow(play);
  if (changed || now - play.told >= TELL_MS) tell(play, now);
}

function lookAtAll() {
  const now = Date.now();
  // One player that fails keeps none of the others from being told.
  plays.forEach(swallow((play, player) => look(player, play, now)));
  if (plays.size === 0 && looking !== null) {
    clearInterval(looking);
    looking = null;
  }
}

function seek(player: HTMLMediaElement, play: Play, now: number) {
  advance(player, play, now);
  const to = player.currentTime || 0;
  if (!play.started) {
    play.time = play.from = to;
    return;
  }
  if (!play.drag || now - play.drag.at > ONE_DRAG_MS) {
    play.drag = { at: now, from: play.time, back: false };
    play.seeks += 1;
  }
  play.drag.at = now;
  if (to < play.drag.from && !play.drag.back) {
    play.drag.back = true;
    play.back += 1;
  }
  play.time = to;
  play.furthest = Math.max(play.furthest, to);
}

function onMedia(event: Event) {
  const player = event.target;
  if (!(player instanceof HTMLMediaElement)) return;
  const now = Date.now();
  let play = plays.get(player);
  if (play && ownFile(player) !== play.video) {
    over(player, play, now, "switched");
    play = undefined;
  }
  if (event.type === "loadstart") {
    // A player that starts by itself is on its way from here: it plays once enough has loaded.
    if (!play && player.autoplay && playedLast.get(player) !== ownFile(player)) begin(player, now);
    return;
  }
  if (event.type === "play") {
    if (play?.phase === "paused" && now - play.pausedAt >= PAUSED_OVER_MS) {
      over(player, play, now, stoppedNow(play));
      play = undefined;
    }
    if (!play) return begin(player, now);
    // The start of one that waited is the same start.
    if (play.phase !== "paused") return;
    advance(player, play, now);
    play.phase = play.started ? "playing" : "waiting";
    play.starts += 1;
    tell(play, now);
    return;
  }
  if (!play) return;
  switch (event.type) {
    case "timeupdate":
      advance(player, play, now);
      return;
    case "seeking":
      seek(player, play, now);
      return;
    case "waiting":
      advance(player, play, now);
      if (play.phase === "playing") play.phase = "stalled";
      return;
    case "pause":
      advance(player, play, now);
      // A video that ends pauses first, and one held until it can play through goes on.
      if (play.phase === "paused" || player.ended) return;
      if (!isPreparing(player)) pause(play, now);
      else if (play.started) play.phase = "stalled";
      return;
    case "ended":
      advance(player, play, now);
      play.ended = true;
      play.started = true;
      if (Number.isFinite(play.length)) play.furthest = play.length;
      over(player, play, now, "ended");
  }
}

function onPress(event: Event) {
  if (event instanceof KeyboardEvent && event.key !== "Enter" && event.key !== " ") return;
  lastPress = Date.now();
}

const MEDIA = ["loadstart", "play", "pause", "ended", "timeupdate", "seeking", "waiting"];
const PRESSES = ["pointerdown", "click", "keydown"];

/** Records the page's plays from now on. Returns a way to stop. */
export function watchPlays(): () => void {
  const media = swallow(onMedia);
  const press = swallow(onPress);
  for (const kind of MEDIA) document.addEventListener(kind, media, true);
  for (const kind of PRESSES) document.addEventListener(kind, press, true);
  return () => {
    for (const kind of MEDIA) document.removeEventListener(kind, media, true);
    for (const kind of PRESSES) document.removeEventListener(kind, press, true);
    plays.clear();
    if (looking !== null) clearInterval(looking);
    looking = null;
  };
}

/** Tells how each play stands as the page is hidden or goes. One that comes back goes on. */
export function playsLeft() {
  const now = Date.now();
  plays.forEach(
    swallow((play, player) => {
      look(player, play, now);
      if (plays.has(player)) tell(play, now, play.phase === "paused" ? stoppedNow(play) : "left");
    }),
  );
}

/** Whether any video or sound is playing now. A muted offer video plays by itself, so it says
 * nothing about the person. */
export function anythingPlaying(): boolean {
  return [...document.querySelectorAll<HTMLMediaElement>("video, audio")].some(
    (player) =>
      !player.paused && !player.ended && !(player.muted && player.hasAttribute(FOUNDER_VIDEO)),
  );
}

/** One of our videos or sounds failed to load (spec #1830): once per file per page load. An
 * error on a `<source>` is its player's. */
export function mediaFailed(event: Event) {
  const target = event.target;
  const player = target instanceof HTMLSourceElement ? target.parentElement : target;
  if (!(player instanceof HTMLMediaElement)) return;
  const video = ownFile(player);
  if (video === null || failed.has(video)) return;
  failed.add(video);
  queue({
    kind: "video_failed",
    video,
    area: cut(areaOf(player), NAME_LIMIT),
    error: player.error?.code ?? null,
  });
}

/** Forgets what this page load knew, for tests. */
export function forgetPlays() {
  plays.clear();
  failed.clear();
  lastPress = -Infinity;
}
