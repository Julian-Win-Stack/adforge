"""Draw the words page as a transparent layer over an ad.

Write HTML and inline CSS. A timed element has data-start and/or data-end. Values are
seconds (such as "1.5") or refer to a cut, numbered from 1 ("cut:2:start",
"cut:2:end", "cut:2:start+0.25", "cut:2:end-0.2") or the end card ("end-card:start",
"end-card:end").
The element shows from its start up to its end, excluding the end. Omitted bounds default
to the ad's start and end.

CSS animations play from the start of the element they animate, or its closest timed
ancestor. For an entry transition, write the starting style on the element and the
ending style under [data-active]. The renderer adds data-active to timed elements
to start the transition and samples it on the ad's clock. Use keyframes for other
changes within an element's time. The canvas defaults to transparent.

Refer to named files by their file name, for example <img src="shop-logo.png">.
Use Inter, Cormorant Garamond and Archivo Black by font-family name. An animated picture
shows its first frame. Scripts, event handlers, embedded pages and link or base tags are
removed. Outside resources are still refused.
Use literal strings or an element's attribute for text in CSS content and list markers.

The app's end card (`card`) is drawn as a page of its own, from the end of the last cut on, so
no rule, tag or animation of the words page reaches the card, and none of the card's reaches the
words.
"""

import asyncio
import io
import logging
import math
import mimetypes
import re
import subprocess
import time
from base64 import b64decode
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal, NotRequired, TypedDict, cast
from urllib.parse import quote, unquote, urljoin, urlsplit

from bs4 import BeautifulSoup
from django.conf import settings
from PIL import Image
from playwright.async_api import BrowserContext, CDPSession, Page, Route, async_playwright
from playwright.async_api import Error as BrowserError
from tinycss2 import (  # type: ignore[import-untyped]
    parse_blocks_contents,
    parse_component_value_list,
    serialize,
)

from jobs.assembly import FONT_FILES, FONTS, FRAME_HEIGHT, FRAME_RATE, FRAME_WIDTH, frames_before
from jobs.assembly import Cut as AssemblyCut

from . import page_browser, still_cover, words_card, words_layout

logger = logging.getLogger(__name__)

DRAW_LIMIT_SECONDS = 180.0
DRAW_LIMIT_BYTES = 256 * 1024 * 1024
SAFE_TOP = 285
_DRAW_SPACE_PROBLEM = "Drawing the words page would use too much disk space."
_DRAW_OUTPUT_PROBLEM = "The words page could not be written to its output file."
# Leave room for the MOV metadata and sample tables when limiting the encoded packets.
_MOV_HEADER_BYTES = 64 * 1024
_MOV_SAMPLE_BYTES = 128
_ORIGIN = "https://words-page.invalid"
_PAGE_URL = f"{_ORIGIN}/"
_CARD_URL = f"{_ORIGIN}/end-card"
_TIMING = re.compile(r"cut:([1-9][0-9]*):(start|end)([+-][0-9]+(?:\.[0-9]+)?)?")
_END_CARD_TIMING = re.compile(r"end-card:(start|end)([+][0-9]+(?:\.[0-9]+)?)?")
_DOM_ID = "data-words-page-item"
_CSP = (
    "default-src 'none'; img-src 'self'; font-src 'self'; style-src 'unsafe-inline'; "
    "script-src 'none'; base-uri 'none'; form-action 'none'"
)
_UNSAFE_TAGS = {"applet", "embed", "frame", "iframe", "object", "portal", "fencedframe"}
_MOVING_TAGS = {"audio", "video"}
_URL_ATTRS = {
    "action",
    "background",
    "cite",
    "data",
    "formaction",
    "href",
    "longdesc",
    "poster",
    "src",
    "xlink:href",
}
_CLOCK_CSS = """
@layer wordsPageClock {
    *, *::before, *::after {animation-play-state:paused!important;}
}
"""

# The card fills the frame from its edges.
_CARD_CSS = "\nbody{margin:0;}"

_FONT_FILES = (
    *(
        (FONTS / FONT_FILES[name], "Inter", weight)
        for name, weight in (
            ("Inter Medium", 500),
            ("Inter SemiBold", 600),
            ("Inter Bold", 700),
            ("Inter ExtraBold", 800),
        )
    ),
    (FONTS.parent / "cormorant" / "CormorantGaramond.ttf", "Cormorant Garamond", "300 700"),
    (FONTS.parent / "archivo" / "ArchivoBlack-Regular.ttf", "Archivo Black", 400),
)
FONT_NAMES = tuple(dict.fromkeys(family for _, family, _ in _FONT_FILES))
type Picture = bytes | Callable[[], bytes]

_GENERIC_FONTS = {
    "serif",
    "sans-serif",
    "monospace",
    "cursive",
    "fantasy",
    "system-ui",
    "ui-serif",
    "ui-sans-serif",
    "ui-monospace",
    "ui-rounded",
    "math",
    "emoji",
    "fangsong",
}
_CSS_DEFAULTS = {"inherit", "initial", "unset", "revert", "revert-layer"}
_SYSTEM_FONTS = {"caption", "icon", "menu", "message-box", "small-caption", "status-bar"}
_FONT_SIZES = {
    "xx-small",
    "x-small",
    "small",
    "medium",
    "large",
    "x-large",
    "xx-large",
    "xxx-large",
    "smaller",
    "larger",
    "math",
}

_USE_SHIPPED_FONTS = r"""
(fonts) => {
    const allowed = new Set(fonts);
    function family(value) {
        if (!value) return value;
        const font = /\s*("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^,]+)\s*(?:,|$)/g;
        const parts = Array.from(value.matchAll(font), match => match[1].trim());
        if (!parts.length || parts.some(part => /^var\s*\(/i.test(part))) return value;
        const kept = parts.filter(part =>
            allowed.has(part.trim().replace(/^[\x22\x27]|[\x22\x27]$/g, "").toLowerCase())
        );
        if (kept.length === parts.length) return value;
        return kept.join(", ") || "serif";
    }
    function fit(style) {
        const value = style.getPropertyValue("font-family");
        const fitted = family(value);
        if (fitted !== value) {
            style.setProperty("font-family", fitted, style.getPropertyPriority("font-family"));
        }
    }
    function visit(rules) {
        for (const rule of rules) {
            if (rule.style) fit(rule.style);
            if (rule.cssRules) visit(rule.cssRules);
        }
    }
    for (const sheet of document.styleSheets) visit(sheet.cssRules);
    for (const element of document.querySelectorAll("[style], [font-family], font[face]")) {
        fit(element.style);
        for (const name of ["font-family", ...(element.localName === "font" ? ["face"] : [])]) {
            if (element.hasAttribute(name)) {
                element.setAttribute(name, family(element.getAttribute(name)));
            }
        }
    }
}
"""

