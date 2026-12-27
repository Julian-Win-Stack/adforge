/** Page loads (spec #2138, "Pages, loads and leaving"): how this one came, from where, on what
 * screen, and each change of page inside the app that is not a chat. */

import { cutPath, hostOf, queryKeys } from "./pagePaths";
import { pageIs, queue, showPage, swallow, type Recording } from "./pageSeen";
import { isTouchScreen } from "./touchScreen";

/** This page load was already told, by an earlier recording of it (the sign-in page's). */
let told = false;

const HOWS = new Set(["navigate", "reload", "back_forward"]);

function pageLoaded() {
  const came = performance.getEntriesByType?.("navigation")[0] as
    PerformanceNavigationTiming | undefined;
  // The address it landed on: the app may have changed it since.
  const landed = new URL(came?.name || window.location.href, window.location.href);
  const { connection } = navigator as Navigator & { connection?: { effectiveType?: string } };
  queue({
    kind: "page_loaded",
    how: came && HOWS.has(came.type) ? came.type : "navigate",
    path: cutPath(landed.pathname),
    keys: queryKeys(landed.search),
    from: hostOf(document.referrer),
    ready_ms: Math.round(performance.now()),
    screen_w: window.screen.width,
    screen_h: window.screen.height,
    ratio: window.devicePixelRatio,
    touch: isTouchScreen(),
    zone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    language: navigator.language,
    connection: connection?.effectiveType ?? "",
  });
}

export function startPages(now: Recording) {
  if (!told) {
    told = true;
    pageLoaded();
  }
  pageIs(window.location.pathname);
  // Back, forward and a changed address.
  const moved = swallow(() => showPage(window.location.pathname + window.location.search));
  for (const kind of ["popstate", "hashchange"]) {
    window.addEventListener(kind, moved);
    now.stops.push(() => window.removeEventListener(kind, moved));
  }
}

/** For tests: the next recording is a new page load's. */
export function forgetPageLoad() {
  told = false;
}
