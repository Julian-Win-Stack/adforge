/** Tells the server that someone is using the page, so a deploy waits until nobody has for 5
 * minutes (backend/activity/touches.py). It runs on every page, for everyone: staff, shops and
 * visitors with no account. Only real input counts (a click, tap, scroll, key or moving mouse),
 * so a tab left open and untouched says nothing. It sends no more than that, and a failure in
 * here breaks nothing: the call is made again, for as long as the touch still matters. */

const EVERY_MS = 20_000;
/** How long after a touch a deploy still waits for it, as in backend/activity/touches.py. */
const MATTERS_MS = 5 * 60_000;
/** `scroll` is left out on purpose: the chat scrolls itself as an answer comes in. */
const INPUTS = ["pointerdown", "keydown", "input", "wheel", "touchmove"] as const;

let page: string | null = null;
let timer: ReturnType<typeof setTimeout> | null = null;
/** Touched again since the last call, so another goes out when the 20 s are over. */
let waiting = false;
let last = 0;

/** A random id, plain enough for the server to keep. */
export function pageId(): string {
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
  }).then(
    (response) => {
      if (!response.ok) untold();
    },
    () => untold(),
  );
}

/** The call failed, so the next one is due even if the person does nothing more. */
function untold() {
  if (Date.now() - last >= MATTERS_MS) return;
  waiting = true;
  if (timer === null) rest();
}

function rest() {
  timer = setTimeout(() => {
    timer = null;
    if (!waiting) return;
    tell();
    rest();
  }, EVERY_MS);
}

/** The person did something: told at once, then at most every 20 s while it goes on. */
export function touched() {
  last = Date.now();
  if (timer !== null) {
    waiting = true;
    return;
  }
  tell();
  rest();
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