_VISIBLE_CONTENT = r"""
async ({onCard, reportWords}) => {
    const elements = [document.body, ...document.body.querySelectorAll("*")];
    // Hit-test paint even when an author disabled interaction on a foreground layer.
    const restored = elements.filter(element => getComputedStyle(element).pointerEvents === "none")
        .map(element => [element, element.getAttribute("style")]);
    for (const [element] of restored) {
        element.style.setProperty("pointer-events", "auto", "important");
    }
    const visible = element => {
        for (let current = element; current; current = current.parentElement) {
            const style = getComputedStyle(current);
            if (style.display === "none" || style.contentVisibility === "hidden" ||
                Number(style.opacity) === 0) return false;
        }
        return getComputedStyle(element).visibility === "visible";
    };
    const checkOpaque = element => {
        const style = getComputedStyle(element);
        const colour = style.backgroundColor;
        const alpha = colour.startsWith("rgba(") ? colour.slice(5, -1).split(",").at(-1) :
            (colour.split("/")[1] ?? "1").replace(")", "");
        if (Number(alpha) !== 1 || style.mixBlendMode !== "normal" ||
            style.backgroundClip === "text") return false;
        for (let surface = element; surface; surface = surface.parentElement) {
            const surfaceStyle = getComputedStyle(surface);
            if (Number(surfaceStyle.opacity) !== 1 || surfaceStyle.maskImage !== "none" ||
                surfaceStyle.filter !== "none") return false;
        }
        return true;
    };
    const paint = new Map();
    const opaque = element => {
        if (!paint.has(element)) paint.set(element, checkOpaque(element));
        return paint.get(element);
    };
    const onScreen = (rect, element, ancestor, fully = false) => {
        let left = Math.max(rect.left, 0), right = Math.min(rect.right, innerWidth);
        let top = Math.max(rect.top, 0), bottom = Math.min(rect.bottom, innerHeight);
        for (let parent = ancestor; parent; parent = parent.parentElement) {
            if (right <= left || bottom <= top) return false;
            const style = getComputedStyle(parent);
            if (style.overflowX === "visible" && style.overflowY === "visible") continue;
            const clip = parent.getBoundingClientRect();
            if (style.overflowX !== "visible") {
                left = Math.max(left, clip.left);
                right = Math.min(right, clip.right);
            }
            if (style.overflowY !== "visible") {
                top = Math.max(top, clip.top);
                bottom = Math.min(bottom, clip.bottom);
            }
        }
        if (right <= left || bottom <= top) return false;
        if (fully && (right - left) * (bottom - top) < rect.width * rect.height * .98) {
            return false;
        }
        const checks = [0.1, 0.5, 0.9].flatMap(x => [0.1, 0.5, 0.9].map(y => {
            const stack = document.elementsFromPoint(
                left + (right - left) * x, top + (bottom - top) * y
            );
            for (const above of stack) {
                if (element.contains(above) || above.contains(element)) return true;
                if (opaque(above)) return false;
            }
            return true;
        }));
        return fully ? checks.every(value => value) : checks.some(value => value);
    };
    const clean = value => value.trim().replace(/\s+/g, " ");
    const generated = source => {
        if (!source.startsWith('"')) return "";
        return clean([...source.matchAll(/"((?:[^"\\]|\\.)*)"/gs)].map(([, literal]) =>
            literal.replace(/\\([0-9a-f]{1,6})(?:\s)?|\\(.)/gis, (_, hex, escaped) =>
                hex ? String.fromCodePoint(Math.min(parseInt(hex, 16), 0x10FFFF)) : escaped)
        ).join(""));
    };
    const text = [], withoutEntrance = [], landed = [], photos = [], pictures = [];
    const readableNodes = reportWords ? new Map() : null;
    const readableAdditions = reportWords ? new Map() : null;
    const nearOpaque = (element, pseudo = "") => {
        let opacity = pseudo ? Number(getComputedStyle(element, pseudo).opacity) : 1;
        for (let node = element; node; node = node.parentElement) {
            opacity *= Number(getComputedStyle(node).opacity);
        }
        return opacity >= .025;
    };
    let hasGraphic = false;
    let hasPaintedText = false;
    const seen = window.wordsSeenText ??= new WeakMap();
    const landmarks = window.wordsLandmarks ??= {next: 0, ids: new WeakMap()};
    const partLanded = (element, identity, name, pseudo = "", rects = null) => {
        const boxes = rects ?? [element.getBoundingClientRect()];
        if (!nearOpaque(element, pseudo) || !window.wordsLanded(element, pseudo) ||
            !boxes.every(rect => onScreen(rect, element, element.parentElement, true))) return;
        if (!landmarks.ids.has(identity)) landmarks.ids.set(identity, landmarks.next++);
        landed.push(`${landmarks.ids.get(identity)}:${pseudo}:${name}`);
    };
    const noteText = (words, element, identity, pseudo = "", rects = null) => {
        text.push(words);
        const style = getComputedStyle(element, pseudo || null);
        if (nearOpaque(element, pseudo) && style.color !== "rgba(0, 0, 0, 0)") {
            hasPaintedText = true;
            partLanded(element, identity, words, pseudo, rects);
            if (readableNodes && identity instanceof Text) {
                readableNodes.set(identity, identity.data);
            } else if (readableAdditions) {
                if (!readableAdditions.has(element)) readableAdditions.set(element, {});
                readableAdditions.get(element)[pseudo] = words;
            }
        }
        if (!seen.has(identity)) seen.set(identity, new Set());
        const appearances = seen.get(identity);
        const key = pseudo + words;
        if (!appearances.has(key) && !window.wordsEntrance(element, pseudo)) {
            withoutEntrance.push(words);
        }
        appearances.add(key);
    };
    const productPictures = new Set();
    const notePicture = address => {
        if (!address) return null;
        const url = new URL(address, location.href);
        if (url.origin !== location.origin || !/^\/picture-\d+\.[a-z]+$/i.test(url.pathname)) {
            return null;
        }
        const name = url.pathname.slice(1);
        productPictures.add(name);
        return name;
    };
    const noteStylePictures = style => {
        for (const value of [style.backgroundImage, style.content]) {
            for (const [, url] of value.matchAll(/url\("([^"]+)"\)/g)) notePicture(url);
        }
    };
    const dimensions = window.wordsImageDimensions ??= new Map();
    const sizeOf = async name => {
        if (!dimensions.has(name)) {
            const image = new Image();
            image.src = new URL(name, location.href);
            dimensions.set(name, image.decode().then(
                () => [image.naturalWidth, image.naturalHeight], () => [0, 0]
            ));
        }
        return dimensions.get(name);
    };
    const paintedColour = value => {
        const colours = value.match(/(?:rgba?|hsla?|color)\([^()]*\)/g) ?? [];
        return colours.some(colour => {
            const parts = colour.slice(0, -1);
            if (parts.includes("/")) return parseFloat(parts.split("/").at(-1)) > 0;
            if (parts.startsWith("rgba(") || parts.startsWith("hsla(")) {
                return parseFloat(parts.split(",").at(-1)) > 0;
            }
            return true;
        });
    };
    const decorations = (element, rect) => {
        const boxes = [];
        for (let box = element; box; box = box.parentElement) {
            const bounds = box.getBoundingClientRect();
            if (bounds.width > rect.width + 40 || bounds.height > rect.height + 40) break;
            if (bounds.left < rect.left - 16 || bounds.right > rect.right + 16 ||
                bounds.top < rect.top - 16 || bounds.bottom > rect.bottom + 16) break;
            const style = getComputedStyle(box);
            const hasBorder = ["Top", "Right", "Bottom", "Left"].some(side =>
                parseFloat(style[`border${side}Width`]) > 0 &&
                paintedColour(style[`border${side}Color`]));
            const hasOutline = style.outlineStyle !== "none" && paintedColour(style.outlineColor);
            const filters = style.filter.match(/drop-shadow\((?:[^()]|\([^()]*\))*\)/g) ?? [];
            if (paintedColour(style.boxShadow) || hasOutline || hasBorder ||
                filters.some(paintedColour)) boxes.push(elements.indexOf(box));
        }
        return boxes;
    };
    const measurePhoto = (element, name, naturalWidth, naturalHeight, fit) => {
        if (!naturalWidth || !naturalHeight) return;
        const rect = element.getBoundingClientRect();
        const aspect = naturalWidth / naturalHeight;
        const match = fit === "cover" ? Math.max : Math.min;
        const scales = ["contain", "cover", "scale-down"].includes(fit);
        let width = scales ? match(rect.width, rect.height * aspect) : rect.width;
        let height = scales ? match(rect.height, rect.width / aspect) : rect.height;
        if (fit === "scale-down") {
            width = Math.min(width, naturalWidth);
            height = Math.min(height, naturalHeight);
        }
        if (fit === "none" || fit === "auto") [width, height] = [naturalWidth, naturalHeight];
        photos.push({name, box: [rect.left, rect.top, rect.right, rect.bottom], width,
            height, naturalWidth, naturalHeight, decorations: decorations(element, rect)});
    };
    const range = document.createRange();
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    // Where painted words sit: every line, and the lines of blocks that center their text.
    const lineParts = new Map();
    let extent = null;
    const blockOf = element => {
        let block = element;
        while (block.parentElement && block !== document.body) {
            const display = getComputedStyle(block).display;
            if (display !== "contents" && !display.startsWith("inline")) break;
            block = block.parentElement;
        }
        return block;
    };
    const placeWords = (text, element, rects) => {
        const style = getComputedStyle(element);
        if (!nearOpaque(element) || style.color === "rgba(0, 0, 0, 0)" ||
            !window.wordsLanded(element, "")) return;
        const shown = rects.filter(rect => rect.width && rect.height &&
            onScreen(rect, element, element));
        if (!shown.length) return;
        for (const rect of shown) {
            const top = Math.max(rect.top, 0), bottom = Math.min(rect.bottom, innerHeight);
            extent = extent ? [Math.min(extent[0], top), Math.max(extent[1], bottom)]
                : [top, bottom];
        }
        if (!["center", "-webkit-center"].includes(style.textAlign)) return;
        const block = blockOf(element);
        if (!lineParts.has(block)) lineParts.set(block, []);
        lineParts.get(block).push(...shown.map(rect => [text, rect]));
    };
    while (walk.nextNode()) {
        const node = walk.currentNode;
        const text = clean(node.textContent || "");
        if (!text || !visible(node.parentElement)) continue;
        range.selectNodeContents(node);
        const rects = [...range.getClientRects()];
        if (rects.some(
            rect => onScreen(rect, node.parentElement, node.parentElement)
        )) {
            noteText(text, node.parentElement, node, "", rects);
            placeWords(text, node.parentElement, rects);
        }
    }
    // Inline pieces on one text line of a block are one line.
    const centered = [];
    const blocks = window.wordsBlocks ??= {next: 0, ids: new WeakMap()};
    for (const [block, parts] of lineParts) {
        if (!blocks.ids.has(block)) blocks.ids.set(block, blocks.next++);
        const box = block.getBoundingClientRect();
        const lines = [];
        for (const [text, rect] of parts) {
            const middle = (rect.top + rect.bottom) / 2;
            const line = lines.find(line =>
                Math.abs((line.top + line.bottom) / 2 - middle) < rect.height / 2);
            if (line) {
                line.left = Math.min(line.left, rect.left);
                line.right = Math.max(line.right, rect.right);
                line.top = Math.min(line.top, rect.top);
                line.bottom = Math.max(line.bottom, rect.bottom);
                if (!line.texts.includes(text)) line.texts.push(text);
            } else {
                lines.push({texts: [text], left: rect.left, right: rect.right, top: rect.top,
                    bottom: rect.bottom});
            }
        }
        for (const line of lines) {
            centered.push({text: line.texts.join(" "), left: line.left, right: line.right,
                top: line.top, bottom: line.bottom, boxLeft: box.left, boxRight: box.right,
                block: blocks.ids.get(block)});
        }
    }
    for (const element of elements) {
        if (!visible(element) ||
            !onScreen(element.getBoundingClientRect(), element, element.parentElement)) continue;
        const parent = getComputedStyle(element);
        if (onCard && nearOpaque(element) && (element instanceof HTMLImageElement ||
            element instanceof SVGImageElement || parent.backgroundImage.includes("url("))) {
            const rect = element.getBoundingClientRect();
            pictures.push([rect.left, rect.top, rect.right, rect.bottom]);
        }
        if (onCard) {
            noteStylePictures(parent);
            if (element instanceof HTMLImageElement && element.complete && element.naturalWidth) {
                hasGraphic ||= nearOpaque(element);
                const name = notePicture(element.currentSrc);
                partLanded(element, element, element.currentSrc);
                if (name) {
                    measurePhoto(element, name, element.naturalWidth, element.naturalHeight,
                        parent.objectFit);
                }
            }
            const backgrounds = [...parent.backgroundImage.matchAll(/url\("([^"]+)"\)/g)];
            for (const [, url] of backgrounds) {
                const name = notePicture(url);
                if (!name) continue;
                hasGraphic ||= nearOpaque(element);
                const [width, height] = await sizeOf(name);
                partLanded(element, element, url);
                const fit = parent.backgroundSize.split(",")[0].trim();
                measurePhoto(element, name, width, height, fit === "auto auto" ? "auto" : fit);
            }
            if (element instanceof SVGImageElement) {
                const name = notePicture(element.href.baseVal);
                if (name) {
                    hasGraphic ||= nearOpaque(element);
                    const [width, height] = await sizeOf(name);
                    partLanded(element, element, name);
                    measurePhoto(element, name, width, height, "contain");
                }
            }
        }
        for (const pseudo of ["::before", "::after", "::marker"]) {
            const style = getComputedStyle(element, pseudo);
            if (style.display === "none" || style.visibility === "hidden"
                || Number(style.opacity) === 0) continue;
            if (pseudo === "::marker" && !parent.display.split(" ").includes("list-item"))
                continue;
            if (onCard && style.content !== "none" && style.content !== "normal") {
                noteStylePictures(style);
            }
            const content = pseudo === "::marker" && style.content === "normal"
                ? parent.listStyleType : style.content;
            const text = generated(content);
            if (text) noteText(text, element, element, pseudo);
        }
        if (element.matches("input:not([type=password]), textarea, select")) {
            const shown = element instanceof HTMLSelectElement
                ? element.selectedOptions[0]?.text : element.value || element.placeholder;
            if (shown && clean(shown)) noteText(clean(shown), element, element);
        }
    }
    // Rejoin painted text nodes in DOM order. A timed child owns its words, even when
    // its parent has timing too. Inline markup alone must not split a word.
    const byItem = new Map();
    const add = (item, words) => {
        if (!words) return;
        if (!byItem.has(item)) byItem.set(item, []);
        byItem.get(item).push(words);
    };
    const walkWords = (node, inherited) => {
        if (node instanceof Text) {
            add(inherited, readableNodes.get(node) ?? (/^\s+$/.test(node.data) ? " " : ""));
            return;
        }
        if (!(node instanceof Element)) return;
        const display = getComputedStyle(node).display;
        if (display === "none") return;
        const timed = node.getAttribute("data-words-page-item");
        const item = timed === null ? inherited : Number(timed);
        const separates = item !== inherited || node.tagName === "BR" ||
            (display !== "contents" && !display.startsWith("inline"));
        if (separates) add(inherited, " ");
        const extras = readableAdditions.get(node);
        add(item, extras?.["::marker"]);
        add(item, extras?.["::before"]);
        add(item, extras?.[""]);
        for (const child of node.childNodes) walkWords(child, item);
        add(item, extras?.["::after"]);
        if (separates) add(inherited, " ");
    };
    if (reportWords) walkWords(document.body, null);
    const wordsByItem = [...byItem].map(([item, parts]) => [item, clean(parts.join(""))])
        .filter(([, words]) => words);
    for (const [element, style] of restored) {
        if (style === null) element.removeAttribute("style");
        else element.setAttribute("style", style);
    }
    return {text, withoutEntrance, productPictures: [...productPictures], landed, photos,
        hasGraphic, hasPaintedText, wordsByItem, centered, extent, pictures};
}
"""

