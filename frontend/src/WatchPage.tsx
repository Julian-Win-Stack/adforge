import { useEffect, useRef, useState } from "react";
import { openSharedLink } from "./api";
import { PreparingVideo } from "./PreparingVideo";
import { usePlayThrough } from "./usePlayThrough";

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

/** The page a shared link opens (spec #1330), for anyone holding it: no account, no
 * sign-in, nothing else of the app. The video plays from the exact file the app keeps, and
 * Download saves that file. */
export function WatchPage({ code }: { code: string }) {
  // undefined while asking, null when the link no longer works.
  const [video, setVideo] = useState<string | null | undefined>(undefined);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    document.title = "Shared video";
    let stale = false;
    openSharedLink(code)
      .then((found) => {
        if (!stale) setVideo(found);
      })
      .catch(() => {
        if (!stale) setFailed(true);
      });
    return () => {
      stale = true;
    };
  }, [code]);

  return (
    <main className="gate watch-page">
      {failed ? (
        <p className="watch-said" role="alert">
          Couldn't open the video. Reload the page to try again.
        </p>
      ) : video === undefined ? (
        <p className="watch-said" role="status">
          Opening the video...
        </p>
      ) : video === null ? (
        <p className="watch-said" role="alert">
          This link doesn't work anymore. Ask whoever sent it for a new one.
        </p>
      ) : (
        <>
          <SharedVideo url={video} />
          <a className="watch-download" href={video} download="video.mp4">
            Download
          </a>
        </>
      )}
    </main>
  );
}

/** The shared video: it loads at once and, once pressed, plays only when it can play through
 * without stopping (spec #1413). */
function SharedVideo({ url }: { url: string }) {
  const player = useRef<HTMLVideoElement>(null);
  const { preparing, progress } = usePlayThrough(player, url);
  return (
    <div className="watch-player">
      <video
        ref={player}
        className="watch-video"
        src={url}
        controls
        playsInline
        preload="auto"
        aria-label="Shared video"
      />
      {preparing && <PreparingVideo progress={progress} />}
    </div>
  );
}
