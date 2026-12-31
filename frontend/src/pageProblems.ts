/** Problems (spec #2138): the app's own errors, slow and failed calls, and a lost connection,
 * each a row that grows instead of repeating. */

import { onCallAnswered, onCallFailed } from "./api";
import { pageId } from "./lastTouch";
import { cut, NAME_LIMIT } from "./pageNames";
import { cutPath, withCutAddresses } from "./pagePaths";
import { listen, queue, swallow, visible, type Recording, type Row } from "./pageSeen";

const SAID_LIMIT = 200;
/** The same failed call is one row for this long, so staff's alerts still see one that goes on. */
const SAME_CALL_MS = 60_000;
const SLOW_MS = 5_000;
/** Most different errors one page load reports. */
const MOST_ERRORS = 50;

function onWindow(now: Recording, kind: string, handler: (event: Event) => void) {
  window.addEventListener(kind, handler);
  now.stops.push(() => window.removeEventListener(kind, handler));
}

// --- Calls -----------------------------------------------------------------------------------

type Failing = { row: Row; first: number; ready: boolean };

export function startCalls(now: Recording) {
  const failing = new Map<string, Failing>();

  function failed(method: string, url: string, response: Response | null) {
    const status = response?.status ?? 0;
    // Nobody signed in is an answer, not a failure.
    if (status === 401 && url.split(/[?#]/)[0] === "/api/auth/me/") return;
    const path = cutPath(url);
    const at = Date.now();
    const same = `${method.toUpperCase()} ${path} ${status}`;
    const before = failing.get(same);
    if (before && at - before.first < SAME_CALL_MS) {
      before.row.times = (before.row.times as number) + 1;
      before.row.seconds = Math.round((at - before.first) / 1000);
      if (before.ready) queue(before.row, before.first);
      return;
    }
    const row: Row = {
      kind: "failed_call",
      id: pageId(),
      method: method.toUpperCase(),
      path,
      status,
      said: "",
      times: 1,
      seconds: 0,
    };
    const one = { row, first: at, ready: false };
    failing.set(same, one);
    const put = swallow(() => {
      one.ready = true;
      if (!now.over) queue(row, at);
    });
    if (!response) {
      put();
      return;
    }
    response
      .clone()
      .json()
      .then(
        (answer: { detail?: unknown; code?: unknown }) => {
          if (typeof answer?.detail === "string") row.said = cut(answer.detail, SAID_LIMIT);
          if (typeof answer?.code === "string") row.code = cut(answer.code, NAME_LIMIT);
        },
        () => undefined,
      )
      .finally(put);
  }

  now.stops.push(onCallFailed(swallow(failed)));
  // A phone freezes a page that isn't on screen, so an answer can wait there for minutes with
  // nobody watching: only the time on screen makes a call slow.
  const away: { from: number; to: number }[] = [];
  let left = visible() ? null : Date.now();
  listen(
    now,
    "visibilitychange",
    swallow(() => {
      if (!visible()) {
        left ??= Date.now();
      } else if (left !== null) {
        away.push({ from: left, to: Date.now() });
        left = null;
      }
    }),
  );

  function onScreen(ms: number) {
    const until = Date.now();
    const looks = left === null ? away : [...away, { from: left, to: until }];
    return looks.reduce(
      (rest, one) => rest - Math.max(0, one.to - Math.max(one.from, until - ms)),
      ms,
    );
  }

  now.stops.push(
    onCallAnswered(
      swallow((method: string, url: string, took: number, status: number) => {
        const ms = onScreen(took);
        if (ms < SLOW_MS) return;
        queue({ kind: "slow_call", method, path: cutPath(url), ms: Math.round(ms), status });
      }),
    ),
  );
}

// --- Errors ----------------------------------------------------------------------------------

/** A script's name and line, from its address or from an error's own trace. Blank for a line of
 * the page itself, whose address may hold a link's token. */
function whereIn(words: string): string {
  const found = words.match(/([\w@.-]+\.(?:m?jsx?|tsx?))(?:\?[^:\s]*)?:(\d+)/);
  return found ? cut(`${found[1]}:${found[2]}`, NAME_LIMIT) : "";
}

export function startErrors(now: Recording) {
  const rows = new Map<string, { row: Row; first: number }>();

  function tell(said: string, where: string, how: string) {
    const message = cut(withCutAddresses(said), SAID_LIMIT);
    // A browser's word about its own layout timing: nothing broke.
    if (message.startsWith("ResizeObserver loop")) return;
    let one = rows.get(message);
    if (one) {
      one.row.times = (one.row.times as number) + 1;
    } else {
      if (rows.size >= MOST_ERRORS) return;
      const row = { kind: "app_error", id: pageId(), message, where, how, times: 1 };
      one = { row, first: Date.now() };
      rows.set(message, one);
    }
    queue(one.row, one.first);
  }

  onWindow(
    now,
    "error",
    swallow((event) => {
      if (!(event instanceof ErrorEvent)) return;
      // Thrown by something the person added to their browser, not by the app.
      if (/^[a-z-]+-extension:/.test(event.filename)) return;
      const where = event.filename ? whereIn(`${event.filename}:${event.lineno}`) : "";
      tell(event.message || String(event.error ?? ""), where, "error");
    }),
  );
  onWindow(
    now,
    "unhandledrejection",
    swallow((event) => {
      const { reason } = event as PromiseRejectionEvent;
      const stack = reason instanceof Error ? (reason.stack ?? "") : "";
      if (/[a-z]-extension:/.test(stack)) return;
      const line = stack.split("\n").find((one) => /:\d+:\d+\)?\s*$/.test(one)) ?? "";
      const said = reason instanceof Error ? `${reason.name}: ${reason.message}` : String(reason);
      tell(said, whereIn(line.trim()), "promise");
    }),
  );
}

// --- The connection --------------------------------------------------------------------------

export function startConnection(now: Recording) {
  let gone: { id: string; at: number } | null = null;
  const tell = () => {
    if (!gone) return;
    const seconds = Math.round((Date.now() - gone.at) / 1000);
    queue({ kind: "offline", id: gone.id, seconds }, gone.at);
  };
  const lost = swallow(() => {
    gone ??= { id: pageId(), at: Date.now() };
    tell();
  });
  onWindow(now, "offline", lost);
  onWindow(
    now,
    "online",
    swallow(() => {
      tell();
      gone = null;
    }),
  );
  if (navigator.onLine === false) lost();
  now.leaving.push(tell);
}
