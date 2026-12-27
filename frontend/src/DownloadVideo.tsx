import { useContext, useEffect, useRef, useState, type MouseEvent } from "react";
import { DownloadLock } from "./downloadLock";
import { clickForApp, sharedFromMenu, shareStopped } from "./pageDownloads";
import { isPreviewCopy } from "./previewCopy";
import { isTouchScreen } from "./touchScreen";

/** The name a download link gives a video: the last part of its address. */
function lastPart(url: string): string {
  return url.split(/[?#]/)[0].split("/").pop() || "video.mp4";
}

/** Whether this browser, on a touch screen, can hand a video file to the phone's share menu. */
function sharesVideoFiles(name: string): boolean {
  if (!isTouchScreen() || typeof navigator.canShare !== "function") return false;
  return navigator.canShare({ files: [new File([], name, { type: "video/mp4" })] });
}

type DownloadVideoProps = {
  url: string;
  /** The saved file's name; without it, the last part of the address, as the link names it. */
  fileName?: string;
  early: boolean;
  className?: string;
  label?: string;
  /** The video was handed over: the browser took the download link, or the phone's share
   * menu finished with it. Never for a share menu the owner closed. */
  onDownloaded?: () => void;
};

/** Download for a finished video (ticket #1680). On a touch screen whose browser can share
 * files, it opens the phone's own share menu holding the video, so the owner can tap Save
 * Video and find the ad in Photos. Everywhere else, and whenever sharing fails other than by
 * the owner closing the menu, it is the plain download link.
 *
 * Safari opens the share menu only inside the tap itself, so the file is fetched ahead when
 * `early` (the player beside it loads the same address, so the browser's cache usually
 * serves it), or else on the first tap. One control serves one address: give it a new `key`
 * when its video changes, so the old file goes with the old control.
 *
 * For an account that may not download (`DownloadLock`), it looks the same but holds no address
 * and fetches nothing: a press opens the offer. Once it may, a preview copy's address is still not
 * handed over: the clean one is on its way (`Chat.tsx`). */
export function DownloadVideo(props: DownloadVideoProps) {
  const openOffer = useContext(DownloadLock);
  const waiting = openOffer === null && isPreviewCopy(props.url);
  if (openOffer === null && !waiting) return <OpenDownload {...props} />;
  return (
    <button
      type="button"
      className={props.className}
      aria-label={props.label}
      aria-disabled={waiting ? "true" : undefined}
      onClick={() => openOffer?.()}
    >
      Download
    </button>
  );
}

function OpenDownload({
  url,
  fileName,
  early,
  className,
  label,
  onDownloaded,
}: DownloadVideoProps) {
  const name = fileName ?? lastPart(url);
  const [shares] = useState(() => sharesVideoFiles(name));
  const link = useRef<HTMLAnchorElement>(null);
  // The fetch of the video's file, and the file once it is here.
  const fetching = useRef<Promise<File> | null>(null);
  const ready = useRef<File | null>(null);
  // Set just before the link is clicked again to download it the plain way.
  const plain = useRef(false);
  const [mode, setMode] = useState<"rest" | "busy" | "again">("rest");

  function fetchFile(): Promise<File> {
    fetching.current ??= fetch(url)
      .then((response) => {
        if (!response.ok) throw new Error(`The video answered ${response.status}`);
        return response.blob();
      })
      .then((blob) => (ready.current = new File([blob], name, { type: "video/mp4" })));
    return fetching.current;
  }

  useEffect(() => {
    if (shares && early) void fetchFile().catch(() => undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- one address per control (see above)
  }, []);

  function downloadPlainly() {
    plain.current = true;
    clickForApp(link.current);
  }

  async function share(file: File, waited: boolean) {
    try {
      await navigator.share({ files: [file] });
      setMode("rest");
      sharedFromMenu(url, link.current, label ?? "Download");
      onDownloaded?.();
    } catch (error) {
      const kind = error instanceof DOMException ? error.name : "";
      shareStopped(url, link.current, kind === "AbortError" ? "closed" : "failed");
      if (kind === "AbortError") {
        setMode("rest");
      } else if (kind === "NotAllowedError" && waited) {
        // The tap went stale while the file arrived; the next tap shares it at once.
        setMode("again");
      } else {
        setMode("rest");
        downloadPlainly();
      }
    }
  }

  function onClick(event: MouseEvent<HTMLAnchorElement>) {
    if (plain.current) {
      plain.current = false;
      onDownloaded?.();
      return;
    }
    if (!shares) {
      onDownloaded?.();
      return;
    }
    event.preventDefault();
    if (mode === "busy") return;
    if (ready.current) {
      void share(ready.current, false);
      return;
    }
    setMode("busy");
    fetchFile().then(
      (file) => share(file, true),
      () => {
        setMode("rest");
        downloadPlainly();
      },
    );
  }

  const words = mode === "busy" ? "Getting the video…" : mode === "again" ? "Save video" : null;
  return (
    <a
      ref={link}
      className={className}
      href={url}
      download={fileName ?? ""}
      aria-label={words ? undefined : label}
      aria-disabled={mode === "busy" ? "true" : undefined}
      onClick={onClick}
    >
      {words ?? "Download"}
    </a>
  );
}
