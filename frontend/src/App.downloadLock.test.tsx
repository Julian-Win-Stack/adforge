import {
  act,
  cleanup,
  createEvent,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import type { FreeAdsLimit, ShopOffer } from "./api";

// The download lock in the app (spec #2083): while the server says the account may not
// download, Download looks the same, holds no address, and a press opens the offer.

const NOW = "2026-12-24T10:00:00Z";

const OFFER: ShopOffer = {
  kind: "card",
  founder_note: "",
  video: null,
  lines: ["Unlimited video ads", "Then $20"],
  note: "",
  button_note: "",
  button: "Add your card",
  small_print: "",
  terms_url: "/terms",
};

const USED = { left: 0, free_left: 0, asked: false, paused: false, free_ads: 1, month: null };
const LOCKED: FreeAdsLimit = { ...USED, download_open: false, offer: OFFER };
const OPEN: FreeAdsLimit = { ...USED, download_open: true, offer: null };

const ad = (url: string) => ({
  ad: 1,
  kind: "video",
  position: 1,
  scene: null,
  url,
  finished_ad: true,
});
const clip = { ...ad("/media/clip.mp4"), scene: 1, finished_ad: false };

/** A file as the server gives it with the preview mark on: a finished ad is its preview copy while
 * the account may not download. */
const shownTo = (limit: FreeAdsLimit | null) => (file: typeof clip | ReturnType<typeof ad>) =>
  file.finished_ad && limit?.download_open === false
    ? { ...file, url: file.url.replace("/media/", "/media/previews/") }
    : file;

/** The app open on a chat with two versions of an ad and a scene clip. The card check answers
 * `afterCheck`, as do the polls from then on. */
async function openChat({
  limit = LOCKED as FreeAdsLimit | null,
  afterCheck = LOCKED as FreeAdsLimit | null,
  isStaff = false,
} = {}) {
  const seen: Record<string, unknown>[] = [];
  let now = limit;
  const messages = [clip, ad("/media/ad-1.mp4"), ad("/media/ad-2.mp4")].map((file, index) => ({
    seq: index + 1,
    role: "agent",
    level: "",
    text: `File ${index + 1}.`,
    created_at: NOW,
    attachments: [file],
    step: null,
    suggested_note: null,
    ad: 1,
  }));
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const { pathname, searchParams } = new URL(url, "http://test");
    if (pathname === "/api/auth/me/") {
      return Response.json({
        email: "owner@shop.test",
        is_staff: isStaff,
        ad_limit: limit,
        records_activity: true,
      });
    }
    if (pathname === "/api/seen/") {
      seen.push(...JSON.parse(String(init?.body)).rows);
      return new Response(null, { status: 204 });
    }
    if (pathname === "/api/auth/card/check/") {
      now = afterCheck;
      return Response.json({ saved_line: "Your card is saved.", ad_limit: afterCheck });
    }
    if (pathname === "/api/sessions/") {
      return Response.json([
        { id: "session-1", name: "Mug", created_at: NOW, folder: null, owner_email: null },
      ]);
    }
    if (pathname.startsWith("/media/")) {
      const bytes = new Blob([new Uint8Array(12)], { type: "video/mp4" });
      return { ok: true, status: 200, blob: async () => bytes } as unknown as Response;
    }
    if (pathname === "/api/sessions/session-1/messages/") {
      const after = Number(searchParams.get("after") ?? 0);
      return Response.json(
        messages
          .filter((one) => one.seq > after)
          .map((one) => ({ ...one, attachments: one.attachments.map(shownTo(now)) })),
        now ? { headers: { "X-Ad-Limit": JSON.stringify(now) } } : {},
      );
    }
    return Response.json([]);
  });
  render(<App />);
  await screen.findByRole("region", { name: "Your ads" });
  await act(async () => {});
  return { seen };
}

function panel() {
  return within(screen.getByRole("region", { name: "Your ads" }));
}

function pricing() {
  return screen.queryByRole("dialog", { name: /to download this ad$/ });
}

