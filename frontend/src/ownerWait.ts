/** What the shop owner waits for, as the chat poll's X-Owner-Wait says (spec #1475), and the
 * times the chat tells them. A new measurement changes the minutes here. */

/** The first Ideas card is on its way after the owner's product link. */
export type OwnerWait = { for: "ideas" };

/** Minutes told for the first Ideas card: median 141 s on 16 real chats, Dec 6 to 7 2026. */
export const IDEAS_MINUTES = 2;
/** The row's clock past this many seconds says the ideas are late. */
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

/** The working row's head line while the ideas are on their way, `seconds` into its clock. */
export function ideasHeadLine(seconds: number): string {
  if (seconds > IDEAS_LATE_SECONDS) return LATE_LINE;
  return `Your three ideas arrive in about ${IDEAS_MINUTES} minutes`;
}
