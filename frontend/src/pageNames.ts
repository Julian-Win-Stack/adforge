/** What the page's record calls things (spec #1766): a control's name and role, the region it is
 * in, and the nearest named thing inside that region. Never what is in a text box. */

/** Longest name, area or thing a row carries. */
export const NAME_LIMIT = 80;

export const CONTROLS = [
  "button",
  "a[href]",
  "input",
  "select",
  "textarea",
  "label",
  "summary",
  ...["button", "link", "menuitem", "tab", "checkbox", "radio", "switch", "option"].map(
    (role) => `[role="${role}"]`,
  ),
].join(",");

/** Input types that take typed words: a press or a keystroke in one gives only its label. */
const TYPED = new Set([
  "",
  "text",
  "search",
  "email",
  "url",
  "tel",
  "password",
  "number",
  "date",
  "time",
  "datetime-local",
  "month",
  "week",
]);

export function cut(words: string | null | undefined, limit: number): string {
  return (words ?? "").replace(/\s+/g, " ").trim().slice(0, limit);
}

export function typedBox(element: Element): boolean {
  if (element instanceof HTMLTextAreaElement) return true;
  if (element instanceof HTMLInputElement) return TYPED.has(element.type);
  return element instanceof HTMLElement && element.isContentEditable;
}

/** A text box's label: never what is in it. */
export function boxLabel(element: Element): string {
  const aria = element.getAttribute("aria-label");
  if (aria) return aria;
  if (element instanceof HTMLInputElement || element instanceof HTMLTextAreaElement) {
    const label = element.labels?.[0];
    if (label) return labelWords(label);
    if (element.placeholder) return element.placeholder;
  }
  if (element instanceof HTMLSelectElement) {
    const label = element.labels?.[0];
    if (label) return labelWords(label);
  }
  return element.getAttribute("title") ?? "";
}

/** A label's own words, leaving out any box inside it. */
function labelWords(label: HTMLLabelElement): string {
  const copy = label.cloneNode(true) as HTMLElement;
  copy.querySelectorAll("input, textarea, select").forEach((box) => box.remove());
  return copy.textContent ?? "";
}

export function controlName(control: Element): string {
  if (typedBox(control) || control instanceof HTMLSelectElement) return boxLabel(control);
  if (control instanceof HTMLInputElement) {
    if (control.type === "file") return boxLabel(control);
    if (["button", "submit", "reset"].includes(control.type)) {
      return control.getAttribute("aria-label") || control.value;
    }
    return boxLabel(control);
  }
  if (control instanceof HTMLLabelElement) {
    return control.getAttribute("aria-label") || labelWords(control);
  }
  return (
    control.getAttribute("aria-label") ||
    cut(control.textContent, NAME_LIMIT) ||
    control.getAttribute("title") ||
    ""
  );
}

export function controlRole(control: Element): string {
  const role = control.getAttribute("role");
  if (role) return role;
  if (control instanceof HTMLInputElement) {
    if (["button", "submit", "reset", "image"].includes(control.type)) return "button";
    if (["checkbox", "radio", "file", "range", "color"].includes(control.type)) {
      return control.type;
    }
    return "textbox";
  }
  if (control instanceof HTMLTextAreaElement) return "textbox";
  if (control instanceof HTMLSelectElement) return "select";
  if (control instanceof HTMLAnchorElement) return "link";
  return control.tagName.toLowerCase();
}

const REGIONS = '[data-area], dialog, [role="dialog"], [role="alertdialog"], [role="menu"]';

/** The region a press landed in: its `data-area`, or a dialog's title. */
export function areaOf(element: Element): string {
  const region = element.closest(REGIONS);
  if (!region) return "";
  const named = region.getAttribute("data-area");
  if (named) return named;
  const label = region.getAttribute("aria-label");
  if (label) return label;
  const by = region.getAttribute("aria-labelledby");
  const title = by ? document.getElementById(by) : region.querySelector("h1, h2, h3");
  return title?.textContent ?? "";
}

/** The nearest named thing inside the element's region: which idea, ad, scene or picture it is
 * about ("Idea 3 of 5"), from `data-thing` (spec #2138). Blank when nothing between the element
 * and its region is named. */
export function thingOf(element: Element): string {
  const thing = element.closest("[data-thing]");
  const region = element.closest(REGIONS);
  if (!thing || (region && !region.contains(thing))) return "";
  return cut(thing.getAttribute("data-thing"), NAME_LIMIT);
}

/** The words of the pressed element itself: its own text, or all of it when that is short,
 * so a press on a wide region doesn't name everything in it. */
export function ownWords(element: Element): string {
  const own = [...element.childNodes]
    .filter((node) => node.nodeType === Node.TEXT_NODE)
    .map((node) => node.textContent)
    .join(" ");
  if (own.trim()) return own;
  const all = cut(element.textContent, NAME_LIMIT + 1);
  return all.length <= NAME_LIMIT ? all : "";
}