_HIDE_PHOTO_EDGES = r"""
(indices) => {
    const elements = [document.body, ...document.body.querySelectorAll("*")];
    // The comparison changes paint only, preserving the picture's size and position.
    const styles = indices.map(index => [index, elements[index].getAttribute("style")]);
    for (const index of indices) {
        const element = elements[index];
        const filter = getComputedStyle(element).filter.replace(
            /drop-shadow\((?:[^()]|\([^()]*\))*\)\s*/g, ""
        ).trim();
        for (const [name, value] of Object.entries({"box-shadow": "none",
            "outline-color": "transparent", "border-color": "transparent",
            "filter": filter || "none"})) element.style.setProperty(name, value, "important");
    }
    return styles;
}
"""

_RESTORE_PHOTO_EDGES = """
(styles) => {
    const elements = [document.body, ...document.body.querySelectorAll("*")];
    for (const [index, style] of styles) {
        const element = elements[index];
        if (style === null) element.removeAttribute("style");
        else element.setAttribute("style", style);
    }
}
"""

_BOOTSTRAP = """
document.addEventListener("securitypolicyviolation", event => {
    window.reportWordsPageResource(event.blockedURI);
});
"""

_RECOVERED_SHOT_CONTENT = r"""
(pictures) => {
    const style = element => getComputedStyle(element);
    const visible = element => {
        const rect = element.getBoundingClientRect();
        if (!rect.width || !rect.height || rect.right <= 0 || rect.bottom <= 0 ||
            rect.left >= innerWidth || rect.top >= innerHeight) return false;
        for (let node = element; node; node = node.parentElement) {
            const view = style(node);
            if (view.display === "none" || view.visibility !== "visible" ||
                !Number(view.opacity)) return false;
        }
        return true;
    };
    const isProductPhoto = url => {
        try {
            const asset = new URL(url, location.href);
            return pictures.includes(decodeURIComponent(asset.pathname.slice(1)));
        }
        catch { return false; }
    };
    const hasPhoto = [...document.querySelectorAll("body, body *")].some(element => {
        if (!visible(element)) return false;
        if (element instanceof HTMLImageElement && element.naturalWidth &&
            isProductPhoto(element.currentSrc)) return true;
        return [...style(element).backgroundImage.matchAll(/url\("([^"]+)"\)/g)]
            .some(([, url]) => isProductPhoto(url));
    });
    const moving = new Set(window.wordsAnimations.flatMap(animation => {
        const effect = animation.effect;
        const target = effect.target;
        const {delay, duration, iterations} = effect.getTiming();
        const current = animation.currentTime;
        return current < delay || current > delay + duration * iterations ? [] :
            [target instanceof Element ? target : target?.element];
    }));
    const readable = [];
    const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    const range = document.createRange();
    let position = 0;
    while (walk.nextNode()) {
        position++;
        const node = walk.currentNode;
        const text = node.textContent.trim();
        if (!text || !visible(node.parentElement)) continue;
        range.selectNodeContents(node);
        const onScreen = [...range.getClientRects()].some(rect => rect.width && rect.height &&
            rect.right > 0 && rect.bottom > 0 && rect.left < innerWidth && rect.top < innerHeight);
        if (!onScreen) continue;
        let animated = node.parentElement;
        while (animated && !moving.has(animated)) animated = animated.parentElement;
        if (animated) readable.push([position, text]);
    }
    return {hasPhoto, words: readable};
}
"""

_SETUP_CLOCK = r"""
(intervals) => {
    const timed = new Map([...document.querySelectorAll("[data-words-page-item]")]
        .map(element => [element, intervals[Number(element.dataset.wordsPageItem)]]));
    const bounds = element => {
        while (element && !timed.has(element)) element = element.parentElement;
        return timed.get(element) ?? [0, Infinity];
    };

    // Snapshot both styles before the real clock can advance a transition.
    document.documentElement.getBoundingClientRect();
    for (const element of timed.keys()) element.setAttribute("data-active", "");
    document.documentElement.getBoundingClientRect();

    const entrances = new Map();
    const neutral = (property, value) => {
        if (!value || value === "none") return true;
        if (property === "transform") {
            try {
                return new DOMMatrixReadOnly(value).isIdentity;
            } catch {
                return false;
            }
        }
        const base = property === "scale" ? 1 : 0;
        return value.split(/\s+/).every(part => parseFloat(part) === base);
    };
    const animations = document.getAnimations().map(source => {
        const effect = source.effect;
        const target = effect.target;
        let animation = source;
        if (source instanceof CSSTransition) {
            // Keep entry transitions while disabling browser-triggered transitions on
            // timed elements. Their paint must stop immediately at the end of a window.
            animation = new Animation(new KeyframeEffect(target, effect.getKeyframes(), {
                ...effect.getTiming(), pseudoElement: effect.pseudoElement ?? undefined,
            }), document.timeline);
            source.cancel();
        }
        animation.pause();
        const element = target instanceof Element ? target : target?.element;
        const timing = effect.getTiming();
        const keyframes = effect.getKeyframes();
        const first = timing.direction.endsWith("reverse") ? keyframes.at(-1) : keyframes[0];
        const last = timing.direction.endsWith("reverse") ? keyframes[0] : keyframes.at(-1);
        const opacityGain = Number(last?.opacity ?? 1) - Number(first?.opacity ?? 1);
        const travelsAway = ["transform", "translate", "scale", "rotate"].some(property =>
            neutral(property, first?.[property]) && !neutral(property, last?.[property])
        );
        const exits = opacityGain < 0 || (opacityGain === 0 && travelsAway);
        const moves = ["opacity", "transform", "translate", "scale", "rotate",
                       "filter", "clipPath", "top", "left", "right", "bottom"];
        if (element && !exits && timing.duration > 0 && timing.iterations === 1 &&
            moves.some(property => new Set(keyframes.map(frame => frame[property])).size > 1)) {
            const events = entrances.get(element) ?? [];
            const properties = moves.filter(property =>
                new Set(keyframes.map(frame => frame[property])).size > 1);
            events.push([animation, effect.pseudoElement ?? "", timing.delay, timing.duration,
                properties, []]);
            entrances.set(element, events);
        }
        return [animation, bounds(element)[0]];
    });
    window.wordsAnimations = animations.flatMap(([animation]) => {
        const effect = animation.effect;
        const frames = effect.getKeyframes();
        return effect.getTiming().duration > 0 && frames.length > 1 &&
            frames.some(frame => Object.keys(frame).some(key =>
                !["offset", "computedOffset", "easing", "composite"].includes(key) &&
                frame[key] !== frames[0][key]))
            ? [animation] : [];
    });
    window.wordsEntrance = (element, pseudo) => {
        for (let current = element; current; current = current.parentElement) {
            if (entrances.get(current)?.some(([animation, target, delay, duration]) =>
                (target === "" || current === element && target === pseudo) &&
                animation.currentTime >= delay && animation.currentTime <= delay + duration
            )) return true;
        }
        return false;
    };
    // Measure the actual final painted values of each entrance. An animation can
    // visually finish before its nominal duration, including an explicit hold.
    for (const [, events] of entrances) {
        for (const [animation, , delay, duration] of events) {
            animation.currentTime = delay + duration - Math.min(.001, duration / 2);
        }
    }
    for (const [element, events] of entrances) {
        for (const [, target, , , properties, final] of events) {
            const style = getComputedStyle(element, target || null);
            final.push(...properties.map(property => style[property]));
        }
    }
    const matchesPaint = (property, painted, final) => {
        if (painted === final) return true;
        if (property === "opacity") return Math.abs(Number(painted) - Number(final)) <= .01;
        if (property === "transform") {
            const before = new DOMMatrixReadOnly(painted === "none" ? undefined : painted);
            const after = new DOMMatrixReadOnly(final === "none" ? undefined : final);
            return [...before.toFloat64Array()].every((value, index) =>
                Math.abs(value - after.toFloat64Array()[index]) <= (index >= 12 ? 1 : .01));
        }
        if (painted.endsWith("px") && final.endsWith("px")) {
            return Math.abs(parseFloat(painted) - parseFloat(final)) <= 1;
        }
        return false;
    };
    window.wordsLanded = (element, pseudo) => {
        for (let current = element; current; current = current.parentElement) {
            for (const [animation, target, delay, duration, properties, final]
                of entrances.get(current) ?? []) {
                if (target !== "" && (current !== element || target !== pseudo)) continue;
                if (animation.currentTime >= delay + duration) continue;
                const painted = getComputedStyle(current, target || null);
                if (properties.some((property, index) =>
                    !matchesPaint(property, painted[property], final[index]))) return false;
            }
        }
        return true;
    };
    const authorOpacity = new Map();
    for (const element of timed.keys()) {
        const style = element.style;
        authorOpacity.set(element, [style.getPropertyValue("opacity"),
                                    style.getPropertyPriority("opacity")]);
        style.setProperty("transition-property", "none", "important");
    }
    const svgs = [...document.querySelectorAll("svg")].filter(svg => !svg.ownerSVGElement);
    for (const svg of svgs) svg.pauseAnimations();
    let previous = [];

    window.drawWordsClock = (second) => {
        const visibleState = [];
        for (const [element, [start, end]] of timed) {
            const hidden = second < start || second >= end;
            if (hidden !== previous[visibleState.length]) {
                // Group opacity covers the element's descendants and pseudo-elements,
                // including an author's inline visibility and opacity declarations.
                const [value, priority] = hidden ? ["0", "important"] : authorOpacity.get(element);
                element.style.setProperty("opacity", value, priority);
            }
            visibleState.push(hidden);
        }
        for (const [animation, start] of animations) {
            animation.currentTime = Math.max(0, second - start) * 1000;
            const timing = animation.effect.getComputedTiming();
            visibleState.push(timing.progress, timing.currentIteration);
        }
        for (const svg of svgs) svg.setCurrentTime(Math.max(0, second - bounds(svg)[0]));
        const changed = svgs.length > 0 ||
            visibleState.some((value, index) => value !== previous[index]);
        previous = visibleState;
        return changed;
    };
    return animations.length > 0 || svgs.length > 0;
}
"""


