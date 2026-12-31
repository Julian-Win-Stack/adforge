// The To send page with a list that answers slower than the page asks. On Dec 30 2026 the list
// took 2.6 s with 195 rows, the page asked every 2 s and showed only the newest question's
// answer: it froze on "Writing this email..." and showed old words after a save.
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { DraftRow } from "./outreachApi";
import { ToSendDialog } from "./ToSend";

/** How long the list takes to answer. */
let answerMs: number;
/** The rows the server holds when a question arrives. */
let serverRows: () => DraftRow[];
let listAsked: number;
let saved: string[];
/** What each save said it started from. */
let savedFrom: { shown: string; basis?: string }[];

const row = (over: Partial<DraftRow> = {}): DraftRow => ({
  id: "draft-7",
  kind: "video_ready",
  thread: 4,
  shop: "Oakridge Boards",
  open_url: "https://mail.example/thread",
  goes_out_on: "Instantly",
  said: null,
  chats: [],
  draft: 7,
  text: "Hi Tom,\n\nOld words.",
  writing: false,
  edited: false,
  waited: null,
  old_words: [],
  notes: [],
  problem: "",
  being_changed: "",
  sending: false,
  send_problem: "",
  may_have_gone: false,
  ...{ known: null, page: null },
  ...over,
});

beforeEach(() => {
  vi.useFakeTimers();
  listAsked = 0;
  saved = [];
  savedFrom = [];
  vi.stubGlobal("fetch", (url: string | URL | Request, options?: RequestInit) => {
    const path = String(url instanceof Request ? url.url : url);
    if (options?.method === "PUT") {
      const { text, shown, basis } = JSON.parse(String(options.body)) as Record<string, string>;
      saved.push(text);
      savedFrom.push({ shown, basis });
      return Promise.resolve(Response.json({ basis: "after the save" }));
    }
    if (!path.endsWith("/api/outreach/to-send/")) return Promise.resolve(Response.json({}));
    listAsked += 1;
    const rows = serverRows();
    return new Promise((resolve, reject) => {
      options?.signal?.addEventListener("abort", () => reject(new Error("aborted")));
      setTimeout(() => resolve(Response.json({ rows, wrong_links: [] })), answerMs);
    });
  });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function open() {
  render(
    <ToSendDialog
      onClose={() => {}}
      onConnections={() => {}}
      onOpenChat={() => {}}
      onSent={() => {}}
      onStartAd={() => {}}
      onUseForEvery={() => {}}
    />,
  );
}

const pass = (ms: number) => act(() => vi.advanceTimersByTimeAsync(ms));

test("a list slower than the page asks still shows the draft once it is written", async () => {
  answerMs = 2600;
  const opened = Date.now();
  serverRows = () =>
    Date.now() - opened < 20_000
      ? [row({ writing: true, text: "" })]
      : [row({ text: "Hi Tom,\n\nNew words." })];
  open();
  await pass(3000);
  expect(screen.getByText("Writing this email...")).toBeTruthy();
  expect(screen.getByText("Writing 1 draft. This page updates by itself.")).toBeTruthy();
  await pass(30_000);
  expect(screen.queryByText("Writing this email...")).toBeNull();
  expect(screen.getByText(/New words\./)).toBeTruthy();
  expect(screen.queryByText(/This page updates by itself/)).toBeNull();
});

test("a list that takes longer than the slow asking still loads", async () => {
  answerMs = 11_000;
  serverRows = () => [row()];
  open();
  await pass(12_000);
  expect(screen.queryByText("Getting your drafts...")).toBeNull();
  expect(screen.getByText(/Old words\./)).toBeTruthy();
});

test("it never asks for the list while the list is still on its way", async () => {
  answerMs = 2600;
  serverRows = () => [row({ writing: true, text: "" })];
  open();
  // A second at a time: the page takes in each answer before the clock goes on.
  for (let second = 0; second < 60; second += 1) await pass(1000);
  // Every 2 s would be 30; each answer takes 2.6 s, so every second tick asks.
  expect(listAsked).toBeLessThanOrEqual(16);
  expect(listAsked).toBeGreaterThanOrEqual(13);
});

test("saved words show at once, and an answer the save overtook never shows the old ones", async () => {
  answerMs = 2600;
  let kept = "Hi Tom,\n\nOld words.";
  serverRows = () => [row({ text: kept, edited: kept.includes("My own") })];
  open();
  await pass(3000);
  fireEvent.click(screen.getByRole("button", { name: "Edit" }));
  fireEvent.change(screen.getByLabelText("Email to Oakridge Boards"), {
    target: { value: "Hi Tom,\n\nMy own words.  " },
  });
  // The page's next question leaves while he presses Save: its answer still has the old words.
  await pass(9_500 - 3000 + 600);
  expect(listAsked).toBe(2);
  kept = "Hi Tom,\n\nMy own words.";
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await vi.advanceTimersByTimeAsync(0);
  });
  expect(saved).toEqual(["Hi Tom,\n\nMy own words.  "]);
  expect(screen.queryByLabelText("Email to Oakridge Boards")).toBeNull();
  expect(screen.getByText(/My own words\./)).toBeTruthy();
  // He can send them right away.
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Send" }).disabled).toBe(false);
  // Or change them again, from what they are for now.
  fireEvent.click(screen.getByRole("button", { name: "Edit" }));
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await vi.advanceTimersByTimeAsync(0);
  });
  expect(savedFrom[1].basis).toBe("after the save");
  await pass(2600); // the overtaken answer lands
  expect(screen.getByText(/My own words\./)).toBeTruthy();
  expect(screen.queryByText(/Old words\./)).toBeNull();
  await pass(3000); // the question after the save lands
  expect(listAsked).toBe(3);
  expect(screen.getByText(/My own words\./)).toBeTruthy();
});

