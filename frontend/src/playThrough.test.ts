import { expect, test } from "vitest";
import { playThrough } from "./playThrough";

// Spec #1413: a video starts only once it can play to its end without stopping, worked out
// from how fast it is really arriving.

const at = (loadedTo: number, speed: number | null, time = 0, duration = 15) =>
  playThrough({ duration, time, loadedTo, speed });

test("a video loaded to within a second of its end is safe at any speed", () => {
  expect(at(14, null).safe).toBe(true);
  expect(at(14, 0).safe).toBe(true);
  expect(at(13.9, null).safe).toBe(false);
});

test("a fast line needs two seconds ahead", () => {
  expect(at(2, 2).safe).toBe(true);
  expect(at(1, 2).safe).toBe(false);
  expect(at(7, 1.25, 5).safe).toBe(true);
});

test("a slow line needs enough loaded that the rest arrives before it is played", () => {
  // s = 0.5 on 15 s: 15 × (1 − 0.4) = 9 seconds.
  expect(at(8.9, 0.5).safe).toBe(false);
  expect(at(9, 0.5).safe).toBe(true);
  expect(at(8.9, 0.5).progress).toBeCloseTo(8.9 / 9);
});

test("a seek to a stretch not loaded is not safe", () => {
  // Nothing holds the new position, so nothing is loaded ahead of it.
  expect(at(0, 3, 10).safe).toBe(false);
  expect(at(0, 3, 10).progress).toBe(0);
});

test("an unknown speed is not safe", () => {
  expect(at(10, null).safe).toBe(false);
  expect(at(10, null).progress).toBeCloseTo(10 / 14);
});
