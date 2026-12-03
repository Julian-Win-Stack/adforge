import { describe, expect, it } from "vitest";
import { sceneAt, stepTime, timelineParts } from "./markFixTimeline";

const scenes = [
  { scene: 1, start: 0, end: 4 },
  { scene: 2, start: 4, end: 8 },
  { scene: 3, start: 8, end: 12 },
];

describe("the marked video's timeline", () => {
  it("uses the scene playing at the exact moment and leaves the end card unnumbered", () => {
    expect(sceneAt(scenes, 3.999)).toBe(1);
    expect(sceneAt(scenes, 4)).toBe(2);
    expect(sceneAt(scenes, 5)).toBe(2);
    expect(sceneAt(scenes, 12)).toBeNull();
    expect(timelineParts(scenes, 16)).toEqual([...scenes, { scene: null, start: 12, end: 16 }]);
  });

  it("uses a plain timeline for a video without saved scene times", () => {
    expect(timelineParts([], 16)).toEqual([{ scene: null, start: 0, end: 16 }]);
  });

  it("keeps the right widths with an opening gap or overlapping saved spans", () => {
    const spans = [
      { scene: 1, start: 1, end: 5 },
      { scene: 2, start: 4, end: 8 },
    ];
    expect(sceneAt(spans, 4.5)).toBe(1);
    expect(timelineParts(spans, 6)).toEqual([
      { scene: null, start: 0, end: 1 },
      { scene: 1, start: 1, end: 5 },
      { scene: 2, start: 5, end: 6 },
    ]);
  });

  it("steps by a tenth of a second and stops at the video's limits", () => {
    expect(stepTime(5, 1, 16)).toBe(5.1);
    expect(stepTime(5.1, -1, 16)).toBe(5);
    expect(stepTime(5.05, 1, 16)).toBe(5.15);
    expect(stepTime(0.04, -1, 16)).toBe(0);
    expect(stepTime(15.99, 1, 16)).toBe(16);
  });
});