@dataclass(frozen=True)
class Cut:
    """A cut's start and end on the ad timeline, in seconds."""

    start: float
    end: float


type TimelineCut = Cut | AssemblyCut


@dataclass(frozen=True)
class Drawing[Value]:
    value: Value | None
    problems: tuple[str, ...] = ()
    technical_failure: bool = False
    # What code changed on the page to draw it, for the Producer's answer.
    notes: tuple[str, ...] = ()


@dataclass(frozen=True)
class TimedText:
    text: str
    start: float
    end: float


@dataclass(frozen=True)
class RenderedText:
    visible: tuple[str, ...]
    timed: tuple[TimedText, ...]


@dataclass(frozen=True)
class Draft:
    path: Path
    frames: dict[float, bytes]
    text: tuple[str, ...]
    review: Review | None = None
    card_previews: tuple[tuple[str, bytes], ...] = ()
    # Each filmed scene with words over it, in order, and its frames left to right: the words
    # layer at each chosen second (`_SceneWords.seconds`).
    scene_previews: tuple[tuple[int, tuple[tuple[float, bytes], ...]], ...] = ()
    rendered_text: RenderedText | None = None


@dataclass(frozen=True)
class Review:
    """What was visible on the end card and over the filmed cuts."""

    product_picture: bool
    card_text: tuple[str, ...]
    scenes_without_text: tuple[int, ...]
    text_without_entrance: tuple[str, ...]
    product_photo_names: tuple[str, ...] = ()
    card_findings: tuple[str, ...] = ()
    layout_findings: tuple[str, ...] = ()
    still_findings: tuple[str, ...] = ()

    def record(self) -> ReviewRecord:
        return {
            "product_picture": self.product_picture,
            "card_text": self.card_text,
            "scenes_without_text": self.scenes_without_text,
            "text_without_entrance": self.text_without_entrance,
            "card_findings": self.card_findings,
            "layout_findings": self.layout_findings,
            "still_findings": self.still_findings,
        }


class ReviewRecord(TypedDict):
    product_picture: bool
    card_text: Sequence[str]
    scenes_without_text: Sequence[int]
    text_without_entrance: Sequence[str]
    card_findings: NotRequired[Sequence[str]]
    layout_findings: NotRequired[Sequence[str]]
    still_findings: NotRequired[Sequence[str]]


class _Content(TypedDict):
    text: list[str]
    withoutEntrance: list[str]
    productPictures: list[str]
    landed: list[str]
    photos: list[words_card.Photo]
    hasGraphic: bool
    hasPaintedText: bool
    wordsByItem: list[tuple[int | None, str]]
    centered: list[words_layout.CenteredLine]
    extent: tuple[float, float] | None
    pictures: list[words_layout.Box]


# A piece of words is taken to have arrived this long after it first shows (later if the landed
# test says its entrance is still running), and to still be fully on this long before it goes;
# at most a third of its stretch each.
_ENTRANCE_SECONDS = 0.6
_EXIT_SECONDS = 0.3
# A landed entry is "<id>:<pseudo-element or nothing>:<words>".
_LANDED_ENTRY = re.compile(r"\d+:(?:::?[\w-]+)?:(.*)", re.DOTALL)


@dataclass(frozen=True)
class _Stretch:
    """One unbroken run of frames showing a piece of words: when it has arrived, when it is
    last fully on, and its first and last frames."""

    arrived: float
    last: float
    first: float
    final: float

    def covers(self, second: float) -> bool:
        return self.first <= second <= self.final


@dataclass
class _SceneWords:
    """What the words page shows over one filmed scene, frame by frame: each frame's second,
    its readable words, and those of them that have landed (`partLanded`)."""

    frames: list[tuple[float, tuple[str, ...], frozenset[str]]] = field(default_factory=list)

    def seconds(self) -> tuple[float, ...]:
        """The frames that show this scene's words: when they have arrived, the middle of the
        stretch they are on, and the last moment they are fully on, left to right. A stretch of
        words that none of those shows whole adds the middle of its own stretch, and a stretch
        too short for three different frames gives fewer."""
        shown = [second for second, texts, _ in self.frames if texts]
        if not shown:
            return ()
        stretches = self._stretches()
        first = min(stretch.arrived for stretch in stretches)
        opening = [stretch for stretch in stretches if stretch.covers(first)]
        start = max(stretch.arrived for stretch in opening)
        if any(stretch.final < start for stretch in opening):
            start = first
        final = max(stretch.last for stretch in stretches)
        closing = [stretch for stretch in stretches if stretch.covers(final)]
        end = min(stretch.last for stretch in closing)
        if any(end < stretch.first for stretch in closing):
            end = final
        end = max(end, start)
        chosen = {start, end, _nearest(shown, (start + end) / 2)}
        for stretch in stretches:
            if not any(stretch.arrived <= second <= stretch.last for second in chosen):
                chosen.add(_nearest(shown, (stretch.arrived + stretch.last) / 2))
        return tuple(sorted(chosen))

    def _stretches(self) -> list[_Stretch]:
        runs: dict[str, list[list[int]]] = {}
        for index, (_, texts, _) in enumerate(self.frames):
            for text in texts:
                kept = runs.setdefault(text, [])
                if kept and kept[-1][-1] == index - 1:
                    kept[-1].append(index)
                else:
                    kept.append([index])
        stretches = []
        for text, text_runs in runs.items():
            for run in text_runs:
                on = [self.frames[index][0] for index in run]
                landed = [self.frames[index][0] for index in run if text in self.frames[index][2]]
                # A short stretch keeps its middle third between the two.
                third = (on[-1] - on[0]) / 3
                wanted = on[0] + min(_ENTRANCE_SECONDS, third)
                if landed:
                    wanted = max(wanted, landed[0])
                arrived = _nearest(on, min(on[-1], wanted))
                last = _nearest(on, max(arrived, on[-1] - min(_EXIT_SECONDS, third)))
                stretches.append(_Stretch(arrived, last, on[0], on[-1]))
        return stretches


def _nearest(seconds: list[float], wanted: float) -> float:
    return min(seconds, key=lambda second: (abs(second - wanted), second))


@dataclass
class _Inspection:
    card_start: float
    last_frame: int
    silent_cuts: dict[int, tuple[float, float]]
    cut_times: tuple[tuple[int, float, float], ...]
    # The filmed cuts (a cut with a clip): each scene's number, start and end.
    filmed_cuts: tuple[tuple[int, float, float], ...] = ()
    preview: bool = False
    report_words: bool = False
    text: dict[str, None] = field(default_factory=dict)
    words_by_item: dict[tuple[int | None, str], None] = field(default_factory=dict)
    card_text: dict[str, None] = field(default_factory=dict)
    without_entrance: dict[str, None] = field(default_factory=dict)
    product_pictures: dict[str, None] = field(default_factory=dict)
    card: words_card.CardReview = field(init=False)
    covers: still_cover.CoverWatch = field(init=False)
    strip: list[bytes] = field(default_factory=list)
    held: bytes | None = None
    scene_words: dict[int, _SceneWords] = field(default_factory=dict)
    scene_frames: list[tuple[int, tuple[tuple[float, bytes], ...]]] = field(default_factory=list)
    # Where words and pictures sit on the held card, and each scene line where it landed.
    card_lines: list[words_layout.CenteredLine] = field(default_factory=list)
    card_extent: tuple[float, float] | None = None
    card_boxes: list[words_layout.Box] = field(default_factory=list)
    # Each centered block over the shots: the scene it first landed in and its fullest lines.
    scene_lines: dict[int, tuple[int, list[words_layout.CenteredLine]]] = field(
        default_factory=dict
    )

    def __post_init__(self) -> None:
        self.card = words_card.CardReview(self.card_start)
        self.covers = still_cover.CoverWatch(self.filmed_cuts)

    def note(self, second: float, content: _Content) -> None:
        self.without_entrance.update(dict.fromkeys(content["withoutEntrance"]))
        texts = content["text"]
        self._place(second, content)
        if second >= self.card_start:
            self.card.note(
                second,
                content["hasPaintedText"] or content["hasGraphic"],
                content["landed"],
                content["photos"],
            )
        if not texts and not content["productPictures"]:
            return
        self.text.update(dict.fromkeys(texts))
        if second >= self.card_start:
            self.product_pictures.update(dict.fromkeys(content["productPictures"]))
            if texts:
                self.card_text.setdefault(" ".join(texts), None)
        elif texts:
            for scene, (start, end) in list(self.silent_cuts.items()):
                if start <= second < end:
                    del self.silent_cuts[scene]

    def _place(self, second: float, content: _Content) -> None:
        if second >= self.card_start:
            # The last call is the held frame.
            self.card_lines = content["centered"]
            self.card_extent = content["extent"]
            self.card_boxes = content["pictures"]
            return
        scene = next((scene for scene, start, end in self.cut_times if start <= second < end), None)
        if scene is None:
            return
        by_block: dict[int, list[words_layout.CenteredLine]] = {}
        for line in content["centered"]:
            by_block.setdefault(line["block"], []).append(line)
        for block, lines in by_block.items():
            # Words that land one by one are measured once the block shows the most of them.
            first, kept = self.scene_lines.get(block, (scene, []))
            if sum(len(line["text"]) for line in lines) > sum(len(line["text"]) for line in kept):
                self.scene_lines[block] = (first, lines)

    def layout_findings(self) -> tuple[str, ...]:
        found = words_layout.across_findings("The end card", self.card_lines)
        if card := words_layout.down_finding(self.card_extent, self.card_boxes):
            found.append(card)
        for scene in sorted({scene for scene, _ in self.scene_lines.values()}):
            found.extend(
                words_layout.across_findings(
                    f"Scene {scene}",
                    [
                        line
                        for number, lines in self.scene_lines.values()
                        if number == scene
                        for line in lines
                    ],
                )
            )
        return tuple(found)

    def sample(self, number: int, second: float, content: _Content) -> tuple[bool, bool]:
        if second >= self.card_start:
            first = not self.card.saw_first_frame
            strip = (
                self.preview
                and len(self.strip) < 6
                and second - self.card_start + 1e-8 >= len(self.strip) * 0.2
            )
            return first or number == self.last_frame, strip
        if self.preview:
            self._note_scene_words(second, content)
        return False, False

    def _note_scene_words(self, second: float, content: _Content) -> None:
        scene = next(
            (scene for scene, start, end in self.filmed_cuts if start <= second < end), None
        )
        if scene is None:
            return
        texts = tuple(dict.fromkeys(content["text"]))
        done = {
            match.group(1)
            for entry in content["landed"]
            if (match := _LANDED_ENTRY.fullmatch(entry))
        }
        landed = frozenset(text for text in texts if text in done)
        self.scene_words.setdefault(scene, _SceneWords()).frames.append((second, texts, landed))

    def scene_seconds(self) -> tuple[tuple[int, tuple[float, ...]], ...]:
        """Each filmed scene with words over it and the seconds of its frames."""
        return tuple(
            (scene, seconds)
            for scene, words in sorted(self.scene_words.items())
            if (seconds := words.seconds())
        )

    def capture(
        self,
        number: int,
        second: float,
        frame: bytes,
        *,
        ground: bool,
        strip: bool,
    ) -> None:
        if ground:
            if not self.card.saw_first_frame:
                self.card.set_ground(frame, first=True)
            if number == self.last_frame:
                self.card.set_ground(frame, first=False)
                if self.preview:
                    self.held = frame
        if strip:
            self.strip.append(frame)

    def card_previews(self) -> tuple[tuple[str, bytes], ...]:
        pictures = []
        if self.held is not None:
            pictures.append(("End card held", self.held))
        if self.strip:
            pictures.append(("End card first second, left to right", words_card.strip(self.strip)))
        if self.held is not None and self.card.photo is not None:
            pictures.append(
                ("End card product close-up", words_card.close_up(self.held, self.card.photo))
            )
        return tuple(pictures)

    def review(self) -> Review:
        return Review(
            bool(self.product_pictures),
            tuple(self.card_text),
            tuple(self.silent_cuts),
            tuple(self.without_entrance),
            tuple(self.product_pictures),
            self.card.findings(),
            self.layout_findings(),
            self.covers.findings(),
        )

    def rendered_text(self, intervals: tuple[tuple[float, float], ...]) -> RenderedText:
        timed = [(item, text) for item, text in self.words_by_item if item is not None]
        return RenderedText(
            tuple(dict.fromkeys(text for _, text in self.words_by_item)),
            tuple(
                TimedText(text, *intervals[item])
                for item, text in sorted(timed, key=lambda row: row[0])
            ),
        )


