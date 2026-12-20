import { useEffect, useRef, useState } from "react";
import { openSharedLink } from "./api";
import { DownloadVideo } from "./DownloadVideo";
import { startSharedRecording, viewerId } from "./pageSeen";
import { pictureLook, PlayThroughButton } from "./PlayThroughButton";
import { usePlayThrough } from "./usePlayThrough";
import { useSavedVideo } from "./useSavedVideo";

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

  // Plays and downloads of a shared link are recorded for the link's owner (spec #1766), with
  // this browser's viewer id (spec #1971).
  useEffect(() => startSharedRecording(code), [code]);

  useEffect(() => {
    document.title = "Shared video";
    let stale = false;
    openSharedLink(code, viewerId())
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
    <main className="gate watch-page" data-area="Shared video page">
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
          <DownloadVideo className="watch-download" url={video} fileName="video.mp4" early />
        </>
      )}
    </main>
  );
}

/** The shared video: its first picture shows at once while it loads, and once pressed it plays
 * only when it can play through without stopping (spec #1413). */
function SharedVideo({ url }: { url: string }) {
  const player = useRef<HTMLVideoElement>(null);
  const src = useSavedVideo(player, url, { save: true });
  const look = usePlayThrough(player, src ?? "");
  const picture = pictureLook(look);
  return (
    <div className="watch-player play-through-frame">
      <video
        ref={player}
        className={`watch-video ${picture.className}`}
        style={picture.style}
        src={src}
        // The real address, for the page's records when it plays a saved copy (spec #1971).
        data-video={url}
        controls={look.controls}
        playsInline
        preload="auto"
        aria-label="Shared video"
      />
      <PlayThroughButton look={look} />
    </div>
  );
}
