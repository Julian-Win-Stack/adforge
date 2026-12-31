// @vitest-environment node

import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { type AtRule, type Container, parse, type Rule } from "postcss";
import { expect, test } from "vitest";
import { readsLikeAnAdvert } from "./advertNames";

const fontSizes = new Map(
  [12, 13, 14, 15, 16, 17, 20, 32, 52].map((size) => [`--font-size-${size}`, `${size}px`]),
);
const corners = new Map([
  ["--radius-6", "6px"],
  ["--radius-8", "8px"],
  ["--radius-12", "12px"],
  ["--radius-18", "18px"],
  ["--radius-pill", "999px"],
]);
const fontSizeToken = /var\(--font-size-(?:12|13|14|15|17|20|32|52)\)/;
const fontShorthand = new RegExp(
  String.raw`^(?:(?:normal|italic|oblique|small-caps|bold|bolder|lighter|\d{1,4})\s+)*` +
    fontSizeToken.source +
    String.raw`(?=[\s/])`,
);
// Rule 1: 16 is for text boxes on touch screens only, so iPhone Safari does not zoom on a tap.
const touchTextBoxSize = "var(--font-size-16)";
const touchMedia = "(pointer: coarse)";
const textBoxes = [
  "textarea",
  "input:not([type])",
  ...["text", "email", "password", "search", "url", "number", "tel"].map(
    (type) => `input[type="${type}"]`,
  ),
];
const touchTextBoxSelectors = new Set([
  ...textBoxes.flatMap((box) => [box, `${box}::placeholder`]),
  ".shop-words-shown", // the words drawn under a see-through text box, letter on letter
]);

/** Whether a declaration sits in the one touch-screen text-box rule. */
function inTouchTextBoxRule(parent: Container | undefined): boolean {
  if (parent?.type !== "rule") return false;
  const media = parent.parent;
  if (media?.type !== "atrule" || (media as AtRule).params !== touchMedia) return false;
  const selectors = (parent as Rule).selectors;
  return (
    selectors.length === touchTextBoxSelectors.size &&
    selectors.every((selector) => touchTextBoxSelectors.has(selector))
  );
}
const cornerToken = /^var\(--radius-(?:6|8|12|18|pill)\)$/;

const circles = new Set([
  ".status-editor-swatch", // a staff status's colour in the Edit statuses box
  ".plan-card-tick", // a round tick on a one-choice row (an idea's tick is a rounded square)
  ".plan-card-step", // back and next on the Ideas card
  ".working-ring", // activity ring
  ".ideas-wait-dot", // a step not started yet in the first ideas wait
  ".ideas-wait-ring", // the step at work
  ".ideas-wait-tick", // a finished step
  ".ideas-wait-photo-tick", // a picked photo the app has noted
  ".offer-box-tick", // a row of the founding offer
  ".founder-video-play", // the play mark on Julian's video where it can't start by itself
  ".activity-on-now-dot", // someone on the app now, on staff's Activity page
  ".shop-writing-number", // the box's number, on staff's "How I write to shops"
  ".to-send-play", // the play mark on a finished ad, on staff's To send
  ".switch-track::before", // a switch's knob
  ".connections-dot", // whether a mailbox works, on staff's Connections page
  ".page-panel-dot", // page-reading status
  ".spinner", // shared busy ring
  ".results-panel-tab-noted", // an ad with notes
  ".chat-notes-dot", // a chat with a staff note
  ".mark-fix-play", // the video play button
  ".video-play", // the round play button over a loading video
  ".video-play-disc", // its middle
  ".mark-fix-dot", // a marked moment on the timeline
  ".scene-status-ring", // clip progress
  ".scene-thumb-badge", // mark over a shot thumbnail
  ".notice-list-item::before", // list bullet
  ".composer-preview-remove", // the remove button on an attached file
  ".mark-fix-photos .photo-thumb button", // the remove button on a marked fix photo
  ".session-item.active .session-open::before", // the open chat
  ".plan-card-writing-dot", // where the agent is writing on the Ideas card
  '.plan-card-writing-opening[data-writing="true"] .prose > :last-child::after', // the same, on the opening
]);

