/** Tells the server that someone is using the page, so a deploy waits until nobody has for 5
 * minutes (backend/activity/touches.py). It runs on every page, for everyone: staff, shops and
 * visitors with no account. Only real input counts (a click, tap, scroll, key or moving mouse),
 * so a tab left open and untouched says nothing. It sends no more than that, and a failure in
 * here is swallowed. */

const EVERY_MS = 20_000;
/** `scroll` is left out on purpose: the chat scrolls itself as an answer comes in. */
const INPUTS = ["pointerdown", "keydown", "input", "wheel", "touchmove"] as const;

let page: string | null = null;
let timer: ReturnType<typeof setTimeout> | null = null;
/** Touched again since the last call, so another goes out when the 20 s are over. */
let waiting = false;

function pageId(): string {
  try {
    return crypto.randomUUID();
  } catch {
    return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  }
}

function tell() {
  waiting = false;
  page ??= pageId();
  // Not apiFetch: a failure here is no failed call of the person's.
  fetch("/api/touch/", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ page }),
    keepalive: true,
  }).catch(() => undefined);
}

/** The person did something: told at once, then at most every 20 s while it goes on. */
export function touched() {
  if (timer !== null) {
    waiting = true;
    return;
  }
  tell();
  timer = setTimeout(() => {
    timer = null;
    if (waiting) touched();
  }, EVERY_MS);
}

/** Starts watching for input on the whole page. Returns a way to stop. */
export function startTouches(): () => void {
  let mouse: string | null = null;
  // A browser may report a mouse at rest when the page moves under it: only a new place counts.
  const moved = (event: PointerEvent) => {
    const place = `${event.screenX},${event.screenY}`;
    if (mouse !== null && mouse !== place) touched();
    mouse = place;
  };
  const leaving = () => {
    if (waiting) tell();
  };
  const quietly = { capture: true, passive: true };
  INPUTS.forEach((kind) => document.addEventListener(kind, touched, quietly));
  document.addEventListener("pointermove", moved, quietly);
  window.addEventListener("pagehide", leaving);
  return () => {
    INPUTS.forEach((kind) => document.removeEventListener(kind, touched, quietly));
    document.removeEventListener("pointermove", moved, quietly);
    window.removeEventListener("pagehide", leaving);
    if (timer !== null) clearTimeout(timer);
    timer = null;
    waiting = false;
  };
}
