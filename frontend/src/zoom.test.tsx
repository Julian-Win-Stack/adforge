// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";

/** A window whose width a test changes, as zooming in and out does. */
let resizeTo: (width: number) => void;
let staff = false;
let touch = false;
/** The ad's message is on the server. */
let adMade = true;
/** The second chat's messages wait for this. */
let secondChat: Promise<void> | null = null;

beforeEach(() => {
  let width = 1352;
  staff = false;
  touch = false;
  adMade = true;
  secondChat = null;
  const lists = new Set<{ matches: boolean; tell: () => void }>();
  const fits = (query: string) => {
    if (query === "(pointer: coarse)") return touch;
    const most = /max-width: ([\d.]+)px/.exec(query);
    return most !== null && width <= Number(most[1]);
  };
  vi.stubGlobal("matchMedia", (query: string) => {
    const listeners = new Set<() => void>();
    const list = {
      get matches() {
        return fits(query);
      },
      tell: () => listeners.forEach((listener) => listener()),
      addEventListener: (_: string, listener: () => void) => listeners.add(listener),
      removeEventListener: (_: string, listener: () => void) => listeners.delete(listener),
    };
    lists.add(list);
    return list;
  });
  resizeTo = (next) =>
    act(() => {
      width = next;
      lists.forEach((list) => list.tell());
    });
  Element.prototype.scrollTo = () => {};
  vi.stubGlobal("fetch", async (url: string) => {
    if (url.endsWith("/me/"))
      return Response.json({ email: "owner@shop.example", is_staff: staff, has_password: true });
    if (url.includes("/second/messages/")) await secondChat;
    if (url.includes("/messages/") && !/after=[1-9]/.test(url) && adMade)
      return Response.json([
        {
          seq: 1,
          role: "agent",
          level: "",
          text: "Ad 1 is ready.",
          created_at: "2026-12-15T10:00:00Z",
          attachments: [
            { position: 1, kind: "video", url: "/ad.mp4", scene: null, ad: 1, finished_ad: true },
          ],
          step: null,
          suggested_note: null,
        },
      ]);
    if (url.endsWith("/sessions/"))
      return Response.json([
        { id: "mug", name: "Mug ad", folder: null, created_at: "2026-12-15T10:00:00Z" },
        { id: "second", name: "Second ad", folder: null, created_at: "2026-12-15T10:00:00Z" },
      ]);
    if (url.endsWith("/notes/")) return Response.json({ text: "", status: "", updated_at: null });
    return Response.json([]);
  });
});

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
});

async function openChat() {
  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: "Mug ad" }));
}

async function openMugAd(isStaff = false) {
  staff = isStaff;
  await openChat();
  await screen.findByRole("region", { name: "Your ads" });
}

const pill = () => screen.findByRole("button", { name: /^Your ads/ });
const rememberNotes = () => localStorage.setItem("adforge.staffNotesOpen", "1");

const ads = () => screen.queryByRole("region", { name: "Your ads" }) !== null;
const notes = () => screen.queryByRole("region", { name: "My notes" }) !== null;
const list = () => screen.queryByRole("button", { name: "Show chats" }) === null;

test("zooming in keeps the chat on screen, and zooming out puts everything back", async () => {
  await openMugAd();
  expect([list(), ads()]).toEqual([true, true]);

  resizeTo(1081); // 125%
  expect([list(), ads()]).toEqual([true, true]);

  resizeTo(901); // 150%: the chat list makes room
  expect([list(), ads()]).toEqual([false, true]);

  resizeTo(676); // 200%: only the chat
  expect([list(), ads()]).toEqual([false, false]);

  resizeTo(901);
  expect([list(), ads()]).toEqual([false, true]);
  resizeTo(1352);
  expect([list(), ads()]).toEqual([true, true]);
});

test("the folded chat list opens over the chat, and comes back once the ads are closed", async () => {
  await openMugAd();
  resizeTo(901);
  fireEvent.click(screen.getByRole("button", { name: "Show chats" }));
  expect([list(), ads()]).toEqual([true, true]);
  fireEvent.click(document.querySelector(".backdrop")!);
  expect(list()).toBe(false);

  fireEvent.click(screen.getByRole("button", { name: "Close your ads" }));
  expect([list(), ads()]).toEqual([true, false]);
});

test("ads closed while zoomed in stay closed after zooming out", async () => {
  await openMugAd();
  resizeTo(676);
  fireEvent.click(screen.getByRole("button", { name: /^Your ads/ }));
  expect(ads()).toBe(true);
  fireEvent.click(screen.getByRole("button", { name: "Close your ads" }));
  resizeTo(1352);
  expect(ads()).toBe(false);
});

test("with notes and ads both open, zooming in leaves room for the chat", async () => {
  await openMugAd(true);
  fireEvent.click(screen.getByRole("button", { name: "My notes" }));
  expect([ads(), notes()]).toEqual([true, true]);
  resizeTo(1081);
  expect([ads(), notes()]).toEqual([true, false]);
  resizeTo(676);
  expect([ads(), notes()]).toEqual([false, false]);
  resizeTo(1352);
  expect([ads(), notes()]).toEqual([true, true]);
});

test("turning a phone, or leaving a fullscreen video at 200%, keeps the ads open", async () => {
  await openMugAd();
  touch = true;
  resizeTo(390);
  expect(ads()).toBe(true);
  touch = false;

  // The fullscreen element is already gone when the page narrows again.
  const fullscreen = (element: Element | null) =>
    Object.defineProperty(document, "fullscreenElement", { value: element, configurable: true });
  fullscreen(document.body);
  resizeTo(1352);
  fullscreen(null);
  resizeTo(676);
  expect(ads()).toBe(true);
});

test("an ad that finishes at 200% waits off the chat until there is room", async () => {
  adMade = false;
  await openChat();
  resizeTo(676);
  adMade = true;
  await screen.findByRole("button", { name: /^Your ads/ }, { timeout: 5000 });
  expect(ads()).toBe(false);
  resizeTo(1352);
  expect(ads()).toBe(true);
}, 10_000);

test("a chat opened at 200% shows its ads and notes after zooming out", async () => {
  staff = true;
  rememberNotes();
  resizeTo(676);
  await openChat();
  await pill();
  expect([ads(), notes()]).toEqual([false, false]);

  // The app hiding the notes for the ads doesn't shut them for good.
  fireEvent.click(await pill());
  expect([ads(), notes()]).toEqual([true, false]);
  resizeTo(1352);
  expect([ads(), notes()]).toEqual([true, true]);
  expect(localStorage.getItem("adforge.staffNotesOpen")).toBe("1");
});

test("opening a chat at 125% leaves open notes in the one place there is", async () => {
  staff = true;
  rememberNotes();
  resizeTo(1081);
  await openChat();
  await pill();
  expect([ads(), notes()]).toEqual([false, true]);
});

test("going from chat to chat at 150% keeps the list folded while the next one loads", async () => {
  await openMugAd();
  resizeTo(901);
  let arrive = () => {};
  secondChat = new Promise((resolve) => (arrive = resolve));
  fireEvent.click(screen.getByRole("button", { name: "Show chats" }));
  fireEvent.click(screen.getByRole("button", { name: "Second ad" }));
  expect([list(), ads()]).toEqual([false, false]);
  arrive();
  await screen.findByRole("region", { name: "Your ads" });
  expect(list()).toBe(false);
});
