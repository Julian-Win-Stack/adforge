import { readdirSync, readFileSync } from "node:fs";
import { resolve } from "node:path";
import { expect, test } from "vitest";
import { isAnAdvertWord, readsLikeAnAdvert } from "./advertNames";

test("a name reads like an advert when one of its words is, or starts as, ad or sponsor", () => {
  const hidden = [
    "ads-panel",
    "ad-bar",
    "in-ad",
    "ad_2",
    "adcard",
    "adPanel",
    "top-adverts",
    "sponsoredBy",
  ];
  expect(hidden.filter((name) => !readsLikeAnAdvert(name))).toEqual([]);
  const shown = [
    "results-panel",
    "scene-bar",
    "add-note",
    "address-line",
    "thread",
    "upload",
    "shadow",
  ];
  expect(shown.filter(readsLikeAnAdvert)).toEqual([]);
});

test("a label is an advert word only when it is that word alone", () => {
  expect(
    ["Ads", " ad ", "Advertisement", "Sponsored"].filter((one) => !isAnAdvertWord(one)),
  ).toEqual([]);
  expect(["Your ads", "Choose an ad", "Ad 1's video", ""].filter(isAnAdvertWord)).toEqual([]);
});

test("no class, id or label written out in the app's pieces is one an ad blocker hides", () => {
  const pieces = readdirSync(resolve("src")).filter(
    (file) => file.endsWith(".tsx") && !file.includes(".test."),
  );
  const written = (attribute: string) =>
    pieces.flatMap((file) =>
      [
        ...readFileSync(resolve("src", file), "utf8").matchAll(
          new RegExp(`\\b${attribute}="([^"]*)"`, "g"),
        ),
      ].map(([, value]) => value),
    );
  const names = [...written("className").flatMap((value) => value.split(/\s+/)), ...written("id")];
  expect(names.length).toBeGreaterThan(100);
  expect([...new Set(names)].filter(readsLikeAnAdvert)).toEqual([]);
  const labels = written("aria-label");
  expect(labels.length).toBeGreaterThan(30);
  expect([...new Set(labels)].filter(isAnAdvertWord)).toEqual([]);
});
