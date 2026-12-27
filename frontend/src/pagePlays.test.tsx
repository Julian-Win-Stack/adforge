import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Attachment } from "./api";
import { AttachmentView } from "./ChatAttachment";
import { DownloadVideo } from "./DownloadVideo";
import { anythingPlaying } from "./pagePlays";
import { forgetForTests, FOUNDER_VIDEO, startRecording, startSharedRecording } from "./pageSeen";
import { SceneClipPlayer } from "./SceneClipPlayer";
import { useSaveMenus, DownloadLock } from "./downloadLock";

// Every play as it really went, and real downloads (spec #2138, ticket #2140).

vi.mock("./savedVideos", () => ({
  isSavedVideo: (url: string) => url.startsWith("/media/saved/"),
  openSavedVideo: async () => new Blob(["video"], { type: "video/mp4" }),
  saveWatchedVideo: () => undefined,
}));

type SentRow = Record<string, unknown> & { kind: string; id: string; ago_ms: number };

const AD = "/media/sessions/s1/ad.mp4";
let stop: (() => void) | null = null;
let calls: { rows: SentRow[]; at: number }[] = [];

beforeEach(() => {
  vi.useFakeTimers();
  calls = [];
  let copies = 0;
  vi.spyOn(URL, "createObjectURL").mockImplementation(() => `blob:http://x/${(copies += 1)}`);
  vi.spyOn(URL, "revokeObjectURL").mockReturnValue(undefined);
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (!url.endsWith("/seen/")) {
      // The page's own Blob, as a browser's fetch gives it.
      const bytes = new Blob(["video"], { type: "video/mp4" });
      return { ok: true, status: 200, blob: async () => bytes };
    }
    const { rows } = JSON.parse(init!.body as string) as { rows: SentRow[] };
    calls.push({ rows, at: Date.now() });
    return new Response(null, { status: 204 });
  });
});

