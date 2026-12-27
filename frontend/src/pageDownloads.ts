/** Files the app really handed over, share menus that didn't, and the browser's own save menu
 * (spec #2138, "Downloads and saving"). `pageSeen.ts` starts it and sends its rows. */

import { areaOf, controlName, cut, NAME_LIMIT, thingOf } from "./pageNames";
import { ownFile, ownPath } from "./pagePlays";
import { pageRecorded, queue, swallow, type Row } from "./pageSeen";

/** A finger held this long on a picture or a video opens the phone's menu. iPhones tell no page about it. */
const HOLD_MS = 500;
/** A finger that moves this many pixels scrolls instead. */
const HOLD_MOVED = 10;

let appClicks = false;

/** Clicks a link for the app itself (a share that failed falls back to it): no press of theirs. */
export function clickForApp(link: HTMLElement | null) {
  appClicks = true;
  try {
    link?.click();
  } finally {
    appClicks = false;
  }
}

/** Whether the click being heard now is the app's own. */
export function clickIsApps(): boolean {
  return appClicks;
}

/** The phone's share menu finished with the video at `url`: it was handed over. */
export function sharedFromMenu(url: string, control: Element | null, name: string) {
  fromMenu(url, control, { kind: "download", how: "share_menu", name });
}

/** The phone's share menu was closed with nothing taken, or failed. */
export function shareStopped(url: string, control: Element | null, why: "closed" | "failed") {
  fromMenu(url, control, { kind: "download_stopped", why });
}

function fromMenu(url: string, control: Element | null, row: Row) {
  swallow(() => {
    const video = ownPath(url);
    // A shared video's page tells its own downloads (`sharedVideoTaken`).
    if (pageRecorded() === null || video === null) return;
    queue({ ...row, video, area: areaIn(control) });
  })();
}

function areaIn(element: Element | null): string {
  return element ? cut(areaOf(element), NAME_LIMIT) : "";
}

/** The browser took a download link. Heard after the page's own handlers, so a press the app
 * took over (the share menu) is none. */
function onTaken(event: Event) {
  if (event.defaultPrevented || !(event.target instanceof Element)) return;
  const link = event.target.closest<HTMLAnchorElement>("a[href][download]");
  const video = link && ownPath(link.getAttribute("href"));
  if (!video) return;
  const name = cut(controlName(link), NAME_LIMIT);
  queue({ kind: "download", video, how: "link", name, area: areaIn(link) });
}

/** The player or picture of ours at `target`, also under the round play button. */
function savable(target: EventTarget | null) {
  if (!(target instanceof Element)) return null;
  const element =
    target instanceof HTMLMediaElement || target instanceof HTMLImageElement
      ? target
      : target.closest(".play-through-frame")?.querySelector("video");
  if (!element) return null;
  if (element instanceof HTMLImageElement) {
    const file = ownPath(element.getAttribute("src") || element.currentSrc);
    return file === null ? null : { element, on: "picture", file };
  }
  const file = ownFile(element);
  const on = element instanceof HTMLVideoElement ? "video" : "sound";
  return file === null ? null : { element, on, file };
}

function menuOpened(target: EventTarget | null, blocked: boolean) {
  const found = savable(target);
  if (!found) return;
  const { element, on, file } = found;
  queue({
    kind: "menu_opened",
    on,
    file,
    blocked,
    area: areaIn(element),
    thing: thingOf(element),
  });
}

/** Records downloads by link and save menus from now on. Returns a way to stop. */
export function watchDownloads(): () => void {
  let holding: ReturnType<typeof setTimeout> | undefined;
  let held: { x: number; y: number } | null = null;
  let toldAt = -Infinity;
  const letGo = () => {
    clearTimeout(holding);
    held = null;
  };
  const taken = swallow(onTaken);
  const menu = swallow((event: Event) => {
    letGo();
    // The hold already told it.
    if (Date.now() - toldAt < 1000) return;
    // Heard last, so `saveMenus.ts` has already kept a locked video's menu off.
    menuOpened(event.target, event.defaultPrevented);
  });
  const touched = swallow((event: TouchEvent) => {
    letGo();
    const file = event.target;
    const ours = file instanceof HTMLImageElement || file instanceof HTMLMediaElement;
    if (event.touches.length !== 1 || !ours) return;
    held = { x: event.touches[0].clientX, y: event.touches[0].clientY };
    holding = setTimeout(
      swallow(() => {
        toldAt = Date.now();
        menuOpened(file, false);
      }),
      HOLD_MS,
    );
  });
  const moved = swallow((event: TouchEvent) => {
    const at = event.touches[0];
    if (!held || !at) return;
    if (Math.hypot(at.clientX - held.x, at.clientY - held.y) > HOLD_MOVED) letGo();
  });
  const passive = { passive: true };
  window.addEventListener("click", taken);
  window.addEventListener("contextmenu", menu);
  window.addEventListener("touchstart", touched, passive);
  window.addEventListener("touchmove", moved, passive);
  window.addEventListener("touchend", letGo, passive);
  window.addEventListener("touchcancel", letGo, passive);
  return () => {
    letGo();
    window.removeEventListener("click", taken);
    window.removeEventListener("contextmenu", menu);
    window.removeEventListener("touchstart", touched);
    window.removeEventListener("touchmove", moved);
    window.removeEventListener("touchend", letGo);
    window.removeEventListener("touchcancel", letGo);
  };
}
