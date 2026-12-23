import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import { ShopEmailLine, ShopPill } from "./ChatShop";
import type { ChatShop, DraftRow, OwedRow, PickRow, ShopChat, ToSendRow } from "./outreachApi";
import { onDay, ToSendDialog } from "./ToSend";

const LINK = "https://app.example/watch/one";

let rows: ToSendRow[];
let staff: boolean;
let sent: { method: string; path: string; body: unknown }[];
let refuse: string | null;

const chat = (session: string, made_at: string): ShopChat => ({
  session,
  name: session,
  made_at,
  videos: [{ number: 1, video: `/media/${session}.mp4`, finished_at: made_at }],
});

const draft = (over: Partial<DraftRow> = {}): DraftRow => ({
  id: "draft-7",
  kind: "video_ready",
  thread: 4,
  shop: "Oakridge Boards",
  open_url: "https://mail.example/thread",
  goes_out_on: "Instantly",
  said: { id: 9, pile: "yes", at: "2026-12-20T18:00:00Z", text: "Sure, would love to see it" },
  chats: [chat("one", "2026-12-20T18:00:00Z")],
  draft: 7,
  text: `Hi Tom,\n\nHere it is:\n${LINK}`,
  writing: false,
  edited: false,
  problem: "",
  being_changed: "",
  sending: false,
  send_problem: "",
  may_have_gone: false,
  ...over,
});

const pick = (sessions: string[]): PickRow => ({
  id: "pick-4",
  kind: "pick",
  thread: 4,
  shop: "Oakridge Boards",
  open_url: "https://mail.example/thread",
  goes_out_on: "Instantly",
  said: null,
  chats: sessions.map((one, i) => chat(one, `2026-12-2${i}T18:00:00Z`)),
});