afterEach(() => {
  stop?.();
  stop = null;
  forgetForTests();
  cleanup();
  setVisibility("visible");
  delete (navigator as { share?: unknown }).share;
  delete (navigator as { canShare?: unknown }).canShare;
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function setVisibility(state: DocumentVisibilityState) {
  Object.defineProperty(document, "visibilityState", { configurable: true, get: () => state });
}

async function pass(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}

const sentRows = (kind: string) =>
  calls.flatMap((call) => call.rows).filter((row) => row.kind === kind);

/** The last report of each play, in the order they began. */
function plays() {
  const last = new Map<string, SentRow>();
  for (const row of sentRows("play")) last.set(row.id, row);
  return [...last.values()];
}

/** A player that behaves as a browser's does, as jsdom plays nothing. */
function fake(player: HTMLMediaElement, length = 20) {
  const state = { time: 0, paused: true, seeking: false, ended: false, full: false };
  const own = (name: string, get: () => unknown, set?: (value: never) => void) =>
    Object.defineProperty(player, name, { configurable: true, get, set });
  own("duration", () => length);
  own("paused", () => state.paused);
  own("seeking", () => state.seeking);
  own("ended", () => state.ended);
  own(
    "currentTime",
    () => state.time,
    (value: number) => (state.time = value),
  );
  const tell = (name: string) => fireEvent(player, new Event(name));
  return {
    tell,
    play() {
      state.paused = false;
      state.ended = false;
      tell("play");
    },
    pause() {
      state.paused = true;
      tell("pause");
    },
    /** Plays on for this many seconds. */
    async run(seconds: number) {
      for (let step = 0; step < seconds * 4; step += 1) {
        await pass(250);
        state.time += 0.25;
        tell("timeupdate");
      }
    },
    seek(to: number) {
      state.seeking = true;
      state.time = to;
      tell("seeking");
      tell("timeupdate");
      state.seeking = false;
      tell("seeked");
    },
    end() {
      state.time = length;
      state.ended = true;
      state.paused = true;
      tell("timeupdate");
      tell("pause");
      tell("ended");
    },
  };
}

function oneVideo(props: React.VideoHTMLAttributes<HTMLVideoElement> = {}) {
  const view = render(
    <section data-area="Your ads panel">
      <div data-thing="Ad 2">
        <video aria-label="Ad" src={AD} {...props} />
      </div>
    </section>,
  );
  const element = screen.getByLabelText<HTMLVideoElement>("Ad");
  return { ...view, element, video: fake(element) };
}

test("a play to the end says how it went, under the time it began", async () => {
  stop = startRecording();
  const { video } = oneVideo();
  fireEvent.click(document.body);
  const began = Date.now();
  video.play();
  await pass(2000);
  await video.run(20);
  video.end();
  await pass(5000);

  expect(plays()).toEqual([
    expect.objectContaining({
      video: AD,
      area: "Your ads panel",
      thing: "Ad 2",
      from: 0,
      furthest: 20,
      length: 20,
      ended: true,
      started: true,
      auto: false,
      watched: 20,
      starts: 1,
      pauses: 0,
      seeks: 0,
      back: 0,
      waited: 2,
      stalled: 0,
      sound: true,
      fullscreen: false,
      stopped: "ended",
    }),
  ]);
  expect(plays()[0]).not.toHaveProperty("rate");
  for (const { rows, at } of calls)
    for (const row of rows) if (row.kind === "play") expect(at - row.ago_ms).toBe(began);
});

test("a play going for 12 s was sent at least twice", async () => {
  stop = startRecording();
  const { video } = oneVideo();
  video.play();
  await video.run(12);

  const reports = sentRows("play");
  expect(reports.length).toBeGreaterThanOrEqual(2);
  expect(reports.at(-1)).toMatchObject({ stopped: "", ended: false });
  expect(reports.at(-1)!.watched).toBeGreaterThan(4);
});

test("the chat's clip and a scene's clip playing a saved copy are sent by their real address", async () => {
  stop = startRecording();
  const attachment = { position: 1, kind: "video", url: "/media/saved/1.mp4", scene: 1 };
  render(
    <>
      <AttachmentView
        attachment={attachment as Attachment}
        role="agent"
        label="Scene 1 clip"
        cover={undefined}
      />
      <SceneClipPlayer
        url="/media/saved/2.mp4"
        poster={null}
        captions={[]}
        scene={2}
        label="Scene 2's clip"
        autoPlay={false}
        video={{ current: null }}
      />
    </>,
  );
  await pass(0);
  for (const label of ["Video the agent made", "Scene 2's clip"]) {
    const player = screen.getByLabelText<HTMLVideoElement>(label);
    expect(player.getAttribute("src")).toMatch(/^blob:/);
    fake(player).play();
  }
  await pass(5000);

  expect(plays().map((row) => row.video)).toEqual(["/media/saved/1.mp4", "/media/saved/2.mp4"]);
});

test("one player given a second file makes two plays", async () => {
  stop = startRecording();
  const { video, element } = oneVideo();
  video.play();
  await video.run(3);
  element.src = "/media/sessions/s1/other.mp4";
  element.currentTime = 0;
  video.tell("emptied");
  video.tell("timeupdate");
  video.play();
  await video.run(2);
  video.pause();
  await pass(5000);

  expect(plays()).toEqual([
    expect.objectContaining({ video: AD, watched: 3, furthest: 3, stopped: "switched" }),
    expect.objectContaining({
      video: "/media/sessions/s1/other.mp4",
      from: 0,
      watched: 2,
      stopped: "paused",
    }),
  ]);
});

test("a pause and a resume within a minute are one play, after a minute two", async () => {
  stop = startRecording();
  const { video } = oneVideo();
  video.play();
  await video.run(2);
  video.pause();
  await pass(50_000);
  video.play();
  await video.run(2);
  video.pause();
  await pass(5000);
  expect(plays()).toEqual([
    expect.objectContaining({ starts: 2, pauses: 2, watched: 4, stopped: "paused" }),
  ]);

  await pass(60_000);
  video.play();
  await video.run(1);
  await pass(5000);
  expect(plays()).toHaveLength(2);
  expect(plays()[1]).toMatchObject({ from: 4, starts: 1 });
});

test("played to the end and again is two plays", async () => {
  stop = startRecording();
  const { video, element } = oneVideo();
  video.play();
  await video.run(1);
  video.end();
  element.currentTime = 0;
  video.play();
  await video.run(1);
  await pass(5000);

  expect(plays().map((row) => row.ended)).toEqual([true, false]);
});

test("a seek adds nothing watched, a drag is one seek, and back counts a rewind", async () => {
  stop = startRecording();
  const { video } = oneVideo();
  video.play();
  await video.run(2);
  for (const to of [6, 9, 12]) video.seek(to);
  await video.run(2);
  video.seek(1);
  await video.run(1);
  video.pause();
  await pass(5000);

  expect(plays()).toEqual([
    expect.objectContaining({ watched: 5, seeks: 2, back: 1, furthest: 14 }),
  ]);
});

test("a press that never starts says how long it waited, and that they left", async () => {
  stop = startRecording();
  const { video } = oneVideo();
  video.play();
  await pass(7000);
  setVisibility("hidden");
  fireEvent(document, new Event("visibilitychange"));
  await pass(0);

  expect(plays()).toEqual([
    expect.objectContaining({ started: false, waited: 7, watched: 0, stopped: "left" }),
  ]);

  // Back on the page it goes on, and is no longer left.
  setVisibility("visible");
  fireEvent(document, new Event("visibilitychange"));
  await video.run(6);
  expect(plays()).toEqual([expect.objectContaining({ started: true, stopped: "" })]);
});

test("the round button's hold is one start, and a second press drops it", async () => {
  stop = startRecording();
  render(
    <SceneClipPlayer
      url="/media/sessions/s1/scene.mp4"
      poster="/media/sessions/s1/scene.png"
      captions={[]}
      scene={1}
      label="Clip"
      autoPlay={false}
      video={{ current: null }}
    />,
  );
  const player = screen.getByLabelText<HTMLVideoElement>("Clip");
  const video = fake(player);
  // The hold pauses the video itself, as a browser would hear it.
  player.play = async () => video.play();
  player.pause = () => video.pause();
  const press = () => fireEvent.click(screen.getByRole("button", { name: "Play video" }));

  press();
  await pass(3500);
  press();
  await pass(5000);
  expect(plays()).toEqual([
    expect.objectContaining({
      started: false,
      auto: false,
      starts: 1,
      pauses: 0,
      stopped: "paused",
    }),
  ]);
  // The drop has no event of its own: it is seen within a quarter of a second.
  expect(plays()[0].waited).toBeGreaterThanOrEqual(3.5);
  expect(plays()[0].waited).toBeLessThanOrEqual(3.8);

  // Pressed again, nothing more loads, and after its longest wait it plays anyway.
  press();
  await pass(4000);
  await video.run(3);
  await pass(10_000);
  expect(plays()).toEqual([
    expect.objectContaining({ started: true, starts: 2, pauses: 0, watched: 3 }),
  ]);
  expect(plays()[0].waited).toBeGreaterThan(6);
});

test("a stop to load is counted apart from the wait to start", async () => {
  stop = startRecording();
  const { video } = oneVideo();
  video.play();
  await video.run(2);
  video.tell("waiting");
  await pass(3000);
  await video.run(1);
  video.pause();
  await pass(5000);

  expect(plays()).toEqual([
    expect.objectContaining({ waited: 0, stalled: 3, watched: 3, pauses: 1 }),
  ]);
});

test("muted, faster, full screen and started by itself are told", async () => {
  stop = startRecording();
  const { video, element } = oneVideo({ autoPlay: true });
  element.muted = true;
  element.playbackRate = 2;
  video.tell("loadstart");
  await pass(2000);
  video.play();
  Object.defineProperty(document, "fullscreenElement", { configurable: true, value: element });
  await video.run(1);
  Object.defineProperty(document, "fullscreenElement", { configurable: true, value: null });
  await video.run(1);
  video.pause();
  await pass(5000);

  expect(plays()).toEqual([
    expect.objectContaining({
      auto: true,
      sound: false,
      rate: 2,
      fullscreen: true,
      starts: 1,
      pauses: 1,
    }),
  ]);
  expect(plays()[0].waited).toBeGreaterThanOrEqual(2);
});

test("a player that leaves the page ends its play", async () => {
  stop = startRecording();
  const { video, unmount } = oneVideo();
  video.play();
  await video.run(3);
  unmount();
  await pass(5500);

  expect(plays()).toEqual([expect.objectContaining({ watched: 3, stopped: "switched" })]);
});

test("a sound's play and a sound that failed are sent, and Julian's own video never", async () => {
  stop = startRecording();
  render(
    <section data-area="Chat">
      <audio aria-label="Sound" src="/media/sessions/s1/voice.mp3" />
      <video aria-label="Founder" src="/media/founder.mp4" {...{ [FOUNDER_VIDEO]: "" }} />
    </section>,
  );
  const sound = screen.getByLabelText<HTMLAudioElement>("Sound");
  const founder = screen.getByLabelText<HTMLVideoElement>("Founder");
  for (const player of [sound, founder]) {
    const it = fake(player);
    it.play();
    await it.run(1);
    fireEvent.error(player);
    fireEvent.contextMenu(player);
  }
  await pass(5000);

  expect(plays()).toEqual([expect.objectContaining({ video: "/media/sessions/s1/voice.mp3" })]);
  expect(sentRows("video_failed")).toEqual([
    expect.objectContaining({ video: "/media/sessions/s1/voice.mp3", area: "Chat" }),
  ]);
  expect(sentRows("menu_opened")).toEqual([expect.objectContaining({ on: "sound" })]);
});

test("anythingPlaying is true only while something plays", () => {
  const { video } = oneVideo();
  expect(anythingPlaying()).toBe(false);
  video.play();
  expect(anythingPlaying()).toBe(true);
  video.pause();
  expect(anythingPlaying()).toBe(false);
});

test("a shared video's page sends the same details", async () => {
  stop = startSharedRecording("code-1");
  const { video } = oneVideo({ src: "/shared/code-1/video.mp4" });
  video.play();
  await video.run(2);
  video.pause();
  await pass(5000);

  expect(plays()).toEqual([
    expect.objectContaining({ video: "/shared/code-1/video.mp4", watched: 2, stopped: "paused" }),
  ]);
});

test("a player that throws at every look keeps working", async () => {
  stop = startRecording();
  const { video, element } = oneVideo();
  Object.defineProperty(element, "currentTime", {
    get: () => {
      throw new Error("broken");
    },
  });
  // A listener that throws is told to the window.
  const broke = vi.fn();
  window.addEventListener("error", broke);
  video.play();
  await pass(1000);
  window.removeEventListener("error", broke);

  expect(broke).not.toHaveBeenCalled();
});

// --- Downloads and saving ----------------------------------------------------------------------

/** A phone that shares files, whose share menu does `share`. */
function phone(share: () => Promise<void>) {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query === "(pointer: coarse)" }));
  const define = (name: string, value: unknown) =>
    Object.defineProperty(navigator, name, { configurable: true, value });
  define("canShare", () => true);
  define("share", share);
}

