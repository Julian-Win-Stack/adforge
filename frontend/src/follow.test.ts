// @vitest-environment node
import { expect, test } from "vitest";
import { PLACE_GAP, cardArrivalTop, nextFollowing, questionTop } from "./follow";

test.each([
  ["the code's own scroll, landing after more loaded below", 1000, 1000, false, true, true],
  ["the code's own scroll, while not following", 400, 400, false, false, false],
  ["the reader scrolls up", 700, 1000, false, true, false],
  ["the reader scrolls up a few pixels", 995, 1000, false, true, false],
  ["the reader scrolls up a hair, within a pixel", 999.5, 1000, false, true, true],
  ["the reader scrolls back near the bottom", 1480, 900, true, false, true],
  ["the reader scrolls down but not near the bottom", 1200, 900, false, false, false],
  ["the reader, following again, scrolls up a second time", 1100, 1600, false, true, false],
])("%s", (_, top, placedAt, nearBottom, following, expected) => {
  expect(nextFollowing({ top, placedAt, nearBottom, following })).toBe(expected);
});

test.each([
  ["a card taller than the thread, while following", true, 1200, 505, 1400 - PLACE_GAP],
  ["a card that fits the thread", true, 400, 505, null],
  ["a card exactly as tall as the thread", true, 505, 505, null],
  ["a card taller than the thread, but the reader scrolled up", false, 1200, 505, null],
])("an Ideas card arrives: %s", (_, following, cardHeight, viewHeight, expected) => {
  expect(cardArrivalTop({ following, cardTop: 1400, cardHeight, viewHeight })).toBe(expected);
});

test.each([
  ["the row above the visible thread", 600, 1000, 600 - PLACE_GAP],
  ["the row cut by the top edge", 990, 1000, 990 - PLACE_GAP],
  ["the row below the visible thread", 1600, 1000, 1600 - PLACE_GAP],
  ["the row cut by the bottom edge", 1480, 1000, 1480 - PLACE_GAP],
  ["the row fully in view", 1200, 1000, null],
  ["the row just inside both edges", 1000, 1000, null],
])("another question: %s", (_, rowTop, viewTop, expected) => {
  expect(questionTop({ rowTop, rowHeight: 30, viewTop, viewHeight: 505 })).toBe(expected);
});
