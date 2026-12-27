/** Looking (spec #2138): the time the person was doing something, their own scrolling, and what
 * came on their screen. */

import { pageId } from "./lastTouch";
import { areaOf, CONTROLS, cut, NAME_LIMIT, thingOf, typedBox } from "./pageNames";
import {
  chatOpen,
  FOUNDER_VIDEO,
  listen,
  queue,
  swallow,
  visible,
  type Recording,
} from "./pageSeen";
import { HALF_STEPS, halfOn } from "./useHalfOnScreen";

/** Moves and scrolls are looked at this often at most, however many there are. */
const LOOK_MS = 250;
const QUIETLY = { capture: true, passive: true };

// --- Doing something -------------------------------------------------------------------------

const SLICE_MS = 5_000;

/** A video or sound on the page is playing. Julian's own plays by itself with no sound: that is
 * nobody doing anything. */
function somethingPlaying(): boolean {
  return Array.from(document.querySelectorAll<HTMLMediaElement>("video, audio")).some(
    (player) =>
      !player.paused && !player.ended && !(player.muted && player.hasAttribute(FOUNDER_VIDEO)),
  );
}

/** Counts the 5-second slices the person did something in, into `now.activeMs`, which each call
 * takes from. */
export function startDoing(now: Recording) {
  now.activeMs = 0;
  let sliceEnds = 0;
  const did = () => {
    const at = Date.now();
    // The clock may have been set back.
    if ((at < sliceEnds && at >= sliceEnds - SLICE_MS) || !visible()) return;
    sliceEnds = at + SLICE_MS;
    now.activeMs = (now.activeMs ?? 0) + SLICE_MS;
  };
  for (const kind of ["pointerdown", "keydown", "input", "wheel", "touchmove"] as const) {
    listen(now, kind, swallow(did), QUIETLY);
  }
  // A browser may report a mouse at rest when the page moves under it: only a new place counts.
  let mouse: string | null = null;
  let lookedAt = -Infinity;
  listen(
    now,
    "pointermove",
    swallow((event) => {
      if (Date.now() - lookedAt < LOOK_MS) return;
      lookedAt = Date.now();
      const place = `${event.screenX},${event.screenY}`;
      if (mouse !== null && mouse !== place) did();
      mouse = place;
    }),
    QUIETLY,
  );
  const playing = setInterval(
    swallow(() => {
      if (somethingPlaying()) did();
    }),
    1000,
  );
  now.stops.push(() => clearInterval(playing));
}

// --- Scrolling -------------------------------------------------------------------------------

/** A scroll is the person's own within this long of what they did to make it. */
const OWN_MS = 1_000;
/** A swipe rolls on after the finger is up: it goes on while no gap is longer than this. */
const ROLLS_MS = 400;
const STILL_MS = 2_000;
const SCROLL_KEYS = new Set([
  "ArrowUp",
  "ArrowDown",
  "ArrowLeft",
  "ArrowRight",
  "PageUp",
  "PageDown",
  "Home",
  "End",
  " ",
]);

type Stretch = {
  id: string;
  first: number;
  last: number;
  up: boolean;
  timer: ReturnType<typeof setTimeout>;
};

function reached(region: Element): string {
  const room = region.scrollHeight - region.clientHeight;
  if (room <= 1) return "";
  if (region.scrollTop <= 1) return "top";
  return region.scrollTop >= room - 2 ? "bottom" : "";
}

/** The person's own scrolling, one growing row per stretch and region. Pressing a button or
 * writing never counts as scrolling, as the chat scrolls itself after them. */
