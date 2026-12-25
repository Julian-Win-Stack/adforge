import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { App } from "./App";
import { Chat } from "./Chat";
import type { Attachment, Message } from "./api";

// Ticket #1680: on a touch screen that can share files, Download opens the phone's own share
// menu holding the video file, so the owner can tap Save Video and find the ad in Photos.
// Everywhere else Download stays the plain download link.

const NOW = "2026-12-06T10:00:00Z";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  delete (navigator as { share?: unknown }).share;
  delete (navigator as { canShare?: unknown }).canShare;
  window.history.replaceState(null, "", "/");
});

type Shared = { files?: File[]; title?: string; text?: string; url?: string };

/** A phone: the main pointer is a finger, and the browser shares files unless told not to. */
function phone({
  touch = true,
  canShare = true as boolean | "missing",
  share = (async () => undefined) as (data: Shared) => Promise<void>,
} = {}) {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: touch && query === "(pointer: coarse)",
  }));
  const shared: Shared[] = [];
  if (canShare !== "missing") {
    Object.defineProperty(navigator, "canShare", {
      configurable: true,
      value: (data: Shared) => canShare && (data.files?.length ?? 0) > 0,
    });
  }
  Object.defineProperty(navigator, "share", {
    configurable: true,
    value: (data: Shared) => {
      shared.push(data);
      return share(data);
    },
  });
  return shared;
}

function refusedWith(name: string) {
  return async () => {
    throw new DOMException("refused", name);
  };
}

/** The video's bytes as the server sends them; a test can hold one back. */
function videoServer() {
  const fetched: string[] = [];
  const held = new Map<string, () => void>();
  let holding = false;
  let failing = false;
  async function serve(path: string) {
    fetched.push(path);
    if (failing) throw new TypeError("Failed to fetch");
    if (holding) await new Promise<void>((resolve) => held.set(path, resolve));
    // The page's own Blob, as a browser's fetch gives it.
    const bytes = new Blob([new Uint8Array(1234)], { type: "video/mp4" });
    return { ok: true, status: 200, blob: async () => bytes } as unknown as Response;
  }
  return {
    fetched,
    serve,
    hold: () => (holding = true),
    fail: () => (failing = true),
    release: (path: string) => held.get(path)?.(),
  };
}

function said(role: Message["role"], text: string, attachments: Attachment[] = []) {
  return {
    role,
    text,
    level: "" as const,
    created_at: NOW,
    attachments,
    step: null,
    suggested_note: null,
  };
}

function finishedAd(url: string): Attachment {
  return { position: 1, kind: "video", url, scene: null, version: "", finished_ad: true };
}

async function chatWithAds(urls: string[], videos: ReturnType<typeof videoServer>) {
  const messages: Message[] = [
    said("user", "https://shop.example/mug"),
    ...urls.map((url, index) => said("agent", `Take ${index + 1}.`, [finishedAd(url)])),
  ].map((message, index) => ({ ...message, seq: index + 1 }));
  vi.stubGlobal("fetch", async (url: string) => {
    const address = new URL(url, "http://x");
    if (address.pathname.startsWith("/media/")) return videos.serve(address.pathname);
    if (address.pathname.endsWith("/scenes/")) return Response.json([]);
    const after = Number(address.searchParams.get("after") ?? 0);
    return Response.json(messages.filter((message) => message.seq > after));
  });
  const user = userEvent.setup();
  render(
    <Chat
      sessionId="session-1"
      title="Mug"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );
  await screen.findByRole("region", { name: "Your ads" });
  return user;
}

async function watchPage(videos: ReturnType<typeof videoServer>, seen: string[] = []) {
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (url === "/api/shared/code-1/seen/") seen.push(init!.body as string);
    if (url.split("?")[0] === "/api/shared/code-1/")
      return Response.json({ video: "/shared/code-1/v.mp4", download: { state: "open" } });
    if (url.startsWith("/shared/")) return videos.serve(url);
    return new Response(null, { status: 401 });
  });
  window.history.replaceState(null, "", "/watch/code-1");
  const user = userEvent.setup();
  render(<App />);
  await screen.findByLabelText("Shared video");
  return user;
}

function panel() {
  return within(screen.getByRole("region", { name: "Your ads" }));
}

