import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createRef } from "react";
import { afterEach, expect, test, vi } from "vitest";
import { AdsPanel, type PanelAd } from "./AdsPanel";
import type { Attachment, Message } from "./api";
import { AttachmentView } from "./ChatAttachment";
import { SceneClipPlayer } from "./SceneClipPlayer";
import { useSceneWork } from "./sceneWork";
import { WatchPage } from "./WatchPage";

// Spec #1413: a pressed video waits, showing "Preparing your video…", until it can play to
// its end without stopping to load, then plays by itself. Each test states a line speed and a
// press, and checks when the video starts.

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const PREPARING = "Preparing your video…";

/** Gives a jsdom video the parts a browser has: a length, loaded stretches, play and pause. */
function fakeVideo(video: HTMLVideoElement, duration = 15) {
  let loaded = 0;
  let paused = true;
  let time = 0;
  let ready: number = HTMLMediaElement.HAVE_METADATA;
  let plays = 0;
  Object.defineProperties(video, {
    duration: { get: () => duration, configurable: true },
    buffered: {
      get: () => ({
        length: loaded > 0 ? 1 : 0,
        start: () => 0,
        end: () => loaded,
      }),
      configurable: true,
    },
    paused: { get: () => paused, configurable: true },
    currentTime: {
      get: () => time,
      set: (value: number) => {
        time = value;
      },
      configurable: true,
    },
    readyState: { get: () => ready, configurable: true },
  });
  video.play = () => {
    if (paused) {
      paused = false;
      plays += 1;
      video.dispatchEvent(new Event("play"));
    }
    return Promise.resolve();
  };
  video.pause = () => {
    if (paused) return;
    paused = true;
    video.dispatchEvent(new Event("pause"));
  };
  const self = {
    /** Seconds of the video loaded from its start. */
    load(seconds: number) {
      loaded = Math.min(duration, seconds);
      act(() => {
        video.dispatchEvent(new Event("progress"));
      });
    },
    /** The line delivers `speed` seconds of video per second, for `ms` of real time. */
    arrive(speed: number, ms: number) {
      for (let spent = 0; spent < ms; spent += 250) {
        self.load(loaded + speed / 4);
        act(() => {
          vi.advanceTimersByTime(250);
        });
      }
    },
    wait(ms: number) {
      act(() => {
        vi.advanceTimersByTime(ms);
      });
    },
    press() {
      act(() => {
        void video.play();
      });
    },
    /** The video ran out of loaded picture at `at` while playing. */
    runDry(at: number) {
      time = at;
      ready = HTMLMediaElement.HAVE_CURRENT_DATA;
      act(() => {
        video.dispatchEvent(new Event("waiting"));
      });
    },
    /** The video has enough loaded again, as a browser says once a short wait is over. */
    recover() {
      ready = HTMLMediaElement.HAVE_ENOUGH_DATA;
    },
    /** A pause from outside the video's controls, such as a keyboard's media key. */
    pauseFromOutside() {
      act(() => {
        video.dispatchEvent(new Event("pause"));
      });
    },
    playing: () => !paused,
    plays: () => plays,
  };
  return self;
}

async function sharedVideo() {
  vi.stubGlobal("fetch", async () => Response.json({ video: "/shared/c/video.mp4" }));
  render(<WatchPage code="c" />);
  const video = (await screen.findByLabelText("Shared video")) as HTMLVideoElement;
  vi.useFakeTimers();
  return fakeVideo(video);
}

test("a press on a fast line that has loaded enough plays at once", async () => {
  const video = await sharedVideo();
  video.arrive(4, 1000);
  video.press();
  expect(video.playing()).toBe(true);
  expect(screen.queryByText(PREPARING)).toBeNull();
});

test("a video already loaded plays at once on any line", async () => {
  const video = await sharedVideo();
  video.load(15);
  video.press();
  expect(video.playing()).toBe(true);
  expect(screen.queryByText(PREPARING)).toBeNull();
});

test("a press too early prepares the video, then plays it by itself", async () => {
  const video = await sharedVideo();
  video.press();
  expect(video.playing()).toBe(false);
  expect(screen.getByRole("status").textContent).toBe(PREPARING);

  // A 50 Mbps line: about 7 seconds of video arrive each second.
  video.arrive(7, 1_250);
  expect(video.playing()).toBe(true);
  expect(screen.queryByText(PREPARING)).toBeNull();
});

test("a slow line waits until the rest will arrive before it is played", async () => {
  const video = await sharedVideo();
  // Half a second of video each second: 15 × (1 − 0.8 × 0.5) = 9 seconds must be loaded.
  video.arrive(0.5, 2_000);
  video.press();
  video.arrive(0.5, 14_000);
  expect(video.playing()).toBe(false);
  const bar = document.querySelector<HTMLElement>(".video-preparing-bar > span")!;
  expect(Number.parseFloat(bar.style.width)).toBeGreaterThan(80);
  // Measured from a stepped line, the speed reads a little low, so it waits a little more.
  video.arrive(0.5, 4_000);
  expect(video.playing()).toBe(true);
  expect(screen.queryByText(PREPARING)).toBeNull();
});

test("a video that loads nothing more for 4 seconds plays anyway", async () => {
  const video = await sharedVideo();
  video.load(1);
  video.press();
  video.wait(3_750);
  expect(video.playing()).toBe(false);
  video.wait(500);
  expect(video.playing()).toBe(true);
  expect(screen.queryByText(PREPARING)).toBeNull();
});

