import { useEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import { FullscreenIcon } from "./icons";

type NativeVideo = HTMLVideoElement & { webkitEnterFullscreen?: () => void };

/** Wraps a video with its own full-screen button, because a browser's built-in controls can
 * hide theirs (a narrow player, or `controlsList="nofullscreen"`). By default the video itself
 * goes full screen with the browser's controls; `whole` sends the frame instead, so things drawn
 * over the video come along. iPhone Safari, which has no element full screen, opens the video
 * in its own player. */
export function FullscreenFrame({
  video,
  name,
  className,
  whole = false,
  children,
}: {
  video: RefObject<HTMLVideoElement | null>;
  /** The button's accessible name. */
  name: string;
  className?: string;
  whole?: boolean;
  children: ReactNode;
}) {
  const frame = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(false);
  const [error, setError] = useState(false);

  useEffect(() => {
    const changed = () => {
      const shown = document.fullscreenElement;
      setOpen(shown !== null && (shown === frame.current || shown === video.current));
    };
    document.addEventListener("fullscreenchange", changed);
    return () => document.removeEventListener("fullscreenchange", changed);
  }, [video]);

  async function toggle() {
    setError(false);
    try {
      const target: HTMLElement | null = whole ? frame.current : video.current;
      if (target && document.fullscreenElement === target) {
        await document.exitFullscreen();
      } else if (target?.requestFullscreen) {
        await target.requestFullscreen();
      } else {
        const native = video.current as NativeVideo | null;
        if (!native?.webkitEnterFullscreen) throw new Error("Full screen unavailable");
        native.webkitEnterFullscreen();
      }
    } catch {
      setError(true);
    }
  }

  return (
    <div className={className ? `fullscreen-frame ${className}` : "fullscreen-frame"} ref={frame}>
      {children}
      <button
        type="button"
        className="fullscreen-button tap-area"
        onClick={toggle}
        aria-label={open ? "Exit full screen" : name}
        title={open ? "Exit full screen" : "Full screen"}
      >
        <FullscreenIcon />
      </button>
      {error && (
        <p className="fullscreen-error" role="alert">
          Couldn't open full screen. Try again or use another browser.
        </p>
      )}
    </div>
  );
}
