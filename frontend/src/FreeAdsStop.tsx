import { createContext, useContext, useEffect, useState, type ReactNode } from "react";

import type { FreeAdsLimit, ShopOffer } from "./api";
import { OfferBox } from "./OfferBox";
import { outOfAdsSeen } from "./pageSeen";

/** Asks staff for more ads from the open chat; the chat provides it. Every stop box shows
 * the Ask button when it is there. */
export const AskForMoreAds = createContext<(() => Promise<void>) | null>(null);

/** Sends the browser to Stripe's page for the offer's button in the open chat (spec #1544):
 * the card page for `card`, the pay page for `pay` and `retry`. The chat provides it to the
 * shop owner only. */
export const OpenOfferPage = createContext<((kind: ShopOffer["kind"]) => Promise<void>) | null>(
  null,
);

/** The stop box's sentence: why no ad can start in this chat. The server's
 * `ChatLimit.sentence` says the same. */
export function stopSentence(limit: FreeAdsLimit): string {
  if (limit.paused) return "You've reached the limit for your free ads. Want to keep going?";
  if (limit.month || limit.free_ads === 0) return "You've used all your ads. Want to make more?";
  if (limit.free_ads === 1) return "You've used your free ad. Want to make more?";
  return `You've used your ${limit.free_ads} free ads. Want to make more?`;
}

/** Whether no new ad can start in this chat. */
export function stopped(limit: FreeAdsLimit | null | undefined): limit is FreeAdsLimit {
  return limit != null && (limit.left === 0 || limit.paused);
}

/** The grey box shown when no ad can start: its sentence, and the button that asks staff
 * for more ads, or that it was asked. When the account is offered the founding offer, the
 * offer takes the place of both. */
export function LimitStop({ limit, children }: { limit: FreeAdsLimit; children?: ReactNode }) {
  const ask = useContext(AskForMoreAds);
  const openOfferPage = useContext(OpenOfferPage);
  const [asking, setAsking] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  // Staff hear of it even when the shop doesn't press Ask (spec #1830).
  useEffect(() => outOfAdsSeen(), []);

  async function openOfferNow(kind: ShopOffer["kind"]) {
    if (!openOfferPage || asking) return;
    setAsking(true);
    setProblem(null);
    try {
      // On success the browser leaves for Stripe, so the button stays busy.
      await openOfferPage(kind);
    } catch {
      setProblem("That didn't go through. Try again.");
      setAsking(false);
    }
  }

  if (limit.offer) {
    const offer = limit.offer;
    return (
      <div className="limit-stop limit-stop-offer">
        <OfferBox
          founderNote={offer.founder_note}
          founderVideo={offer.video}
          lines={offer.lines}
          button={offer.button}
          note={offer.note}
          buttonNote={offer.button_note}
          smallPrint={offer.small_print}
          termsUrl={offer.terms_url}
          onPress={openOfferPage ? () => void openOfferNow(offer.kind) : undefined}
          busy={asking}
          seenAs="stop"
        />
        {children}
        {problem && <p className="limit-stop-problem">{problem}</p>}
      </div>
    );
  }

  async function askNow() {
    if (!ask || asking) return;
    setAsking(true);
    setProblem(null);
    try {
      await ask();
    } catch {
      setProblem("That didn't go through. Try again.");
    } finally {
      setAsking(false);
    }
  }

  return (
    <div className="limit-stop">
      <p className="limit-stop-text" role="status">
        {stopSentence(limit)}
      </p>
      {children}
      {ask &&
        (limit.asked ? (
          <p className="limit-stop-asked">Asked. We'll email you.</p>
        ) : (
          <button
            type="button"
            className="text-button primary"
            disabled={asking}
            onClick={() => void askNow()}
          >
            Ask for more ads
          </button>
        ))}
      {problem && <p className="limit-stop-problem">{problem}</p>}
    </div>
  );
}
