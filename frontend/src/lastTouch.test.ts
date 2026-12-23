import { fireEvent } from "@testing-library/dom";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { startTouches } from "./lastTouch";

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

test("a click whose call failed is told again until it gets through", async () => {
  let up = false;
  let calls = 0;
  vi.stubGlobal("fetch", async () => {
    calls += 1;
    return new Response(null, { status: up ? 204 : 502 });
  });
  fireEvent.pointerDown(document.body);
  await vi.advanceTimersByTimeAsync(21_000);
  expect(calls).toBe(2);
  up = true;
  await vi.advanceTimersByTimeAsync(60 * 60_000);
  expect(calls).toBe(3);
});

test("a click that can't be told is given up on after 5 minutes", async () => {
  const calls = vi.fn(() => Promise.reject(new TypeError("offline")));
  vi.stubGlobal("fetch", calls);
  fireEvent.keyDown(document.body);
  await vi.advanceTimersByTimeAsync(6 * 60_000);
  const made = calls.mock.calls.length;
  expect(made).toBeGreaterThan(10);
  await vi.advanceTimersByTimeAsync(60 * 60_000);
  expect(calls.mock.calls.length).toBe(made);
});

test("the app's page starts watching as it loads", async () => {
  stop();
  vi.doMock("./App", () => ({ App: () => null }));
  document.body.innerHTML = '<div id="root"></div>';
  await import("./main");
  fireEvent.pointerDown(document.body);
  expect(sent).toHaveLength(1);
});
