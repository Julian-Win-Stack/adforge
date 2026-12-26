import { act, cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import type { FounderVideoState } from "./api";
import { FounderVideoField } from "./FounderVideoField";

// Staff's own video on the Offer page and who watched it (ticket #2116).

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const SAVED = { id: 7, url: "/shared/note/a/video.mp4", still: "/s.jpg", seconds: 34 };

test("a video being made ready is asked about until it is saved, with its numbers", async () => {
  vi.useFakeTimers();
  let state: FounderVideoState = { saved: null, making: true, problem: "", watched: [] };
  vi.stubGlobal("fetch", async () => Response.json(state));
  const onSaved = vi.fn();
  render(<FounderVideoField onSaved={onSaved} />);
  await act(() => vi.advanceTimersByTimeAsync(0));
  expect(screen.getByRole("status").textContent).toContain("Making your video ready");

  const people = { saw: 5, silent: 4, sound: 3, half: 2, end: 1, card: 0 };
  state = { saved: SAVED, making: false, problem: "", watched: [{ place: "Pay link", ...people }] };
  await act(() => vi.advanceTimersByTimeAsync(4000));

  expect(screen.queryByRole("status")).toBeNull();
  expect(onSaved).toHaveBeenLastCalledWith(SAVED);
  const row = screen.getByRole("row", { name: /^Pay link/ });
  expect(
    within(row)
      .getAllByRole("cell")
      .map((cell) => cell.textContent),
  ).toEqual(["5", "4", "3", "2", "1", "0"]);
  expect(screen.getByRole("columnheader", { name: /Played with no sound/ })).toBeTruthy();
});
