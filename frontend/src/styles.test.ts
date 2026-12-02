// @vitest-environment node

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { parse } from "postcss";
import { expect, test } from "vitest";

const fontSizes = new Map(
  [12, 13, 14, 15, 17, 20].map((size) => [`--font-size-${size}`, `${size}px`]),
);
const corners = new Map([
  ["--radius-6", "6px"],
  ["--radius-8", "8px"],
  ["--radius-12", "12px"],
  ["--radius-18", "18px"],
  ["--radius-pill", "999px"],
]);
const fontSizeToken = /var\(--font-size-(?:12|13|14|15|17|20)\)/;
const fontShorthand = new RegExp(
  String.raw`^(?:(?:normal|italic|oblique|small-caps|bold|bolder|lighter|\d{1,4})\s+)*` +
    fontSizeToken.source +
    String.raw`(?=[\s/])`,
);
const cornerToken = /^var\(--radius-(?:6|8|12|18|pill)\)$/;

const circles = new Set([
  ".plan-card-tick", // a round tick on a one-choice row (an idea's tick is a rounded square)
  ".plan-card-step", // back and next on the Ideas card
  ".working-ring", // activity ring
  ".page-panel-dot", // page-reading status
  ".spinner", // shared busy ring
  ".ads-panel-tab-noted", // an ad with notes
  ".scene-status-ring", // clip progress
  ".scene-thumb-badge", // mark over a shot thumbnail
  ".notice-list-item::before", // list bullet
  ".composer-preview-remove", // the remove button on an attached file
]);

// The only places the brand colour may show (rule 5): never a button's ground or an outline.
const brandMarks = new Set([
  ".brand-mark", // the logo
  ".hero-mark", // the logo on the first screen
  ".working-ring", // the progress ring
  ".spinner", // every spinner
  ".scene-status-ring", // a clip's progress
  ".menu-check", // a picked menu item
  ".plan-card-pick", // the words "Agent's pick"
  ".plan-card-summary-check", // the tick on a folded Ideas card
  '.ad-bar-part[aria-pressed="true"]', // the open scene
  ".ad-bar-part.noted::after", // a scene's note mark
  ".ads-panel-tab-noted", // an ad's note mark
  ".notice.needs-you", // the left edge of a notice that needs the owner
  ".scene-none-passed", // the same edge on a scene's choice
  ".passage-mark", // the soft ground on words picked to reply to
  ".passage-badge", // a reply's number at the end of its words
  ".passage-quote", // the left edge of a quoted reply
  ".passage-pop-quote", // the same edge on the quote in the reply popup
  ".passage-row-mark", // a reply's number in the message box's list
]);
const brandProperties =
  /^(?:color|background(?:-color)?|border-(?:left|inline-start|top-color|bottom-color|left-color|color))$/;
const brandColour = /var\(--accent(?:-soft)?\)/;
const limeColours = /#c8f04a|#d8f76f|rgba?\(\s*200,\s*240,\s*74\b|--accent-2\b|--on-accent\b/i;

const raisedOverlays = new Set([
  ".menu", // chat and folder menus sit over the sidebar
  ".passage-pill", // the Reply pill floats over the chat
  ".passage-pop", // the reply popup floats over the chat
]);

function violations(css: string): string[] {
  const found: string[] = [];
  parse(css).walkDecls(({ prop: sourceProperty, value, parent }) => {
    const prop = sourceProperty.startsWith("--")
      ? sourceProperty
      : sourceProperty.toLowerCase().replace(/^-(?:webkit|moz)-/, "");
    const rule = parent?.type === "rule" ? parent.selector : (parent?.type ?? "<stylesheet>");
    const selectors = rule.split(",").map((selector) => selector.trim());
    const permittedTokenValue = fontSizes.get(prop) ?? corners.get(prop);
    const isSize = prop === "font-size" || prop === "font";
    const isCorner = /^border-(?:[a-z]+-)*radius$/.test(prop);
    const isShadow =
      prop === "box-shadow" ||
      prop === "text-shadow" ||
      (prop === "filter" && value.toLowerCase().includes("drop-shadow("));

    let valid = true;
    if (permittedTokenValue) {
      valid = value === permittedTokenValue;
    } else if (isSize) {
      valid =
        value.toLowerCase() === "inherit" ||
        (prop === "font-size"
          ? value.match(fontSizeToken)?.[0] === value
          : fontShorthand.test(value));
    } else if (isCorner) {
      valid = value
        .split(/[\s/]+/)
        .every(
          (part) =>
            part === "0" ||
            cornerToken.test(part) ||
            (part === "50%" && selectors.every((selector) => circles.has(selector))),
        );
    } else if (isShadow) {
      valid =
        value.toLowerCase() === "none" ||
        selectors.every((selector) => raisedOverlays.has(selector));
    }
    if (valid && limeColours.test(`${sourceProperty}: ${value}`)) {
      valid = false;
    } else if (valid && !prop.startsWith("--") && brandColour.test(value)) {
      valid = brandProperties.test(prop) && selectors.every((selector) => brandMarks.has(selector));
    }
    if (!valid) found.push(`${rule} { ${sourceProperty}: ${value} }`);
  });
  return found;
}

