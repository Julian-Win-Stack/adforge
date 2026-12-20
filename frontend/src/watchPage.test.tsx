import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";

// Spec #1330: a shared video's link opens a page anyone can use, with no account and no
// sign-in: the video at its full quality and a Download button, and nothing else of the app.

let asked: string[] = [];

beforeEach(() => {
  asked = [];
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  window.history.replaceState(null, "", "/");
});

/** Opens `/watch/<code>` with the server answering the link's check with `status`. */
function open(code: string, status: number) {
  vi.stubGlobal("fetch", async (url: string) => {
    asked.push(url);
    const link = url.split("?")[0] === `/api/shared/${code}/`;
    if (link && status === 200) return Response.json({ video: `/shared/${code}/video.mp4` });
    return new Response(null, { status: link ? status : 401 });
  });
  window.history.replaceState(null, "", `/watch/${code}`);
  render(<App />);
}

test("a shared link plays the video and offers Download, with no sign-in", async () => {
  open("code-1", 200);
  expect(screen.getByText("Opening the video...")).toBeTruthy();

  const video = (await screen.findByLabelText("Shared video")) as HTMLVideoElement;
  expect(video.tagName).toBe("VIDEO");
  expect(video.getAttribute("src")).toBe("/shared/code-1/video.mp4");
  // Before its first start the round button plays it; the browser's controls come after.
  expect(video.controls).toBe(false);
  expect(video.hasAttribute("playsinline")).toBe(true);
  const download = screen.getByRole("link", { name: "Download" });
  expect(download.getAttribute("href")).toBe("/shared/code-1/video.mp4");
  expect(download.getAttribute("download")).toBe("video.mp4");
  expect(document.title).toBe("Shared video");

  // Nothing else of the app: no question of who is signed in, no sign-in page, no chats.
  expect(asked.map((url) => url.split("?")[0])).toEqual(["/api/shared/code-1/"]);
  expect(screen.queryByRole("button", { name: "Sign in" })).toBeNull();
  expect(screen.queryByRole("navigation", { name: "Chats" })).toBeNull();
});

test("a stopped or unknown link says it no longer works", async () => {
  open("old", 404);

  expect(
    await screen.findByText("This link doesn't work anymore. Ask whoever sent it for a new one."),
  ).toBeTruthy();
  expect(screen.queryByLabelText("Shared video")).toBeNull();
  expect(screen.queryByRole("link", { name: "Download" })).toBeNull();
});

test("when the server can't be reached the page says to reload", async () => {
  open("code-1", 502);

  expect(
    await screen.findByText("Couldn't open the video. Reload the page to try again."),
  ).toBeTruthy();
  expect(asked.map((url) => url.split("?")[0])).toEqual(["/api/shared/code-1/"]);
});

test("the page sends one viewer id, kept in the browser, with every shared link it opens", async () => {
  open("code-1", 200);
  await screen.findByLabelText("Shared video");
  cleanup();
  open("code-2", 200);
  await screen.findByLabelText("Shared video");

  const viewers = asked.map((url) => new URL(url, "http://x").searchParams.get("viewer"));
  expect(viewers[0]).toMatch(/^[A-Za-z0-9-]{8,64}$/);
  expect(viewers).toEqual([viewers[0], viewers[0]]);
  expect(window.localStorage.getItem("adforge.watcher")).toBe(viewers[0]);
});
