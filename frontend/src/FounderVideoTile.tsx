import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { createPortal, flushSync } from "react-dom";
import { clock } from "./activityParts";
import type { FounderVideo } from "./api";
import { CloseIcon, PlayIcon } from "./icons";
import { FOUNDER_VIDEO, founderVideoDid, type OfferPlace } from "./pageSeen";

/** How far a video got this page load, by its address: every tile showing it goes on from there,
 * and once it played to its end they all keep its last frame (Julian, Dec 25 2026). */
type Played = { at: number; ended: boolean; heard: boolean };
const played = new Map<string, Played>();
const tiles = new Set<() => void>();

function playedOf(video: FounderVideo): Played {
  let one = played.get(video.url);
  if (!one) {
    one = { at: 0, ended: false, heard: false };
    played.set(video.url, one);
  }
  return one;
}

function playedToItsEnd(video: FounderVideo, heard: boolean) {
  const one = playedOf(video);
  one.ended = true;
  one.heard ||= heard;
  tiles.forEach((changed) => changed());
}

function followTiles(changed: () => void) {
  tiles.add(changed);
  return () => {
    tiles.delete(changed);
  };
}

/** Forgets what played, for tests. */
export function forgetPlayedForTests() {
  played.clear();
}

/** The videos of Julian that may play now, the last come on top: only that one plays, as Pricing
 * can open over a chat that shows the box too. */
type Turn = { play: () => void; pause: () => void };
const turns: Turn[] = [];

function takeTurn(mine: Turn) {
  turns.at(-1)?.pause();
  turns.push(mine);
  mine.play();
}

function leaveTurn(mine: Turn) {
  const place = turns.indexOf(mine);
  if (place < 0) return;
  const top = place === turns.length - 1;
  turns.splice(place, 1);
  mine.pause();
  if (top) turns.at(-1)?.play();
}

/** The large video closes by itself this long after its end, back to the offer's button. */
const CLOSES_AFTER_MS = 2000;
/** The last frame is this far before the end: a browser may draw nothing at the very end. */
const LAST_FRAME = 0.05;

const MARK = { [FOUNDER_VIDEO]: "" };

function lessMotion(): boolean {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
}

/** Julian's video beside his note (ticket #2116). On screen it plays once with no sound and stops
 * on its last frame. A tap opens it large, with sound, from its first second. It never makes sound
 * by itself. `seenAs` is where the shop sees it; the Offer page's preview has none. */
export function FounderVideoTile({
  video: given,
  seenAs,
}: {
  video: FounderVideo;
  seenAs?: OfferPlace;
}) {
  // The box draws a new tile for a new address, and its polls bring the same video as a new
  // object: that must not stop the one playing.
  const [video] = useState(given);
  const tile = useRef<HTMLButtonElement>(null);
  const player = useRef<HTMLVideoElement>(null);
  const large = useRef<HTMLVideoElement>(null);
  const [open, setOpen] = useState(false);
  /** This tile played, so its look has something to tell when the box goes. */
  const counted = useRef(false);
  const ended = useSyncExternalStore(followTiles, () => playedOf(video).ended);
  const heard = useSyncExternalStore(followTiles, () => playedOf(video).heard);
  // The first frame with a play button: no video may start by itself here.
  const [still, setStill] = useState(lessMotion);
  const [gone, setGone] = useState(false);

  /** Puts the tile where this page load left the video. */
  const place = useCallback(() => {
    const found = player.current;
    if (!found) return;
    const mine = playedOf(video);
    const length = Number.isFinite(found.duration) ? found.duration : video.seconds;
    const at = mine.ended ? Math.max(length - LAST_FRAME, 0) : mine.at;
    if (at > 0 && Math.abs(found.currentTime - at) > LAST_FRAME) found.currentTime = at;
  }, [video]);

  // Plays while on screen. Closing the box, leaving the screen or the tab pauses it.
  useEffect(() => {
    const found = player.current;
    if (!found || ended || still || open || typeof IntersectionObserver === "undefined") return;
    let on = false;
    let stopped = false;
    const turn = {
      play: () => {
        place();
        found.play()?.catch((refused: unknown) => {
          if (!stopped && refused instanceof DOMException && refused.name === "NotAllowedError")
            setStill(true);
        });
      },
      pause: () => found.pause(),
    };
    let mine = false;
    const settle = () => {
      const now = on && document.visibilityState !== "hidden";
      if (now === mine) return;
      mine = now;
      if (mine) takeTurn(turn);
      else leaveTurn(turn);
    };
    const watcher = new IntersectionObserver(
      (entries) => {
        const last = entries[entries.length - 1];
        on = last.isIntersecting && last.intersectionRatio >= 0.5;
        settle();
      },
      { threshold: 0.5 },
    );
    watcher.observe(found);
    document.addEventListener("visibilitychange", settle);
    return () => {
      stopped = true;
      watcher.disconnect();
      document.removeEventListener("visibilitychange", settle);
      leaveTurn(turn);
      if (counted.current) founderVideoDid(seenAs, video, { now: true });
    };
  }, [video, seenAs, ended, still, open, place]);

  // Played to its end here, large, or in another box: this one holds the last frame too.
  useEffect(() => {
    if (ended && !player.current?.ended) place();
  }, [ended, place]);

  function moved() {
    const found = player.current;
    const mine = playedOf(video);
    if (!found || mine.ended) return;
    const more = found.currentTime - mine.at;
    mine.at = found.currentTime;
    // A step this long was a jump, not playing.
    if (more <= 0 || more >= 2) return;
    counted.current = true;
    founderVideoDid(seenAs, video, { silent: more });
  }

  function silentEnd() {
    moved();
    playedToItsEnd(video, false);
    founderVideoDid(seenAs, video, { now: true });
  }

  function hear() {
    founderVideoDid(seenAs, video, { heard: 0, now: true });
    // Drawn now, so the video starts inside the tap: a phone lets no other start have sound.
    flushSync(() => setOpen(true));
    large.current?.play()?.catch(() => undefined);
  }

  const close = useCallback(() => {
    setOpen(false);
    tile.current?.focus({ preventScroll: true });
  }, []);

  function heardToTheEnd() {
    playedToItsEnd(video, true);
    setStill(false);
  }

  if (gone) return null;
  const invites = !(ended && heard);
  return (
    <>
      <button
        ref={tile}
        type="button"
        className="founder-video"
        aria-label={`Play Julian's video with sound, ${clock(video.seconds)}`}
        onClick={hear}
      >
        <video
          ref={player}
          src={video.url}
          poster={video.still}
          muted
          playsInline
          preload={ended ? "auto" : "none"}
          disableRemotePlayback
          {...MARK}
          onLoadedMetadata={place}
          onTimeUpdate={moved}
          onEnded={silentEnd}
          onError={() => setGone(true)}
        />
        {still && !ended && (
          <span className="founder-video-play" aria-hidden="true">
            <PlayIcon size={18} />
          </span>
        )}
        {invites && (
          <span className="founder-video-pill" aria-hidden="true">
            Tap for sound · {clock(video.seconds)}
          </span>
        )}
      </button>
      {open &&
        createPortal(
          <LargeVideo
            video={video}
            player={large}
            seenAs={seenAs}
            onEnd={heardToTheEnd}
            onClose={close}
            onBroken={() => {
              setOpen(false);
              setGone(true);
            }}
          />,
          document.body,
        )}
    </>
  );
}

