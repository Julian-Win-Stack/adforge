import type { ReactNode } from "react";

import type { FreeAdsLimit } from "./api";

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
  if (!limit.first_product)
    return `Your ${FREE_ADS} free ads were for your first product. Want to make ads for this one too?`;
  return `You've used your ${FREE_ADS} free ads. Want to make more?`;
}

/** Whether no new ad can start in this chat. */
export function stopped(limit: FreeAdsLimit | null | undefined): limit is FreeAdsLimit {
  return limit != null && (limit.left === 0 || limit.paused);
}

/** The grey box shown when no ad can start: its sentence, and whatever the owner can do about
 * it (later, the button that asks for more). */
export function LimitStop({ limit, children }: { limit: FreeAdsLimit; children?: ReactNode }) {
  return (
    <div className="limit-stop" role="status">
      <p className="limit-stop-text">{stopSentence(limit)}</p>
      {children}
    </div>
  );
}
