import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import type { FreeAdsLimit, ShopOffer } from "./api";

// The founding offer right after a shop downloads an ad it has watched: the Pricing window
// opens by itself, once per ad on each page load.

const NOW = "2026-12-22T10:00:00Z";

const OFFER: ShopOffer = {
  kind: "card",
  lines: ["Unlimited video ads", "Then $20 a month"],
  note: "",
  button_note: "",
  button: "Add your card",
  small_print: "",
  terms_url: "/terms",
};

function used(offer: ShopOffer | null): FreeAdsLimit {
  return { left: 0, free_left: 0, asked: false, paused: false, free_ads: 1, month: null, offer };
}

/** The app open on a shop's chat with these ads finished; the server says it already
 * recorded the shop watching `watched`. */
async function openChat({
  ads = [1],
  watched = [] as number[],
  offer = OFFER as ShopOffer | null,
  versions = 1,
} = {}) {
  const seen: Record<string, unknown>[] = [];
  const made = ads.flatMap((ad) => Array.from({ length: versions }, () => ad));
  const messages = made.map((ad, index) => ({
    seq: index + 1,
    role: "agent",
    level: "",
    text: `Ad ${ad} is ready.`,
    created_at: NOW,
    attachments: [
      { ad, kind: "video", position: 1, scene: null, url: `/media/ad${ad}-${index}.mp4` },
    ],
    step: null,
    suggested_note: null,
    ad,
  }));
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const { pathname, searchParams } = new URL(url, "http://test");
    if (pathname === "/api/auth/me/") {
      return Response.json({
        email: "owner@shop.test",
        is_staff: false,
        ad_limit: used(offer),
        records_activity: true,
      });
    }
    if (pathname === "/api/seen/") {
      seen.push(...JSON.parse(String(init?.body)).rows);
      return new Response(null, { status: 204 });
    }
    if (pathname === "/api/sessions/") {
      return Response.json([
        { id: "session-1", name: "Mug", created_at: NOW, folder: null, owner_email: null },
        { id: "session-2", name: "Lamp", created_at: NOW, folder: null, owner_email: null },
      ]);
    }
    if (pathname.endsWith("/post-question/")) return Response.json({ ads: [], watched });
    if (pathname.startsWith("/media/")) {
      const bytes = new Blob([new Uint8Array(12)], { type: "video/mp4" });
      return { ok: true, status: 200, blob: async () => bytes } as unknown as Response;
    }
    if (pathname === "/api/sessions/session-1/messages/") {
      const after = Number(searchParams.get("after") ?? 0);
      return Response.json(
        messages.filter((one) => one.seq > after),
        { headers: { "X-Ad-Limit": JSON.stringify(used(offer)) } },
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

/** Plays the panel's 20-second video to `at`. */
function playTo(at: number) {
  const video = panel().getByLabelText(/video$/) as HTMLVideoElement;
  Object.defineProperty(video, "duration", { configurable: true, value: 20 });
  Object.defineProperty(video, "currentTime", { configurable: true, value: at });
  fireEvent.timeUpdate(video);
}

async function download() {
  await userEvent.click(panel().getByRole("link", { name: "Download" }));
}

function offerWindow() {
  return screen.queryByRole("dialog", { name: "Pricing" });
}

/** A phone whose share menu ends as `share` does. */
function phone(share: () => Promise<void>) {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query === "(pointer: coarse)" }));
  const asked = vi.fn(share);
  Object.defineProperty(navigator, "canShare", { configurable: true, value: () => true });
  Object.defineProperty(navigator, "share", { configurable: true, value: asked });
  return asked;
}

const stay = (event: MouseEvent) => event.preventDefault();

beforeEach(() => {
  window.history.replaceState(null, "", "/chats/session-1");
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  window.addEventListener("click", stay);
});

afterEach(() => {
  cleanup();
  window.removeEventListener("click", stay);
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  delete (navigator as { share?: unknown }).share;
  delete (navigator as { canShare?: unknown }).canShare;
});