@dataclass(frozen=True)
class RecoveredCut:
    scene: int
    start: float
    end: float
    pictures: tuple[str, ...]
    owner_words: tuple[str, ...] = ()


@dataclass(frozen=True)
class _WordsPage:
    html: str
    intervals: tuple[tuple[float, float], ...]
    visible_intervals: tuple[tuple[float, float], ...]
    problems: tuple[str, ...]
    assets: Mapping[str, tuple[Path | Picture, str]]
    font_css: str
    notes: list[str] = field(default_factory=list)
    referenced_pictures: set[str] = field(default_factory=set)
    # The app's end card, drawn on its own page. Its timed elements are numbered on from the
    # words page's, and `intervals`, `problems`, `notes` and the pictures above cover both.
    card_html: str = ""


def frame_count(seconds: float, frame_rate: int) -> int:
    """Count the frame starts strictly before the ad's end."""
    if not math.isfinite(seconds) or seconds <= 0 or frame_rate <= 0:
        raise ValueError("The drawing needs a positive length and frame rate.")
    return frames_before(seconds, frame_rate)


def resolve_time(value: str, cuts: Sequence[TimelineCut], seconds: float) -> float:
    """Resolve a words-page timing value against the ad timeline."""
    if matched := _TIMING.fullmatch(value):
        number, point, offset = matched.groups()
        index = int(number) - 1
        if index >= len(cuts):
            raise ValueError(f"There is no cut {number} on the ad's timeline.")
        cut = cuts[index]
        base = cut.start if point == "start" else cut.end
        return float(Decimal(str(base)) + Decimal(offset or "0"))
    if matched := _END_CARD_TIMING.fullmatch(value):
        if not cuts or cuts[-1].end >= seconds:
            raise ValueError("There is no end card on the ad's timeline.")
        point, offset = matched.groups()
        base = cuts[-1].end if point == "start" else seconds
        return float(Decimal(str(base)) + Decimal(offset or "0"))
    try:
        second = float(value)
    except ValueError:
        second = math.nan
    if math.isfinite(second):
        return second
    raise ValueError(f'The time "{value}" must be seconds or refer to a cut or the end card.')


def _css_addresses(tokens: Iterable[Any], *, use_strings: bool = False) -> Iterator[str]:
    return (token.value for token in _css_resource_tokens(tokens, use_strings=use_strings))


def _css_resource_tokens(tokens: Iterable[Any], *, use_strings: bool = False) -> Iterator[Any]:
    after_import = False
    for token in tokens:
        if token.type in {"comment", "whitespace"}:
            continue
        if token.type == "url" or (token.type == "string" and (use_strings or after_import)):
            yield token
        children = getattr(token, "content", ())
        if token.type == "function":
            children = token.arguments
        if children:
            yield from _css_resource_tokens(
                children,
                use_strings=token.type == "function"
                and token.lower_name in {"url", "image-set", "-webkit-image-set"},
            )
        after_import = token.type == "at-keyword" and token.lower_value == "import"


def _significant(tokens: Iterable[Any]) -> list[Any]:
    return [token for token in tokens if token.type not in {"whitespace", "comment"}]


def _font_families(tokens: list[Any], *, shorthand: bool) -> Iterator[str]:
    """Extract font names from both font-family and font, including CSS fallback lists."""
    if not tokens:
        return
    if len(tokens) == 1 and tokens[0].type == "ident":
        defaults = _CSS_DEFAULTS | (_SYSTEM_FONTS if shorthand else set())
        if tokens[0].lower_value in defaults:
            return
    if shorthand:
        for index, token in enumerate(tokens):
            if (
                token.type == "dimension"
                and token.lower_unit not in {"deg", "rad", "grad", "turn"}
                or token.type == "percentage"
                or token.type == "number"
                and token.value == 0
                or token.type == "ident"
                and token.lower_value in _FONT_SIZES
                or token.type == "function"
                and token.lower_name in {"min", "max", "calc", "clamp"}
            ):
                tokens = tokens[index + 1 :]
                if tokens and tokens[0].type == "literal" and tokens[0].value == "/":
                    tokens = tokens[2:]
                break
        else:
            for index, token in enumerate(tokens):
                if token.type == "function" and token.lower_name == "var":
                    tokens = tokens[index + 1 :]
                    if not tokens:
                        yield ""
                    break
            else:
                return
    family: list[str] = []
    for token in tokens:
        if token.type == "literal" and token.value == ",":
            if family:
                yield " ".join(family)
                family.clear()
        elif token.type in {"ident", "string"}:
            family.append(token.value)
        else:
            yield ""
            return
    if family:
        yield " ".join(family)


def _uses_css_variable(tokens: list[Any]) -> bool:
    return any(
        token.type == "function"
        and (token.lower_name == "var" or _uses_css_variable(token.arguments))
        for token in tokens
    )


def _unlisted_fonts(tokens: list[Any], *, shorthand: bool = False) -> Iterator[str]:
    """Notes on fonts the page can't draw as named: they are drawn with the fallback font."""
    if _uses_css_variable(tokens):
        yield "A font set through var() could not be checked."
        return
    named = _GENERIC_FONTS | {name.casefold() for name in FONT_NAMES}
    for font in _font_families(_significant(tokens), shorthand=shorthand):
        if font and font.casefold() not in named:
            yield f'The font "{font}" was not given, so the fallback font is drawn.'


def _supported_content(value: list[Any]) -> bool:
    if len(value) == 1:
        token = value[0]
        if token.type == "url" or token.type == "function" and token.lower_name == "url":
            return True
        if token.type == "ident" and token.lower_value in _CSS_DEFAULTS | {"none", "normal"}:
            return True
    return all(
        token.type == "string" or token.type == "function" and token.lower_name == "attr"
        for token in value
    )


_OWN_RULES = {"font-face", "counter-style"}


def _css_writing_problems(css: str | list[Any], notes: list[str]) -> Iterator[str]:
    """Problems that stop the page; what code changes or can't check goes in `notes`."""
    for item in parse_blocks_contents(css, skip_comments=True, skip_whitespace=True):
        if item.type in {"qualified-rule", "at-rule"} and item.content is not None:
            yield from _css_writing_problems(item.content, notes)
        elif item.type == "declaration" and item.lower_name in {"font", "font-family"}:
            notes.extend(_unlisted_fonts(item.value, shorthand=item.lower_name == "font"))
        elif item.type == "declaration" and item.lower_name == "content":
            if not _supported_content(_significant(item.value)):
                yield 'Use literal strings for words in CSS content, such as content: "$24".'


def _without_own_rules(tokens: list[Any], notes: list[str]) -> list[Any]:
    """Remove unsupported rules at any nesting level, preserving the other CSS tokens."""
    kept = []
    starts_statement = True
    removing = False
    for token in tokens:
        ends_statement = token.type == "{} block" or (
            token.type == "literal" and token.value == ";"
        )
        if starts_statement and token.type == "at-keyword" and token.lower_value in _OWN_RULES:
            notes.append(f"The page's own @{token.lower_value} rule was removed.")
            removing = True
        if not removing:
            if token.type == "{} block":
                token.content = _without_own_rules(token.content, notes)
            kept.append(token)
        if ends_statement:
            starts_statement = True
            removing = False
        elif token.type not in {"whitespace", "comment"}:
            starts_statement = False
    return kept


def _srcset_addresses(value: str) -> Iterator[str]:
    return (address for address, _ in _srcset_candidates(value))


def _srcset_candidates(value: str) -> Iterator[tuple[str, str]]:
    # A URL can contain commas (for example in data:). Its descriptor, when given,
    # ends at the next comma. A URL without a descriptor may end with a comma.
    while value := value.lstrip(" ,\t\n\f\r"):
        matched = re.match(r"[^\t\n\f\r ]+", value)
        assert matched is not None
        address = matched.group()
        remainder = value[matched.end() :]
        if address.endswith(","):
            yield address.rstrip(","), ""
            value = remainder
        else:
            descriptor, _, value = remainder.partition(",")
            yield address, descriptor