function pauseOthers(mine: HTMLVideoElement | null) {
  document.querySelectorAll("video").forEach((other) => {
    if (other !== mine) other.pause();
  });
}

/** The video large over a dimmed page, with sound: captions are readable here. A tap on it pauses
 * and plays it; the ✕, a tap beside it and Escape close it, and so does its end, 2 s later. */
function LargeVideo({
  video,
  player,
  seenAs,
  onEnd,
  onClose,
  onBroken,
}: {
  video: FounderVideo;
  player: React.RefObject<HTMLVideoElement | null>;
  seenAs?: OfferPlace;
  onEnd: () => void;
  onClose: () => void;
  onBroken: () => void;
}) {
  const over = useRef<HTMLDivElement>(null);
  const [playing, setPlaying] = useState(true);
  const closing = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => {
    const mine = player.current;
    over.current?.querySelector<HTMLElement>(".founder-video-large")?.focus();
    // No tile plays under it.
    const turn = { play: () => undefined, pause: () => undefined };
    takeTurn(turn);
    pauseOthers(mine);
    // Two videos never talk at once: the others stop, and one that starts later stops this one.
    const started = (event: Event) => {
      if (!(event.target instanceof HTMLElement)) return;
      if (event.target === mine) pauseOthers(mine);
      else if (!event.target.hasAttribute(FOUNDER_VIDEO)) mine?.pause();
    };
    // Before the window under it, which closes on Escape too.
    const keys = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopImmediatePropagation();
        onClose();
      } else if (event.key === "Tab") {
        const [first, last] = over.current?.querySelectorAll("button") ?? [];
        event.preventDefault();
        (document.activeElement === first ? last : first)?.focus();
      }
    };
    const hidden = () => {
      if (document.visibilityState === "hidden") mine?.pause();
    };
    document.addEventListener("play", started, true);
    document.addEventListener("keydown", keys, true);
    document.addEventListener("visibilitychange", hidden);
    return () => {
      document.removeEventListener("play", started, true);
      document.removeEventListener("keydown", keys, true);
      document.removeEventListener("visibilitychange", hidden);
      clearTimeout(closing.current);
      mine?.pause();
      leaveTurn(turn);
      founderVideoDid(seenAs, video, { now: true });
    };
  }, [player, seenAs, video, onClose]);

  function toggle() {
    const mine = player.current;
    if (!mine) return;
    clearTimeout(closing.current);
    if (mine.paused) mine.play()?.catch(() => undefined);
    else mine.pause();
  }

  function heard(ended: boolean) {
    const at = player.current?.currentTime ?? 0;
    const to = ended ? { heard: video.seconds, ended, now: true } : { heard: at };
    founderVideoDid(seenAs, video, to);
  }

  return (
    <div
      ref={over}
      className="founder-video-over"
      role="dialog"
      aria-modal="true"
      aria-label="Julian's video"
      data-area="Julian's video"
      // React hands these on to the window the box is in, which would close.
      onMouseDown={(event) => event.stopPropagation()}
      onKeyDown={(event) => event.stopPropagation()}
      onClick={(event) => {
        event.stopPropagation();
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <button
        type="button"
        className="founder-video-large"
        aria-label={playing ? "Pause Julian's video" : "Play Julian's video"}
        onClick={toggle}
      >
        <video
          ref={player}
          src={video.url}
          poster={video.still}
          playsInline
          preload="auto"
          {...MARK}
          onError={onBroken}
          onPlay={() => setPlaying(true)}
          onPause={() => setPlaying(false)}
          onTimeUpdate={() => heard(false)}
          onEnded={() => {
            heard(true);
            onEnd();
            closing.current = setTimeout(onClose, CLOSES_AFTER_MS);
          }}
        />
      </button>
      <button
        type="button"
        className="founder-video-close tap-area"
        aria-label="Close"
        onClick={onClose}
      >
        <CloseIcon size={16} />
      </button>
    </div>
  );
}
