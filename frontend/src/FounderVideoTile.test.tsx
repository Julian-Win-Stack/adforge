import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { forgetPlayedForTests } from "./FounderVideoTile";
import { OfferBox } from "./OfferBox";
import { forgetForTests, startPayRecording } from "./pageSeen";

// Julian's video beside his note in the offer box (ticket #2116).

const VIDEO = {
  id: 7,
  url: "/shared/note/one/video.mp4",
  still: "/shared/note/one/still.jpg",
  seconds: 34.2,
};

let refusing: boolean;
/** Each observer now watching, with what it watches. */
let watching: Map<(entries: Partial<IntersectionObserverEntry>[]) => void, Element>;

beforeEach(() => {
  vi.useFakeTimers();
  refusing = false;
  watching = new Map();
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      constructor(readonly told: (entries: Partial<IntersectionObserverEntry>[]) => void) {}
      observe(element: Element) {
        watching.set(this.told, element);
      }
      disconnect() {
        watching.delete(this.told);
      }
    },
  );
  const paused = new WeakMap<HTMLMediaElement, boolean>();
  vi.spyOn(HTMLMediaElement.prototype, "paused", "get").mockImplementation(function (
    this: HTMLMediaElement,
  ) {
    return paused.get(this) ?? true;
  });
  vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(async function (
    this: HTMLMediaElement,
  ) {
    if (refusing && this.muted) throw new DOMException("no", "NotAllowedError");
    paused.set(this, false);
    fireEvent.play(this);
  });
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(function (
    this: HTMLMediaElement,
  ) {
    if (paused.get(this) ?? true) return;
    paused.set(this, true);
    fireEvent.pause(this);
  });
});

afterEach(() => {
  cleanup();
  forgetForTests();
  forgetPlayedForTests();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function drawBox(seenAs?: "pay") {
  return render(
    <OfferBox
      founderNote="Hi, I'm Julian."
      founderVideo={VIDEO}
      lines={["The deal:"]}
      button="Add your card"
      smallPrint=""
      termsUrl="/terms"
      seenAs={seenAs}
    />,
  );
}

async function onScreen(part: number) {
  await act(async () => {
    [...watching.keys()].forEach((told) =>
      told([
        {
          isIntersecting: part > 0,
          intersectionRatio: part,
          intersectionRect: { height: 0 } as DOMRect,
          rootBounds: null,
        },
      ]),
    );
  });
}

const tile = () => screen.getByRole("button", { name: "Play Julian's video with sound, 0:34" });
const small = () => tile().querySelector("video")!;
const large = () => screen.getByRole("dialog").querySelector("video")!;
const pill = () => screen.queryByText("Tap for sound · 0:34");

function playTo(video: HTMLVideoElement, second: number) {
  video.currentTime = second;
  fireEvent.timeUpdate(video);
}

function playToTheEnd(video: HTMLVideoElement) {
  playTo(video, VIDEO.seconds);
  video.pause();
  fireEvent.ended(video);
}

test("it plays by itself with no sound while half of it is on screen, and pauses off it", async () => {
  drawBox();
  expect(small().paused).toBe(true);

  await onScreen(0.6);
  expect(small().paused).toBe(false);
  expect(small().muted).toBe(true);
  expect(small().controls).toBe(false);
  expect(pill()).not.toBeNull();

  await onScreen(0.2);
  expect(small().paused).toBe(true);
});

test("at its end it holds the last frame, with the pill, and a box opened again keeps it", async () => {
  const box = drawBox();
  await onScreen(1);
  playToTheEnd(small());

  expect(small().loop).toBe(false);
  await onScreen(0);
  await onScreen(1);
  expect(small().paused).toBe(true);
  expect(pill()).not.toBeNull();

  box.unmount();
  drawBox();
  await onScreen(1);
  fireEvent.loadedMetadata(small());
  expect(small().paused).toBe(true);
  expect(small().currentTime).toBeCloseTo(34.15);
});

test("a tap opens it large with sound from the first second, and it closes 2 s after its end", async () => {
  drawBox();
  await onScreen(1);
  playTo(small(), 9);

  fireEvent.click(tile());

  expect(large().paused).toBe(false);
  expect(large().muted).toBe(false);
  expect(large().currentTime).toBe(0);
  expect(small().paused).toBe(true);

  playToTheEnd(large());
  await act(() => vi.advanceTimersByTimeAsync(1900));
  expect(screen.queryByRole("dialog")).not.toBeNull();
  await act(() => vi.advanceTimersByTimeAsync(200));

  // Heard: the tile holds the plain last frame, and doesn't start again.
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(tile());
  expect(pill()).toBeNull();
  await onScreen(1);
  expect(small().paused).toBe(true);
  expect(small().currentTime).toBeCloseTo(34.15);
});

test("a tap on the large video pauses and plays it, and Escape closes only it", async () => {
  const under = vi.fn();
  document.addEventListener("keydown", under);
  drawBox();
  fireEvent.click(tile());

  fireEvent.click(screen.getByRole("button", { name: "Pause Julian's video" }));
  expect(large().paused).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Play Julian's video" }));
  expect(large().paused).toBe(false);

  fireEvent.keyDown(document.activeElement!, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(under).not.toHaveBeenCalled();
  document.removeEventListener("keydown", under);
});

test("where no video may start by itself, the first frame shows with a play button", async () => {
  refusing = true;
  drawBox();
  await onScreen(1);

  expect(tile().querySelector(".founder-video-play")).not.toBeNull();
  expect(small().poster).toContain(VIDEO.still);
  fireEvent.click(tile());
  expect(large().paused).toBe(false);
});

test("two videos never talk at once", async () => {
  const other = document.body.appendChild(document.createElement("video"));
  drawBox();
  await other.play();

  fireEvent.click(tile());
  expect(other.paused).toBe(true);

  await act(() => other.play());
  expect(large().paused).toBe(true);
  other.remove();
});

test("a look is one record: where, seconds with no sound, and how far it was heard", async () => {
  const sent: Record<string, unknown>[] = [];
  vi.stubGlobal("fetch", async (_: string, init: RequestInit) => {
    sent.push(...(JSON.parse(init.body as string) as { rows: Record<string, unknown>[] }).rows);
    return new Response(null, { status: 204 });
  });
  const box = drawBox("pay");
  const stop = startPayRecording();
  await onScreen(1);
  playTo(small(), 1.5);
  playTo(small(), 3);
  fireEvent.click(tile());
  playTo(large(), 12);
  box.unmount();
  await act(() => vi.advanceTimersByTimeAsync(5000));

  const looks = sent.filter((row) => row.kind === "offer_seen");
  expect(new Set(looks.map((row) => row.play)).size).toBe(1);
  expect(looks.at(-1)).toMatchObject({
    where: "pay",
    founder_video: 7,
    silent: 3,
    sound: true,
    furthest: 12,
    ended: false,
    length: 34.2,
  });
  // It is no ad played.
  expect(sent.filter((row) => row.kind === "play")).toEqual([]);
  stop();
});