def _asset_url(url: str) -> str:
    parsed = urlsplit(url)
    path = quote(unquote(parsed.path), safe="/")
    return parsed._replace(path=path, fragment="").geturl()


def without_named_pictures(html: str, names: Collection[str]) -> tuple[str, tuple[str, ...]]:
    """Omit forbidden local picture names before validating or loading page resources."""
    if not names:
        return html, ()
    forbidden = {_asset_url(urljoin(_PAGE_URL, name)): name for name in names}
    omitted: dict[str, None] = {}

    def omit(address: str) -> bool:
        address = re.sub(r"[\r\n\t]", "", address).strip()
        try:
            parsed = urlsplit(_asset_url(urljoin(_PAGE_URL, address)))
        except ValueError:
            return False  # The renderer still validates every remaining resource address.
        if (name := forbidden.get(parsed._replace(query="").geturl())) is None:
            return False
        omitted.setdefault(name, None)
        return True

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(True):
        stripped = False
        for attribute, value in list(tag.attrs.items()):
            if attribute in _URL_ATTRS and omit(str(value)):
                del tag[attribute]
                stripped = True
            elif attribute in {"srcset", "imagesrcset"}:
                candidates = list(_srcset_candidates(str(value)))
                kept = [
                    address + descriptor for address, descriptor in candidates if not omit(address)
                ]
                if len(kept) != len(candidates):
                    stripped = True
                    if kept:
                        tag[attribute] = ", ".join(kept)
                    else:
                        del tag[attribute]
            elif attribute == "style":
                tokens = parse_component_value_list(str(value))
                if _omit_css_pictures(tokens, omit):
                    tag[attribute] = serialize(tokens)
        if tag.name == "style":
            tokens = parse_component_value_list(tag.get_text())
            if _omit_css_pictures(tokens, omit):
                tag.string = serialize(tokens)
        if (
            stripped
            and tag.name == "img"
            and not tag.has_attr("src")
            and not tag.has_attr("srcset")
        ):
            tag.decompose()
    return (str(soup), tuple(omitted)) if omitted else (html, ())


def _omit_css_pictures(tokens: Iterable[Any], omit: Callable[[str], bool]) -> bool:
    changed = False
    for token in _css_resource_tokens(tokens):
        if omit(token.value):
            token.value = "#"
            token.representation = 'url("#")' if token.type == "url" else '"#"'
            changed = True
    return changed


def _unlisted(address: str, allowed: Collection[str]) -> str | None:
    address = re.sub(r"[\r\n\t]", "", address).strip()
    if not address or address.startswith("#"):
        return None
    try:
        resolved = urljoin(_PAGE_URL, address)
        return _resource_problem(resolved) if _asset_url(resolved) not in allowed else None
    except ValueError:
        return "The words page names an invalid resource address."


def _prepare(
    html: str,
    seconds: float,
    cuts: Sequence[TimelineCut],
    files: Mapping[str, Picture],
    brand_colours: Sequence[str] = (),
    card: str = "",
) -> _WordsPage:
    words = _prepare_page(html, seconds, cuts, files, brand_colours)
    if not card:
        return words
    drawn = _prepare_page(
        card,
        seconds,
        cuts,
        files,
        brand_colours,
        first_item=len(words.intervals),
        base_css=_CARD_CSS,
    )
    return replace(
        words,
        intervals=words.intervals + drawn.intervals,
        visible_intervals=words.visible_intervals + drawn.visible_intervals,
        problems=tuple(dict.fromkeys((*words.problems, *drawn.problems))),
        notes=words.notes + drawn.notes,
        referenced_pictures=words.referenced_pictures | drawn.referenced_pictures,
        card_html=drawn.html,
    )


def _prepare_page(
    html: str,
    seconds: float,
    cuts: Sequence[TimelineCut],
    files: Mapping[str, Picture],
    brand_colours: Sequence[str],
    *,
    first_item: int = 0,
    base_css: str = "",
) -> _WordsPage:
    soup = BeautifulSoup(html, "html.parser")
    problems: list[str] = []
    notes: list[str] = []
    assets, font_css = _files(files, problems)
    intervals: list[tuple[float, float]] = []
    visible_intervals: list[tuple[float, float]] = []
    visible_times: dict[int, tuple[float, float]] = {}
    referenced_pictures: set[str] = set()
    for tag in soup.find_all(True):
        if tag.decomposed:
            continue
        if tag.name == "script":
            notes.append("A script was removed: the page runs no script.")
            tag.decompose()
            continue
        if tag.name in _UNSAFE_TAGS | _MOVING_TAGS or (
            tag.name == "meta" and tag.has_attr("http-equiv")
        ):
            notes.append(f"An unsupported <{tag.name}> element was removed.")
            tag.decompose()
            continue
        # External styles and resource hints are outside inline CSS.
        if tag.name in {"link", "base"}:
            notes.append(f"A <{tag.name}> element was removed: external files are not loaded.")
            tag.decompose()
            continue
        urls: list[str] = []
        for name, value in list(tag.attrs.items()):
            address = re.sub(r"[\r\t\n]", "", str(value)).strip().lower()
            if name.startswith("on") or (name in _URL_ATTRS and address.startswith("javascript:")):
                notes.append("An inline script or event handler was removed.")
                del tag[name]
                continue
            addresses: Iterable[str] = ()
            if name in _URL_ATTRS:
                addresses = (str(value),)
            elif name in {"srcset", "imagesrcset"}:
                addresses = _srcset_addresses(str(value))
            elif name == "font-family" or name == "face" and tag.name == "font":
                notes.extend(_unlisted_fonts(parse_component_value_list(str(value))))
            elif name == "style":
                tokens = _without_own_rules(parse_component_value_list(str(value)), notes)
                tag[name] = serialize(tokens)
                problems.extend(_css_writing_problems(tokens, notes))
                addresses = _css_addresses(tokens)
            urls.extend(addresses)
        if tag.name == "style":
            tokens = _without_own_rules(parse_component_value_list(tag.get_text()), notes)
            tag.string = serialize(tokens)
            problems.extend(_css_writing_problems(tokens, notes))
            urls.extend(_css_addresses(tokens))
        images: set[str] = set()
        for resource in urls:
            if issue := _unlisted(resource, assets):
                problems.append(issue)
                continue
            address = re.sub(r"[\r\n\t]", "", resource).strip()
            url = _asset_url(urljoin(_PAGE_URL, address))
            if (asset := assets.get(url)) and asset[1].startswith("image/"):
                images.add(unquote(urlsplit(url).path[1:]))
        if tag.name == "img":
            tag["loading"] = "eager"
        tag.attrs.pop(_DOM_ID, None)
        tag.attrs.pop("data-active", None)
        parent_start, parent_end = visible_times.get(id(tag.parent), (0.0, seconds))
        start, end = 0.0, seconds
        if tag.has_attr("data-start") or tag.has_attr("data-end"):
            bounds: list[float] = []
            for attribute, fallback in (("data-start", 0.0), ("data-end", seconds)):
                try:
                    bounds.append(
                        resolve_time(str(tag[attribute]), cuts, seconds)
                        if tag.has_attr(attribute)
                        else fallback
                    )
                except ValueError as problem:
                    problems.append(str(problem))
            if len(bounds) != 2:
                continue
            start, end = bounds
            if not 0 <= start < end <= seconds:
                given = (start, end)
                start, end = sorted(min(seconds, max(0.0, bound)) for bound in bounds)
                given_time = f"An element timed {given[0]:g} to {given[1]:g}"
                if start == end:
                    notes.append(f"{given_time} never shows in the {seconds:g}-second ad.")
                else:
                    notes.append(
                        f"{given_time} plays {start:g} to {end:g}, in order within the "
                        f"{seconds:g}-second ad."
                    )
            tag[_DOM_ID] = str(first_item + len(intervals))
            intervals.append((start, end))
        inherited = max(start, parent_start), min(end, parent_end)
        if tag.has_attr(_DOM_ID):
            visible_intervals.append(inherited)
        visible_times[id(tag)] = inherited
        if inherited[0] < inherited[1] or tag.name == "style":
            referenced_pictures.update(images)

    # Pause CSS animations before the first paint, including ones that would finish
    # before the browser reports that resources have finished loading.
    style = soup.new_tag("style")
    palette = "".join(
        f"--brand-{number}:{value};"
        for number, value in enumerate(brand_colours, 1)
        if re.fullmatch(r"#[0-9a-fA-F]{6}", value)
    )
    style.string = _CLOCK_CSS + base_css + (f"\n:root{{{palette}}}" if palette else "")
    if soup.html is not None:
        head = soup.html.head or soup.new_tag("head")
        if head.parent is None:
            soup.html.insert(0, head)
        head.insert(0, style)
    else:
        soup.insert(0, style)
    return _WordsPage(
        f"<!doctype html>{soup}",
        tuple(intervals),
        tuple(visible_intervals),
        tuple(dict.fromkeys(problems)),
        assets,
        font_css,
        notes,
        referenced_pictures,
    )


def referenced_pictures(
    html: str,
    *,
    seconds: float,
    cuts: Sequence[TimelineCut],
    files: Mapping[str, Picture],
    card: str = "",
) -> set[str]:
    """Find named pictures left in renderable markup before opening the browser."""
    source = _prepare(html, seconds, cuts, files, card=card)
    return set() if source.problems else source.referenced_pictures


def _resource_problem(address: str) -> str:
    try:
        parsed = urlsplit(address)
        if address.startswith("//") or parsed.scheme in {"https", "http", "ftp", "ws", "wss"}:
            if parsed.hostname != "words-page.invalid":
                return f"The words page tried to reach an internet address ({parsed.hostname})."
        scheme = address if address in {"file", "data", "blob"} else parsed.scheme
        if scheme and scheme not in {"http", "https"}:
            return f"The words page tried to open a resource using {scheme}:."
        name = unquote(parsed.path).lstrip("/")
        return f'The words page names a file that was not given ("{name}").'
    except ValueError:
        return "The words page names an invalid resource address."


