import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { createRef } from "react";
import { afterEach, expect, test, vi } from "vitest";
import { AdsPanel, type PanelAd } from "./AdsPanel";
import type { Attachment, Message } from "./api";
import { AttachmentView } from "./ChatAttachment";
import { SceneClipPlayer } from "./SceneClipPlayer";
import { useSceneWork } from "./sceneWork";
import { WatchPage } from "./WatchPage";

// Spec #1413: a video shows its picture and one round play button at once. Its ring fills as it
// loads; a press waits, in the button's waiting state, until the video can play to its end
// without stopping to load, then it plays by itself. Each test states a line speed and a press,
// and checks what the viewer sees and when the video starts.

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

/** The round button's state: "rest", "waiting", or null when it is gone. */
function button(): string | null {
  return screen.queryByRole("button", { name: "Play video" })?.getAttribute("data-state") ?? null;
}

/** How full the ring around the button is, 0 to 1. */
function ring(): number {
  return Number(document.querySelector(".video-play-fill")!.getAttribute("data-progress"));
}

/** The words under the button, or null when there are none. */
function words(): string | null {
  return document.querySelector(".video-play-words")?.textContent ?? null;
}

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
    /** Seconds of the video loaded from its start. The first ones paint its first picture. */
    load(seconds: number) {
      const first = loaded === 0 && seconds > 0;
      loaded = Math.min(duration, seconds);
      if (first) ready = Math.max(ready, HTMLMediaElement.HAVE_CURRENT_DATA);
      act(() => {
        if (first) video.dispatchEvent(new Event("loadeddata"));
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
    /** A start from anywhere: the controls once shown, the keyboard, a scene press. */
    press() {
      act(() => {
        void video.play();
      });
    },
    /** A press of the round play button. */
    tap() {
      fireEvent.click(screen.getByRole("button", { name: "Play video" }));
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
    /** The video plays to its end and stops there, back at its start. */
    end() {
      paused = true;
      time = 0;
      video.dispatchEvent(new Event("pause"));
      video.dispatchEvent(new Event("ended"));
    },
    playing: () => !paused,
    plays: () => plays,
  };
  return self;
}

async function sharedVideo(address = "/shared/c/video.mp4") {
  vi.stubGlobal("fetch", async () =>
    Response.json({ video: address, download: { state: "open" } }),
  );
  // Fake timers from the start: the video is watched from the moment it shows.
  vi.useFakeTimers();
  render(<WatchPage code="c" />);
  await act(() => vi.advanceTimersByTimeAsync(0));
  const video = screen.getByLabelText("Shared video") as HTMLVideoElement;
  return fakeVideo(video);
}

test("before a press the picture shows one play button, with no controls and no words", async () => {
  const video = await sharedVideo();
  const element = screen.getByLabelText("Shared video") as HTMLVideoElement;
  expect(button()).toBeNull();
  video.load(0.5);
  expect(button()).toBe("rest");
  expect(element.controls).toBe(false);
  expect(words()).toBeNull();
  expect(screen.queryByRole("status")).toBeNull();
});

test("a player whose browser paints nothing still shows its button after a second", () => {
  vi.useFakeTimers();
  render(
    <SceneClipPlayer
      url="/media/s1.mp4"
      poster={null}
      captions={[]}
      scene={1}
      label="Scene 1 clip"
      autoPlay={false}
      video={createRef<HTMLVideoElement>()}
    />,
  );
  expect(button()).toBeNull();
  act(() => {
    vi.advanceTimersByTime(1_000);
  });
  expect(button()).toBe("rest");
});

test("the ring fills as the video loads before any press, and fades once it is safe", async () => {
  const video = await sharedVideo();
  // Half a second of video each second: 9 seconds must be loaded to be safe.
  video.arrive(0.5, 1_500);
  const early = ring();
  video.arrive(0.5, 1_500);
  expect(ring()).toBeGreaterThan(early);
  expect(ring()).toBeLessThan(1);
  expect(document.querySelector(".video-play-ring")!.getAttribute("data-done")).toBeNull();
  video.load(15);
  expect(ring()).toBe(1);
  expect(document.querySelector(".video-play-ring")!.getAttribute("data-done")).toBe("true");
  expect(video.playing()).toBe(false);
});

test("an early tap waits with no words, says Starting… after 2 seconds, then plays", async () => {
  const video = await sharedVideo();
  const element = screen.getByLabelText("Shared video") as HTMLVideoElement;
  video.load(0.5);
  video.tap();
  expect(video.playing()).toBe(false);
  expect(button()).toBe("waiting");
  expect(words()).toBeNull();
  video.wait(1_750);
  expect(words()).toBeNull();
  video.wait(500);
  expect(words()).toBe("Starting…");
  expect(screen.getByRole("status").textContent).toBe("Starting…");

  video.arrive(7, 1_250);
  expect(video.playing()).toBe(true);
  expect(button()).toBeNull();
  expect(words()).toBeNull();
  expect(element.controls).toBe(true);
});

test("a tap when safe plays at once and turns the controls on", async () => {
  const video = await sharedVideo();
  const element = screen.getByLabelText("Shared video") as HTMLVideoElement;
  video.load(15);
  video.tap();
  expect(video.playing()).toBe(true);
  expect(button()).toBeNull();
  expect(element.controls).toBe(true);
});

test("a second tap while waiting drops the start", async () => {
  const video = await sharedVideo();
  video.load(0.5);
  video.tap();
  expect(button()).toBe("waiting");
  video.tap();
  expect(button()).toBe("rest");
  video.arrive(7, 2_000);
  expect(video.playing()).toBe(false);
});

test("a video that runs dry in the middle says Loading… after 2 seconds", async () => {
  const video = await sharedVideo();
  video.arrive(2, 2_500);
  video.press();
  video.wait(2_000);
  video.runDry(5);
  video.wait(400);
  expect(button()).toBe("waiting");
  expect(words()).toBeNull();
  // Slow arrival, so the stall rule does not start it first.
  video.arrive(0.2, 2_000);
  expect(words()).toBe("Loading…");
  video.arrive(4, 1_000);
  expect(video.playing()).toBe(true);
  expect(button()).toBeNull();
});

test("a press on a fast line that has loaded enough plays at once", async () => {
  const video = await sharedVideo();
  video.arrive(4, 1000);
  video.press();
  expect(video.playing()).toBe(true);
  expect(button()).toBeNull();
});

test("a video already loaded plays at once on any line", async () => {
  const video = await sharedVideo();
  video.load(15);
  video.press();
  expect(video.playing()).toBe(true);
  expect(button()).toBeNull();
});

test("a press too early prepares the video, then plays it by itself", async () => {
  const video = await sharedVideo();
  video.press();
  expect(video.playing()).toBe(false);
  expect(button()).toBe("waiting");

  // A 50 Mbps line: about 7 seconds of video arrive each second.
  video.arrive(7, 1_250);
  expect(video.playing()).toBe(true);
  expect(button()).toBeNull();
});

test("a slow line waits until the rest will arrive before it is played", async () => {
  const video = await sharedVideo();
  // Half a second of video each second: 15 × (1 − 0.8 × 0.5) = 9 seconds must be loaded.
  video.arrive(0.5, 2_000);
  video.press();
  video.arrive(0.5, 14_000);
  expect(video.playing()).toBe(false);
  expect(ring()).toBeGreaterThan(0.8);
  // Measured from a stepped line, the speed reads a little low, so it waits a little more.
  video.arrive(0.5, 4_000);
  expect(video.playing()).toBe(true);
  expect(button()).toBeNull();
});

test("a video that loads nothing more for 4 seconds plays anyway", async () => {
  const video = await sharedVideo();
  video.load(1);
  video.press();
  video.wait(3_750);
  expect(video.playing()).toBe(false);
  video.wait(500);
  expect(video.playing()).toBe(true);
  expect(button()).toBeNull();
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
  expect(button()).toBe("waiting");

  video.arrive(4, 1_000);
  expect(video.playing()).toBe(true);
  expect(button()).toBeNull();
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
  expect(button()).toBe("waiting");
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
  vi.useFakeTimers();
  render(<Panel videos={[{ attachment: finished, message: 9 }]} />);
  await act(() => vi.advanceTimersByTimeAsync(0));
  const element = screen.getByLabelText("Your ad's video") as HTMLVideoElement;
  const video = fakeVideo(element);
  video.press();
  expect(button()).toBe("waiting");

  fireEvent.click(screen.getByRole("button", { name: "Mark a fix" }));
  expect(button()).toBe("rest");
  video.arrive(7, 2_000);
  expect(video.playing()).toBe(false);
});

test("a pause from outside the controls while preparing drops the start", async () => {
  const video = await sharedVideo();
  video.press();
  video.pauseFromOutside();
  expect(button()).toBe("rest");
  video.arrive(7, 2_000);
  expect(video.playing()).toBe(false);
});

test("a press again once the video is safe plays at once", async () => {
  const video = await sharedVideo();
  video.press();
  video.load(15);
  video.press();
  expect(video.playing()).toBe(true);
  expect(button()).toBeNull();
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
  expect(button()).toBeNull();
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
  expect(button()).toBe("waiting");
  video.arrive(7, 1_250);
  expect(video.playing()).toBe(true);
  expect(button()).toBeNull();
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
  expect(button()).toBe("waiting");
  fireEvent.click(screen.getByRole("button", { name: /^Mark a fix/ }));
  expect(button()).toBe("rest");
  video.arrive(7, 2_000);
  expect(video.playing()).toBe(false);
});

function scenePreview(url: string, autoPlay = false) {
  return (
    <SceneClipPlayer
      url={url}
      poster={null}
      captions={[]}
      scene={1}
      label="Scene 1 clip"
      autoPlay={autoPlay}
      video={sceneRef}
    />
  );
}
const sceneRef = createRef<HTMLVideoElement>();

test("autoPlay counts as a press: the button waits at once, then the video plays", () => {
  vi.useFakeTimers();
  render(scenePreview("/media/s1.mp4", true));
  expect(button()).toBe("waiting");
  const video = fakeVideo(sceneRef.current!);
  video.arrive(7, 1_250);
  expect(video.playing()).toBe(true);
  expect(button()).toBeNull();
});

test("a new video in the same player starts afresh, with its button and no controls", () => {
  vi.useFakeTimers();
  const { rerender } = render(scenePreview("/media/s1.mp4"));
  const video = fakeVideo(sceneRef.current!);
  video.load(15);
  video.tap();
  expect(sceneRef.current!.controls).toBe(true);
  rerender(scenePreview("/media/s2.mp4"));
  expect(sceneRef.current!.controls).toBe(false);
  act(() => {
    vi.advanceTimersByTime(1_000);
  });
  expect(button()).toBe("rest");
});

test("the video itself full screen shows the browser's controls before the first start", () => {
  vi.useFakeTimers();
  render(scenePreview("/media/s1.mp4"));
  expect(sceneRef.current!.controls).toBe(false);
  Object.defineProperty(document, "fullscreenElement", {
    get: () => sceneRef.current,
    configurable: true,
  });
  act(() => {
    document.dispatchEvent(new Event("fullscreenchange"));
  });
  expect(sceneRef.current!.controls).toBe(true);
  Object.defineProperty(document, "fullscreenElement", { get: () => null, configurable: true });
  act(() => {
    document.dispatchEvent(new Event("fullscreenchange"));
  });
  expect(sceneRef.current!.controls).toBe(false);
});

test("after a video played anyway and ended, a new press waits again", async () => {
  const video = await sharedVideo();
  video.load(1);
  video.press();
  video.wait(4_250);
  expect(video.playing()).toBe(true);
  act(() => {
    video.end();
  });
  video.press();
  expect(video.playing()).toBe(false);
  expect(button()).toBe("waiting");
});

test("a preview copy still being made keeps the waiting look, asked for again until it is there", async () => {
  const video = await sharedVideo("/shared/c/video.mp4?copy=preview");
  const element = screen.getByLabelText("Shared video") as HTMLVideoElement;
  let ready: number = HTMLMediaElement.HAVE_NOTHING;
  Object.defineProperty(element, "readyState", { get: () => ready });
  const asked = vi.fn(() => void element.dispatchEvent(new Event("error")));
  element.load = asked;
  act(() => void element.dispatchEvent(new Event("error")));
  video.press();

  video.wait(12_000);
  expect(asked.mock.calls.length).toBeGreaterThanOrEqual(3);
  expect(button()).toBe("waiting");
  expect(words()).toBe("Starting…");

  // Made at last: the press still counts.
  asked.mockImplementation(() => {});
  ready = HTMLMediaElement.HAVE_CURRENT_DATA;
  video.load(15);
  expect(video.playing()).toBe(true);
});

test("a preview copy that never comes gives the play button back", async () => {
  const video = await sharedVideo("/shared/c/video.mp4?copy=preview");
  const element = screen.getByLabelText("Shared video") as HTMLVideoElement;
  Object.defineProperty(element, "readyState", { get: () => HTMLMediaElement.HAVE_NOTHING });
  video.press();
  video.wait(181_000);
  expect(button()).toBe("rest");
  expect(video.playing()).toBe(false);
});

test("the button shrinks with a small player", () => {
  const seen: ResizeObserverCallback[] = [];
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(callback: ResizeObserverCallback) {
        seen.push(callback);
      }
      observe() {}
      disconnect() {}
    },
  );
  vi.useFakeTimers();
  render(scenePreview("/media/s1.mp4"));
  const video = fakeVideo(sceneRef.current!);
  video.load(0.5);
  expect(seen).toHaveLength(1);
  act(() => {
    seen[0](
      [{ contentRect: { width: 200, height: 356 } } as ResizeObserverEntry],
      {} as ResizeObserver,
    );
  });
  const place = document.querySelector<HTMLElement>(".video-play-place")!;
  expect(place.style.getPropertyValue("--play-scale")).toBe("0.521");
});
