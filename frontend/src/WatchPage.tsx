import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import {
  answerSharedVideo,
  openSharedLink,
  type OpenedLink,
  type SharedAnswerPick,
  type SharedQuestion,
} from "./api";
import { PlayIcon, WatchAgainIcon } from "./icons";
import { SharedDownload } from "./SharedDownload";
import { saveMenusOff } from "./saveMenus";
import { questionSeen, startSharedRecording, viewerId } from "./pageSeen";
import { pictureLook, PlayThroughButton } from "./PlayThroughButton";
import { useHalfOnScreen } from "./useHalfOnScreen";
import { usePlayThrough } from "./usePlayThrough";
import { useResting, useSecondPress } from "./useResting";
import { useSavedVideo } from "./useSavedVideo";
import { WatchQuestion } from "./WatchQuestion";

/** The code in a shared video's address, `/watch/<code>`, or null on any other page. */
export function watchCode(): string | null {
  const found = window.location.pathname.match(/^\/watch\/([^/]+)\/?$/);
  if (!found) return null;
  try {
    return decodeURIComponent(found[1]);
  } catch {
    // A mangled link: the server answers that it isn't one, and the page says so.
    return found[1];
  }
}

/** The question was on the page once it stayed this long: a video that stopped to load rests
 * for an instant as it plays on. */
const SHOWN_MS = 300;

/** By then the video is done stepping back (260 ms in styles.css), so the question has its place. */
const STEPPED_BACK_MS = 300;

/** The page a shared link opens (spec #1330), for anyone holding it: no account, no
 * sign-in, nothing else of the app. The video plays from the exact file the app keeps. It is
 * watch only, but for an ad staff sent to one shop (`SharedDownload`, spec #2083). On a link
 * staff made for a shop, the video steps back when it is paused late or ends, and one question
 * shows beside it, or under it on a narrow screen (ticket #2015). */
export function WatchPage({ code }: { code: string }) {
  // undefined while asking, null when the link no longer works.
  const [link, setLink] = useState<OpenedLink | null | undefined>(undefined);
  const [question, setQuestion] = useState<SharedQuestion | null>(null);
  const [resting, setResting] = useState(false);
  // The question was on the page, and the video has played since.
  const [again, setAgain] = useState(false);
  useEffect(() => {
    if (!resting) return;
    const since = Date.now();
    return () => {
      if (Date.now() - since >= SHOWN_MS) setAgain(true);
    };
  }, [resting]);
  const [failed, setFailed] = useState(false);
  // The iPhone's own full-screen player is over the page.
  const [covered, setCovered] = useState(false);
  const place = useRef<HTMLDivElement>(null);
  useHalfOnScreen(place, question?.answer === null && resting && !covered, questionSeen);

  // Where the screen is too short for both, the page moves up until the whole question shows, its
  // last row included. A viewer asked on opening is asked before the video has its size, which
  // then pushes the question down: the page moves again. It never moves under someone writing an
  // answer or reading the offer box.
  const [sized, setSized] = useState(0);
  useEffect(() => {
    if (!resting) return;
    const settled = setTimeout(() => {
      const asked = place.current;
      if (!asked || asked.contains(document.activeElement)) return;
      if (asked.parentElement?.querySelector(".watch-offer")) return;
      asked.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
    }, STEPPED_BACK_MS);
    return () => clearTimeout(settled);
  }, [resting, sized]);

  // Plays and downloads of a shared link are recorded for the link's owner (spec #1766), with
  // this browser's viewer id (spec #1971).
  useEffect(() => startSharedRecording(code), [code]);

  useEffect(() => {
    document.title = "Shared video";
    let stale = false;
    const card = new URLSearchParams(window.location.search).get("card");
    openSharedLink(code, viewerId(), card)
      .then((found) => {
        if (stale) return;
        // Kept only while the card is still to be checked, which a reload does again.
        if (card !== null && found?.download.card !== "unknown")
          window.history.replaceState(null, "", window.location.pathname);
        setLink(found);
        setQuestion(found?.question ?? null);
      })
      .catch(() => {
        if (!stale) setFailed(true);
      });
    return () => {
      stale = true;
    };
  }, [code]);

  const save = (answer: SharedAnswerPick, text?: string) =>
    answerSharedVideo(code, viewerId(), answer, text).then(setQuestion);

  return (
    <main
      className="gate watch-page"
      data-area="Shared video page"
      data-asking={resting ? "true" : undefined}
    >
      {failed ? (
        <p className="watch-said" role="alert">
          Couldn't open the video. Reload the page to try again.
        </p>
      ) : link === undefined ? (
        <p className="watch-said" role="status">
          Opening the video...
        </p>
      ) : link === null ? (
        <p className="watch-said" role="alert">
          This link doesn't work anymore. Ask whoever sent it for a new one.
        </p>
      ) : (
        <>
          <div className="watch-main">
            <SharedVideo
              url={link.video}
              locked={link.download.state !== "open"}
              asks={question !== null}
              atOnce={link.question?.seen_before ?? false}
              onResting={setResting}
              onSized={() => setSized((times) => times + 1)}
              onCovered={setCovered}
            />
            <SharedDownload
              code={code}
              video={link.video}
              download={link.download}
              onChanged={setLink}
            />
          </div>
          {question && (
            // Kept while the video plays again, so words not sent yet stay.
            <div ref={place} className="watch-question-place" hidden={!resting}>
              <WatchQuestion
                question={question}
                downloads={link.download.state === "open"}
                again={again || (link.question?.seen_before ?? false)}
                save={save}
              />
            </div>
          )}
        </>
      )}
    </main>
  );
}