const refused = (name: string) => async () => {
  throw new DOMException("refused", name);
};

test.each([
  ["finished", async () => undefined, [{ kind: "download", how: "share_menu" }]],
  ["closed", refused("AbortError"), [{ kind: "download_stopped", why: "closed" }]],
  [
    "failed, so the link took over",
    refused("DataError"),
    [
      { kind: "download_stopped", why: "failed" },
      { kind: "download", how: "link" },
    ],
  ],
])("a share menu that %s", async (_, share, expected) => {
  phone(share);
  stop = startRecording();
  render(
    <section data-area="Your ads panel">
      <DownloadVideo url={AD} early />
    </section>,
  );
  await pass(0);
  fireEvent.click(screen.getByText("Download"));
  await pass(5000);

  expect(sentRows("click")).toHaveLength(1);
  const taken = [...sentRows("download_stopped"), ...sentRows("download")];
  expect(taken).toEqual(
    expected.map((row) => expect.objectContaining({ ...row, video: AD, area: "Your ads panel" })),
  );
});

function LockedVideo() {
  return <video aria-label="Ad" src={AD} {...useSaveMenus()} />;
}

test("a right-click on a locked video is told as blocked, and its menu stays off", async () => {
  stop = startRecording();
  render(
    <section data-area="Chat">
      <DownloadLock.Provider value={() => undefined}>
        <LockedVideo />
      </DownloadLock.Provider>
      <img alt="Scene" src="/media/sessions/s1/scene.png" />
      <img alt="Elsewhere" src="https://example.com/a.png" />
    </section>,
  );
  // `fireEvent` says false when the page kept the browser's own menu off.
  expect(fireEvent.contextMenu(screen.getByLabelText("Ad"))).toBe(false);
  expect(fireEvent.contextMenu(screen.getByAltText("Scene"))).toBe(true);
  fireEvent.contextMenu(screen.getByAltText("Elsewhere"));
  await pass(5000);

  expect(sentRows("menu_opened")).toEqual([
    expect.objectContaining({ on: "video", file: AD, blocked: true, area: "Chat" }),
    expect.objectContaining({
      on: "picture",
      file: "/media/sessions/s1/scene.png",
      blocked: false,
    }),
  ]);
});

test("a finger held on a video is told, where the browser tells no menu", async () => {
  stop = startRecording();
  const { element } = oneVideo();
  fireEvent.touchStart(element, { touches: [{ clientX: 0, clientY: 0 }] });
  await pass(6000);

  expect(sentRows("menu_opened")).toEqual([expect.objectContaining({ on: "video" })]);
});

test("a finger held on a picture is told once, and one that scrolls never", async () => {
  stop = startRecording();
  render(<img alt="Scene" src="/media/sessions/s1/scene.png" />);
  const picture = screen.getByAltText("Scene");
  const at = (clientY: number) => ({ touches: [{ clientX: 0, clientY }] });

  fireEvent.touchStart(picture, at(0));
  fireEvent.touchMove(picture, at(40));
  await pass(1000);
  fireEvent.touchEnd(picture);
  fireEvent.touchStart(picture, at(0));
  await pass(600);
  fireEvent.contextMenu(picture);
  await pass(5000);

  expect(sentRows("menu_opened")).toHaveLength(1);
});
