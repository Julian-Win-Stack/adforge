import { useCallback, useEffect, useRef, useState, type MouseEvent } from "react";
import { isTouchScreen } from "./touchScreen";

/** The name a download link gives a video: the last part of its address. */
function lastPart(url: string): string {
  return url.split(/[?#]/)[0].split("/").pop() || "video.mp4";
}

/** Whether this browser, on a touch screen, can hand a video file to the phone's share menu. */
function sharesVideoFiles(name: string): boolean {
  if (!isTouchScreen() || typeof navigator.canShare !== "function") return false;
  try {
    return navigator.canShare({ files: [new File([], name, { type: "video/mp4" })] });
  } catch {
    return false;
  }
}

type Mode = "rest" | "busy" | "again";

/** Download for a finished video (ticket #1680). On a touch screen whose browser can share
 * files, it opens the phone's own share menu holding the video, so the owner can tap Save
 * Video and find the ad in Photos. Everywhere else, and whenever sharing fails other than by
 * the owner closing the menu, it is the plain download link.
 *
 * Safari opens the share menu only inside the tap itself, so the file is fetched ahead when
 * `early` (the player beside it loads the same address, so the browser's cache usually
 * serves it), or else on the first tap. */
export function DownloadVideo({
  url,
  fileName,
  early,
  className,
  label,
}: {
  url: string;
  /** The saved file's name; without it, the last part of the address, as the link names it. */
  fileName?: string;
  early: boolean;
  className?: string;
  label?: string;
}) {
  const name = fileName ?? lastPart(url);
  const [shares] = useState(() => sharesVideoFiles(name));
  const link = useRef<HTMLAnchorElement>(null);
  // The fetch of this address's file, and the file once it is here.
  const fetching = useRef<Promise<File> | null>(null);
  const ready = useRef<File | null>(null);
  const failed = useRef(false);
  // Set just before the link is clicked again to download it the plain way.
  const plain = useRef(false);
  const [mode, setMode] = useState<{ url: string; mode: Mode }>({ url, mode: "rest" });
  const shown = mode.url === url ? mode.mode : "rest";
  const showMode = useCallback((next: Mode) => setMode({ url, mode: next }), [url]);
  const current = useRef(url);

  const fetchFile = useCallback((): Promise<File> => {
    if (fetching.current) return fetching.current;
    const promise = fetch(url)
      .then((response) => {
        if (!response.ok) throw new Error(`The video answered ${response.status}`);
        return response.arrayBuffer();
      })
      .then((bytes) => {
        const file = new File([bytes], name, { type: "video/mp4" });
        if (fetching.current === promise) ready.current = file;
        return file;
      });
    promise.catch(() => {
      if (fetching.current === promise) failed.current = true;
    });
    fetching.current = promise;
    return promise;
  }, [url, name]);

  useEffect(() => {
    current.current = url;
    if (shares && early) void fetchFile().catch(() => undefined);
    // Let the file go when the control goes away or its video changes.
    return () => {
      fetching.current = null;
      ready.current = null;
      failed.current = false;
    };
  }, [shares, early, url, fetchFile]);

  function downloadPlainly() {
    plain.current = true;
    link.current?.click();
  }

  async function share(file: File, waited: boolean, forUrl: string) {
    try {
      await navigator.share({ files: [file] });
      if (current.current === forUrl) showMode("rest");
    } catch (error) {
      if (current.current !== forUrl) return;
      const kind = error instanceof DOMException ? error.name : "";
      if (kind === "AbortError") {
        showMode("rest");
      } else if (kind === "NotAllowedError" && waited) {
        // The tap went stale while the file arrived; the next tap shares it at once.
        showMode("again");
      } else {
        showMode("rest");
        downloadPlainly();
      }
    }
  }

  function onClick(event: MouseEvent<HTMLAnchorElement>) {
    if (plain.current) {
      plain.current = false;
      return;
    }
    if (!shares || failed.current) return;
    event.preventDefault();
    if (shown === "busy") return;
    const forUrl = url;
    if (ready.current) {
      void share(ready.current, false, forUrl);
      return;
    }
    showMode("busy");
    fetchFile().then(
      (file) => {
        if (current.current === forUrl) void share(file, true, forUrl);
      },
      () => {
        if (current.current !== forUrl) return;
        showMode("rest");
        downloadPlainly();
      },
    );
  }

  const words = shown === "busy" ? "Getting the video…" : shown === "again" ? "Save video" : null;
  return (
    <a
      ref={link}
      className={className}
      href={url}
      download={fileName ?? ""}
      aria-label={words ? undefined : label}
      aria-disabled={shown === "busy" ? "true" : undefined}
      onClick={onClick}
    >
      {words ?? "Download"}
    </a>
  );
}
