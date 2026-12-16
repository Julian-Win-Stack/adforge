import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { AdReady } from "./FinishedAd";
import { SceneClipPlayer } from "./SceneClipPlayer";

const saved = vi.hoisted(() => ({
  isSavedVideo: vi.fn((url: string) => url.startsWith("/media/saved.mp4")),
  openSavedVideo: vi.fn(async () => new Blob(["video"], { type: "video/mp4" })),
  saveWatchedVideo: vi.fn(),
}));
vi.mock("./savedVideos", () => saved);

beforeEach(() => {
  vi.clearAllMocks();
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:copy");
  vi.spyOn(URL, "revokeObjectURL").mockReturnValue(undefined);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

/** Makes the browser report the whole video loaded, then says so as it would. */
function loadToEnd(video: HTMLVideoElement, end = 8) {
  Object.defineProperty(video, "duration", { value: 8, configurable: true });
  Object.defineProperty(video, "buffered", {
    value: { length: 1, start: () => 0, end: () => end },
    configurable: true,
  });
  video.dispatchEvent(new Event("progress"));
  video.dispatchEvent(new Event("suspend"));
}

function player(url: string) {
  return render(
    <SceneClipPlayer
      url={url}
      poster={null}
      captions={[]}
      scene={1}
      label="Scene 1's clip"
      autoPlay={false}
      video={{ current: null }}
    />,
  );
}

it("plays a saved video from its copy, keeping its start time", async () => {
  const { unmount } = player("/media/saved.mp4");
  const video = screen.getByLabelText("Scene 1's clip");
  await waitFor(() => expect(video.getAttribute("src")).toBe("blob:copy#t=0.1"));
  expect(saved.openSavedVideo).toHaveBeenCalledWith("/media/saved.mp4", { touch: true });
  unmount();
  expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:copy");
});

it("plays a video that is not saved from its address, and saves it once loaded to its end", () => {
  player("/media/new.mp4");
  const video = screen.getByLabelText("Scene 1's clip") as HTMLVideoElement;
  expect(video.getAttribute("src")).toBe("/media/new.mp4#t=0.1");
  expect(saved.openSavedVideo).not.toHaveBeenCalledWith("/media/new.mp4");

  loadToEnd(video);
  expect(saved.saveWatchedVideo).toHaveBeenCalledTimes(1);
  expect(saved.saveWatchedVideo).toHaveBeenCalledWith("/media/new.mp4");
});

it("does not save a video loaded only part of the way", () => {
  player("/media/part.mp4");
  const video = screen.getByLabelText("Scene 1's clip") as HTMLVideoElement;
  loadToEnd(video, 3);
  expect(saved.saveWatchedVideo).not.toHaveBeenCalledWith("/media/part.mp4");
});

it("saves a video whose copy turned out lost, once it loads to its end again", async () => {
  saved.openSavedVideo.mockResolvedValueOnce(null as never);
  player("/media/saved.mp4");
  const video = screen.getByLabelText("Scene 1's clip") as HTMLVideoElement;
  await waitFor(() => expect(video.getAttribute("src")).toBe("/media/saved.mp4#t=0.1"));
  // The watcher starts after the render that found the copy lost.
  await waitFor(() => {
    loadToEnd(video);
    expect(saved.saveWatchedVideo).toHaveBeenCalledWith("/media/saved.mp4");
  });
});

it("a finished ad's first-frame picture uses a saved copy without counting it, and never saves", async () => {
  const card = (url: string) =>
    render(
      <AdReady
        attachment={{ position: 0, kind: "video", url, scene: null } as never}
        label="Ad 1"
        title={null}
        picture={null}
        earlier={false}
        onOpen={() => undefined}
      />,
    );
  const { container, unmount } = card("/media/saved.mp4");
  const saved1 = container.querySelector("video")!;
  await waitFor(() => expect(saved1.getAttribute("src")).toBe("blob:copy#t=0.1"));
  expect(saved.openSavedVideo).toHaveBeenCalledWith("/media/saved.mp4", { touch: false });
  unmount();

  const other = card("/media/new.mp4").container.querySelector("video")!;
  expect(other.getAttribute("src")).toBe("/media/new.mp4#t=0.1");
  loadToEnd(other);
  expect(saved.saveWatchedVideo).not.toHaveBeenCalled();
});