/** A phone that can share files; answers what was shared. */
function phone() {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query === "(pointer: coarse)" }));
  const share = vi.fn(async () => undefined);
  Object.defineProperty(navigator, "canShare", { configurable: true, value: () => true });
  Object.defineProperty(navigator, "share", { configurable: true, value: share });
  return share;
}

/** Whether a right-click on the video shows the browser's own menu. */
function menuShows(video: HTMLElement) {
  const event = createEvent.contextMenu(video);
  fireEvent(video, event);
  return !event.defaultPrevented;
}

beforeEach(() => {
  window.history.replaceState(null, "", "/chats/session-1");
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  delete (navigator as { share?: unknown }).share;
  delete (navigator as { canShare?: unknown }).canShare;
});

test("locked, Download on the newest and on an earlier version only opens the offer", async () => {
  const share = phone();
  await openChat();
  await userEvent.click(panel().getByRole("button", { name: "Earlier versions" }));

  for (const name of ["Download", "Download version 1"]) {
    expect(panel().queryByRole("link", { name })).toBeNull();
    await userEvent.click(panel().getByRole("button", { name }));
    expect(within(pricing()!).getByRole("button", { name: "Add your card" })).toBeTruthy();
    await userEvent.click(within(pricing()!).getByRole("button", { name: "Close" }));
  }

  expect(share).not.toHaveBeenCalled();
  expect(document.querySelector("a[download], a[href*='/media/ad']")).toBeNull();
});

test("a failed charge opens the box to retry it", async () => {
  await openChat({
    limit: { ...LOCKED, offer: { ...OFFER, kind: "retry", button: "Pay $20" } },
  });

  await userEvent.click(panel().getByRole("button", { name: "Download" }));

  expect(within(pricing()!).getByRole("button", { name: "Pay $20" })).toBeTruthy();
});

test("locked, no player has the browser's save menus", async () => {
  await openChat();
  await userEvent.click(panel().getByRole("button", { name: "Mark a fix" }));

  for (const name of ["Your ad's video", "Video the agent made", "Video to mark"]) {
    const video = screen.getByLabelText(name);
    expect(video.getAttribute("controlslist"), name).toBe("nodownload");
    expect(menuShows(video), name).toBe(false);
  }
});

test.each([
  ["a card on file", OPEN, false],
  ["staff", null, true],
  ["a server from before the lock", { ...USED, offer: OFFER }, false],
])("open (%s), Download and the browser's menus are as they were", async (_, limit, isStaff) => {
  await openChat({ limit, isStaff });

  expect(panel().getByRole("link", { name: "Download" }).getAttribute("href")).toBe(
    "/media/ad-2.mp4",
  );
  const video = panel().getByLabelText("Your ad's video");
  expect(video.getAttribute("controlslist")).toBeNull();
  expect(menuShows(video)).toBe(true);
});

test("back from Stripe with the card saved, Download works without a reload", async () => {
  window.history.replaceState(null, "", "/chats/session-1?card=saved");
  await openChat({ afterCheck: OPEN });

  // The clean video's, though the chat first came with the preview copy's address.
  const download = await panel().findByRole("link", { name: "Download" });
  expect(download.getAttribute("href")).toBe("/media/ad-2.mp4");
  expect(panel().getByLabelText("Your ad's video").getAttribute("data-video")).toBe(
    "/media/ad-2.mp4",
  );
  expect(panel().queryByRole("button", { name: "Download" })).toBeNull();
});

test("the offer seen this way is recorded as on Download", async () => {
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      seen: IntersectionObserverCallback;
      constructor(seen: IntersectionObserverCallback) {
        this.seen = seen;
      }
      observe(target: Element) {
        this.seen(
          [{ isIntersecting: true, intersectionRatio: 1, target } as IntersectionObserverEntry],
          this as unknown as IntersectionObserver,
        );
      }
      unobserve() {}
      disconnect() {}
    },
  );
  const { seen } = await openChat();

  await userEvent.click(panel().getByRole("button", { name: "Download" }));
  await act(async () => {
    window.dispatchEvent(new Event("pagehide"));
  });

  expect(seen.filter((row) => row.kind === "offer_seen")).toMatchObject([{ where: "download" }]);
});
