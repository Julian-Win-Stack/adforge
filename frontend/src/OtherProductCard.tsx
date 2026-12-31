import { createContext, useContext, useState } from "react";

import type { OtherProduct } from "./api";

/** Opens the chat of another product this chat showed, making it when there is none yet. The
 * chat provides it. */
export const OpenOtherProduct = createContext<((product: OtherProduct) => Promise<void>) | null>(
  null,
);

/** Under a message about another product: its photo, its name and the one button that starts
 * its ad in a chat of its own, or the way to that chat once it is open. Under a full chat's
 * last line it is this chat's own product, so only the button shows. `found`: the app searched
 * for it by name, so it may be the wrong one, and what to do then is said under the button. */
export function OtherProductCard({
  product,
  found = false,
}: {
  product: OtherProduct;
  found?: boolean;
}) {
  const open = useContext(OpenOtherProduct);
  const [opening, setOpening] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const [photoFailed, setPhotoFailed] = useState(false);
  const isOpen = product.opened !== null;
  const button = isOpen ? "Open it" : product.full_chat ? "Open a new chat" : "Make this ad";
  // The app's line above says it all once the chat is open, unless the product was shown here.
  const shown = !product.full_chat && (found || !isOpen);

  async function press() {
    if (!open || opening) return;
    setOpening(true);
    setProblem(null);
    try {
      await open(product);
    } catch (error) {
      setProblem(error instanceof Error ? error.message : "That didn't go through. Try again.");
    } finally {
      setOpening(false);
    }
  }

  return (
    <div
      className={shown ? "other-product other-product-shown" : "other-product"}
      role="group"
      aria-label={product.name || "Another product"}
    >
      <div className="other-product-row">
        {shown && product.photo && !photoFailed && (
          <img
            src={product.photo}
            alt=""
            referrerPolicy="no-referrer"
            onError={() => setPhotoFailed(true)}
          />
        )}
        {shown && (
          <a href={product.link} target="_blank" rel="noreferrer" className="other-product-name">
            {product.name || product.link}
          </a>
        )}
        {open && (
          <button
            type="button"
            className={`text-button tap-area ${isOpen ? "other-product-open" : "primary"}`}
            disabled={opening}
            onClick={() => void press()}
          >
            {opening ? "Opening…" : button}
          </button>
        )}
      </div>
      {found && !isOpen && (
        <p className="other-product-help">
          Not the right one? Paste its link here. Or tell me to show both in this ad.
        </p>
      )}
      {problem && <p className="other-product-help">{problem}</p>}
    </div>
  );
}