test("the app stylesheet keeps to the style rules' sizes, corners, shadows and brand colour", () => {
  const css = readFileSync(resolve("src/styles.css"), "utf8");
  expect(violations(css)).toEqual([]);
});

test("checks browser aliases and the actual size in a font shorthand", () => {
  expect(
    violations(`
      .label { FONT-SIZE: 13.5px; }
      .card { BORDER-RADIUS: 20px; -webkit-box-shadow: 0 2px 6px #000; }
      .quote { font: 13.5px "var(--font-size-13)"; }
      .heading { font: 700 var(--font-size-20)/1.2 var(--font); }
      .question { font-size: var(--font-size-17); border-radius: var(--radius-18); }
    `),
  ).toEqual([
    ".label { FONT-SIZE: 13.5px }",
    ".card { BORDER-RADIUS: 20px }",
    ".card { -webkit-box-shadow: 0 2px 6px #000 }",
    '.quote { font: 13.5px "var(--font-size-13)" }',
  ]);
});

test("names the rules and values for a fractional size, oversized corner and added shadow", () => {
  expect(
    violations(`
      .message { font-size: 13.5px; }
      @media (max-width: 700px) { .panel { border-radius: 20px; } }
      .card { box-shadow: 0 2px 6px #000; }
    `),
  ).toEqual([
    ".message { font-size: 13.5px }",
    ".panel { border-radius: 20px }",
    ".card { box-shadow: 0 2px 6px #000 }",
  ]);
});

test("requires names even for an approved size and keeps circle and overlay exceptions narrow", () => {
  expect(
    violations(`
      :root { --font-size-13: 13.5px; }
      .old-label { font-size: 13px; }
      .card, .spinner { border-radius: 50%; }
      .card { filter: drop-shadow(0 2px 6px #000); }
      .spinner { border-radius: 50%; }
      .menu { box-shadow: 0 2px 6px #000; }
      .label { font-size: var(--font-size-13); border-radius: var(--radius-6); }
      .chip { border-radius: var(--radius-pill); }
    `),
  ).toEqual([
    ":root { --font-size-13: 13.5px }",
    ".old-label { font-size: 13px }",
    ".card, .spinner { border-radius: 50% }",
    ".card { filter: drop-shadow(0 2px 6px #000) }",
  ]);
});

test("allows only the five named corners and names the old ones", () => {
  expect(
    violations(`
      :root { --radius-12: 10px; }
      .card { border-radius: var(--radius-12); }
      .bubble { border-radius: var(--radius-18) var(--radius-18) var(--radius-8) 0; }
      .row { border-radius: var(--radius-m); }
      .box { border-radius: 12px; }
    `),
  ).toEqual([
    ":root { --radius-12: 10px }",
    ".row { border-radius: var(--radius-m) }",
    ".box { border-radius: 12px }",
  ]);
});

test("keeps the brand colour to its marks, never a button's ground, an outline or lime", () => {
  expect(
    violations(`
      :root { --accent: #ff7a45; --accent-soft: rgba(255, 122, 69, 0.26); }
      .brand-mark { background: var(--accent); }
      .notice.needs-you { border-left: 3px solid var(--accent); }
      .spinner { border-top-color: var(--accent); }
      .send { background: var(--accent); }
      .composer:focus-within { outline: 2px solid var(--accent); }
      .plan-card-pick { color: var(--accent); }
      .brand-mark { outline: 1px solid var(--accent); }
      .working-ring { border: 2px solid rgba(200, 240, 74, 0.22); }
      .yes-button { color: var(--on-accent); }
      .old { --accent: #c8f04a; }
    `),
  ).toEqual([
    ".send { background: var(--accent) }",
    ".composer:focus-within { outline: 2px solid var(--accent) }",
    ".brand-mark { outline: 1px solid var(--accent) }",
    ".working-ring { border: 2px solid rgba(200, 240, 74, 0.22) }",
    ".yes-button { color: var(--on-accent) }",
    ".old { --accent: #c8f04a }",
  ]);
});
