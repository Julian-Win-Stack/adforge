// @vitest-environment node
import { expect, test } from "vitest";
import { picturePercent } from "./pictureProgress";

test.each([
  [0, 0],
  [0.5, 63],
  [1, 84],
  [2, 94],
  [10, 95],
])("after %s usual draw times, the estimate is %s percent", (times, expected) => {
  expect(picturePercent(times * 30, 30)).toBe(expected);
});

test("the estimate never decreases or exceeds 95 before the picture lands", () => {
  const estimates = Array.from({ length: 301 }, (_, seconds) => picturePercent(seconds, 30));
  expect([...estimates].sort((a, b) => a - b)).toEqual(estimates);
  expect(Math.max(...estimates)).toBe(95);
});
