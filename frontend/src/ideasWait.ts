import { useEffect, useState } from "react";
import { type IdeasWait, getIdeasWait } from "./api";

/** How often the page asks for the first ideas wait's steps. */
export const IDEAS_WAIT_EVERY_MS = 1000;

/** The newest answer of the ideas-wait endpoint for `sessionId`, asked once a second while
 * `asking` (the ideas wait is on and the agent works). A failed ask keeps the last answer and
 * tries again; a 204 stops asking (keeping the last answer) until `asking` starts again. */
export function useIdeasWait(sessionId: string | null, asking: boolean): IdeasWait | null {
  const [wait, setWait] = useState<IdeasWait | null>(null);
  useEffect(() => {
    if (sessionId === null || !asking) return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    async function ask(id: string) {
      try {
        const answer = await getIdeasWait(id);
        if (stopped) return;
        // A 204 mid-wait means the card is made: the last answer stays until the chat's poll
        // ends the wait, so the steps never flash back to the working row before the card.
        if (answer === null) return;
        setWait(answer);
      } catch {
        if (stopped) return;
      }
      timer = setTimeout(() => void ask(id), IDEAS_WAIT_EVERY_MS);
    }
    void ask(sessionId);
    return () => {
      stopped = true;
      clearTimeout(timer);
      setWait(null);
    };
  }, [sessionId, asking]);
  return asking ? wait : null;
}