/** Records whether a click on a link was left to the browser (a download) or taken over. */
function downloads() {
  const left: string[] = [];
  const listen = (event: MouseEvent) => {
    const link = (event.target as Element).closest("a");
    if (link && !event.defaultPrevented) left.push(link.getAttribute("href") ?? "");
  };
  // Runs after React's own handler, which sits on the root.
  window.addEventListener("click", listen);
  return left;
}

function expectOneVideoFile(data: Shared | undefined, name: string) {
  expect(data).toBeDefined();
  expect(Object.keys(data!)).toEqual(["files"]);
  expect(data!.files).toHaveLength(1);
  const file = data!.files![0];
  expect(file).toBeInstanceOf(File);
  expect(file.type).toBe("video/mp4");
  expect(file.name).toBe(name);
  expect(file.size).toBe(1234);
}

test("the Your ads Download shares the newest video's file, fetched before any tap", async () => {
  const shared = phone();
  const videos = videoServer();
  const left = downloads();
  const user = await chatWithAds(["/media/ads/take-1.mp4"], videos);

  await waitFor(() => expect(videos.fetched).toEqual(["/media/ads/take-1.mp4"]));
  await user.click(panel().getByRole("link", { name: "Download" }));

  await waitFor(() => expect(shared).toHaveLength(1));
  expectOneVideoFile(shared[0], "take-1.mp4");
  expect(left).toEqual([]);
  expect(videos.fetched).toHaveLength(1);
  expect(panel().getByRole("link", { name: "Download" })).toBeTruthy();
});

test("an Earlier versions row fetches its video only on the first tap, then shares it", async () => {
  const shared = phone();
  const videos = videoServer();
  const left = downloads();
  const user = await chatWithAds(["/media/first.mp4", "/media/second.mp4"], videos);
  await waitFor(() => expect(videos.fetched).toEqual(["/media/second.mp4"]));

  await user.click(panel().getByRole("button", { name: "Earlier versions" }));
  const row = within(panel().getByRole("list", { name: "Earlier versions" }));
  expect(videos.fetched).toEqual(["/media/second.mp4"]);
  await user.click(row.getByRole("link", { name: "Download version 1" }));

  await waitFor(() => expect(shared).toHaveLength(1));
  expectOneVideoFile(shared[0], "first.mp4");
  expect(videos.fetched).toEqual(["/media/second.mp4", "/media/first.mp4"]);
  expect(left).toEqual([]);
});

test("the shared-video page's Download shares video.mp4, fetched before any tap", async () => {
  const shared = phone();
  const videos = videoServer();
  const left = downloads();
  const user = await watchPage(videos);

  await waitFor(() => expect(videos.fetched).toEqual(["/shared/code-1/v.mp4"]));
  await user.click(screen.getByRole("link", { name: "Download" }));

  await waitFor(() => expect(shared).toHaveLength(1));
  expectOneVideoFile(shared[0], "video.mp4");
  expect(left).toEqual([]);
});

test.each([
  ["a share menu that finished", {}, 1],
  ["a share menu only closed", { share: refusedWith("AbortError") }, 0],
  ["a share that failed and fell back to the link", { share: refusedWith("DataError") }, 1],
  ["the plain link", { touch: false }, 1],
])("the shared-video page counts downloads: %s", async (_, setup, times) => {
  phone(setup);
  const videos = videoServer();
  const seen: string[] = [];
  const user = await watchPage(videos, seen);
  if (!("touch" in setup)) await waitFor(() => expect(videos.fetched).toHaveLength(1));
  await act(() => Promise.resolve());

  await user.click(screen.getByRole("link", { name: "Download" }));
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
  // Leaving the page sends what waits.
  window.dispatchEvent(new Event("pagehide"));

  const rows = seen.flatMap((body) => (JSON.parse(body) as { rows: { download?: string }[] }).rows);
  expect(rows.map((row) => row.download).filter(Boolean)).toEqual(
    Array(times).fill("/shared/code-1/v.mp4"),
  );
});

test("tapped before the file is ready, Download is busy, then shares once it arrives", async () => {
  const shared = phone();
  const videos = videoServer();
  videos.hold();
  const user = await chatWithAds(["/media/take.mp4"], videos);
  await waitFor(() => expect(videos.fetched).toEqual(["/media/take.mp4"]));

  await user.click(panel().getByRole("link", { name: "Download" }));
  const busy = panel().getByRole("link", { name: "Getting the video…" });
  expect(busy.getAttribute("aria-disabled")).toBe("true");
  await user.click(busy);
  expect(shared).toEqual([]);

  act(() => videos.release("/media/take.mp4"));

  await waitFor(() => expect(shared).toHaveLength(1));
  expectOneVideoFile(shared[0], "take.mp4");
  expect(await panel().findByRole("link", { name: "Download" })).toBeTruthy();
});

