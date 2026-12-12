import { afterEach, expect, test } from "vitest";
import { heardVideoLimits, lengthWords, videoLimits } from "./videoLimits";

afterEach(() => heardVideoLimits({ most_seconds: 180, most_bytes: 2_000_000_000 }));

test("lengths read as the owner would say them", () => {
  expect(lengthWords(40)).toBe("40 seconds");
  expect(lengthWords(180)).toBe("3 minutes");
  expect(lengthWords(99)).toBe("1 min 39 s");
});

test("limits a server didn't send, or sent wrong, change nothing", () => {
  heardVideoLimits(undefined);
  heardVideoLimits({ most_seconds: "180", most_bytes: 2 });
  heardVideoLimits({ most_seconds: 0, most_bytes: 2 });

  expect(videoLimits()).toEqual({ mostSeconds: 180, mostBytes: 2_000_000_000 });

  heardVideoLimits({ most_seconds: 120, most_bytes: 1_000_000_000 });
  expect(videoLimits()).toEqual({ mostSeconds: 120, mostBytes: 1_000_000_000 });
});
