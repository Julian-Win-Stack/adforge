import { fireEvent } from "@testing-library/dom";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { startTouches, touched } from "./lastTouch";

// The page saying someone is using it, so a deploy waits (deploy/deploy.sh).

let stop: () => void;
let sent: { page: string }[];

beforeEach(() => {
  vi.useFakeTimers();
  sent = [];
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    expect(url).toBe("/api/touch/");
    sent.push(JSON.parse(init.body as string));
    return new Response(null, { status: 204 });
  });
  stop = startTouches();
});

afterEach(() => {
  stop();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("a tab left open and untouched says nothing", () => {
  vi.advanceTimersByTime(60 * 60_000);
  // The app scrolls the chat itself as an answer comes in.
  fireEvent.scroll(document);
  expect(sent).toEqual([]);
});

test.each([
  ["click or tap", () => fireEvent.pointerDown(document.body)],
  ["key", () => fireEvent.keyDown(document.body, { key: "a" })],
  ["typing by voice or paste", () => fireEvent.input(document.body)],
  ["wheel scroll", () => fireEvent.wheel(document.body)],
  ["finger scroll", () => fireEvent.touchMove(document.body)],
])("a %s is told at once", (_name, act) => {
  act();
  expect(sent).toHaveLength(1);
  expect(sent[0].page).toMatch(/^[A-Za-z0-9-]{1,64}$/);
});

test("input that goes on is told every 20 s, and its last one is never lost", () => {
  for (let second = 0; second < 30; second += 1) {
    fireEvent.wheel(document.body);
    vi.advanceTimersByTime(1000);
  }
  expect(sent).toHaveLength(2);
  vi.advanceTimersByTime(10_000);
  expect(sent).toHaveLength(3);
  vi.advanceTimersByTime(60 * 60_000);
  expect(sent).toHaveLength(3);
});

test("input waiting to be told goes out as the tab closes", () => {
  fireEvent.keyDown(document.body);
  vi.advanceTimersByTime(1000);
  fireEvent.keyDown(document.body);
  fireEvent(window, new Event("pagehide"));
  expect(sent).toHaveLength(2);
});

test("a moving mouse counts, one resting on a changing page does not", () => {
  const move = (screenX: number) => {
    const event = new Event("pointermove", { bubbles: true });
    Object.assign(event, { screenX, screenY: 5 });
    fireEvent(document.body, event);
  };
  move(10);
  move(10);
  expect(sent).toHaveLength(0);
  move(11);
  expect(sent).toHaveLength(1);
});

test("an upload under way counts", () => {
  touched();
  expect(sent).toHaveLength(1);
});

test("a call that fails breaks nothing", async () => {
  vi.stubGlobal("fetch", () => Promise.reject(new TypeError("offline")));
  fireEvent.keyDown(document.body);
  await vi.advanceTimersByTimeAsync(60_000);
});
