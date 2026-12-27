/** Records a shop owner's screen while the app is on it, for staff to watch on Activity
 * (RecordingPage.tsx): rrweb writes down the page and each change to it, and this sends that
 * to the server a few seconds at a time (backend/activity/screens.py).
 *
 * One recording is one page load, from opening the app to leaving it. While the tab is hidden
 * nothing is recorded; coming back carries on the same recording from a fresh picture of the
 * page. Quiet waits are recorded like anything else. Every text box is masked before anything
 * leaves the browser, and a picked file's name goes as "a file". Any failure is swallowed: the app goes on without a recording.
 *
 * No name in here holds a word that privacy blockers match. */

import { csrfToken } from "./api";
import { withRealAddresses } from "./copyAddresses";
import { pageRecorded } from "./pageSeen";

const FLUSH_MS = 5_000;
/** The page was asleep (a closed laptop) when nothing ran in it for this long. */
const ASLEEP_MS = 60_000;
/** A browser finishes a call for a page that is going away when all of them together carry
 * less than 64 KB. */
const LAST_CALL_BYTES = 60_000;
/** This much waiting goes at once, so little is left to send when the page closes. */
const SEND_NOW = 40_000;
/** Waiting for a server that can't be reached, a page keeps no more than about this. */
const MOST_WAITING = 20_000_000;

/** The event that says the person left the page here: the tab hidden or closed, or the
 * computer asleep. The player skips from it to the next picture of the page. */
export const AWAY = "away";

/** A few seconds of the recording. It waits until the server has it. */
type Part = { number: number; json: string; sending: boolean };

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

function bytes(body: BodyInit): number {
  return typeof body === "string" ? new Blob([body]).size : (body as ArrayBuffer).byteLength;
}

async function post(page: string, number: number, body: BodyInit): Promise<Response> {
  const token = csrfToken();
  const headers: Record<string, string> = { "Content-Type": "application/octet-stream" };
  if (token !== null) headers["X-CSRFToken"] = token;
  const send = (keepalive: boolean) =>
    fetch(`/api/seen/screen/?page=${encodeURIComponent(page)}&number=${number}`, {
      method: "POST",
      headers,
      body,
      keepalive,
    });
  if (bytes(body) >= LAST_CALL_BYTES) return send(false);
  // Refused when the calls under way already carry too much: then as any other call.
  return send(true).catch(() => send(false));
}

/** `work` with any failure swallowed: recording never breaks the app. */
function swallow<A extends unknown[]>(work: (...args: A) => void): (...args: A) => void {
  return (...args) => {
    try {
      work(...args);
    } catch {
      // Recording never breaks the app.
    }
  };
}

const FILE_NAME = /.\.[a-z0-9]{2,5}$/i;

/** The names of the files the person picks, drops or pastes, which the page then shows. */
function pickedNames(names: Set<string>): () => void {
  const picked = swallow((event: Event) => {
    const files =
      (event.target instanceof HTMLInputElement && event.target.files) ||
      (event as DragEvent).dataTransfer?.files ||
      (event as ClipboardEvent).clipboardData?.files;
    for (const { name } of files ?? []) {
      // As it stands inside JSON.
      if (FILE_NAME.test(name)) names.add(JSON.stringify(name).slice(1, -1));
    }
  });
  const kinds = ["input", "change", "drop", "paste"];
  // From the window: rrweb hears the same press of a file box from the document.
  kinds.forEach((kind) => window.addEventListener(kind, picked, true));
  return () => kinds.forEach((kind) => window.removeEventListener(kind, picked, true));
}

/** Starts keeping the screen of the page load that `startRecording` (pageSeen.ts) began.
 * Returns a way to stop, on signing out. */
