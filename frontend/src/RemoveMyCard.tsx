import { useEffect, useRef, useState } from "react";
import { ApiError, removeMyCard, type FreeAdsLimit } from "./api";

/** The small window behind "Remove my card" in a shop's account menu: asks once, then takes the
 * card off and hands on the account's limit, now with no month. */
export function RemoveMyCardWindow({
  onRemoved,
  onClose,
}: {
  onRemoved: (limit: FreeAdsLimit | null) => void;
  onClose: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const dialog = useRef<HTMLDivElement>(null);

  // Focus goes into the window, so Escape closes it, and back where it was after.
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    dialog.current?.focus({ preventScroll: true });
    return () => before?.focus();
  }, []);

  async function remove() {
    if (busy) return;
    setBusy(true);
    setProblem(null);
    try {
      onRemoved(await removeMyCard());
    } catch (e) {
      setProblem(e instanceof ApiError ? e.message : "That didn't go through. Try again.");
      setBusy(false);
    }
  }

  return (
    <div className="dialog-backdrop" onMouseDown={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-label="Remove your card?"
        className="invite-dialog"
        tabIndex={-1}
        ref={dialog}
        onMouseDown={(event) => event.stopPropagation()}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            onClose();
          }
        }}
      >
        <div className="invite-dialog-head">
          <h2>Remove your card?</h2>
        </div>
        <p className="invite-dialog-text">
          You are not charged. Downloading locks again until you add a card.
        </p>
        <div className="remove-my-card-actions">
          <button
            type="button"
            className="gate-button"
            disabled={busy}
            onClick={() => void remove()}
          >
            Remove my card
          </button>
          <button type="button" className="text-button tap-area" onClick={onClose}>
            Keep it
          </button>
        </div>
        {problem && (
          <p role="alert" className="gate-error">
            {problem}
          </p>
        )}
      </div>
    </div>
  );
}
