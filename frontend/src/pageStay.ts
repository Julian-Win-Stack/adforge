/** A shared video's page (spec #2138, "Pages before sign-in, and shared pages"): how long it was
 * on the viewer's screen, and their presses that no other row tells. */

import { pageId } from "./lastTouch";
import { watchDoing } from "./pageLooks";
import { CONTROLS } from "./pageNames";
import { controlRow, linkDetails } from "./pagePresses";
import { listen, queue, swallow, visible, type Recording } from "./pageSeen";

/** Told this often in the first minute, then once a minute. */
const TELL_S = 10;
const LATER_S = 60;
/** A scroll is the viewer's own within this long of what they did to make it. */
const OWN_MS = 1_000;

/** One growing row per page load. */
export function startStay(now: Recording) {
  const id = pageId();
  const began = Date.now();
  let shownSince = visible() ? began : null;
  let shown = 0;
  let active = 0;
  let scrolled = false;
  let toldAt = 0;
  let moved = -Infinity;

  const seconds = () => (shown + (shownSince === null ? 0 : Date.now() - shownSince)) / 1000;
  const tell = () => {
    const stayed = Math.round(seconds());
    toldAt = stayed;
    const active_seconds = Math.min(stayed, Math.round(active / 1000));
    queue({ kind: "stay", id, seconds: stayed, active_seconds, scrolled }, began);
  };

  watchDoing(now, (ms) => (active += ms));
  for (const kind of ["wheel", "touchmove", "keydown"] as const) {
    listen(
      now,
      kind,
      swallow(() => (moved = Date.now())),
      { capture: true, passive: true },
    );
  }
  listen(
    now,
    "scroll",
    swallow(() => (scrolled ||= Date.now() - moved <= OWN_MS)),
    { capture: true, passive: true },
  );
  listen(
    now,
    "visibilitychange",
    swallow(() => {
      if (visible()) shownSince ??= Date.now();
      else if (shownSince !== null) {
        shown += Date.now() - shownSince;
        shownSince = null;
      }
    }),
  );
  const going = setInterval(
    swallow(() => {
      if (visible() && seconds() - toldAt >= (toldAt < LATER_S ? TELL_S : LATER_S)) tell();
    }),
    1_000,
  );
  now.stops.push(() => clearInterval(going));
  now.leaving.push(tell);
}

/** Presses on the page's controls that no other row tells: not the download, the round play
 * button, nor one the page reports as a named step (a button of its feedback box). */
export function startSharedPresses(now: Recording) {
  listen(
    now,
    "click",
    swallow((event) => {
      const control = event.target instanceof Element ? event.target.closest(CONTROLS) : null;
      if (!control || control.matches('a[download], .watch-download, [aria-label="Play video"]')) {
        return;
      }
      const row = controlRow(control);
      if (control instanceof HTMLAnchorElement) {
        queue({ ...row, ...linkDetails(control, event) });
        return;
      }
      const at = Date.now();
      const before = now.steps;
      // The page has answered the press by then.
      setTimeout(
        swallow(() => {
          if (!now.over && now.steps === before) queue(row, at);
        }),
        0,
      );
    }),
  );
}