// Ember marks (rule 5). The round send button is the sole button with an Ember ground.
const brandMarks = new Set([
  ".brand-mark", // the logo
  ".working-ring", // the progress ring
  ".ideas-wait-ring", // the first ideas wait: the step at work
  ".ideas-wait-tick", // a finished step
  '.ideas-wait-step[data-state="done"]:not(:last-child)::before', // the rail behind it
  ".ideas-wait-photo-tick", // a picked photo the app has noted
  ".picture-progress-fill",
  ".picture-progress-fill::before",
  ".spinner", // every spinner
  ".scene-status-ring", // a clip's progress
  ".video-play-ring", // a loading video's ring around its play button
  ".composer-upload-ring-fill", // an uploading video's ring in the message box
  ".menu-check", // a picked menu item
  ".offer-box-tick", // a row of the founding offer
  ".send",
  '.send[data-look="send"]:not(:disabled)',
  '.send[data-look="queue"]:not(:disabled)',
  ".session-item.active .session-open::before",
  ".new-session svg",
  '.plan-card-row[data-picked="true"]',
  '.post-question-choice[aria-pressed="true"]', // a picked answer under “Would you post this ad?”
  '.watch-question-choice[aria-pressed="true"]', // the same, while it is being changed
  ".watch-question-chosen", // a picked answer under a shared video
  '.plan-card-row[data-picked="true"] .plan-card-tick',
  ".plan-card-pick",
  ".latest-versions-new", // the New mark on a changed ad in the Latest versions box
  ".plan-card-gift-box", // the ask for the shop's own gift box on the Ideas card
  ".plan-card-gift-box-icon",
  ".plan-card-gift-box-words strong",
  '.plan-card-progress-bar[data-filled="true"]',
  '.plan-card-writing-bar[data-state="done"]', // the Ideas card's bars while it is written
  '.plan-card-writing-bar[data-state="now"]',
  ".plan-card-writing-dot", // where the agent is writing on the Ideas card
  '.plan-card-writing-opening[data-writing="true"] .prose > :last-child::after',
  '.wait-box-stage[data-state="done"] .wait-box-bar', // the wait box's stage bars
  '.wait-box-stage[data-state="current"] .wait-box-bar',
  ".link-chip",
  ".prose a",
  ".prose a:hover",
  ".gate-link", // "Forgot your password?" and the other links on the sign-in card
  ".gate-link:hover",
  ".activity-thread", // Open thread, the link to a shop's emails on Activity
  ".activity-thread:hover",
  ".shop-words-chip", // what AdForge fills in, in the words of the automatic reply
  ".to-send-link", // a link in a draft, on staff's To send
  ".to-send-problem", // the left edge of what keeps a draft from going out
  ".to-send-note", // the left edge of what staff told AdForge about a shop
  ".hero-accent",
  ".plan-card-summary-check", // the tick on a folded Ideas card
  '.scene-bar-part[aria-pressed="true"]', // the open scene
  ".scene-bar-part.noted::after", // a scene's note mark
  ".results-panel-tab-noted", // an ad's note mark
  ".chat-notes-dot", // a chat with a staff note
  ".mark-fix-chip", // the moment being marked
  ".mark-fix-row-time", // the moment of a saved fix
  ".mark-fix-dot", // a saved fix on the timeline
  '.mark-fix-part[data-active="true"]', // the current scene's text and underline
  ".mark-fix-box", // the owner's box on a video
  ".results-panel-mark-fix.fix-pointer-lit", // Mark a fix lit on a shop's first ads
  ".fix-pointer", // the bubble pointing at it
  ".fix-pointer::before", // its arrow
  ".fix-pointer-words em", // “Fixes are free.” in it
  ".notice.needs-you", // the left edge of a notice that needs the owner
  ".scene-none-passed", // the same edge on a scene's choice
  ".passage-mark", // the soft ground on words picked to reply to
  ".passage-badge", // a reply's number at the end of its words
  ".passage-quote", // the left edge of a quoted reply
  ".passage-pop-quote", // the same edge on the quote in the reply popup
  ".passage-row-mark", // a reply's number in the message box's list
  ".marked-fix-time", // the scene and time on a sent fix
  ".usage-meter-link", // See pricing on the free-ads meter
  ".usage-meter-fill", // the free-ads meter's bar
  '.activity-step[data-stopped="true"]', // where a person stopped, on staff's Activity page
  '.shops-track-step[data-stopped="true"]', // the same step, in a shop's row there
  ".came-step[data-money]", // card tapped, card saved or paid, on In the app
  ".activity-row-links a", // links on staff's Activity page
  ".activity-table a",
  ".story-row a", // the same, in a shop's story
  ".story-every", // Show every tap and scroll, the way from a story to its timeline
  ".plan-card-shots-toggle.plan-card-make-too", // the words of Make this idea too on an answered Ideas card
  ".plan-card-summary-more", // the count of ideas still to make on a folded Ideas card
]);
const brandProperties =
  /^(?:color|background(?:-color)?|border(?:-(?:left|inline-start|top-color|bottom-color|left-color|color))?)$/;