test("downloading an ad watched on this page opens the offer, once per ad", async () => {
  await openChat({ ads: [1, 2] });
  playTo(10);
  expect(offerWindow()).toBeNull();

  await download();
  expect(within(offerWindow()!).getByText("You have used your free ad.")).toBeTruthy();
  expect(within(offerWindow()!).getByRole("button", { name: "Add your card" })).toBeTruthy();

  await userEvent.click(within(offerWindow()!).getByRole("button", { name: "Close" }));
  await download();
  expect(offerWindow()).toBeNull();

  await userEvent.click(panel().getByRole("tab", { name: "Ad 1" }));
  playTo(20);
  await download();
  expect(offerWindow()).toBeTruthy();
});

test("a play of the ad's saved copy counts as watched", async () => {
  await openChat();
  const video = panel().getByLabelText(/video$/) as HTMLVideoElement;
  video.src = "blob:http://test/saved-copy";
  playTo(20);

  await download();

  expect(offerWindow()).toBeTruthy();
});

test("an ad watched before opening another chat still counts after coming back", async () => {
  await openChat();
  playTo(10);

  await userEvent.click(screen.getByText("Lamp"));
  expect(screen.queryByRole("region", { name: "Your ads" })).toBeNull();
  await userEvent.click(screen.getByText("Mug"));
  await screen.findByRole("region", { name: "Your ads" });
  await download();

  expect(offerWindow()).toBeTruthy();
});

test("downloading an earlier version of a watched ad opens the offer", async () => {
  await openChat({ watched: [1], versions: 2 });

  await userEvent.click(panel().getByRole("button", { name: "Earlier versions" }));
  await userEvent.click(panel().getByRole("link", { name: "Download version 1" }));

  expect(offerWindow()).toBeTruthy();
});

test("the offer seen this way is recorded as after a download", async () => {
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      constructor(private readonly tell: (entries: unknown[]) => void) {}
      observe() {
        this.tell([{ isIntersecting: true, intersectionRatio: 1 }]);
      }
      unobserve() {}
      disconnect() {}
    },
  );
  const { seen } = await openChat({ watched: [1] });

  await download();
  // Leaving the page sends what waits.
  window.dispatchEvent(new Event("pagehide"));

  await waitFor(() =>
    expect(seen.filter(({ kind }) => kind === "offer_seen")).toEqual([
      expect.objectContaining({ where: "download", session: "session-1" }),
    ]),
  );
});

test("downloading an ad not watched yet opens nothing", async () => {
  await openChat();
  playTo(9);

  await download();

  expect(offerWindow()).toBeNull();
});

test("a play the server recorded on an earlier visit counts as watched", async () => {
  await openChat({ watched: [1] });

  await download();

  expect(offerWindow()).toBeTruthy();
});

test("on a phone the offer waits for the share menu to save the video", async () => {
  let save = () => {};
  const share = phone(() => new Promise((resolve) => (save = resolve)));
  await openChat({ watched: [1] });

  await download();
  await waitFor(() => expect(share).toHaveBeenCalledOnce());
  expect(offerWindow()).toBeNull();

  await act(async () => save());
  expect(offerWindow()).toBeTruthy();
});

test("an ad watched while the phone saves it counts", async () => {
  let save = () => {};
  const share = phone(() => new Promise((resolve) => (save = resolve)));
  await openChat();

  await download();
  await waitFor(() => expect(share).toHaveBeenCalledOnce());
  playTo(10);
  await act(async () => save());

  expect(offerWindow()).toBeTruthy();
});

test("a share that breaks falls back to the plain download, which opens the offer", async () => {
  phone(async () => {
    throw new DOMException("broken", "DataError");
  });
  await openChat({ watched: [1] });

  await download();

  await waitFor(() => expect(offerWindow()).toBeTruthy());
});

test("closing the phone's share menu without saving opens nothing", async () => {
  const share = phone(async () => {
    throw new DOMException("closed", "AbortError");
  });
  await openChat({ watched: [1] });

  await download();
  await waitFor(() => expect(share).toHaveBeenCalledOnce());
  await act(async () => {});

  expect(offerWindow()).toBeNull();
});

test.each([
  ["no offer", null],
  ["a failed charge to retry", { ...OFFER, kind: "retry" as const }],
])("an account with %s sees nothing after a download", async (_, offer) => {
  await openChat({ watched: [1], offer });

  await download();

  expect(offerWindow()).toBeNull();
});