test("a video that runs dry in the middle is prepared again and carries on", async () => {
  const video = await sharedVideo();
  video.arrive(2, 2_500);
  video.press();
  expect(video.playing()).toBe(true);

  // The line stops; the video catches up with what has loaded.
  video.wait(2_000);
  video.runDry(5);
  video.wait(200);
  expect(video.playing()).toBe(true);
  video.wait(200);
  expect(video.playing()).toBe(false);
  expect(screen.getByText(PREPARING)).toBeTruthy();

  video.arrive(4, 1_000);
  expect(video.playing()).toBe(true);
  expect(screen.queryByText(PREPARING)).toBeNull();
});

test("leaving the video while it prepares drops the start", async () => {
  const video = await sharedVideo();
  video.press();
  cleanup();
  video.load(15);
  video.wait(5_000);
  expect(video.plays()).toBe(1);
});

test("a chat clip starts loading with the press and prepares like the rest", () => {
  const clip: Attachment = { position: 1, kind: "video", url: "/media/s3.mp4", scene: 3 };
  render(<AttachmentView attachment={clip} role="agent" label="Clip" cover="/media/s3.png" />);
  const element = screen.getByLabelText("Video the agent made") as HTMLVideoElement;
  expect(element.getAttribute("preload")).toBe("none");
  vi.useFakeTimers();
  const video = fakeVideo(element);
  video.press();
  expect(element.getAttribute("preload")).toBe("auto");
  expect(video.playing()).toBe(false);
  expect(screen.getByText(PREPARING)).toBeTruthy();
  video.arrive(7, 1_250);
  expect(video.playing()).toBe(true);
});

const SCENES: Message[] = [
  {
    seq: 1,
    role: "agent",
    level: "",
    text: "",
    created_at: "",
    attachments: [{ position: 1, kind: "picture", url: "/p1.png", scene: 1, version: "" }],
    step: null,
    suggested_note: null,
  },
];

function Panel({ videos }: { videos: PanelAd["videos"] }) {
  const work = useSceneWork({ sessionId: "one", messages: SCENES, watch: null });
  const first = work.byAd.get(1);
  if (!first) return null;
  const ad: PanelAd = { ad: 1, label: "Your ad", work: first, videos, cut: true };
  return (
    <AdsPanel
      id="results"
      sessionId="one"
      ads={[ad]}
      shown={ad}
      onChoose={() => {}}
      onClose={() => {}}
      onMarkFix={() => {}}
      ask={null}
      earlier={null}
    />
  );
}

test("the ads panel prepares its ad, and Mark a fix drops the pending start", async () => {
  vi.stubGlobal("IntersectionObserver", undefined);
  vi.stubGlobal("fetch", async () => Response.json([]));
  const finished: Attachment = { position: 1, kind: "video", url: "/media/ad1.mp4", scene: null };
  render(<Panel videos={[{ attachment: finished, message: 9 }]} />);
  const element = (await screen.findByLabelText("Your ad's video")) as HTMLVideoElement;
  vi.useFakeTimers();
  const video = fakeVideo(element);
  video.press();
  expect(screen.getByText(PREPARING)).toBeTruthy();

  fireEvent.click(screen.getByRole("button", { name: "Mark a fix" }));
  expect(screen.queryByText(PREPARING)).toBeNull();
  video.arrive(7, 2_000);
  expect(video.playing()).toBe(false);
});

test("a pause from outside the controls while preparing drops the start", async () => {
  const video = await sharedVideo();
  video.press();
  video.pauseFromOutside();
  expect(screen.queryByText(PREPARING)).toBeNull();
  video.arrive(7, 2_000);
  expect(video.playing()).toBe(false);
});

test("a press again once the video is safe plays at once", async () => {
  const video = await sharedVideo();
  video.press();
  video.load(15);
  video.press();
  expect(video.playing()).toBe(true);
  expect(screen.queryByText(PREPARING)).toBeNull();
});

test("a short wait the browser gets over by itself is left alone", async () => {
  const video = await sharedVideo();
  video.arrive(2, 2_500);
  video.press();
  video.wait(2_000);
  video.runDry(5);
  video.recover();
  video.wait(500);
  expect(video.playing()).toBe(true);
  expect(screen.queryByText(PREPARING)).toBeNull();
});

test("a scene preview prepares like the rest", () => {
  const ref = createRef<HTMLVideoElement>();
  render(
    <SceneClipPlayer
      url="/media/s1.mp4"
      poster={null}
      captions={[]}
      scene={1}
      label="Scene 1 clip"
      autoPlay={false}
      video={ref}
    />,
  );
  vi.useFakeTimers();
  const video = fakeVideo(ref.current!);
  video.press();
  expect(screen.getByText(PREPARING)).toBeTruthy();
  video.arrive(7, 1_250);
  expect(video.playing()).toBe(true);
  expect(screen.queryByText(PREPARING)).toBeNull();
});

test("Mark a fix on a chat clip drops its pending start", () => {
  const clip: Attachment = { position: 1, kind: "video", url: "/media/s3.mp4", scene: 3 };
  render(
    <AttachmentView
      attachment={clip}
      role="agent"
      label="Clip"
      cover="/media/s3.png"
      markFix={{
        source: { label: "Scene 3 clip", url: clip.url, video: { clip: 3 } },
        open: () => {},
      }}
    />,
  );
  const element = screen.getByLabelText("Video the agent made") as HTMLVideoElement;
  vi.useFakeTimers();
  const video = fakeVideo(element);
  video.press();
  expect(screen.getByText(PREPARING)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: /^Mark a fix/ }));
  expect(screen.queryByText(PREPARING)).toBeNull();
  video.arrive(7, 2_000);
  expect(video.playing()).toBe(false);
});
