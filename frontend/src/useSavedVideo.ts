import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { copyAddress } from "./copyAddresses";
import { isSavedVideo, openSavedVideo, saveWatchedVideo } from "./savedVideos";

/** Whether the video has loaded from its start to its end. */
function loadedToEnd(video: HTMLVideoElement): boolean {
  const { duration, buffered } = video;
  if (!Number.isFinite(duration) || duration <= 0 || buffered.length !== 1) return false;
  return buffered.start(0) <= 0.1 && buffered.end(0) >= duration - 0.1;
}

/** The events after which a video may have loaded to its end. */
const LOADING = ["progress", "suspend", "canplaythrough", "loadeddata"] as const;

/**
 * The `src` a player gives its video (spec #1754): the saved copy's blob address when the
 * app has one, keeping any `#t=` part; undefined for the moment the copy is being opened;
 * else `src` itself, so a video that is not saved loads exactly as before. With `save`, a
 * video that loads to its end is saved for next time; a first-frame picture never saves.
 */
export function useSavedVideo(
  video: RefObject<HTMLVideoElement | null>,
  src: string,
  { save }: { save: boolean },
): string | undefined {
  const cut = src.indexOf("#");
  const plain = cut < 0 ? src : src.slice(0, cut);
  const part = cut < 0 ? "" : src.slice(cut);
  const saved = useMemo(() => isSavedVideo(plain), [plain]);
  // The copy opened for `of`; `lost` when the list had it but the store no longer does.
  const [copy, setCopy] = useState<{ of: string; src: string; lost: boolean } | null>(null);
  const lost = copy?.of === plain && copy.lost;

  useEffect(() => {
    if (!saved) return;
    let gone = false;
    let made: string | null = null;
    void openSavedVideo(plain, { touch: save }).then((blob) => {
      if (gone) return;
      made = blob ? copyAddress(blob, plain) : null;
      setCopy({ of: plain, src: made ?? plain, lost: !blob });
    });
    return () => {
      gone = true;
      if (made) URL.revokeObjectURL(made);
    };
  }, [plain, saved, save]);

  // Runs after every render: the video element may come later, or be a new one.
  const watching = useRef<{ element: HTMLVideoElement; plain: string; stop: () => void } | null>(
    null,
  );
  useEffect(() => {
    const element = save && (!saved || lost) ? video.current : null;
    if (watching.current?.element === element && watching.current?.plain === plain) return;
    watching.current?.stop();
    watching.current = null;
    if (!element) return;
    const check = () => {
      if (!loadedToEnd(element)) return;
      saveWatchedVideo(plain);
      stop();
    };
    const stop = () => {
      for (const name of LOADING) element.removeEventListener(name, check);
    };
    for (const name of LOADING) element.addEventListener(name, check);
    watching.current = { element, plain, stop };
    check();
  });
  useEffect(
    () => () => {
      watching.current?.stop();
      watching.current = null;
    },
    [],
  );

  if (!saved) return src;
  return copy?.of === plain ? copy.src + part : undefined;
}
