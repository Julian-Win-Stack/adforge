import { useEffect, useState } from "react";
import { endFixPointer, readFixPointer, type FixPointerEnd } from "./api";

/** The pointer at Mark a fix on the shown ad (ticket #1807). */
export type FixPointer = {
  /** Whether this ad's Mark a fix button is lit, with the bubble under it. */
  shows: (ad: number) => boolean;
  /** The owner pressed Mark a fix or the bubble's X: gone for good for this ad. */
  end: (ad: number, how: FixPointerEnd) => void;
};

/** What the page knows of one chat's pointers. `ended` holds the ads ended on this page:
 * never shown again here, whatever a late answer from the server says. */
type Pointers = { session: string | null; ads: ReadonlySet<number>; ended: ReadonlySet<number> };

/** A lit Mark a fix button and a bubble pointing at it, under each finished ad of a shop
 * owner's first batch, from the moment the Your ads panel shows its video. The server says
 * which ads of the chat still show it; asked again each time an ad of the chat finishes.
 *
 * `finished` lists the chat's ads that have a finished video. */
export function useFixPointer({
  sessionId,
  asks,
  finished,
}: {
  sessionId: string | null;
  /** False for staff and for a chat that isn't the signed-in person's own. */
  asks: boolean;
  finished: readonly number[];
}): FixPointer {
  const [held, setHeld] = useState<Pointers>(() => empty(sessionId));
  let state = held;
  if (held.session !== sessionId) {
    // Another chat: nothing of this one's carries over.
    state = empty(sessionId);
    setHeld(state);
  }
  const enabled = asks && sessionId !== null;
  const known = [...finished].sort((a, b) => a - b).join(",");

  useEffect(() => {
    if (!asks || sessionId === null || known === "") return;
    let current = true;
    readFixPointer(sessionId)
      .then((ads) => {
        if (!current) return;
        setHeld((before) =>
          before.session === sessionId ? { ...before, ads: new Set(ads) } : before,
        );
      })
      .catch(() => undefined);
    return () => {
      current = false;
    };
  }, [asks, sessionId, known]);

  return {
    shows: (ad) => enabled && state.ads.has(ad) && !state.ended.has(ad),
    end: (ad, how) => {
      if (!enabled || sessionId === null || !state.ads.has(ad) || state.ended.has(ad)) return;
      setHeld((before) => ({ ...before, ended: new Set(before.ended).add(ad) }));
      // An end that fails is recorded with the page's other failed calls; the bubble goes.
      void endFixPointer(sessionId, ad, how).catch(() => undefined);
    },
  };
}

function empty(session: string | null): Pointers {
  return { session, ads: new Set(), ended: new Set() };
}
