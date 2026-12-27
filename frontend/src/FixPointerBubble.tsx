import { useLayoutEffect, useRef, type CSSProperties, type RefObject } from "react";
import { CloseIcon } from "./icons";

/** The area name staff's Activity page gives presses on the pointer and its lit button. */
export const FIX_POINTER_AREA = "Mark a fix pointer";

/** The bubble under the Your ads panel's buttons (ticket #1807), its arrow on the middle of
 * the Mark a fix button wherever the row wraps it. It sits in the page's flow, so it covers
 * nothing. */
export function FixPointerBubble({
  button,
  onClose,
}: {
  button: RefObject<HTMLButtonElement | null>;
  onClose: () => void;
}) {
  const bubble = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    const own = bubble.current;
    if (!own) return;
    function place() {
      const target = button.current;
      if (!own || !target) return;
      const at = target.getBoundingClientRect();
      const from = own.getBoundingClientRect();
      own.style.setProperty("--fix-pointer-arrow", `${at.left + at.width / 2 - from.left}px`);
    }
    place();
    if (typeof ResizeObserver === "undefined") return;
    const watcher = new ResizeObserver(place);
    watcher.observe(own);
    if (button.current) watcher.observe(button.current);
    return () => watcher.disconnect();
  }, [button]);

  return (
    <div
      ref={bubble}
      className="fix-pointer"
      role="note"
      data-area={FIX_POINTER_AREA}
      data-seen="Fix pointer"
      style={{ "--fix-pointer-arrow": "50%" } as CSSProperties}
    >
      <p className="fix-pointer-words">
        <strong>Something wrong?</strong> Pause the video where it's wrong, press <b>Mark a fix</b>,
        and tell the agent what to change. <em>Fixes are free.</em>
      </p>
      <button
        type="button"
        className="icon-button fix-pointer-close tap-area"
        aria-label="Close the Mark a fix tip"
        title="Close"
        onClick={onClose}
      >
        <CloseIcon size={12} />
      </button>
    </div>
  );
}
