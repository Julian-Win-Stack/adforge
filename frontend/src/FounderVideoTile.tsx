import { useCallback, useEffect, useRef, useState } from "react";
import { createPortal, flushSync } from "react-dom";
import type { FounderVideo } from "./api";
import { CloseIcon, PlayIcon } from "./icons";
import { FOUNDER_VIDEO, founderVideoDid, type OfferPlace } from "./pageSeen";

/** How far a video got this page load, by its address: a box opened again goes on from there, and
 * one that played to its end keeps its last frame (Julian, Dec 25 2026). */
type Played = { at: number; ended: boolean; heard: boolean };
const played = new Map<string, Played>();

function playedOf(video: FounderVideo): Played {
  let one = played.get(video.url);
  if (!one) {
    one = { at: 0, ended: false, heard: false };
    played.set(video.url, one);
  }
  return one;
}

/** Forgets what played, for tests. */
export function forgetPlayedForTests() {
  played.clear();
}

/** The large video closes by itself this long after its end, back to the offer's button. */
const CLOSES_AFTER_MS = 2000;
/** The last frame is this far before the end: a browser may draw nothing at the very end. */
const LAST_FRAME = 0.05;

const MARK = { [FOUNDER_VIDEO]: "" };

function clock(seconds: number): string {
  const whole = Math.floor(seconds);
  return `${Math.floor(whole / 60)}:${String(whole % 60).padStart(2, "0")}`;
}

function lessMotion(): boolean {
  return window.matchMedia?.("(prefers-reduced-motion: reduce)").matches ?? false;
}

/** Julian's video beside his note (ticket #2116). On screen it plays once with no sound and stops
 * on its last frame. A tap opens it large, with sound, from its first second. It never makes sound
 * by itself. `seenAs` is where the shop sees it; the Offer page's preview has none. */
export function FounderVideoTile({ video, seenAs }: { video: FounderVideo; seenAs?: OfferPlace }) {
  const tile = useRef<HTMLButtonElement>(null);
  const player = useRef<HTMLVideoElement>(null);
  const large = useRef<HTMLVideoElement>(null);
  const [open, setOpen] = useState(false);
  const [ended, setEnded] = useState(() => playedOf(video).ended);
  const [heard, setHeard] = useState(() => playedOf(video).heard);
  // The first frame with a play button: no video may start by itself here.
  const [still, setStill] = useState(lessMotion);
  const [gone, setGone] = useState(false);

  // Plays while on screen. Closing the box, leaving the screen or the tab pauses it.
  useEffect(() => {
    const found = player.current;
    if (!found || ended || still || open || typeof IntersectionObserver === "undefined") return;
    const mine = playedOf(video);
    let on = false;
    let stopped = false;
    const settle = () => {
      if (!on || document.visibilityState === "hidden") {
        found.pause();
        return;
      }
      found.play()?.catch((refused: unknown) => {
        if (!stopped && refused instanceof DOMException && refused.name === "NotAllowedError")
          setStill(true);
      });
    };
    const watcher = new IntersectionObserver(
      (entries) => {
        const last = entries[entries.length - 1];
        const now = last.isIntersecting && last.intersectionRatio >= 0.5;
        if (now === on) return;
        on = now;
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
      found.pause();
      if (mine.at > 0) founderVideoDid(seenAs, video, { now: true });
    };
  }, [video, seenAs, ended, still, open]);

  /** Puts the tile where this page load left the video. */
  function place() {
    const found = player.current;
    if (!found) return;
    const mine = playedOf(video);
    const length = Number.isFinite(found.duration) ? found.duration : video.seconds;
    const at = mine.ended ? Math.max(length - LAST_FRAME, 0) : mine.at;
    if (at > 0 && Math.abs(found.currentTime - at) > LAST_FRAME) found.currentTime = at;
  }

  function moved() {
    const found = player.current;
    const mine = playedOf(video);
    if (!found || mine.ended) return;
    const more = found.currentTime - mine.at;
    mine.at = found.currentTime;
    // A step this long was a jump, not playing.
    if (more > 0 && more < 2) founderVideoDid(seenAs, video, { silent: more });
  }

  function silentEnd() {
    moved();
    playedOf(video).ended = true;
    setEnded(true);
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
    const mine = playedOf(video);
    mine.ended = mine.heard = true;
    setEnded(true);
    setHeard(true);
    setStill(false);
    place();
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
          />,
          document.body,
        )}
    </>
  );
}

/** The video large over a dimmed page, with sound: captions are readable here. A tap on it pauses
 * and plays it; the ✕, a tap beside it and Escape close it, and so does its end, 2 s later. */
function LargeVideo({
  video,
  player,
  seenAs,
  onEnd,
  onClose,
}: {
  video: FounderVideo;
  player: React.RefObject<HTMLVideoElement | null>;
  seenAs?: OfferPlace;
  onEnd: () => void;
  onClose: () => void;
}) {
  const over = useRef<HTMLDivElement>(null);
  const [playing, setPlaying] = useState(true);
  const closing = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);

  useEffect(() => {
    const mine = player.current;
    over.current?.querySelector<HTMLElement>(".founder-video-large")?.focus();
    // Two videos never talk at once: the others stop, and one that starts later stops this one.
    document.querySelectorAll("video").forEach((other) => {
      if (other !== mine) other.pause();
    });
    const started = (event: Event) => {
      if (event.target !== mine) mine?.pause();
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