test("a share refused for a tap gone stale becomes Save video, and the next tap shares at once", async () => {
  let refuse = true;
  const shared = phone({
    share: async () => {
      if (refuse) {
        refuse = false;
        throw new DOMException("too late", "NotAllowedError");
      }
    },
  });
  const videos = videoServer();
  videos.hold();
  const user = await chatWithAds(["/media/take.mp4"], videos);
  await waitFor(() => expect(videos.fetched).toHaveLength(1));

  await user.click(panel().getByRole("link", { name: "Download" }));
  act(() => videos.release("/media/take.mp4"));

  const save = await panel().findByRole("link", { name: "Save video" });
  await user.click(save);

  await waitFor(() => expect(shared).toHaveLength(2));
  expectOneVideoFile(shared[1], "take.mp4");
  expect(videos.fetched).toHaveLength(1);
  expect(await panel().findByRole("link", { name: "Download" })).toBeTruthy();
});

test("closing the share menu does nothing more: no error, no download", async () => {
  const shared = phone({
    share: async () => {
      throw new DOMException("closed", "AbortError");
    },
  });
  const videos = videoServer();
  const left = downloads();
  const user = await chatWithAds(["/media/take.mp4"], videos);
  await waitFor(() => expect(videos.fetched).toHaveLength(1));

  const download = panel().getByRole("link", { name: "Download" });
  await user.click(download);

  await waitFor(() => expect(shared).toHaveLength(1));
  expect(left).toEqual([]);
  expect(screen.queryByRole("alert")).toBeNull();
  expect(panel().getByRole("link", { name: "Download" })).toBe(download);
});

test("a share that fails another way falls back to downloading the same address", async () => {
  phone({
    share: async () => {
      throw new DOMException("broken", "DataError");
    },
  });
  const videos = videoServer();
  const left = downloads();
  const user = await chatWithAds(["/media/take.mp4"], videos);
  await waitFor(() => expect(videos.fetched).toHaveLength(1));

  await user.click(panel().getByRole("link", { name: "Download" }));

  await waitFor(() => expect(left).toEqual(["/media/take.mp4"]));
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a share refused on a file already here falls back to downloading the same address", async () => {
  const shared = phone({
    share: async () => {
      throw new DOMException("not now", "NotAllowedError");
    },
  });
  const videos = videoServer();
  const left = downloads();
  const user = await chatWithAds(["/media/take.mp4"], videos);
  await waitFor(() => expect(videos.fetched).toHaveLength(1));
  await act(() => Promise.resolve());

  await user.click(panel().getByRole("link", { name: "Download" }));

  await waitFor(() => expect(left).toEqual(["/media/take.mp4"]));
  expect(shared).toHaveLength(1);
  expect(panel().getByRole("link", { name: "Download" })).toBeTruthy();
});

test("a failed fetch falls back to downloading the same address", async () => {
  const shared = phone();
  const videos = videoServer();
  videos.fail();
  const left = downloads();
  const user = await watchPage(videos);
  await waitFor(() => expect(videos.fetched).toHaveLength(1));

  await user.click(screen.getByRole("link", { name: "Download" }));

  await waitFor(() => expect(left).toEqual(["/shared/code-1/v.mp4"]));
  expect(shared).toEqual([]);
});

test.each([
  ["a laptop", { touch: false }],
  ["a phone without canShare", { canShare: "missing" as const }],
  ["a phone that can't share files", { canShare: false }],
])("on %s Download is today's link and nothing is fetched", async (_, setup) => {
  const shared = phone(setup);
  const videos = videoServer();
  const left = downloads();
  const user = await chatWithAds(["/media/take.mp4"], videos);

  const download = panel().getByRole("link", { name: "Download" });
  expect(download.getAttribute("href")).toBe("/media/take.mp4");
  expect(download.hasAttribute("download")).toBe(true);
  expect(download.hasAttribute("aria-disabled")).toBe(false);
  await user.click(download);

  expect(left).toEqual(["/media/take.mp4"]);
  expect(shared).toEqual([]);
  expect(videos.fetched).toEqual([]);
});