export function keepScreen(): () => void {
  const page = pageRecorded();
  if (page === null) return () => undefined;
  let record: typeof import("@rrweb/record").record | null = null;
  let stopRecord: (() => void) | null = null;
  let stopped = false;
  /** Events in no part yet, each as JSON, and their length together. */
  let waiting: string[] = [];
  let length = 0;
  /** Parts the server does not have yet, oldest first. */
  let parts: Part[] = [];
  let next = 0;
  let flushing = false;
  /** When the page last ran, and whether it has just woken from a sleep. */
  let alive = Date.now();
  let waking = false;

  const names = new Set<string>();
  const forgetNames = pickedNames(names);

  const keep = (event: unknown) => {
    let json = withRealAddresses(JSON.stringify(event));
    for (const name of names) json = json.replaceAll(name, "a file");
    waiting.push(json);
    length += json.length;
  };
  const cut = () => {
    if (waiting.length === 0) return;
    parts.push({ number: next++, json: `[${waiting.join(",")}]`, sending: false });
    waiting = [];
    length = 0;
  };
  const begin = () => {
    if (stopped || stopRecord || !record || document.visibilityState === "hidden") return;
    alive = Date.now();
    stopRecord =
      record({
        emit: happened,
        maskAllInputs: true,
        // Masking leaves out a file box, whose value is the picked file's name.
        blockSelector: 'input[type="file"]',
        sampling: { scroll: 150 },
      }) ?? null;
    // The first picture of the page goes at once: without it the rest shows nothing.
    void flush();
  };
  const pause = (at: number) => {
    if (!stopRecord) return;
    stopRecord();
    stopRecord = null;
    keep({ type: 5, data: { tag: AWAY, payload: {} }, timestamp: at });
  };
  /** True when the page slept: the person was away from the last thing it did until now, and
   * the recording carries on from a new picture. */
  const slept = () => {
    const now = Date.now();
    if (waking || now - alive <= ASLEEP_MS) {
      alive = now;
      return waking;
    }
    waking = true;
    const since = alive;
    // Not at once: this may be inside a call of rrweb's.
    queueMicrotask(
      swallow(() => {
        waking = false;
        pause(since);
        begin();
      }),
    );
    return true;
  };
  const happened = swallow((event: unknown) => {
    // What changes on waking is in the new picture.
    if (stopRecord && slept()) return;
    keep(event);
    if (length > SEND_NOW) void flush();
  });

  /** Sends one part; whether the server is done with it. */
  async function send(part: Part, body: BodyInit | Promise<BodyInit>): Promise<boolean> {
    part.sending = true;
    try {
      const answer = await post(page!, part.number, body instanceof Promise ? await body : body);
      // Too many calls or a server restarting: again later. Any other refusal stays one.
      if (answer.status >= 500 || answer.status === 429) return false;
      parts = parts.filter((one) => one !== part);
      return true;
    } catch {
      return false;
    } finally {
      part.sending = false;
    }
  }

  /** Sends what is waiting, oldest first, until a call fails: the rest goes next time. */
  async function flush() {
    cut();
    if (flushing) return;
    flushing = true;
    try {
      for (;;) {
        const part = parts.find((one) => !one.sending);
        if (!part || !(await send(part, packed(part.json)))) break;
      }
    } finally {
      flushing = false;
    }
    if (parts.reduce((all, one) => all + one.json.length, 0) > MOST_WAITING) {
      pause(Date.now());
      parts = [];
      waiting = [];
      length = 0;
      begin();
    }
  }

  const leave = () => {
    if (!stopRecord) return;
    const now = Date.now();
    pause(now - alive > ASLEEP_MS ? alive : now);
    cut();
    // The page may be gone before anything is gzipped, so the last part goes as it is.
    const last = parts[parts.length - 1];
    if (bytes(last.json) < LAST_CALL_BYTES) void send(last, last.json);
    void flush();
  };
  const seen = swallow(() => (document.visibilityState === "hidden" ? leave() : begin()));
  const left = swallow(leave);
  const tick = setInterval(
    swallow(() => {
      if (stopRecord) slept();
      void flush();
    }),
    FLUSH_MS,
  );
  document.addEventListener("visibilitychange", seen);
  window.addEventListener("pagehide", left);
  void import("@rrweb/record").then(
    swallow((loaded: typeof import("@rrweb/record")) => {
      record = loaded.record;
      begin();
    }),
    () => undefined,
  );

  return swallow(() => {
    stopped = true;
    leave();
    clearInterval(tick);
    forgetNames();
    document.removeEventListener("visibilitychange", seen);
    window.removeEventListener("pagehide", left);
  });
}
