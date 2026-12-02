// @vitest-environment node

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { parse } from "postcss";
import { expect, test } from "vitest";

const fontSizes = new Map([12, 13, 14, 15, 20].map((size) => [`--font-size-${size}`, `${size}px`]));
const corners = new Map([
  ["--radius-s", "6px"],
  ["--radius-m", "8px"],
  ["--radius-l", "10px"],
]);
const fontSizeToken = /var\(--font-size-(?:12|13|14|15|20)\)/;
const fontShorthand = new RegExp(
  String.raw`^(?:(?:normal|italic|oblique|small-caps|bold|bolder|lighter|\d{1,4})\s+)*` +
    fontSizeToken.source +
    String.raw`(?=[\s/])`,
);
const cornerToken = /^var\(--radius-[sml]\)$/;

const circles = new Set([
  ".plan-card-tick", // selection mark
  ".working-ring", // activity ring
  ".page-panel-dot", // page-reading status
  ".spinner", // shared busy ring
  ".scene-panel-dot", // active-ad status
  ".scene-status-ring", // clip progress
  ".scene-thumb-badge", // mark over a shot thumbnail
  ".notice-list-item::before", // list bullet
  ".ad-bar-part.noted::after", // note dot on the timeline
]);

const raisedOverlays = new Set([
  ".menu", // session and folder menus sit over the sidebar
  ".copy-ask-row", // the session copy dialog is portalled above the sidebar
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
    if (!valid) found.push(`${rule} { ${sourceProperty}: ${value} }`);
  });
  return found;
}

test("the app stylesheet uses Sharp sizes, corners and shadows", () => {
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
      .label { font-size: var(--font-size-13); border-radius: var(--radius-s); }
    `),
  ).toEqual([
    ":root { --font-size-13: 13.5px }",
    ".old-label { font-size: 13px }",
    ".card, .spinner { border-radius: 50% }",
    ".card { filter: drop-shadow(0 2px 6px #000) }",
  ]);
});
