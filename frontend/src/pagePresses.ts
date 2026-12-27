/** Every press on a page that records (spec #2138, "Presses"): what was pressed, where a link
 * leads, how a toggle stands after it, a choice picked from a list, and Escape. */

import { pageId } from "./lastTouch";
import {
  areaOf,
  CONTROLS,
  controlName,
  controlRole,
  cut,
  NAME_LIMIT,
  pictureWords,
  ownWords,
  saidInstead,
  thingOf,
  typedBox,
} from "./pageNames";
import { linkTo } from "./pagePaths";
import { listen, queue, swallow, type Recording, type Row } from "./pageSeen";

/** The area and the nearest named thing of a press. A blank thing is left out. */
function placeOf(element: Element) {
  return { area: cut(areaOf(element), NAME_LIMIT), thing: thingOf(element) || undefined };
}

/** How a control that has two ways to stand stands now. */
function stateOf(control: Element): string | undefined {
  for (const name of ["aria-pressed", "aria-checked", "aria-selected"]) {
    const value = control.getAttribute(name);
    if (value !== null) return value === "false" ? "off" : "on";
  }
  const opened = control.getAttribute("aria-expanded");
  if (opened !== null) return opened === "true" ? "opened" : "closed";
  if (control instanceof HTMLInputElement && ["checkbox", "radio"].includes(control.type)) {
    return control.checked ? "on" : "off";
  }
  return undefined;
}

function isOff(control: Element): boolean {
  return control.matches(':disabled, [aria-disabled="true"]');
}

function controlRow(control: Element): Row {
  return {
    kind: "click",
    name: cut(controlName(control), NAME_LIMIT),
    role: controlRole(control),
    ...placeOf(control),
    control: true,
    off: isOff(control) || undefined,
  };
}

function linkDetails(link: HTMLAnchorElement, event: MouseEvent) {
  const newTab =
    !link.hasAttribute("download") &&
    (link.target === "_blank" ||
      event.ctrlKey ||
      event.metaKey ||
      event.shiftKey ||
      event.button === 1);
  return { to: linkTo(link), new_tab: newTab || undefined };
}

function pressed(event: MouseEvent, stopped: () => boolean) {
  const target = event.target;
  if (!(target instanceof Element)) return;
  if (target instanceof HTMLMediaElement) {
    const name = target instanceof HTMLVideoElement ? "video" : "sound";
    queue({ kind: "click", name, role: name, ...placeOf(target), control: false });
    return;
  }
  const control = target.closest(CONTROLS);
  if (!control) {
    const own = typedBox(target)
      ? ""
      : (saidInstead(target) ?? (ownWords(target) || pictureWords(target)));
    queue({
      kind: "click",
      name: cut(own, NAME_LIMIT),
      role: "",
      ...placeOf(target),
      control: false,
    });
    return;
  }
  // A disabled one is read from the pointer, as most browsers send no click for it.
  if (control.matches(":disabled")) return;
  // A label's box gets its own click straight after.
  if (control instanceof HTMLLabelElement && control.control && !isOff(control.control)) return;
  // The app opens a file box itself, after a press on its own button.
  if (control instanceof HTMLInputElement && control.type === "file" && !event.isTrusted) return;
  const row = controlRow(control);
  if (control instanceof HTMLAnchorElement) {
    Object.assign(row, linkDetails(control, event));
    if (control.hasAttribute("download")) row.download = control.getAttribute("href") ?? "";
  }
  const at = Date.now();
  row.id = pageId();
  queue(row, at);
  if (stateOf(control) === undefined) return;
  // The app has answered the press by then.
  setTimeout(
    swallow(() => {
      if (stopped()) return;
      const state = control.isConnected ? stateOf(control) : undefined;
      if (state !== undefined) queue({ ...row, state }, at);
    }),
    0,
  );
}

export function startPresses(now: Recording) {
  listen(
    now,
    "click",
    swallow((event) => pressed(event, () => now.over)),
  );
  // A link opened in a new tab with the middle button.
  listen(
    now,
    "auxclick",
    swallow((event) => {
      const link = event.target instanceof Element ? event.target.closest("a[href]") : null;
      if (event.button === 1 && link) pressed(event, () => now.over);
    }),
  );

  // Down and up on the same disabled control: a scroll that starts on it is no press.
  let down: Element | null = null;
  const disabledAt = (event: Event) =>
    event.target instanceof Element
      ? (event.target.closest(CONTROLS)?.closest(":disabled") ?? null)
      : null;
  listen(
    now,
    "pointerdown",
    swallow((event) => {
      down = disabledAt(event);
    }),
  );
  listen(
    now,
    "pointerup",
    swallow((event) => {
      if (down !== null && disabledAt(event) === down) queue(controlRow(down));
      down = null;
    }),
  );

  listen(
    now,
    "change",
    swallow((event) => {
      const list = event.target;
      if (!(list instanceof HTMLSelectElement)) return;
      queue({
        kind: "picked",
        name: cut(controlName(list), NAME_LIMIT),
        choice: cut(list.selectedOptions[0]?.textContent, NAME_LIMIT),
        ...placeOf(list),
      });
    }),
  );
  listen(
    now,
    "keydown",
    swallow((event) => {
      if (event.key !== "Escape" || event.repeat) return;
      const area = event.target instanceof Element ? areaOf(event.target) : "";
      queue({ kind: "key", key: "Escape", area: cut(area, NAME_LIMIT) });
    }),
  );
}
