import type { eventWithTime } from "@rrweb/types";
import { expect, test } from "vitest";
import { stretchAt, withoutAway } from "./recordingTimes";

const event = (timestamp: number) => ({ type: 3, data: {}, timestamp }) as unknown as eventWithTime;
const away = (timestamp: number) =>
  ({ type: 5, data: { tag: "away", payload: {} }, timestamp }) as unknown as eventWithTime;

test("time away is cut to a second, and a quiet wait on the page plays in full", () => {
  const { events, stretches } = withoutAway([
    event(1_000),
    event(601_000), // Ten quiet minutes on the page.
    away(611_000),
    event(4_211_000), // Back after an hour.
    away(4_216_000),
  ]);

  expect(events.map((one) => one.timestamp)).toEqual([1_000, 601_000, 611_000, 612_000, 617_000]);
  expect(stretches).toEqual([
    { began: 1_000, at: 0, length: 610_000, away: 0 },
    { began: 4_211_000, at: 611_000, length: 5_000, away: 3_600_000 },
  ]);
  expect(stretchAt(stretches, 610_999)).toBe(stretches[0]);
  expect(stretchAt(stretches, 611_000)).toBe(stretches[1]);
});

test("parts that arrive out of order play in order, and a short look away keeps its length", () => {
  const { events, stretches } = withoutAway([event(1_400), event(1_000), away(1_200)]);

  expect(events.map((one) => one.timestamp)).toEqual([1_000, 1_200, 1_400]);
  expect(stretches.map((one) => one.away)).toEqual([0, 200]);
});