beforeEach(() => {
  rows = [draft()];
  staff = true;
  sent = [];
  refuse = null;
  localStorage.clear();
  window.history.replaceState(null, "", "/");
  vi.stubGlobal("fetch", async (url: string | URL | Request, options?: RequestInit) => {
    const path = String(url instanceof Request ? url.url : url);
    if (path.endsWith("/api/auth/me/")) {
      return Response.json({ email: "me@example.com", is_staff: staff, records_activity: false });
    }
    if (path.includes("/api/outreach/shops/")) {
      const shops = [
        { ...draft(), email: "tom@oakridge.example" },
        { ...draft(), thread: 5, shop: "Fern & Clay", email: "mia@fern.example" },
      ];
      return Response.json({
        shops: shops.filter((one) => !path.includes("fern") || one.thread === 5),
      });
    }
    if (!path.includes("/api/outreach/")) return Response.json([]);
    if (options?.method) {
      sent.push({ method: options.method, path, body: JSON.parse(String(options.body)) });
      if (refuse) return Response.json({ detail: refuse }, { status: 409 });
      return new Response(null, { status: 204 });
    }
    return Response.json({ rows });
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function shown() {
  const done = { onClose: vi.fn(), onOpenChat: vi.fn(), onSent: vi.fn() };
  render(<ToSendDialog {...done} />);
  return { ...done, user: userEvent.setup() };
}

test("staff open To send from the menu, change a draft and send what they read", async () => {
  const user = userEvent.setup();
  render(<App />);
  const sidebar = within(await screen.findByRole("navigation", { name: "Chats" }));
  await user.click(sidebar.getByRole("button", { name: "Account options" }));
  await user.click(screen.getByRole("menuitem", { name: "To send" }));

  const row = within(await screen.findByRole("listitem", { name: "Oakridge Boards" }));
  expect(row.getByText("goes out on Instantly")).toBeTruthy();
  await user.click(row.getByRole("button", { name: "Edit" }));
  const box = row.getByRole("textbox", { name: "Email to Oakridge Boards" });
  await user.type(box, " Bye");
  const text = `${draft().text} Bye`;
  rows = [draft({ text, edited: true })];
  await user.click(row.getByRole("button", { name: "Save" }));

  await user.click(await row.findByRole("button", { name: "Send" }));
  await waitFor(() => expect(sent).toHaveLength(2));
  expect(sent).toEqual([
    {
      method: "PUT",
      path: "/api/outreach/drafts/7/",
      body: { text, shown: draft().text, problem: "" },
    },
    { method: "POST", path: "/api/outreach/drafts/7/send/", body: { text, again: false } },
  ]);
});

test("words changed on a draft that became another one stay in the box, with why", async () => {
  const { user } = shown();
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await user.type(screen.getByRole("textbox"), " Bye");
  refuse = "This draft changed.";
  rows = [draft({ text: "Another email" })];
  await user.click(screen.getByRole("button", { name: "Save" }));
  expect((await screen.findByRole("alert")).textContent).toBe(refuse);
  expect(screen.getByRole<HTMLTextAreaElement>("textbox").value).toBe(`${draft().text} Bye`);
  // The next try still says which text they started from.
  await user.click(screen.getByRole("button", { name: "Save" }));
  expect(sent[1].body).toMatchObject({ shown: draft().text });
  await user.click(screen.getByRole("button", { name: "Cancel" }));
  expect(screen.queryByRole("alert")).toBeNull();
  expect(screen.getByText("Another email")).toBeTruthy();
});

test("a shop never sees To send", async () => {
  staff = false;
  window.history.replaceState(null, "", "/to-send");
  render(<App />);
  await screen.findByRole("navigation", { name: "Chats" });
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("a Send that didn't work says why on its row, and the row stays", async () => {
  const { user, onSent } = shown();
  refuse = "Instantly answered 500.";
  await user.click(await screen.findByRole("button", { name: "Send" }));
  expect((await screen.findByRole("alert")).textContent).toBe(refuse);
  expect(onSent).not.toHaveBeenCalled();
});

test("an email that may have gone is sent again only after a question", async () => {
  rows = [draft({ send_problem: "Instantly didn't say.", may_have_gone: true })];
  const { user } = shown();
  const asked = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  await user.click(await screen.findByRole("button", { name: "Send again" }));
  expect(sent).toEqual([]);
  await user.click(screen.getByRole("button", { name: "Send again" }));
  expect(sent.map((one) => one.body)).toEqual([{ text: draft().text, again: true }]);
  expect(asked).toHaveBeenCalledTimes(2);
});

test("a sent draft leaves, and the chats' statuses are read again", async () => {
  const { user, onSent } = shown();
  const send = await screen.findByRole("button", { name: "Send" });
  rows = [];
  await user.click(send);
  await screen.findByText(/Nothing to send/);
  expect(onSent).toHaveBeenCalledOnce();
});

test("a draft with a wrong link has a plain line and no Send", async () => {
  rows = [draft({ problem: "The link is missing." })];
  const { user } = shown();
  await screen.findByText("The link is missing.");
  expect(screen.queryByRole("button", { name: "Send" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "Write it again" }));
  expect(sent[0].path).toBe("/api/outreach/drafts/7/write-again/");
});

test("Send is locked while the ad is being changed", async () => {
  rows = [draft({ being_changed: "This ad is being changed." })];
  shown();
  await screen.findByText("This ad is being changed.");
  const locked = (name: string) => screen.getByRole<HTMLButtonElement>("button", { name }).disabled;
  expect(["Send", "Edit", "Skip"].map(locked)).toEqual([true, false, false]);
});

test("one press picks the chats whose ads go in: both, one of them, or none", async () => {
  rows = [pick(["old", "new"])];
  const { user } = shown();
  expect(await screen.findByText(/has 2 chats marked Ready to send/)).toBeTruthy();
  expect(screen.queryByRole("checkbox")).toBeNull();
  await user.click(screen.getByRole("button", { name: "Use both" }));
  await user.click(screen.getAllByRole("button", { name: /Only this one/ })[1]);
  await user.click(screen.getByRole("button", { name: "Skip" }));
  const chosen = [["old", "new"], ["new"], []];
  expect(sent).toEqual(
    chosen.map((one) => ({
      method: "POST",
      path: "/api/outreach/threads/4/pick/",
      body: { chosen: one, shown: ["old", "new"] },
    })),
  );
});

test("with three chats, two can be ticked and used", async () => {
  rows = [pick(["a", "b", "c"])];
  const { user } = shown();
  expect(await screen.findByRole("button", { name: "Use all 3" })).toBeTruthy();
  const ticks = screen.getAllByRole("checkbox");
  await user.click(ticks[0]);
  expect(screen.queryByRole("button", { name: "Use the ticked ones" })).toBeNull();
  await user.click(ticks[2]);
  await user.click(screen.getByRole("button", { name: "Use the ticked ones" }));
  expect(sent[0].body).toEqual({ chosen: ["a", "c"], shown: ["a", "b", "c"] });
});

test("closing with changed words asks first", async () => {
  const { user, onClose } = shown();
  const asked = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  await user.type(screen.getByRole("textbox"), "x");
  await user.click(screen.getByRole("button", { name: "Close" }));
  expect(onClose).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", { name: "Close" }));
  expect(onClose).toHaveBeenCalledOnce();
  expect(asked).toHaveBeenCalledTimes(2);
});

test("a reply that needs staff can be moved to another pile from its row", async () => {
  rows = [draft({ kind: "unclear_reply", chats: [], said: { ...draft().said!, pile: "other" } })];
  const { user } = shown();
  await user.click(await screen.findByRole("button", { name: /Anything else/ }));
  await user.click(screen.getByRole("menuitemradio", { name: /Clear yes/ }));
  expect(sent[0]).toMatchObject({ path: "/api/outreach/messages/9/pile/", body: { pile: "yes" } });
});

test("a silent shop's row says what is known instead of what it last said", async () => {
  rows = [
    draft({
      kind: "follow_up",
      chats: [],
      known: { words: "Watched the video Dec 19, to the end.", end: "No reply, no tap." },
    }),
  ];
  shown();
  await screen.findByText("No answer for 3 days");
  expect(screen.getByText("No reply, no tap.").parentElement?.textContent).toBe(
    "Watched the video Dec 19, to the end. No reply, no tap.",
  );
  expect(screen.queryByText(/They said/)).toBeNull();
  expect(screen.getByRole("button", { name: "Send" })).toBeTruthy();
});

test("a video owed has the shop's page and Skip, and nothing to send", async () => {
  const owed: OwedRow = {
    ...pick([]),
    id: "draft-8",
    kind: "video_owed",
    draft: 8,
    known: { words: "Said yes 2 days ago, got the automatic reply,", end: "hasn't used its link." },
    page: { url: "https://birch.example/candle", words: "Open its product page" },
  };
  rows = [owed];
  const { user } = shown();
  expect(await screen.findByText(/You promised this shop a video/)).toBeTruthy();
  const page = screen.getByRole("link", { name: "Open its product page" });
  expect(page.getAttribute("href")).toBe("https://birch.example/candle");
  for (const name of ["Send", "Edit"]) expect(screen.queryByRole("button", { name })).toBeNull();
  expect(screen.queryByText(/goes out on/)).toBeNull();
  await user.click(screen.getByRole("button", { name: "Skip" }));
  expect(sent[0].path).toBe("/api/outreach/drafts/8/skip/");
});

test("a day reads as today with the time, or as its date", () => {
  const now = new Date("2026-12-22T12:00:00");
  expect(onDay("2026-12-22T10:40:00", now)).toBe("today 10:40 AM");
  expect(onDay("2026-12-20T10:40:00", now)).toBe("Dec 20");
});

test("a chat no shop fits says so, and a shop is found and picked", async () => {
  const user = userEvent.setup();
  const none: ChatShop = { shop: null, may_be: [], state: "no_shop", why: "Pick the shop." };
  const picked = vi.fn(async () => {});
  render(
    <>
      <ShopPill shop={none} onPick={picked} />
      <ShopEmailLine shop={none} problem={null} />
    </>,
  );
  expect(screen.getByRole("status").textContent).toBe("Pick the shop.");
  const pill = screen.getByRole("button", { name: "Shop: pick one" });
  await user.click(pill);
  const picker = within(screen.getByRole("dialog", { name: "Pick the shop" }));
  await picker.findByRole("button", { name: /Oakridge/ });
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(pill);

  await user.click(pill);
  await user.type(screen.getByRole("textbox", { name: "Find a shop" }), "fern");
  await waitFor(() => expect(screen.queryByRole("button", { name: /Oakridge/ })).toBeNull());
  await user.click(screen.getByRole("button", { name: /Fern/ }));
  expect(picked).toHaveBeenCalledWith(5);
});
