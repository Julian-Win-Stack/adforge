/** Records a shop owner's screen while the app is on it, for staff to watch on Activity
 * (RecordingPage.tsx): rrweb writes down the page and each change to it, and this sends that
 * to the server a few seconds at a time (backend/activity/screens.py).
 *
 * One recording is one page load, from opening the app to leaving it. While the tab is hidden
 * nothing is recorded; coming back carries on the same recording from a fresh picture of the
 * page. Quiet waits are recorded like anything else. Every text box is masked before anything
 * leaves the browser. Any failure is swallowed: the app goes on without a recording.
 *
 * No name in here holds a word that privacy blockers match. */

import { csrfToken, pageRecorded } from "./pageSeen";
import { withRealAddresses } from "./copyAddresses";

const FLUSH_MS = 5_000;
/** The page was asleep (a closed laptop) when its clock skipped this much. */
const ASLEEP_MS = 60_000;
/** The most a browser sends for a page that is going away, with room to spare. */
const LAST_CALL_BYTES = 60_000;
/** Waiting for a server that can't be reached, a page keeps no more than about this. */
const MOST_WAITING = 20_000_000;

/** The event that says the person left the page here: the tab hidden or closed, or the
 * computer asleep. The player skips from it to the next picture of the page. */
export const AWAY = "away";

type Part = { number: number; body: BodyInit };

/** A part as it is sent: gzipped where the browser can. */
async function packed(json: string): Promise<BodyInit> {
  try {
    const small = new Blob([json]).stream().pipeThrough(new CompressionStream("gzip"));
    return await new Response(small).arrayBuffer();
  } catch {
    // An older browser: as it is.
    return json;
  }
}

function post(page: string, part: Part, keepalive = false): Promise<Response> {
  const token = csrfToken();
  const headers: Record<string, string> = { "Content-Type": "application/octet-stream" };
  if (token !== null) headers["X-CSRFToken"] = token;
  return fetch(`/api/seen/screen/?page=${encodeURIComponent(page)}&number=${part.number}`, {
    method: "POST",
    headers,
    body: part.body,
    keepalive,
  });
}

/** Starts keeping the screen of the page load that `startRecording` (pageSeen.ts) began.
 * Returns a way to stop, on signing out. */
export function keepScreen(): () => void {
  const page = pageRecorded();
  if (page === null) return () => undefined;
  let record: typeof import("@rrweb/record").record | null = null;
  let stopRecord: (() => void) | null = null;
  let stopped = false;
  /** Events not sent yet, each as JSON, and their length together. */
  let waiting: string[] = [];
  let length = 0;
  let next = 0;
  /** A part whose call failed: it goes again, before anything newer. */
  let failed: Part | null = null;
  let sending = false;
  let lastTick = Date.now();

  const put = (event: unknown) => {
    const json = withRealAddresses(JSON.stringify(event));
    waiting.push(json);
    length += json.length;
  };
  const take = () => {
    const json = `[${waiting.join(",")}]`;
    waiting = [];
    length = 0;
    return json;
  };
  const begin = () => {
    if (stopped || stopRecord || !record || document.visibilityState === "hidden") return;
    lastTick = Date.now();
    stopRecord = record({ emit: put, maskAllInputs: true, sampling: { scroll: 150 } }) ?? null;
    // The first picture of the page goes at once: without it the rest shows nothing.
    void flush();
  };
  const pause = (at: number) => {
    if (!stopRecord) return;
    stopRecord();
    stopRecord = null;
    put({ type: 5, data: { tag: AWAY, payload: {} }, timestamp: at });
  };

  async function flush() {
    if (sending || (!failed && waiting.length === 0)) return;
    sending = true;
    try {
      const part: Part = failed ?? { number: next++, body: await packed(take()) };
      failed = part;
      const answer = await post(page!, part);
      // Too many calls or a server restarting: again later. Any other refusal stays one.
      if (answer.ok || (answer.status < 500 && answer.status !== 429)) failed = null;
    } catch {
      // Not sent: it goes again with the next call.
    } finally {
      sending = false;
    }
    if (length > MOST_WAITING) {
      pause(Date.now());
      take();
      begin();
    }
  }

  const leave = () => {
    if (!stopRecord) return;
    pause(Date.now());
    // The page may be gone before an answer comes, so what is left goes in one last call.
    if (new Blob(waiting).size + waiting.length < LAST_CALL_BYTES) {
      void post(page, { number: next++, body: take() }, true).catch(() => undefined);
    } else {
      void flush();
    }
  };
  const swallow = (work: () => void) => () => {
    try {
      work();
    } catch {
      // Recording never breaks the app.
    }
  };
  const seen = swallow(() => (document.visibilityState === "hidden" ? leave() : begin()));
  const left = swallow(leave);
  const tick = setInterval(
    swallow(() => {
      const now = Date.now();
      if (stopRecord && now - lastTick > ASLEEP_MS) {
        pause(lastTick);
        begin();
      }
      lastTick = now;
      void flush();
    }),
    FLUSH_MS,
  );
  document.addEventListener("visibilitychange", seen);
  window.addEventListener("pagehide", left);
  void import("@rrweb/record").then(
    swallowLoaded((loaded) => {
      record = loaded.record;
      begin();
    }),
    () => undefined,
  );

  return swallow(() => {
    stopped = true;
    leave();
    clearInterval(tick);
    document.removeEventListener("visibilitychange", seen);
    window.removeEventListener("pagehide", left);
  });
}

function swallowLoaded<T>(work: (loaded: T) => void): (loaded: T) => void {
  return (loaded) => {
    try {
      work(loaded);
    } catch {
      // Recording never breaks the app.
    }
  };
}
