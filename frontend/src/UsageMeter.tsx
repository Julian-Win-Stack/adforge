import { useEffect, useRef, useState } from "react";
import type { FreeAdsLimit, ShopOffer } from "./api";
import { CloseIcon } from "./icons";
import { OfferBox } from "./OfferBox";
import { DOWNLOAD_ASKS } from "./offerText";
import type { OfferPlace } from "./pageSeen";

/** What the free-ads meter at the foot of the chat list shows (ticket #1585). */
export type Meter = {
  text: string;
  /** How full its bar is, 0 to 1, or null for no bar. */
  bar: number | null;
  /** Whether the quiet "Card saved" line shows under it. */
  saved: boolean;
  /** Whether it links to the Pricing window: only while the account is offered something. */
  pricing: boolean;
};

/** Whether the account still counts only its free ads: no month of the offer. */
function onlyFree(limit: FreeAdsLimit): boolean {
  return !limit.month;
}

/** The meter's count of free ads, for an account with 1 or with more. */
function freeCount(limit: FreeAdsLimit): string {
  if (limit.free_ads === 0) return "No free ads left";
  if (limit.free_ads === 1) return limit.free_left === 0 ? "Free ad used" : "1 free ad left";
  return `${limit.free_left} of ${limit.free_ads} free ads left`;
}

export function meterOf(limit: FreeAdsLimit): Meter {
  let text: string;
  let bar: number | null;
  if (onlyFree(limit)) {
    text = freeCount(limit);
    bar = limit.free_ads > 0 ? Math.min(1, limit.free_left / limit.free_ads) : 0;
  } else {
    // The month's number is a silent limit: a shop reads "unlimited" until none is left.
    text = limit.left > 0 ? "Unlimited ads" : "0 ads left";
    bar = limit.left > 0 ? null : 0;
  }
  return {
    text,
    bar,
    saved: limit.month?.kind === "free_until_launch",
    pricing: Boolean(limit.offer),
  };
}

/** The Pricing window's first line: what the account has left. */
export function pricingCountLine(limit: FreeAdsLimit): string {
  if (onlyFree(limit) && limit.free_ads === 0) return "You have no ads left.";
  if (onlyFree(limit) && limit.free_ads === 1) {
    return limit.free_left === 0 ? "You have used your free ad." : "You have 1 free ad left.";
  }
  if (onlyFree(limit)) {
    return limit.free_left === 0
      ? `You have used your ${limit.free_ads} free ads.`
      : `You have ${limit.free_left} of ${limit.free_ads} free ads left.`;
  }
  return limit.left === 0 ? "You have no ads left." : "You have unlimited ads.";
}

/** The meter at the foot of the chat list: the count, its bar, and See pricing. */
export function UsageMeter({ limit, onPricing }: { limit: FreeAdsLimit; onPricing: () => void }) {
  const meter = meterOf(limit);
  return (
    <div className="usage-meter" data-area="Usage meter">
      <div className="usage-meter-head">
        <span className="usage-meter-count" role="status">
          {meter.text}
        </span>
        {meter.pricing && (
          <button type="button" className="usage-meter-link" onClick={onPricing}>
            See pricing
          </button>
        )}
      </div>
      {meter.bar !== null && (
        <div className="usage-meter-track" aria-hidden="true">
          <div className="usage-meter-fill" style={{ width: `${meter.bar * 100}%` }} />
        </div>
      )}
      {meter.saved && <p className="usage-meter-note">Card saved. Free until launch day.</p>}
    </div>
  );
}

/** The Pricing window: the count, then the founding offer box with the server's own words.
 * It opens from the meter's See pricing, or by a press on a locked Download (`seenAs` says
 * which). Then its title says what the download needs, and there is no count.
 * Its button opens Stripe's card page (`card`) or pay page (`pay`, `retry`) through
 * `onPress`, which leaves the page on success. */
export function PricingWindow({
  limit,
  onPress,
  onClose,
  seenAs,
}: {
  limit: FreeAdsLimit;
  seenAs: OfferPlace;
  onPress: (kind: ShopOffer["kind"]) => Promise<void>;
  onClose: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const offer = limit.offer;
  const asked = seenAs === "download" && offer ? DOWNLOAD_ASKS[offer.kind] : null;
  const title = asked ?? "Pricing";
  const dialog = useRef<HTMLDivElement>(null);

  // Focus goes into the window, so Escape closes it, and back where it was after.
  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    dialog.current?.focus({ preventScroll: true });
    return () => before?.focus();
  }, []);

  async function press(kind: ShopOffer["kind"]) {
    if (busy) return;
    setBusy(true);
    setProblem(null);
    try {
      // On success the browser leaves for Stripe, so the button stays busy.
      await onPress(kind);
    } catch {
      setProblem("That didn't go through. Try again.");
      setBusy(false);
    }
  }

  return (
    <div className="dialog-backdrop" onMouseDown={onClose}>
      <div
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className="invite-dialog pricing-window"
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
          <h2>{title}</h2>
          <button type="button" className="icon-button" aria-label="Close" onClick={onClose}>
            <CloseIcon size={14} />
          </button>
        </div>
        {asked === null && (
          <p className="invite-dialog-text pricing-window-count">{pricingCountLine(limit)}</p>
        )}
        {offer && (
          <OfferBox
            founderNote={offer.founder_note}
            founderVideo={offer.video}
            lines={offer.lines}
            button={offer.button}
            note={offer.note}
            buttonNote={offer.button_note}
            smallPrint={offer.small_print}
            termsUrl={offer.terms_url}
            onPress={() => void press(offer.kind)}
            busy={busy}
            seenAs={seenAs}
          />
        )}
        {problem && <p className="limit-stop-problem pricing-window-problem">{problem}</p>}
      </div>
    </div>
  );
}