const brandColour =
  /var\(\s*--accent(?:-[\w-]+)?(?=[\s,)])|#(?:ff7a45|ff9a5c|ff5f3a|ffa27a)\b|rgba?\(\s*255[\s,]+(?:122[\s,]+69|110[\s,]+60)\b/i;
const limeColours =
  /#c8f04a|#d8f76f|rgba?\(\s*(?:200[\s,]+240[\s,]+74|216[\s,]+247[\s,]+111)\b|--accent-2\b|--on-accent\b/i;

const raisedOverlays = new Set([
  ".menu", // chat and folder menus sit over the sidebar
  ".passage-pill", // the Reply pill floats over the chat
  ".passage-pop", // the reply popup floats over the chat
  ".invite-dialog", // staff's invite dialog floats over the app
  ".video-play-disc", // the play button floats over the video
  ".version-bar", // the new-version bar floats over the app
]);

const raisedBoxes = new Set([
  ".composer",
  ".plan-card-form",
  ".plan-card-form:not([hidden])",
  ".mark-fix-dialog",
  ".mark-fix-leave",
  ".gate-card", // the sign-in and invite card
  ".other-ideas-box", // the ideas left on the card, under the Latest versions box
]);
const emberShadows = new Map([
  [".brand-mark", "var(--shadow-ember-small)"],
  [".results-panel-mark-fix.fix-pointer-lit", "var(--shadow-ember-small)"],
  [".picture-progress-fill::before", "var(--shadow-ember-picture-edge)"],
  ['.send[data-look="send"]:not(:disabled)', "var(--shadow-ember)"],
  ['.send[data-look="queue"]:not(:disabled)', "var(--shadow-ember)"],
]);
const emberShadow = /var\(\s*--shadow-ember(?:-small|-picture-edge)?(?=[\s,)])/;
const chatGlow = new Set([
  ".chat",
  ".chat::before",
  ".chat-main",
  ".chat-main::before",
  ".gate::before", // the sign-in and invite pages share the chat's light
]);

function violations(css: string): string[] {
  const found: string[] = [];
  parse(css).walkDecls(({ prop: sourceProperty, value: sourceValue, parent }) => {
    const value = sourceValue.trim();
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
    if (value.includes("--font-size-16") && !prop.startsWith("--")) {
      valid = prop === "font-size" && value === touchTextBoxSize && inTouchTextBoxRule(parent);
    } else if (permittedTokenValue) {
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
        selectors.every((selector) => {
          if (prop === "box-shadow" && value === "var(--shadow-box)") {
            return raisedBoxes.has(selector);
          }
          if (emberShadow.test(value)) {
            return prop === "box-shadow" && emberShadows.get(selector) === value;
          }
          return raisedOverlays.has(selector);
        });
    }
    if (valid && limeColours.test(`${sourceProperty}: ${value}`)) {
      valid = false;
    } else if (valid && brandColour.test(value) && !(prop.startsWith("--") && rule === ":root")) {
      valid = brandProperties.test(prop) && selectors.every((selector) => brandMarks.has(selector));
    } else if (valid && /var\(\s*--glow(?=[\s,)])/.test(value)) {
      valid = prop === "background" && selectors.every((selector) => chatGlow.has(selector));
    }
    if (!valid) found.push(`${rule} { ${sourceProperty}: ${value} }`);
  });
  return found;
}