export function startScrolling(now: Recording) {
  const stretches = new Map<Element, Stretch>();
  const tops = new WeakMap<Element, number>();
  const looked = new WeakMap<Element, number>();
  let moved = -Infinity;
  let touched = false;
  /** The element pressed on itself: a press on a region's scroll bar is on the region. */
  let held: EventTarget | null = null;
  let letGo = { of: null as EventTarget | null, at: -Infinity };

  const byHand = (touch: boolean) => {
    moved = Date.now();
    touched = touch;
  };
  listen(
    now,
    "wheel",
    swallow(() => byHand(false)),
    QUIETLY,
  );
  listen(
    now,
    "touchmove",
    swallow(() => byHand(true)),
    QUIETLY,
  );
  listen(
    now,
    "keydown",
    swallow((event) => {
      if (!SCROLL_KEYS.has(event.key) || !(event.target instanceof Element)) return;
      // Space presses a control, and any of them moves in a text box.
      const used = event.key === " " ? event.target.closest(CONTROLS) : typedBox(event.target);
      if (!used) byHand(false);
    }),
    QUIETLY,
  );
  listen(
    now,
    "pointerdown",
    swallow((event) => {
      held = event.target;
    }),
    QUIETLY,
  );
  const release = swallow((event: PointerEvent) => {
    // A browser may not say that a scroll bar was let go: the next move with no button does.
    if (held === null || (event.type === "pointermove" && event.buttons !== 0)) return;
    letGo = { of: held, at: Date.now() };
    held = null;
  });
  for (const kind of ["pointerup", "pointercancel", "pointermove"] as const) {
    listen(now, kind, release, QUIETLY);
  }

  function own(region: Element, stretch: Stretch | undefined, at: number): boolean {
    if (at - moved <= OWN_MS || held === region) return true;
    if (letGo.of === region && at - letGo.at <= OWN_MS) return true;
    return touched && stretch !== undefined && at - stretch.last <= ROLLS_MS;
  }
  function tell(region: Element, stretch: Stretch) {
    queue(
      {
        kind: "scroll",
        id: stretch.id,
        area: cut(areaOf(region), NAME_LIMIT),
        seconds: Math.round((stretch.last - stretch.first) / 100) / 10,
        up: stretch.up,
        reached: reached(region),
      },
      stretch.first,
    );
  }
  function end(region: Element, stretch: Stretch) {
    clearTimeout(stretch.timer);
    stretches.delete(region);
    tell(region, stretch);
  }

  listen(
    now,
    "scroll",
    swallow((event) => {
      const region = event.target instanceof Element ? event.target : document.scrollingElement;
      const at = Date.now();
      if (!region || Math.abs(at - (looked.get(region) ?? -Infinity)) < LOOK_MS) return;
      looked.set(region, at);
      const top = region.scrollTop;
      const up = top < (tops.get(region) ?? top);
      tops.set(region, top);
      const going = stretches.get(region);
      if (!own(region, going, at)) return;
      if (going) clearTimeout(going.timer);
      const stretch: Stretch = {
        id: going?.id ?? pageId(),
        first: going?.first ?? at,
        last: at,
        up: up || (going?.up ?? false),
        timer: setTimeout(
          swallow(() => end(region, stretch)),
          STILL_MS,
        ),
      };
      stretches.set(region, stretch);
      if (!going) tell(region, stretch);
    }),
    QUIETLY,
  );
  now.leaving.push(() => stretches.forEach((stretch, region) => end(region, stretch)));
  now.stops.push(() => stretches.forEach(({ timer }) => clearTimeout(timer)));
}

// --- What came on screen -----------------------------------------------------------------------

const SEEN_MS = 1_000;
const SCAN_MS = 250;

/** Every element marked `data-seen="<name>"`, once at least half of it was on screen for a
 * second: one row per page load, name, thing and chat. Where several of one name differ in
 * nothing said, `data-seen-key` tells them apart; it is never sent. */
export function startSeen(now: Recording) {
  if (typeof IntersectionObserver === "undefined") return;
  const told = new Set<string>();
  const watched = new Set<Element>();
  /** Those half on screen, with the second each still needs, or null while the tab is hidden. */
  const on = new Map<Element, ReturnType<typeof setTimeout> | null>();
  let scan: ReturnType<typeof setTimeout> | null = null;

  const wait = (element: Element) =>
    setTimeout(
      swallow(() => seen(element)),
      SEEN_MS,
    );
  function drop(element: Element) {
    const timer = on.get(element);
    if (timer != null) clearTimeout(timer);
    on.delete(element);
  }
  function seen(element: Element) {
    if (!visible() || !element.isConnected) return;
    const name = cut(element.getAttribute("data-seen"), NAME_LIMIT);
    const thing = thingOf(element);
    const key = [chatOpen(), name, thing, element.getAttribute("data-seen-key")].join("\n");
    if (name === "" || told.has(key)) return;
    told.add(key);
    queue({
      kind: "seen",
      name,
      area: cut(areaOf(element), NAME_LIMIT),
      thing: thing || undefined,
    });
  }

  const screen = new IntersectionObserver(
    swallow((entries: IntersectionObserverEntry[]) => {
      for (const entry of entries) {
        if (!halfOn(entry)) drop(entry.target);
        else if (!on.has(entry.target)) {
          on.set(entry.target, visible() ? wait(entry.target) : null);
        }
      }
    }),
    { threshold: HALF_STEPS },
  );
  function look() {
    for (const element of watched) {
      if (element.isConnected && element.hasAttribute("data-seen")) continue;
      screen.unobserve(element);
      watched.delete(element);
      drop(element);
    }
    document.querySelectorAll("[data-seen]").forEach((element) => {
      if (watched.has(element)) return;
      watched.add(element);
      screen.observe(element);
    });
  }
  look();
  const changes = new MutationObserver(
    swallow((records: MutationRecord[]) => {
      // The same box now shows another thing (the next ad): it is looked at afresh.
      for (const { type, target } of records) {
        if (type !== "attributes" || !(target instanceof Element)) continue;
        for (const element of on.keys()) {
          if (!target.contains(element)) continue;
          drop(element);
          on.set(element, visible() ? wait(element) : null);
        }
      }
      scan ??= setTimeout(
        swallow(() => {
          scan = null;
          look();
        }),
        SCAN_MS,
      );
    }),
  );
  changes.observe(document.documentElement, {
    childList: true,
    subtree: true,
    attributes: true,
    attributeFilter: ["data-seen", "data-seen-key", "data-thing"],
  });
  // A second counts only while the tab is on screen.
  listen(
    now,
    "visibilitychange",
    swallow(() => {
      for (const element of [...on.keys()]) {
        drop(element);
        on.set(element, visible() ? wait(element) : null);
      }
    }),
  );
  now.stops.push(() => {
    screen.disconnect();
    changes.disconnect();
    if (scan !== null) clearTimeout(scan);
    [...on.keys()].forEach(drop);
  });
}
