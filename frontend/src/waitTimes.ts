/** The times the app tells the shop owner a wait takes (spec #1475), in one place, so a new
 * measurement changes one number. Measured on the live app Dec 2026: three ads made side by
 * side took about 15 minutes, one ad about 6 (told as 8 to leave room); 2 and 4 or more are
 * estimates. */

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