test("the app stylesheet keeps to the style rules' sizes, corners, shadows and brand colour", () => {
  const css = readFileSync(resolve("src/styles.css"), "utf8");
  expect(violations(css)).toEqual([]);
});

test("on a touch screen every text box and its placeholder is 16 px, so iPhone Safari does not zoom", () => {
  const css = parse(readFileSync(resolve("src/styles.css"), "utf8"));
  const sized = new Set<string>();
  css.walkAtRules("media", (media) => {
    if (media.params !== touchMedia) return;
    media.walkDecls("font-size", (declaration) => {
      if (declaration.value !== touchTextBoxSize || !declaration.important) return;
      (declaration.parent as Rule).selectors.forEach((selector) => sized.add(selector));
    });
  });
  expect([...sized].sort()).toEqual([...touchTextBoxSelectors].sort());
});

test("16 px is refused anywhere but the touch-screen text-box rule", () => {
  expect(
    violations(`
      .label { font-size: var(--font-size-16); }
      @media (pointer: coarse) { .chip { font-size: var(--font-size-16); } }
      @media (max-width: 640px) { textarea { font-size: var(--font-size-16); } }
      .title { font: 600 var(--font-size-16)/1.2 var(--font); }
    `),
  ).toEqual([
    ".label { font-size: var(--font-size-16) }",
    ".chip { font-size: var(--font-size-16) }",
    "textarea { font-size: var(--font-size-16) }",
    ".title { font: 600 var(--font-size-16)/1.2 var(--font) }",
  ]);
});

test("forced colors disable both decorative layers behind the chat", () => {
  const css = parse(readFileSync(resolve("src/styles.css"), "utf8"));
  const layers = new Set([".chat::before", ".chat::after"]);
  css.walkAtRules("media", (media) => {
    if (media.params !== "(forced-colors: active)") return;
    media.walkRules((rule) => {
      rule.walkDecls("background-image", ({ value }) => {
        if (value === "none") rule.selectors.forEach((selector) => layers.delete(selector));
      });
    });
  });
  expect([...layers]).toEqual([]);
});

