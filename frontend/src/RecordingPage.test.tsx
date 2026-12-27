import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { recordingAddress, RecordingPage } from "./RecordingPage";

// Staff's player of a shop's screen, with rrweb's player faked.
const player = vi.hoisted(() => ({
  given: [] as { data: string }[],
  play: vi.fn(),
  pause: vi.fn(),
  setConfig: vi.fn(),
}));
vi.mock("@rrweb/replay", () => ({
  Replayer: class {
    constructor(events: { data: string }[]) {
      player.given = events;
    }
    play = player.play;
    pause = player.pause;
    setConfig = player.setConfig;
    on() {}
    destroy() {}
    getCurrentTime = () => 0;
  },
}));

const START = Date.parse("2026-12-24T20:00:00Z");
const event = (after: number, data: unknown, type = 3) => ({
  type,
  data,
  timestamp: START + after,
});
const LINK = { person: 7, page: "load-1", at: null };

/** The server with these parts, the first answered last. */
function serve(parts: unknown[][] | null) {
  vi.stubGlobal("fetch", async (url: string) => {
    if (parts === null) return Response.json({ detail: "Not found." }, { status: 404 });
    if (url === "/api/activity/7/recordings/load-1/") {
      return Response.json({ parts: parts.map((_, number) => ({ number })) });
    }
    const number = Number(url.match(/\/(\d+)\/$/)![1]);
    await new Promise((done) => setTimeout(done, (parts.length - number) * 10));
    return Response.json(parts[number]);
  });
}

beforeEach(() => {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      observe() {}
      disconnect() {}
    },
  );
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.unstubAllGlobals();
});

const VISITS = [
  [event(0, "one"), event(5_000, { tag: "away", payload: {} }, 5)],
  [event(600_000, "two"), event(604_000, "three")],
];

test("a recording opens at the visit it was opened from, its parts in order, and plays", async () => {
  serve(VISITS);
  render(<RecordingPage link={{ ...LINK, at: "2026-12-24T20:10:01Z" }} />);
  const play = await screen.findByRole("button", { name: "Play" });
  await waitFor(() => expect(play).toHaveProperty("disabled", false));

  expect(player.given.map((one) => one.data)).toEqual([
    "one",
    { tag: "away", payload: {} },
    "two",
    "three",
  ]);
  expect(player.pause).toHaveBeenLastCalledWith(6_000);
  await userEvent.click(play);
  expect(player.play).toHaveBeenLastCalledWith(6_000);

  await userEvent.click(screen.getByRole("button", { name: /8:00:00/ }));
  expect(player.play).toHaveBeenLastCalledWith(0);
  await userEvent.selectOptions(screen.getByLabelText("Speed"), "4");
  expect(player.setConfig).toHaveBeenLastCalledWith({ speed: 4 });
});

test.each([
  ["inside a visit, two seconds early", "2026-12-24T20:10:03.500Z", 7_500],
  ["just after the page was left", "2026-12-24T20:00:06Z", 3_000],
])("a recording opens at a moment %s", async (_what, at, place) => {
  serve(VISITS);
  render(<RecordingPage link={{ ...LINK, at }} />);
  await waitFor(() => expect(player.pause).toHaveBeenLastCalledWith(place));
});

test.each([
  ["an empty recording", [[]], "This recording is empty."],
  ["one the server doesn't have", null, "The server answered 404."],
])("%s says so", async (_what, parts, words) => {
  serve(parts);
  render(<RecordingPage link={LINK} />);
  expect((await screen.findByRole("alert")).textContent).toBe(words);
});

test("a recording's address names the person, the page load and the visit", () => {
  expect(recordingAddress({ ...LINK, at: "2026-12-24T20:10:01+00:00" })).toBe(
    "/activity/7/recordings/load-1?at=2026-12-24T20%3A10%3A01%2B00%3A00",
  );
});