test("he can edit a draft that waits to be written again, and hands back what it was for", async () => {
  answerMs = 0;
  serverRows = () => [row({ writing: true, basis: "ads 1" })];
  open();
  await pass(10);
  // He reads the words it has while other ones are written, and is told he can change them.
  expect(
    screen.getByText("Writing this email again. Edit it now and your words stay."),
  ).toBeTruthy();
  expect(screen.getByText(/Old words\./)).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Edit" }));
  // It is written meanwhile, and its ads changed too: what he started from is what counts.
  serverRows = () => [row({ text: "New words.", basis: "ads 2" })];
  await pass(2000);
  const box = screen.getByLabelText<HTMLTextAreaElement>("Email to Oakridge Boards");
  expect(box.value).toBe("Hi Tom,\n\nOld words.");
  fireEvent.change(box, { target: { value: "Mine" } });
  fireEvent.click(screen.getByRole("button", { name: "Save" }));
  await pass(10);
  expect(savedFrom).toEqual([{ shown: "Hi Tom,\n\nOld words.", basis: "ads 1" }]);
});

test("a draft with no words yet can't be edited", async () => {
  answerMs = 0;
  serverRows = () => [row({ writing: true, text: "" })];
  open();
  await pass(10);
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Edit" }).disabled).toBe(true);
});

test("a list that never answers is given up on, and the next one shows", async () => {
  answerMs = 10 * 60_000;
  serverRows = () => [row()];
  open();
  await pass(5000);
  answerMs = 100;
  await pass(41_000);
  expect(screen.getByText(/Old words\./)).toBeTruthy();
  expect(screen.queryByText("Couldn't load To send.")).toBeNull();
});

test("a draft being written for a new video or a newer email can't be edited", async () => {
  answerMs = 0;
  serverRows = () => [row({ writing: true, may_edit: false })];
  open();
  await pass(10);
  expect(screen.getByText("Writing this email...")).toBeTruthy();
  expect(screen.queryByText(/Old words\./)).toBeNull();
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Edit" }).disabled).toBe(true);
});

test("the line counts the drafts that are done", async () => {
  answerMs = 0;
  let left = 3;
  serverRows = () =>
    [1, 2, 3].map((n) => row({ id: `draft-${n}`, draft: n, thread: n, writing: n <= left }));
  open();
  await pass(10);
  expect(screen.getByText("Writing 3 drafts. This page updates by itself.")).toBeTruthy();
  left = 1;
  await pass(2100);
  expect(screen.getByText("Writing 3 drafts, 2 done. This page updates by itself.")).toBeTruthy();
});