test("the marked fix text field has no outline or focus ring of its own", () => {
  const css = parse(readFileSync(resolve("src/styles.css"), "utf8"));
  const states = new Set([
    ".mark-fix-note textarea",
    ".mark-fix-note textarea:focus",
    ".mark-fix-note textarea:focus-visible",
  ]);
  const unringed = new Set<string>();
  css.walkRules((rule) => {
    const matched = rule.selectors.filter((selector) => states.has(selector));
    if (!matched.length) return;
    const declarations = new Map<string, string>();
    rule.walkDecls((declaration) => {
      declarations.set(declaration.prop, declaration.value);
    });
    for (const property of ["outline", "box-shadow"]) {
      if (declarations.has(property)) expect(declarations.get(property)).toBe("none");
    }
    if (declarations.get("outline") === "none" && declarations.get("box-shadow") === "none") {
      matched.forEach((selector) => unringed.add(selector));
    }
  });
  expect(unringed).toEqual(states);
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
      .send { background: var(--accent-ground); }
      .composer:focus-within { outline: 2px solid var(--accent); }
      .plan-card-pick { color: var(--accent); }
      .brand-mark { outline: 1px solid var(--accent); }
      .working-ring { border: 2px solid rgba(200, 240, 74, 0.22); }
      .yes-button { color: var(--on-accent); }
      .old { --accent: #c8f04a; }
    `),
  ).toEqual([
    ".composer:focus-within { outline: 2px solid var(--accent) }",
    ".brand-mark { outline: 1px solid var(--accent) }",
    ".working-ring { border: 2px solid rgba(200, 240, 74, 0.22) }",
    ".yes-button { color: var(--on-accent) }",
    ".old { --accent: #c8f04a }",
  ]);
});

test("allows the large headlines and the named shadows on the lifted pieces", () => {
  expect(
    violations(`
    :root { --font-size-32: 32px; --font-size-52: 52px; }
    .hero h1 { font-size: var(--font-size-52); }
    @media (max-width: 720px) { .hero h1 { font-size: var(--font-size-32); } }
    .composer, .plan-card-form:not([hidden]) { box-shadow: var(--shadow-box); }
    .brand-mark { box-shadow: var(--shadow-ember-small); }
    .send[data-look="send"]:not(:disabled) { box-shadow: var(--shadow-ember); }
  `),
  ).toEqual([]);
});

test("checks every Ember value, including literals and shadows", () => {
  const rejected = [
    [".plan-card-go", "background: var(--accent-ground)"],
    [".text-button.primary", "background: var(--accent-pill)"],
    [".results-panel-download", "background: #ff5f3a"],
    [".page-panel-send", "background: rgb(255 122 69 / 90%)"],
    [".composer:focus-within", "outline: 2px solid var(--accent-tint-edge)"],
    [".card", "box-shadow: var(--shadow-box)"],
    [".menu", "box-shadow: var(--shadow-ember)"],
    [".send", "box-shadow: var(--shadow-ember)"],
    [".brand-mark", "box-shadow: var(--shadow-ember)"],
    [".card", "color: var(--accent-ink)"],
    [".card", "color: var(--accent-text)"],
    [".card", "color: #FFA27A"],
    [".card", "color: #ff9a5c"],
    [".card", "color: rgba(255,110,60,.4)"],
    [".card", "color: var(--accent-tint)"],
    [".card", "--tone: var(--accent-ground)"],
    [".card", "color: rgb(200 240 74 / .22)"],
    [".card", "color: rgb(216, 247, 111)"],
  ];
  expect(
    violations(rejected.map(([selector, rule]) => `${selector} { ${rule} }`).join("\n")),
  ).toEqual(rejected.map(([selector, rule]) => `${selector} { ${rule} }`));
});

test("no class is named like an advert, so ad blockers leave the app's pieces showing", () => {
  const named = new Set<string>();
  parse(readFileSync(resolve("src/styles.css"), "utf8")).walkRules((rule) => {
    for (const [, name] of rule.selector.matchAll(/\.(-?[_a-zA-Z][\w-]*)/g)) named.add(name);
  });
  expect(named.size).toBeGreaterThan(100);
  expect([...named].filter(readsLikeAnAdvert)).toEqual([]);
});

/** For each rule naming `piece`, the media query it sits in ("" for none). */
function mediaOf(piece: RegExp): string[] {
  const found: string[] = [];
  parse(readFileSync(resolve("src/styles.css"), "utf8")).walkRules((rule) => {
    if (!piece.test(rule.selector)) return;
    found.push(rule.parent?.type === "atrule" ? (rule.parent as { params: string }).params : "");
  });
  return found;
}

test("the grown tap areas exist only on touch screens", () => {
  const media = mediaOf(/\.tap-area\b/);
  expect(media.length).toBeGreaterThan(0);
  expect(new Set(media)).toEqual(new Set(["(pointer: coarse)"]));
});

/** For each rule naming `selector` that sets `property`, the media query it sits in. */
function mediaSetting(selector: string, property: string): string[] {
  const found: string[] = [];
  parse(readFileSync(resolve("src/styles.css"), "utf8")).walkRules((rule) => {
    if (!rule.selectors.includes(selector)) return;
    rule.walkDecls(property, () => {
      found.push(rule.parent?.type === "atrule" ? (rule.parent as { params: string }).params : "");
    });
  });
  return found;
}

test("the Mark a fix video fills the free height only at phone width", () => {
  expect(mediaSetting(".mark-fix-frame", "flex")).toEqual(["(max-width: 720px)"]);
  // The fixes keep one fixed strip there, so adding fixes never shrinks the video.
  expect(mediaSetting(".mark-fix-list", "height")).toEqual(["(max-width: 720px)"]);
  expect(mediaSetting(".mark-fix-empty", "height")).toEqual(["(max-width: 720px)"]);
});

test("the Activity panel may shrink below its tables' width, so its tables scroll inside it", () => {
  // The panel sits in the centring grid of .dialog-backdrop; without this its smallest
  // width is the widest table's, and a tab with one runs off the right of the screen.
  const found: string[] = [];
  parse(readFileSync(resolve("src/styles.css"), "utf8")).walkRules(".activity-dialog", (rule) => {
    rule.walkDecls("min-width", (decl) => {
      found.push(decl.value);
    });
  });
  expect(found).toEqual(["0"]);
});