/** Leaves the iPhone's own full-screen player, which `document.fullscreenElement` knows nothing
 * of. Any other full screen is left alone. */
function leavePhoneFullscreen(video: PhoneVideo) {
  if (video.webkitDisplayingFullscreen && document.fullscreenElement !== video)
    video.webkitExitFullscreen?.();
}

/** A pause asks only this far into the video or later (ticket #2074): by then the viewer has
 * seen all but its end. */
const ASKS_FROM = 3 / 4;

function isLate(video: HTMLVideoElement): boolean {
  return video.currentTime >= video.duration * ASKS_FROM;
}

type PhoneVideo = HTMLVideoElement & {
  webkitDisplayingFullscreen?: boolean;
  webkitExitFullscreen?: () => void;
};

/** The shared video: its first picture shows at once while it loads, and once pressed it plays
 * only when it can play through without stopping (spec #1413). On a page that asks, it steps back
 * on a pause late in it, with Keep watching on it, which a press on the picture does too, and
 * once over, with Watch again. */
function SharedVideo({
  url,
  locked,
  asks,
  atOnce,
  onResting,
  onSized,
  onCovered,
}: {
  url: string;
  /** The browser's own ways to save the video are off. */
  locked: boolean;
  asks: boolean;
  /** Asked already before the first play: the viewer watched on an earlier visit. */
  atOnce: boolean;
  onResting: (resting: boolean) => void;
  /** The video's own size came, so it takes its place on the page. */
  onSized: () => void;
  /** Whether the iPhone's own full-screen player is open. */
  onCovered: (covered: boolean) => void;
}) {
  const player = useRef<HTMLVideoElement>(null);
  useEffect(() => {
    const video = player.current;
    if (!video) return;
    const open = () => onCovered(true);
    const close = () => onCovered(false);
    video.addEventListener("webkitbeginfullscreen", open);
    video.addEventListener("webkitendfullscreen", close);
    return () => {
      video.removeEventListener("webkitbeginfullscreen", open);
      video.removeEventListener("webkitendfullscreen", close);
    };
  }, [onCovered]);
  const src = useSavedVideo(player, url, { save: true });
  const look = usePlayThrough(player, src ?? "");
  const picture = pictureLook(look);
  const paused = useResting(player, src ?? "");
  const [ended, setEnded] = useState(false);
  const [pausedLate, setPausedLate] = useState(false);
  // Not while a start waits to load, or under a full-screen video.
  const stopped = look.started ? paused && (ended || pausedLate) : atOnce;
  const resting = asks && stopped && !look.pending && !look.fullscreen;
  const watched = resting && look.started;
  useEffect(() => onResting(resting), [resting, onResting]);

  // The button on the video goes from under the keyboard, so its place moves to the video's controls.
  const carriedOn = useRef(false);
  useEffect(() => {
    if (resting || !carriedOn.current) return;
    carriedOn.current = false;
    player.current?.focus({ preventScroll: true });
  }, [resting]);

  /** Plays on from where it stopped, or from the start once it ended. */
  function carryOn() {
    const video = player.current;
    if (!video) return;
    if (ended) video.currentTime = 0;
    carriedOn.current = true;
    void video.play()?.catch(() => undefined);
  }

  // Not once it ended: then nobody pressed anything to stop it.
  useSecondPress(watched && !ended, carryOn);

  // The controls go when the video shrinks; a viewer on the keyboard stays on the video.
  const keyed = useRef(false);
  useEffect(() => {
    if (watched && keyed.current && document.activeElement === document.body)
      player.current?.focus({ preventScroll: true });
  }, [watched]);

  function onKey(event: KeyboardEvent) {
    keyed.current = true;
    if (!watched || (event.key !== " " && event.key !== "Enter")) return;
    event.preventDefault();
    carryOn();
  }

  return (
    <div className="watch-player play-through-frame" data-resting={resting ? "true" : undefined}>
      <video
        ref={player}
        className={`watch-video ${picture.className}`}
        style={picture.style}
        src={src}
        // The real address, for the page's records when it plays a saved copy (spec #1971).
        data-video={url}
        controls={look.controls && !resting}
        {...saveMenusOff(locked)}
        tabIndex={watched ? 0 : undefined}
        onKeyDown={onKey}
        onPointerMove={() => (keyed.current = false)}
        onLoadedMetadata={onSized}
        onPlay={() => setEnded(false)}
        onPause={(event) => setPausedLate(isLate(event.currentTarget))}
        onSeeked={({ currentTarget: video }) => {
          // Dragged to its end while paused, it hasn't played to its end.
          if (!video.ended) setEnded(false);
          // Moved late while paused, they are still looking for a place: nothing asks then.
          if (!isLate(video)) setPausedLate(false);
        }}
        onEnded={(event) => {
          setEnded(true);
          // The question is on the page, behind the full-screen video.
          if (asks) leavePhoneFullscreen(event.currentTarget);
        }}
        onClick={watched ? carryOn : undefined}
        playsInline
        preload="auto"
        aria-label="Shared video"
      />
      <PlayThroughButton look={look} />
      {watched && (
        <button type="button" className="watch-again tap-area" onClick={carryOn}>
          {ended ? <WatchAgainIcon size={16} /> : <PlayIcon size={14} />}
          {ended ? "Watch again" : "Keep watching"}
        </button>
      )}
    </div>
  );
}