def _files(
    files: Mapping[str, Picture], problems: list[str]
) -> tuple[dict[str, tuple[Path | Picture, str]], str]:
    assets: dict[str, tuple[Path | Picture, str]] = {}
    font_rules = []
    for number, (file, family, weight) in enumerate(_FONT_FILES):
        url = f"{_ORIGIN}/.font/{number}.ttf"
        assets[url] = (file, "font/ttf")
        font_rules.append(
            f'@font-face {{font-family:"{family}"; src:url("{url}"); font-weight:{weight};}}'
        )
    for name, data in files.items():
        if name in {"", ".", ".."} or "/" in name or "\\" in name:
            problems.append(f'The file "{name}" needs a name without a folder.')
            continue
        content_type, _ = mimetypes.guess_type(name)
        assets[f"{_ORIGIN}/{quote(name)}"] = (data, content_type or "application/octet-stream")

    return assets, "\n".join(font_rules)


def _first_frame(data: bytes) -> bytes | None:
    """An animated picture's first frame as a PNG, or None for any other picture."""
    try:
        with Image.open(io.BytesIO(data)) as picture:
            if not getattr(picture, "is_animated", False):
                return None
            picture.seek(0)
            with io.BytesIO() as still:
                picture.convert("RGBA").save(still, format="PNG")
                return still.getvalue()
    except OSError, Image.DecompressionBombError, ValueError:
        return None


def static_picture_size(name: str, data: bytes) -> tuple[tuple[int, int] | None, str | None]:
    """Read the dimensions of an intact static image the renderer can use."""
    try:
        with Image.open(io.BytesIO(data)) as picture:
            if getattr(picture, "is_animated", False):
                return None, f'The words page picture "{name}" must be static.'
            picture.load()
            return picture.size, None
    except OSError, Image.DecompressionBombError, ValueError:
        return None, f'The words page picture "{name}" could not be opened.'


class _PageLoadFailed(Exception):
    pass


class _DrawSpaceExceeded(ValueError):
    def __init__(self) -> None:
        super().__init__(_DRAW_SPACE_PROBLEM)


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return remaining


@dataclass(frozen=True)
class _Sheet:
    """One open page of the drawing, set to the ad's clock: the words page or the end card."""

    page: Page
    compositor: CDPSession
    moving: bool

    async def screenshot(self) -> bytes:
        picture = await self.compositor.send(
            "Page.captureScreenshot",
            {"format": "png", "captureBeyondViewport": False, "optimizeForSpeed": True},
        )
        return b64decode(picture["data"])


async def _open_sheet(context: BrowserContext, address: str, source: _WordsPage) -> _Sheet:
    page = await context.new_page()
    try:
        await page.goto(address, wait_until="networkidle")
    except BrowserError as error:
        raise _PageLoadFailed("The words page could not load.") from error
    if any(note.startswith('The font "') for note in source.notes):
        allowed_fonts = sorted(
            _GENERIC_FONTS | _CSS_DEFAULTS | {name.casefold() for name in FONT_NAMES}
        )
        await page.evaluate(_USE_SHIPPED_FONTS, allowed_fonts)
    await page.add_style_tag(content=source.font_css)
    moving = await page.evaluate(_SETUP_CLOCK, source.intervals)
    await page.evaluate("() => document.fonts.ready.then(() => true)")
    await page.wait_for_load_state("networkidle")
    compositor = await context.new_cdp_session(page)
    await compositor.send(
        "Emulation.setDefaultBackgroundColorOverride",
        {"color": {"r": 0, "g": 0, "b": 0, "a": 0}},
    )
    return _Sheet(page, compositor, moving)


async def _draw(
    source: _WordsPage,
    seconds: Iterable[float],
    deadline: float,
    problems: list[str],
    *,
    card_start: float,
    write_frame: Callable[[int, bytes], Awaitable[None]] | None = None,
    inspection: _Inspection | None = None,
    recoveries: Sequence[RecoveredCut] = (),
) -> bytes | None:
    loaded: dict[str, tuple[bytes, str]] = {}
    recovered_words: dict[int, dict[int, str]] = {cut.scene: {} for cut in recoveries}
    documents = {_PAGE_URL: source.html}
    if source.card_html:
        documents[_CARD_URL] = source.card_html

    async def route_asset(route: Route) -> None:
        url = route.request.url
        if url in documents and route.request.is_navigation_request():
            await route.fulfill(
                content_type="text/html; charset=utf-8",
                headers={"Content-Security-Policy": _CSP},
                body=documents[url].encode(),
            )
            return
        if (
            (asset := source.assets.get(_asset_url(url))) is not None
            and route.request.method == "GET"
            and route.request.resource_type in {"image", "font"}
        ):
            file, content_type = asset
            if url not in loaded:
                try:
                    if isinstance(file, Path):
                        data = file.read_bytes()
                    else:
                        data = file() if callable(file) else file
                except OSError:
                    problems.append(
                        f'The words page file "{urlsplit(url).path[1:]}" could not be opened.'
                    )
                    await route.abort()
                    return
                if route.request.resource_type == "image":
                    name = unquote(urlsplit(url).path[1:])
                    if (still := _first_frame(data)) is not None:
                        data, content_type = still, "image/png"
                        source.notes.append(f'The animated picture "{name}" shows its first frame.')
                    _, error = static_picture_size(name, data)
                    if error:
                        problems.append(error)
                        await route.abort()
                        return
                loaded[url] = data, content_type
            data, content_type = loaded[url]
            await route.fulfill(content_type=content_type, body=data)
            return
        problems.append(_resource_problem(url))
        await route.abort()

    async with asyncio.timeout(_remaining(deadline)), async_playwright() as playwright:
        browser = await page_browser.launch(playwright, timeout=_remaining(deadline))
        try:
            context = await browser.new_context(
                viewport={"width": FRAME_WIDTH, "height": FRAME_HEIGHT},
                service_workers="block",
                accept_downloads=False,
                offline=True,
            )
            await context.expose_function(
                "reportWordsPageResource",
                lambda address: problems.append(_resource_problem(address)),
            )
            await context.add_init_script(_BOOTSTRAP)
            await context.route("**/*", route_asset)
            words = await _open_sheet(context, _PAGE_URL, source)
            card = await _open_sheet(context, _CARD_URL, source) if source.card_html else None
            sheet = words

            frame = None
            last_visibility = None
            last_recovery = None
            content: _Content | None = None
            inspected_card = False
            for number, second in enumerate(seconds):
                if problems:
                    return None
                if card is not None and sheet is words and second >= card_start:
                    sheet = card
                    frame = last_visibility = content = None
                page = sheet.page
                visibility = tuple(start <= second < end for start, end in source.intervals)
                changed = False
                if sheet.moving or visibility != last_visibility:
                    changed = await page.evaluate(
                        "(second) => window.drawWordsClock(second)", second
                    )
                    last_visibility = visibility
                active = next((cut for cut in recoveries if cut.start <= second < cut.end), None)
                if active is not None and (active != last_recovery or frame is None or changed):
                    recovery_content = await page.evaluate(_RECOVERED_SHOT_CONTENT, active.pictures)
                    if not recovery_content["hasPhoto"]:
                        problems.append(
                            f"Scene {active.scene} needs a shop product photo throughout its cut."
                        )
                        return None
                    recovered_words[active.scene].update(recovery_content["words"])
                last_recovery = active
                ground, strip, cover = False, False, False
                if inspection is not None:
                    on_card = second >= inspection.card_start
                    if content is None or changed or on_card != inspected_card:
                        content = cast(
                            _Content,
                            await page.evaluate(
                                _VISIBLE_CONTENT,
                                {"onCard": on_card, "reportWords": inspection.report_words},
                            ),
                        )
                        inspection.words_by_item.update(
                            dict.fromkeys((item, text) for item, text in content["wordsByItem"])
                        )
                        inspected_card = on_card
                    inspection.note(second, content)
                    ground, strip = inspection.sample(number, second, content)
                    cover = inspection.covers.wants(number, second)
                    if write_frame is None and not ground and not cover:
                        continue
                if frame is None or changed or (write_frame is None and (ground or cover)):
                    frame = await sheet.screenshot()
                if inspection is not None and cover:
                    inspection.covers.note(
                        second, frame, await page.evaluate(still_cover.WORD_BOXES)
                    )
                if inspection is not None and (ground or strip):
                    inspection.capture(number, second, frame, ground=ground, strip=strip)
                    if number == inspection.last_frame and content is not None:
                        photo = words_card.largest(content["photos"])
                        if photo is not None and photo["decorations"]:
                            styles = await page.evaluate(_HIDE_PHOTO_EDGES, photo["decorations"])
                            try:
                                plain = await sheet.screenshot()
                            finally:
                                await page.evaluate(_RESTORE_PHOTO_EDGES, styles)
                            inspection.card.edge_visible = words_card.visible_edge(
                                frame, plain, photo
                            )
                if write_frame is None:
                    if inspection is None:
                        return _rgba_png(frame)
                else:
                    await write_frame(number, frame)
            if inspection is not None and inspection.preview:
                # The clock draws any second again exactly as the walk drew it.
                for scene, chosen in inspection.scene_seconds():
                    shots = []
                    for second in chosen:
                        await words.page.evaluate(
                            "(second) => window.drawWordsClock(second)", second
                        )
                        shots.append((second, _rgba_png(await words.screenshot())))
                    inspection.scene_frames.append((scene, tuple(shots)))
            if inspection is not None and (photo := inspection.card.photo) is not None:
                if loaded_photo := loaded.get(f"{_ORIGIN}/{photo['name']}"):
                    data, _ = loaded_photo
                    with suppress(ValueError):
                        inspection.card.colour = words_card.main_colour(data)
            for cut in recoveries:
                seen = recovered_words[cut.scene]
                readable_line = " ".join(seen[position] for position in sorted(seen))
                if not readable_line:
                    problems.append(f"Scene {cut.scene} needs animated words over its photo.")
                for line in cut.owner_words:
                    if " ".join(line.split()) not in " ".join(readable_line.split()):
                        problems.append(
                            f"Scene {cut.scene} needs the owner's exact words on screen."
                        )
                        break
        finally:
            await browser.close()
    return None


def _rgba_png(frame: bytes) -> bytes:
    """Keep the alpha channel in preview PNGs when Chromium returns opaque RGB."""
    with Image.open(io.BytesIO(frame)) as picture:
        if picture.mode == "RGBA":
            return frame
        with io.BytesIO() as converted:
            picture.convert("RGBA").save(converted, format="PNG", compress_level=1)
            return converted.getvalue()


