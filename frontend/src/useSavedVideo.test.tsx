import { cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { SceneClipPlayer } from "./SceneClipPlayer";

const saved = vi.hoisted(() => ({
  isSavedVideo: vi.fn((url: string) => url.startsWith("/media/saved.mp4")),
  openSavedVideo: vi.fn(async () => new Blob(["video"], { type: "video/mp4" })),
  saveWatchedVideo: vi.fn(),
}));
vi.mock("./savedVideos", () => saved);

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: vi.fn(() => "blob:copy") }));
  URL.revokeObjectURL = vi.fn();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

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
  expect(saved.openSavedVideo).toHaveBeenCalledWith("/media/saved.mp4");
  unmount();
  expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:copy");
});

it("plays a video that is not saved from its address, and saves it once loaded to its end", () => {
  player("/media/new.mp4");
  const video = screen.getByLabelText("Scene 1's clip") as HTMLVideoElement;
  expect(video.getAttribute("src")).toBe("/media/new.mp4#t=0.1");
  expect(saved.openSavedVideo).not.toHaveBeenCalledWith("/media/new.mp4");

  Object.defineProperty(video, "duration", { value: 8, configurable: true });
  Object.defineProperty(video, "buffered", {
    value: { length: 1, start: () => 0, end: () => 8 },
    configurable: true,
  });
  video.dispatchEvent(new Event("progress"));
  video.dispatchEvent(new Event("suspend"));
  expect(saved.saveWatchedVideo).toHaveBeenCalledTimes(1);
  expect(saved.saveWatchedVideo).toHaveBeenCalledWith("/media/new.mp4");
});

it("does not save a video loaded only part of the way", () => {
  player("/media/part.mp4");
  const video = screen.getByLabelText("Scene 1's clip") as HTMLVideoElement;
  Object.defineProperty(video, "duration", { value: 8, configurable: true });
  Object.defineProperty(video, "buffered", {
    value: { length: 1, start: () => 0, end: () => 3 },
    configurable: true,
  });
  video.dispatchEvent(new Event("progress"));
  expect(saved.saveWatchedVideo).not.toHaveBeenCalledWith("/media/part.mp4");
});
