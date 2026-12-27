import { gunzipSync } from "node:zlib";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { forgetForTests, startRecording } from "./pageSeen";
import { copyAddress } from "./copyAddresses";
import { AWAY, keepScreen } from "./screenKeeper";

// A shop's screen kept for staff (screenKeeper.ts), with rrweb faked: `happens` is a change
// on the page, and each start of rrweb gives a fresh picture of it.
let emit: ((event: unknown) => void) | null = null;
const record = vi.hoisted(() => vi.fn());
vi.mock("@rrweb/record", () => ({ record }));

type Sent = {
  number: number;
  page: string;
  events: { type: number; data: unknown; timestamp: number }[];
};
let sent: Sent[] = [];
let answers: (() => Response)[] = [];
let hidden = false;
let stop: () => void = () => undefined;

const happens = (what: string) => emit?.({ type: 3, data: what, timestamp: Date.now() });
const said = () =>
  sent.flatMap(({ events }) => events.map(({ type, data }) => (type === 5 ? AWAY : data)));

function hide(to: boolean) {
  hidden = to;
  document.dispatchEvent(new Event("visibilitychange"));
}

async function wait(ms: number) {
  await vi.advanceTimersByTimeAsync(ms);
  // Gzip runs outside the fake clock.
  await vi.waitFor(() => new Promise<void>((done) => setImmediate(done)));
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["setTimeout", "setInterval", "clearInterval", "Date"] });
  sent = [];
  answers = [];
  hidden = false;
  vi.spyOn(document, "visibilityState", "get").mockImplementation(() =>
    hidden ? "hidden" : "visible",
  );
  record.mockReset().mockImplementation((options: { emit: typeof emit }) => {
    emit = options.emit;
    happens("picture");
    return () => {
      emit = null;
    };
  });
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    if (!url.startsWith("/api/seen/screen/")) return new Response(null, { status: 204 });
    const answer = answers.shift()?.() ?? new Response(null, { status: 204 });
    const asked = new URL(url, "http://localhost").searchParams;
    const body =
      typeof init.body === "string"
        ? init.body
        : gunzipSync(new Uint8Array(init.body as ArrayBuffer)).toString();
    if (answer.ok) {
      const [number, page] = [Number(asked.get("number")), asked.get("page")!];
      sent.push({ number, page, events: JSON.parse(body) as Sent["events"] });
    }
    return answer;
  });
  startRecording();
});

afterEach(() => {
  stop();
  forgetForTests();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

async function keep() {
  stop = keepScreen();
  await vi.waitFor(() => expect(sent.length).toBe(1));
}

test("the first picture goes at once, then what changed every few seconds, all under one page", async () => {
  await keep();
  expect(record).toHaveBeenCalledWith(expect.objectContaining({ maskAllInputs: true }));
  happens("click");
  await wait(5_000);
  await vi.waitFor(() => expect(sent.length).toBe(2));

  expect(said()).toEqual(["picture", "click"]);
  expect(sent.map((one) => one.number)).toEqual([0, 1]);
  expect(new Set(sent.map((one) => one.page)).size).toBe(1);
});

test("a long quiet wait stays one recording", async () => {
  await keep();
  await wait(20 * 60_000);
  happens("the ad is ready");
  await wait(5_000);
  await vi.waitFor(() => expect(sent.length).toBe(2));

  expect(said()).toEqual(["picture", "the ad is ready"]);
  expect(record).toHaveBeenCalledTimes(1);
});

test("leaving the tab sends the rest and says so; coming back carries on from a new picture", async () => {
  await keep();
  happens("click");
  hide(true);
  await vi.waitFor(() => expect(sent.length).toBe(2));
  expect(emit).toBeNull();
  hide(false);
  await vi.waitFor(() => expect(sent.length).toBe(3));

  expect(said()).toEqual(["picture", "click", AWAY, "picture"]);
  expect(sent.map((one) => one.number)).toEqual([0, 1, 2]);
});

test("a computer that slept was away from the last thing on the page, whatever wakes it", async () => {
  await keep();
  await wait(5_000);
  await wait(2_000);
  happens("click");
  const slept = Date.now();
  vi.setSystemTime(slept + 60 * 60_000);
  // The page changes before the clock's next tick.
  happens("woken");
  await wait(5_000);
  await vi.waitFor(() => expect(said().length).toBe(4));

  expect(said()).toEqual(["picture", "click", AWAY, "picture"]);
  expect(sent.flatMap((one) => one.events)[2].timestamp).toBe(slept);
});

test("a big change goes at once, not at the next tick", async () => {
  await keep();
  happens("x".repeat(50_000));
  await vi.waitFor(() => expect(sent.length).toBe(2));
});

test("the last call that failed on leaving goes again, under its own number", async () => {
  await keep();
  answers = [() => new Response(null, { status: 502 })];
  happens("click");
  hide(true);
  await wait(5_000);
  await vi.waitFor(() => expect(sent.length).toBe(2));

  expect(said()).toEqual(["picture", "click", AWAY]);
  expect(sent.map((one) => one.number)).toEqual([0, 1]);
});

test("a last part too big for a closing page's call is sent as any other", async () => {
  await keep();
  answers = [() => new Response(null, { status: 502 })];
  happens("x".repeat(70_000));
  hide(true);
  await wait(5_000);
  await vi.waitFor(() => expect(said().length).toBe(3));
});

test("with no server for long, it starts again from a new picture", async () => {
  await keep();
  answers = Array.from({ length: 3 }, () => () => new Response(null, { status: 502 }));
  happens("x".repeat(20_000_001));
  await vi.waitFor(() => expect(record).toHaveBeenCalledTimes(2));
  await wait(10_000);
  await vi.waitFor(() => expect(sent.length).toBe(2));
  expect(said()).toEqual(["picture", "picture"]);
});

test("a part the server could not take goes again, before anything newer", async () => {
  await keep();
  answers = [() => new Response(null, { status: 502 })];
  happens("one");
  await wait(5_000);
  happens("two");
  await wait(5_000);
  await vi.waitFor(() => expect(sent.length).toBe(3));

  expect(said()).toEqual(["picture", "one", "two"]);
  expect(sent.map((one) => one.number)).toEqual([0, 1, 2]);
});

test("a saved copy of a video is named by its real address", async () => {
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:http://localhost/1-2");
  copyAddress(new Blob([]), "/media/a.mp4");
  await keep();
  happens("blob:http://localhost/1-2#t=0.1");
  await wait(5_000);
  await vi.waitFor(() => expect(sent.length).toBe(2));

  expect(said()[1]).toBe(`${location.origin}/media/a.mp4#t=0.1`);
});

test("signing out stops it", async () => {
  await keep();
  stop();
  await vi.waitFor(() => expect(said()).toEqual(["picture", AWAY]));
  hide(true);
  hide(false);
  expect(record).toHaveBeenCalledTimes(1);
});

test("a picked file's name never leaves the browser, wherever the page shows it", async () => {
  await keep();
  const box = document.createElement("input");
  box.type = "file";
  document.body.append(box);
  Object.defineProperty(box, "files", { value: [new File(["x"], 'my "own" ring.png')] });
  box.dispatchEvent(new Event("input", { bubbles: true }));
  happens('C:\\fakepath\\my "own" ring.png');
  happens('Remove my "own" ring.png');
  await wait(5_000);
  await vi.waitFor(() => expect(sent.length).toBe(2));

  expect(said()).toEqual(["picture", "C:\\fakepath\\a file", "Remove a file"]);
  box.remove();
});
