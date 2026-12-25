import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { usePostQuestion } from "./postQuestion";

afterEach(() => {
  cleanup();
  document.body.replaceChildren();
  vi.unstubAllGlobals();
});

test("a second watch counts only once the box has been on screen (ticket #2074)", async () => {
  vi.stubGlobal("fetch", async () =>
    Response.json({ ads: [{ ad: 1, watched: true, first: true, watched_again: false }] }),
  );
  const video = document.body.appendChild(document.createElement("video"));
  video.dataset.video = "/media/ad1.mp4";
  const at = { duration: 20, paused: false, currentTime: 0 };
  for (const name of Object.keys(at) as (keyof typeof at)[])
    Object.defineProperty(video, name, { get: () => at[name] });
  const watch = () =>
    act(() => {
      for (at.currentTime of [1, 11]) video.dispatchEvent(new Event("timeupdate"));
    });
  const videos = new Map([[1, ["/media/ad1.mp4"]]]);
  const { result, rerender } = renderHook(
    ({ shown }: { shown: number | null }) =>
      usePostQuestion({ sessionId: "one", asks: true, videos, shown }),
    { initialProps: { shown: null as number | null } },
  );
  await act(async () => {});

  watch();
  expect(result.current.box(1)?.again).toBe(false);
  rerender({ shown: 1 });
  rerender({ shown: null });
  watch();
  expect(result.current.box(1)?.again).toBe(true);
});
