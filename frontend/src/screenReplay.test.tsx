import { act, cleanup, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import { forgetForTests } from "./pageSeen";
import { forgetReplayForTests, startReplay } from "./screenReplay";

// Screen replay through PostHog (spec #1766, ticket #1772), with PostHog's library faked.

const posthog = vi.hoisted(() => {
  let sessionChanged: (() => void) | null = null;
  return {
    init: vi.fn((_key: string, config: { loaded?: (instance: unknown) => void }) => {
      config.loaded?.(posthog);
    }),
    identify: vi.fn(),
    get_session_replay_url: vi.fn(() => "https://replays.test/project/k/replay/one"),
    onSessionId: vi.fn((callback: () => void) => {
      sessionChanged = callback;
      return () => undefined;
    }),
    startSessionRecording: vi.fn(),
    stopSessionRecording: vi.fn(),
    reset: vi.fn(),
    newSession() {
      sessionChanged?.();
    },
  };
});
vi.mock("posthog-js", () => ({ default: posthog }));

const REPLAY = { key: "phc_test", host: "/relay", ui: "https://replays.test", id: "7" };
const SHOP = { email: "shop@example.com", is_staff: false, records_activity: true };

beforeEach(() => {
  vi.useFakeTimers();
  vi.clearAllMocks();
});

afterEach(() => {
  cleanup();
  forgetForTests();
  forgetReplayForTests();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

/** The app opened with the server saying who is signed in; keeps the recording calls. */
function openApp(account: Record<string, unknown>) {
  const seen: Record<string, unknown>[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url === "/api/auth/me/") return Response.json(account);
    if (url === "/api/seen/") {
      seen.push(JSON.parse(init!.body as string) as Record<string, unknown>);
      return new Response(null, { status: 204 });
    }
    if (url === "/api/auth/offer/" || url.startsWith("/api/sessions/?")) return Response.json({});
    return Response.json([]);
  });
  render(<App />);
  return seen;
}

async function wait(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

test.each([
  ["a shop when the server gives no replay", SHOP],
  ["staff, even with a replay", { ...SHOP, is_staff: true, replay: REPLAY }],
])("nothing of PostHog starts for %s", async (_who, account) => {
  openApp(account);
  await wait(60_000);

  expect(posthog.init).not.toHaveBeenCalled();
});

test("a shop with a replay is recorded with every text box masked, known by account id", async () => {
  const seen = openApp({ ...SHOP, replay: REPLAY });
  await wait(0);

  expect(posthog.init).toHaveBeenCalledWith(
    "phc_test",
    expect.objectContaining({
      api_host: "/relay",
      ui_host: "https://replays.test",
      disable_session_recording: false,
      session_recording: expect.objectContaining({ maskAllInputs: true }),
    }),
  );
  expect(posthog.identify).toHaveBeenCalledWith("7", { email: "shop@example.com" });

  await wait(30_000);
  expect(seen.at(-1)?.replay).toBe("https://replays.test/project/k/replay/one");

  // A new PostHog session (after a long idle) has its own replay address.
  posthog.get_session_replay_url.mockReturnValue("https://replays.test/project/k/replay/two");
  posthog.newSession();
  await wait(30_000);
  expect(seen.at(-1)?.replay).toBe("https://replays.test/project/k/replay/two");
});

test("a PostHog library that throws leaves the app and its own recording working", async () => {
  posthog.init.mockImplementationOnce(() => {
    throw new Error("blocked");
  });
  const seen = openApp({ ...SHOP, replay: REPLAY });
  await wait(30_000);

  expect(posthog.init).toHaveBeenCalled();
  expect(seen.length).toBeGreaterThan(0);
  expect(seen.every((call) => !("replay" in call))).toBe(true);
  expect(document.querySelector(".workspace")).not.toBeNull();
});

test("stopping replay, on signing out, ends the recording and forgets the person", async () => {
  const stop = startReplay({ ...SHOP, replay: REPLAY });
  await wait(0);
  stop();

  expect(posthog.stopSessionRecording).toHaveBeenCalled();
  expect(posthog.reset).toHaveBeenCalled();

  // The next shop to sign in in this tab is identified and recorded afresh.
  startReplay({ ...SHOP, email: "next@example.com", replay: { ...REPLAY, id: "8" } });
  await wait(0);
  expect(posthog.init).toHaveBeenCalledTimes(1);
  expect(posthog.identify).toHaveBeenLastCalledWith("8", { email: "next@example.com" });
  expect(posthog.startSessionRecording).toHaveBeenCalled();
});
