import { useCallback, useEffect, useRef, useState } from "react";
import { outreachSummary, type OutreachSummary } from "./outreachApi";

/** How often the count beside To send is asked for. It is no one using the app: only real
 * input counts as that (lastTouch.ts), so it holds no deploy. */
export const SUMMARY_REFRESH_MS = 60_000;

/** Staff only: how many rows wait on To send, and the mailboxes whose replies don't come in.
 * Null until the server said, and always for a shop. */
export function useOutreachSummary(staff: boolean) {
  const [summary, setSummary] = useState<OutreachSummary | null>(null);
  const newest = useRef(0);

  const refresh = useCallback(() => {
    if (!staff) return;
    const mine = ++newest.current;
    outreachSummary()
      .then((found) => {
        if (mine === newest.current) setSummary(found);
      })
      // It asks again by itself, and To send itself works without it.
      .catch(() => {});
  }, [staff]);

  useEffect(() => {
    refresh();
    const asking = window.setInterval(() => {
      if (document.visibilityState !== "hidden") refresh();
    }, SUMMARY_REFRESH_MS);
    return () => {
      newest.current += 1;
      window.clearInterval(asking);
    };
  }, [refresh]);

  return { summary, refresh };
}
