/** What the shop owner waits for, as the chat poll's X-Owner-Wait says (spec #1475), and the
 * times the chat tells them. A new measurement changes the minutes here. */

/** The first Ideas card is on its way after the owner's product link. */
export type OwnerWait = { for: "ideas" };

/** The clock past this many seconds says the ideas are late: the first Ideas card took a
 * median 141 s on 16 real chats, Dec 6 to 7 2026. No time is promised before that. */
export const IDEAS_LATE_SECONDS = 150;

export const LATE_LINE = "Taking a bit longer than usual. Still working.";

/** The ads wait's head line once its told minutes have run out, before it runs late. */
export const ALMOST_READY = "Almost ready";

/** The wait the header names, or null for none, an older server, or a wait this page
 * doesn't know. */
export function ownerWaitOf(header: string | null): OwnerWait | null {
  if (!header) return null;
  try {
    const wait = JSON.parse(header) as { for?: unknown } | null;
    return wait?.for === "ideas" ? { for: "ideas" } : null;
  } catch {
    return null;
  }
}

/** The line shown while the ideas are on their way, `seconds` into the clock: the late line
 * once they run late, else none. */
export function ideasLateLine(seconds: number): string | null {
  return seconds > IDEAS_LATE_SECONDS ? LATE_LINE : null;
}

/* The ads wait: measured Dec 2026, three ads made side by side took about 15 minutes,
   one ad about 6 (told as 8 to leave room); 2 and 4 or more are estimates. */

/** Minutes until the ads are ready, by how many ads are made: 1, 2, 3, then 4 or more. */
export const ADS_READY_MINUTES = { one: 8, two: 12, three: 15, more: 20 } as const;

/** Past the told time by this factor, the wait says it is taking a bit longer. */
export const LATE_AFTER = 1.25;

/** The minutes the owner is told for `ads` ads. */
export function adsReadyMinutes(ads: number): number {
  if (ads <= 1) return ADS_READY_MINUTES.one;
  if (ads === 2) return ADS_READY_MINUTES.two;
  if (ads === 3) return ADS_READY_MINUTES.three;
  return ADS_READY_MINUTES.more;
}

/** Whether a wait told as `minutes` has run late after `seconds`. */
export function runsLate(minutes: number, seconds: number): boolean {
  return seconds > minutes * 60 * LATE_AFTER;
}

/** Past the told time by this factor, the round is taken as left behind (an ad nobody went
 * on with) and the chat shows its usual working row instead of the wait box. */
export const LEFT_BEHIND_AFTER = 3;

/** Whether a wait told as `minutes` is left behind after `seconds`. */
export function leftBehind(minutes: number, seconds: number): boolean {
  return seconds > minutes * 60 * LEFT_BEHIND_AFTER;
}
