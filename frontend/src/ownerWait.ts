/** What the shop owner waits for, as the chat poll's X-Owner-Wait says (spec #1475), and the
 * times the chat tells them. A new measurement changes the minutes here. */

/** The first Ideas card is on its way after the owner's product link. */
export type OwnerWait = { for: "ideas" };

/** The clock past this many seconds says the ideas are late: the first Ideas card took a
 * median 141 s on 16 real chats, Dec 6 to 7 2026. No time is promised before that. */
export const IDEAS_LATE_SECONDS = 150;

export const LATE_LINE = "Taking a bit longer than usual. Still working.";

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

/* The ads wait, measured on the live app from the pick to every picked ad's finished video in
   the chat, on waits with no stop and no owner message between, Dec 13 to 16 2026 (spec #1787):
   1 ad (22 waits) 7 to 22 minutes, median 12.7, 19 of 22 within 20; 2 ads (2 waits) 22 and 25;
   3 ads (8 waits, one chat at a time) 17 to 27, median 22, all within 30; 3 ads while about 5
   chats made ads at once (33 waits) 19 to 47, median 30. 4 or more ads were never measured:
   their 30 to 40 is an estimate to correct once such waits exist. */

/** The minutes the owner is told, low to high, by how many ads are made: 1, 2, 3, then 4 or
 * more. */
export const ADS_READY_MINUTES = {
  one: [10, 20],
  two: [20, 30],
  three: [20, 30],
  more: [30, 40],
} as const;

/** The range of minutes the owner is told for `ads` ads, low and high. */
export function adsReadyMinutes(ads: number): readonly [number, number] {
  if (ads <= 1) return ADS_READY_MINUTES.one;
  if (ads === 2) return ADS_READY_MINUTES.two;
  if (ads === 3) return ADS_READY_MINUTES.three;
  return ADS_READY_MINUTES.more;
}

/** The ads wait's head line once its clock passes the top of the told range. */
export const ADS_LATE_LINE = "Taking longer than usual. Still working.";

/** Whether a wait whose told range tops out at `high` minutes has run late after `seconds`. */
export function runsLate(high: number, seconds: number): boolean {
  return seconds > high * 60;
}

/** Past the top of the told range by this factor, the round is taken as left behind (an ad
 * nobody went on with) and the chat shows its usual working row instead of the wait box. */
export const LEFT_BEHIND_AFTER = 2;

/** Whether a wait whose told range tops out at `high` minutes is left behind after `seconds`. */
export function leftBehind(high: number, seconds: number): boolean {
  return seconds > high * 60 * LEFT_BEHIND_AFTER;
}
