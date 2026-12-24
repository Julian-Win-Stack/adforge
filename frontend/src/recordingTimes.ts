/** What the player of a screen recording needs from its events (RecordingPage.tsx). */

import type { eventWithTime } from "@rrweb/types";
import { AWAY } from "./screenKeeper";

/** How long the player stays on the last picture before the person comes back. */
const AWAY_SHOWN_MS = 1_000;

/** One unbroken stretch of the app on the person's screen: when it began by their clock,
 * where that is in the player, how long it is, and how long they were away before it. */
export type Stretch = { began: number; at: number; length: number; away: number };

/** The events with the times the person was away cut to a second, and the stretches between
 * them. A quiet wait on the page is not away: it plays in full. */
export function withoutAway(events: eventWithTime[]): {
  events: eventWithTime[];
  stretches: Stretch[];
} {
  const sorted = [...events].sort((a, b) => a.timestamp - b.timestamp);
  const kept: eventWithTime[] = [];
  const stretches: Stretch[] = [];
  let cut = 0;
  let leftAt: number | null = null;
  for (const event of sorted) {
    const away = leftAt === null ? 0 : event.timestamp - leftAt;
    if (away > AWAY_SHOWN_MS) cut += away - AWAY_SHOWN_MS;
    const timestamp = event.timestamp - cut;
    const at = timestamp - (kept[0]?.timestamp ?? timestamp);
    if (stretches.length === 0 || leftAt !== null) {
      stretches.push({ began: event.timestamp, at, length: 0, away });
    }
    const now = stretches[stretches.length - 1];
    now.length = at - now.at;
    kept.push({ ...event, timestamp });
    leftAt = event.type === 5 && event.data.tag === AWAY ? event.timestamp : null;
  }
  return { events: kept, stretches };
}

/** The stretch playing at `now`, a time in the player. */
export function stretchAt(stretches: Stretch[], now: number): Stretch {
  return stretches.filter((one) => one.at <= now).at(-1) ?? stretches[0];
}