def _render[Value](
    source: _WordsPage,
    draw: Callable[[list[str]], Awaitable[Value | None]],
) -> Drawing[Value]:
    if source.problems:
        return Drawing(None, source.problems, notes=tuple(dict.fromkeys(source.notes)))
    problems: list[str] = []
    value = None
    technical_failure = False
    try:
        value = asyncio.run(draw(problems))
    except TimeoutError, subprocess.TimeoutExpired:
        technical_failure = True
        problems.append("Drawing the words page took too long.")
    except BrowserError, OSError, subprocess.CalledProcessError:
        technical_failure = True
        logger.warning("Could not draw the words page", exc_info=True)
        problems.append("The words page could not be drawn for the whole length.")
    except _PageLoadFailed as problem:
        technical_failure = True
        logger.warning("Could not load the words page", exc_info=True)
        problems.append(str(problem))
    except ValueError as problem:
        technical_failure = str(problem) == _DRAW_OUTPUT_PROBLEM
        problems.append(str(problem))
    return Drawing(
        value if not problems else None,
        tuple(dict.fromkeys(problems)),
        technical_failure,
        tuple(dict.fromkeys(source.notes)),
    )


def draw_words_frame(
    html: str,
    *,
    seconds: float,
    at: float,
    cuts: Sequence[TimelineCut] = (),
    files: Mapping[str, bytes] | None = None,
    time_limit: float = DRAW_LIMIT_SECONDS,
    card: str = "",
) -> Drawing[bytes]:
    """Return the PNG of one frame with its alpha channel."""
    if not 0 <= at < seconds or not math.isfinite(seconds):
        return Drawing(None, ("The requested picture must be within the ad.",))
    deadline = time.monotonic() + time_limit
    source = _prepare(html, seconds, cuts, files or {}, card=card)
    card_start = _card_start(cuts, seconds)
    return _render(
        source, lambda problems: _draw(source, (at,), deadline, problems, card_start=card_start)
    )


def draw_words_page(
    html: str,
    *,
    seconds: float,
    output: Path,
    frame_rate: int = FRAME_RATE,
    cuts: Sequence[TimelineCut] = (),
    files: Mapping[str, Picture] | None = None,
    time_limit: float = DRAW_LIMIT_SECONDS,
    byte_limit: int = DRAW_LIMIT_BYTES,
    brand_colours: Sequence[str] = (),
) -> Drawing[Path]:
    """Draw a lossless MOV layer with alpha at output."""
    drawn = _draw_movie(
        html, seconds, output, frame_rate, cuts, files or {}, brand_colours, time_limit, byte_limit
    )
    return Drawing(
        drawn.value.path if drawn.value is not None else None,
        drawn.problems,
        drawn.technical_failure,
        drawn.notes,
    )


def draw_words_draft(
    html: str,
    *,
    seconds: float,
    output: Path,
    cuts: Sequence[TimelineCut],
    files: Mapping[str, Picture],
    brand_colours: Sequence[str] = (),
    sample_frames: bool = True,
    recoveries: Sequence[RecoveredCut] = (),
    card: str = "",
) -> Drawing[Draft]:
    """Draw the page and collect the readable words and optional sample PNGs."""
    return _draw_movie(
        html,
        seconds,
        output,
        FRAME_RATE,
        cuts,
        files,
        brand_colours,
        DRAW_LIMIT_SECONDS,
        DRAW_LIMIT_BYTES,
        inspect=True,
        sample_frames=sample_frames,
        recoveries=recoveries,
        card=card,
    )


def inspect_words_page(
    html: str,
    *,
    seconds: float,
    cuts: Sequence[TimelineCut],
    files: Mapping[str, Picture],
    brand_colours: Sequence[str] = (),
    card: str = "",
) -> Drawing[Review]:
    """Review a saved layer's HTML on its clock without drawing a replacement layer."""
    deadline = time.monotonic() + DRAW_LIMIT_SECONDS
    count = frame_count(seconds, FRAME_RATE)
    inspection = _inspection_for(cuts, seconds)
    source = _prepare(html, seconds, cuts, files, brand_colours, card)

    async def review(problems: list[str]) -> Review:
        await _draw(
            source,
            (index / FRAME_RATE for index in range(count)),
            deadline,
            problems,
            card_start=inspection.card_start,
            inspection=inspection,
        )
        return inspection.review()

    return _render(source, review)


def _card_start(cuts: Sequence[TimelineCut], seconds: float) -> float:
    return cuts[-1].end if cuts else seconds


def _inspection_for(
    cuts: Sequence[TimelineCut],
    seconds: float,
    *,
    preview: bool = False,
    report_words: bool = False,
) -> _Inspection:
    return _Inspection(
        _card_start(cuts, seconds),
        frame_count(seconds, FRAME_RATE) - 1,
        {
            cut.scene: (cut.start, cut.end)
            for cut in cuts
            if isinstance(cut, AssemblyCut) and cut.clip is not None and cut.start < cut.end
        },
        tuple(
            (cut.scene, cut.start, cut.end)
            for cut in cuts
            if isinstance(cut, AssemblyCut) and cut.start < cut.end
        ),
        tuple(
            (cut.scene, cut.start, cut.end)
            for cut in cuts
            if isinstance(cut, AssemblyCut) and cut.clip is not None and cut.start < cut.end
        ),
        preview,
        report_words,
    )


def _draw_movie(
    html: str,
    seconds: float,
    output: Path,
    frame_rate: int,
    cuts: Sequence[TimelineCut],
    files: Mapping[str, Picture],
    brand_colours: Sequence[str],
    time_limit: float,
    byte_limit: int,
    *,
    inspect: bool = False,
    sample_frames: bool = False,
    recoveries: Sequence[RecoveredCut] = (),
    card: str = "",
) -> Drawing[Draft]:
    deadline = time.monotonic() + time_limit
    try:
        count = frame_count(seconds, frame_rate)
    except ValueError as problem:
        return Drawing(None, (str(problem),))
    source = _prepare(html, seconds, cuts, files, brand_colours, card)
    try:
        with TemporaryDirectory(prefix="words-page-", dir=output.parent) as directory:
            candidate = Path(directory) / "words.mov"

            async def draw_movie(
                problems: list[str], codec: Literal["qtrle", "copy"]
            ) -> Draft | None:
                inspection = (
                    _inspection_for(cuts, seconds, preview=sample_frames, report_words=True)
                    if inspect
                    else None
                )
                frames: dict[float, bytes] = {}
                sample_indices = (
                    {0, count // 3, 2 * count // 3, count - 1} if sample_frames else set()
                )
                movie_limit = byte_limit - _MOV_HEADER_BYTES - count * _MOV_SAMPLE_BYTES
                if movie_limit <= 0:
                    raise _DrawSpaceExceeded()

                input_bytes = 0
                previous_frame: bytes | None = None
                rgba = b""
                async with (
                    asyncio.timeout(_remaining(deadline)),
                    _encode(candidate, frame_rate, count, movie_limit, problems, codec) as stdin,
                ):

                    async def write_frame(number: int, frame: bytes) -> None:
                        nonlocal input_bytes, previous_frame, rgba
                        if codec == "copy" or number in sample_indices:
                            if frame is not previous_frame:
                                rgba = _rgba_png(frame)
                                previous_frame = frame
                            if number in sample_indices:
                                frames[number / frame_rate] = rgba
                        if codec == "copy":
                            frame = rgba
                            # The fallback accepts everything the previous PNG renderer
                            # fit, using its allowance for both the frames and their movie.
                            input_bytes += len(frame)
                            if 2 * input_bytes > movie_limit:
                                raise _DrawSpaceExceeded()
                        stdin.write(frame)
                        await stdin.drain()

                    await _draw(
                        source,
                        (index / frame_rate for index in range(count)),
                        deadline,
                        problems,
                        card_start=_card_start(cuts, seconds),
                        write_frame=write_frame,
                        inspection=inspection,
                        recoveries=recoveries,
                    )

                if problems:
                    return None
                _check_movie(candidate, count, deadline)
                try:
                    path = candidate.replace(output)
                except OSError:
                    logger.warning("Could not write the words page output file", exc_info=True)
                    raise ValueError(_DRAW_OUTPUT_PROBLEM) from None
                return Draft(
                    path,
                    frames,
                    tuple(inspection.text) if inspection else (),
                    inspection.review() if inspection else None,
                    inspection.card_previews() if inspection else (),
                    tuple(inspection.scene_frames) if inspection else (),
                    inspection.rendered_text(source.visible_intervals) if inspection else None,
                )

            async def draw(problems: list[str]) -> Draft | None:
                try:
                    return await draw_movie(problems, "qtrle")
                except _DrawSpaceExceeded:
                    # PNG can compress repeated rows in gradients and other moving
                    # graphics that do not benefit from reusing pixels between frames.
                    candidate.unlink(missing_ok=True)
                    return await draw_movie(problems, "copy")

            return _render(source, draw)
    except OSError:
        logger.warning("Could not create a temporary directory for the words page", exc_info=True)
        return Drawing(None, (*source.problems, _DRAW_OUTPUT_PROBLEM), technical_failure=True)


@asynccontextmanager
async def _encode(
    candidate: Path,
    frame_rate: int,
    count: int,
    size_limit: int,
    problems: list[str],
    codec: Literal["qtrle", "copy"],
) -> AsyncIterator[asyncio.StreamWriter]:
    # QuickTime Animation stores only changed pixels after its first frame. Keep the
    # same lossless alpha layer and frame clock without writing PNGs to disk or storing
    # an unchanged photo again when the words above it move.
    command = [
        settings.FFMPEG,
        "-hide_banner",
        "-loglevel",
        "error",
        "-nostdin",
        "-f",
        "image2pipe",
        "-framerate",
        str(frame_rate),
        "-c:v",
        "png",
        "-i",
        "pipe:0",
        "-c:v",
        codec,
        *(("-pix_fmt", "argb", "-g", str(count)) if codec == "qtrle" else ()),
        "-fs",
        str(size_limit),
        str(candidate),
    ]
    encoder = await asyncio.create_subprocess_exec(
        *command,
        stdin=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    assert encoder.stdin is not None
    try:
        with suppress(BrokenPipeError, ConnectionResetError):
            yield encoder.stdin
        if problems:
            return
        encoder.stdin.close()
        _, stderr = await encoder.communicate()
        if candidate.exists() and candidate.stat().st_size >= size_limit:
            raise _DrawSpaceExceeded()
        if encoder.returncode:
            raise subprocess.CalledProcessError(encoder.returncode, command, stderr=stderr)
    finally:
        if encoder.returncode is None:
            with suppress(ProcessLookupError):
                encoder.kill()
            await encoder.communicate()


def _check_movie(candidate: Path, frames: int, deadline: float) -> None:
    # A stopped encoder can return success after writing fewer frames than requested.
    probed = subprocess.run(
        [
            settings.FFPROBE,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-count_packets",
            "-show_entries",
            "stream=nb_read_packets",
            "-of",
            "csv=p=0",
            str(candidate),
        ],
        check=True,
        capture_output=True,
        timeout=_remaining(deadline),
    )
    if probed.stderr or probed.stdout.strip() != str(frames).encode():
        raise ValueError(_DRAW_OUTPUT_PROBLEM)
