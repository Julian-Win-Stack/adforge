import { createContext, useContext, useState, type ReactNode } from "react";

import type { FreeAdsLimit } from "./api";

/** Asks staff for more ads from the open chat; the chat provides it. Every stop box shows
 * the Ask button when it is there. */
export const AskForMoreAds = createContext<(() => Promise<void>) | null>(null);

/** How many free ads a limited account gets for its first product (spec #1535). */
export const FREE_ADS = 3;

function ads(count: number, free: boolean): string {
  return `${count} ${free ? "free " : ""}ad${count === 1 ? "" : "s"}`;
}

/** The quiet line by the message box: how many ads can still start in this chat. */
export function countLine(limit: FreeAdsLimit): string {
  return `${ads(limit.left, limit.left === limit.free_left)} left`;
}

/** What the Ideas card says under its ideas: how many of what is left the ticks use. */
export function usesLine(limit: FreeAdsLimit, ticked: number): string {
  if (limit.left === 0) return "You have no free ads left.";
  return `This uses ${ticked} of your ${ads(limit.left, limit.left === limit.free_left)}.`;
}

/** The stop box's sentence: why no ad can start in this chat. */
export function stopSentence(limit: FreeAdsLimit): string {
  if (limit.paused) return "You've reached the limit for your free ads. Want to keep going?";
  if ((limit.added ?? 0) > 0) return "You've used all your ads. Want to make more?";
  if (!limit.first_product)
    return `Your ${FREE_ADS} free ads were for your first product. Want to make ads for this one too?`;
  return `You've used your ${FREE_ADS} free ads. Want to make more?`;
}

/** Whether no new ad can start in this chat. */
export function stopped(limit: FreeAdsLimit | null | undefined): limit is FreeAdsLimit {
  return limit != null && (limit.left === 0 || limit.paused);
}

/** The grey box shown when no ad can start: its sentence, and the button that asks staff
 * for more ads, or that it was asked. */
export function LimitStop({ limit, children }: { limit: FreeAdsLimit; children?: ReactNode }) {
  const ask = useContext(AskForMoreAds);
  const [asking, setAsking] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);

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
