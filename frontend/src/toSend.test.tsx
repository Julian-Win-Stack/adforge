import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import { ShopEmailLine, ShopPill } from "./ChatShop";
import type { Session } from "./api";
import type {
  ChatAbout,
  ChatShop,
  DraftRow,
  OwedRow,
  PickRow,
  ShopChat,
  ToSendRow,
  WrongLink,
} from "./outreachApi";
import { onDay, ToSendDialog } from "./ToSend";

const LINK = "https://app.example/watch/one";

let rows: ToSendRow[];
let wrongLinks: WrongLink[];
let staff: boolean;
let sent: { method: string; path: string; body: unknown }[];
let refuse: string | null;
let notRead: string[];
let sessions: Partial<Session>[];
/** The chat a first message makes. */
const begun = { id: "begun", name: "Candle ad", created_at: "2026-12-22T18:00:00Z" };
let about: Record<string, ChatAbout>;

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
  waited: null,
  old_words: [],
  notes: [],
  problem: "",
  being_changed: "",
  sending: false,
  send_problem: "",
  may_have_gone: false,
  // The server gives a page to every draft's row, null for one with an email.
  ...{ page: null },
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
  wrongLinks = [];
  staff = true;
  sent = [];
  refuse = null;
  notRead = [];
  sessions = [];
  about = {};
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
    if (path.endsWith("/api/sessions/")) {
      if (options?.method !== "POST") return Response.json(sessions);
      return Response.json(begun, { status: 201 });
    }
    if (path.endsWith("/api/sessions/begun/messages/") && options?.method === "POST") {
      const message = {
        id: 1,
        seq: 1,
        role: "user",
        text: JSON.parse(String(options.body)).text as string,
        attachments: [],
        cards: [],
      };
      return Response.json({ session: begun, message }, { status: 201 });
    }
    if (path.endsWith("/api/sessions/begun/")) return new Response(null, { status: 204 });
    if (path.endsWith("/api/outreach/summary/")) {
      return Response.json({ to_send: rows.length, not_read: notRead });
    }
    const asked = path.match(/\/api\/outreach\/chats\/(\w+)\//);
    if (asked && options?.method === "PUT") {
      sent.push({ method: "PUT", path, body: JSON.parse(String(options.body)) });
      if (refuse) return Response.json({ detail: refuse }, { status: 409 });
    }
    if (asked) return Response.json({ chat: null, about: about[asked[1]] ?? null });
    if (!path.includes("/api/outreach/")) return Response.json([]);
    if (options?.method) {
      sent.push({ method: options.method, path, body: JSON.parse(String(options.body ?? null)) });
      if (refuse) return Response.json({ detail: refuse }, { status: 409 });
      return new Response(null, { status: 204 });
    }
    return Response.json({ rows, wrong_links: wrongLinks });
  });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

/** From now on the list is answered only once the test lets go, with the rows of the asking. */
function holdList(status = 200): () => void {
  const answer = window.fetch;
  let letGo = () => {};
  const held = new Promise<void>((resolve) => (letGo = resolve));
  vi.stubGlobal("fetch", async (url: string, options?: RequestInit) => {
    const found = answer(url, options);
    if (!String(url).endsWith("/api/outreach/to-send/")) return found;
    await held;
    return status === 200 ? found : Response.json({ detail: "Down." }, { status });
  });
  return () => letGo();
}

const inRow = (shop: string) => within(screen.getByRole("listitem", { name: shop }));

function shown(notRead: string[] = []) {
  const done = {
    onClose: vi.fn(),
    onConnections: vi.fn(),
    onOpenChat: vi.fn(),
    onSent: vi.fn(),
    onStartAd: vi.fn(),
    onUseForEvery: vi.fn(),
  };
  render(<ToSendDialog {...done} notRead={notRead} />);
  return { ...done, user: userEvent.setup() };
}

test("staff open To send from the menu, change a draft and send what they read", async () => {
  const user = userEvent.setup();
  render(<App />);
  const sidebar = within(await screen.findByRole("navigation", { name: "Chats" }));
  await user.click(sidebar.getByRole("button", { name: "Account options" }));
  await user.click(screen.getByRole("menuitem", { name: "To send · 1" }));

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

test("a wrong link's line does nothing until a button is pressed", async () => {
  const words = "Your email to Libas carries Pearls' link.";
  const wrong = {
    id: 3,
    words,
    shop: "Libas",
    open_url: "https://mail.example/libas",
    at: "2026-12-28T06:33:00Z",
    can_lock: true,
    locked: false,
  };
  wrongLinks = [wrong];
  const { user } = shown();
  const line = within(await screen.findByRole("group", { name: words }));
  expect(sent).toEqual([]);
  wrongLinks = [{ ...wrong, locked: true }];
  await user.click(line.getByRole("button", { name: "Lock this link" }));
  expect(await line.findByRole("button", { name: "Unlock" })).toBeTruthy();
  refuse = "Its email waits on To send.";
  await user.click(line.getByRole("button", { name: "Write the right-link email" }));
  expect((await line.findByRole("alert")).textContent).toBe(refuse);
  refuse = null;
  wrongLinks = [];
  await user.click(line.getByRole("button", { name: "Dismiss" }));
  await waitFor(() => expect(screen.queryByRole("group", { name: words })).toBeNull());
  expect(sent.map((one) => one.path)).toEqual(
    ["lock", "write", "dismiss"].map((what) => `/api/outreach/wrong-links/3/${what}/`),
  );
});

test("a wrong video's line has no lock", async () => {
  const words = "Your email to Libas carries the link to Pearls' video.";
  wrongLinks = [
    {
      id: 4,
      words,
      shop: "Libas",
      open_url: "",
      at: "2026-12-28T06:33:00Z",
      can_lock: false,
      locked: false,
    },
  ];
  shown();
  const line = within(await screen.findByRole("group", { name: words }));
  expect(line.queryByRole("button", { name: "Lock this link" })).toBeNull();
  expect(line.getByRole("button", { name: "Write the right-link email" })).toBeTruthy();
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
  await user.click(screen.getByRole("button", { name: "Write again" }));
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

test("the browser asks before a reload only while words would be lost", async () => {
  const { user } = shown();
  const asks = () => !window.dispatchEvent(new Event("beforeunload", { cancelable: true }));
  await user.click(await screen.findByRole("button", { name: "Edit" }));
  expect(asks()).toBe(false);
  await user.type(screen.getByRole("textbox"), "x");
  expect(asks()).toBe(true);
  vi.spyOn(window, "confirm").mockReturnValue(true);
  await user.click(screen.getByRole("button", { name: "Cancel" }));
  expect(asks()).toBe(false);
  await user.type(screen.getByRole("textbox", { name: /Tell AdForge/ }), "a note");
  expect(asks()).toBe(true);
});

test("opened again, To send is where it was, with its rows before the list answers", async () => {
  const words = "Your email to Libas carries Pearls' link.";
  const at = "2026-12-28T06:33:00Z";
  wrongLinks = [{ id: 3, words, shop: "Libas", open_url: "", at, can_lock: true, locked: false }];
  const user = userEvent.setup();
  render(<App />);
  const open = async () => user.click(await screen.findByRole("button", { name: "To send 1" }));
  const body = () => document.querySelector<HTMLElement>(".shop-writing-body")!;
  await open();
  await screen.findByRole("listitem", { name: "Oakridge Boards" });
  body().scrollTop = 4300;
  await user.click(screen.getByRole("button", { name: "Close" }));
  rows = [draft({ shop: "Newer name" })];
  const letGo = holdList();
  await open();
  expect(screen.getByRole("listitem", { name: "Oakridge Boards" })).toBeTruthy();
  expect(screen.getByRole("group", { name: words })).toBeTruthy();
  expect(screen.queryByText("Getting your drafts...")).toBeNull();
  expect(body().scrollTop).toBe(4300);
  letGo();
  expect(await screen.findByRole("listitem", { name: "Newer name" })).toBeTruthy();
  expect(body().scrollTop).toBe(4300);
});

test("rows from before can't be skipped, nor their ads started, until the list came", async () => {
  const page = { url: "https://birch.example/candle", words: "Open", shared: false };
  const owed = {
    ...draft({ id: "draft-8", draft: 8, shop: "Birch", chats: [] }),
    kind: "video_owed",
    page,
  };
  rows = [draft(), owed as unknown as OwedRow, { ...pick(["one", "two"]), shop: "Fern" }];
  const user = userEvent.setup();
  render(<App />);
  const open = async () => user.click(await screen.findByRole("button", { name: /^To send/ }));
  const locked = () =>
    [
      inRow("Oakridge Boards").getByRole<HTMLButtonElement>("button", { name: "Skip" }),
      inRow("Birch").getByRole<HTMLButtonElement>("button", { name: "Skip" }),
      inRow("Birch").getByRole<HTMLButtonElement>("button", { name: "Start its ad" }),
      inRow("Fern").getByRole<HTMLButtonElement>("button", { name: "Skip" }),
    ].map((button) => button.disabled);
  await open();
  await screen.findByRole("listitem", { name: "Birch" });
  expect(locked()).toEqual([false, false, false, false]);
  const answer = window.fetch;
  holdList(500)();
  await user.click(screen.getByRole("button", { name: "Close" }));
  await open();
  await within(screen.getByRole("dialog")).findByRole("alert");
  expect(locked()).toEqual([true, true, true, true]);
  vi.stubGlobal("fetch", answer);
  await user.click(screen.getByRole("button", { name: "Close" }));
  await open();
  await waitFor(() => expect(locked()).toEqual([false, false, false, false]));
});

test("a page closed with no rows opens on Getting your drafts, not on Nothing to send", async () => {
  const kept = { top: 0, rows: [], wrongLinks: [] };
  const none = () => {};
  render(
    <ToSendDialog
      kept={kept}
      onClose={none}
      onConnections={none}
      onOpenChat={none}
      onSent={none}
      onStartAd={none}
      onUseForEvery={none}
    />,
  );
  expect(screen.getByText("Getting your drafts...")).toBeTruthy();
  expect(await screen.findByRole("listitem", { name: "Oakridge Boards" })).toBeTruthy();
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
    page: { url: "https://birch.example/candle", words: "Open its product page", shared: false },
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
  expect(await screen.findByText("Skipped the video owed to Oakridge Boards.")).toBeTruthy();
});

test("Start its ad opens a new chat with the product page typed in, not sent", async () => {
  rows = [
    {
      ...pick([]),
      kind: "video_owed",
      draft: 8,
      page: { url: "https://birch.example/candle", words: "Open its product page", shared: false },
    },
  ];
  window.history.replaceState(null, "", "/to-send");
  const user = userEvent.setup();
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "Start its ad" }));
  expect(screen.queryByRole("dialog", { name: "To send" })).toBeNull();
  expect(screen.getByDisplayValue("https://birch.example/candle")).toBeTruthy();
  expect(sent).toEqual([]);

  // Its words are asked about before another shop's page takes their place.
  const box = screen.getByDisplayValue("https://birch.example/candle");
  await user.type(box, " in winter");
  const ask = vi.spyOn(window, "confirm").mockReturnValueOnce(false).mockReturnValueOnce(true);
  for (const left of ["https://birch.example/candle in winter", "https://birch.example/candle"]) {
    await user.click(screen.getByRole("button", { name: "To send 1" }));
    await user.click(await screen.findByRole("button", { name: "Start its ad" }));
    expect(screen.getByDisplayValue(left)).toBeTruthy();
  }
  expect(ask).toHaveBeenCalledTimes(2);

  // Once sent, the page is not typed in again when that chat is deleted.
  await user.click(screen.getByRole("button", { name: "Send" }));
  await screen.findByRole("button", { name: /Candle ad/ });
  expect(sent).toMatchObject([{ path: "/api/outreach/chats/begun/", body: { thread: 4 } }]);
  await user.click(screen.getByRole("button", { name: "Chat options" }));
  await user.click(screen.getByRole("menuitem", { name: "Delete" }));
  await user.click(screen.getByRole("button", { name: "Delete" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: /Candle ad/ })).toBeNull());
  expect(screen.queryByDisplayValue("https://birch.example/candle")).toBeNull();
});

test.each([
  [
    "another shop's page",
    "https://fern.example/soap",
    null,
    /^This chat isn't on that shop's page/,
    0,
  ],
  ["a shop that can't be saved", "https://birch.example/candle", "No.", /couldn't save that/, 2],
])("staff are told when To send doesn't learn of the ad: %s", async (_, page, no, told, tries) => {
  const owedPage = { url: "https://birch.example/candle", words: "Open its site", shared: false };
  rows = [{ ...pick([]), kind: "video_owed", draft: 8, page: owedPage }];
  refuse = no;
  window.history.replaceState(null, "", "/to-send");
  const user = userEvent.setup();
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "Start its ad" }));
  const box = screen.getByDisplayValue(owedPage.url);
  await user.clear(box);
  await user.type(box, page);
  await user.click(screen.getByRole("button", { name: "Send" }));
  expect((await screen.findByRole("alert")).textContent).toMatch(told);
  expect(sent).toHaveLength(tries);
  await user.click(screen.getByRole("button", { name: "New chat" }));
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a shop whose ad was started leads to its chat, not to a second ad", async () => {
  const page = {
    url: "https://birch.example/candle",
    words: "Open its product page",
    shared: false,
  };
  rows = [{ ...pick(["begun"]), kind: "video_owed", draft: 8, page }];
  const { user, onOpenChat } = shown();
  expect(await screen.findByText(/^Its ad is being made/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Start its ad" })).toBeNull();
  await user.click(screen.getByRole("button", { name: "Open its chat" }));
  expect(onOpenChat).toHaveBeenCalledWith("begun");
});

test("an ad made by itself leads to its chat, and says why it needs you", async () => {
  rows = [
    { ...pick(["stuck"]), id: "automatic-1", kind: "needs_you", reason: "Its chat is paused." },
    { ...pick(["going"]), id: "automatic-2", kind: "being_made", reason: "" },
  ];
  const { user, onOpenChat } = shown();
  expect(await screen.findByText("Its ad needs you")).toBeTruthy();
  expect(screen.getByText(/^Its chat is paused\./)).toBeTruthy();
  expect(screen.getByText("Its ad is being made")).toBeTruthy();
  for (const name of ["Send", "Skip"]) expect(screen.queryByRole("button", { name })).toBeNull();
  expect(screen.queryByText(/goes out on/)).toBeNull();
  await user.click(screen.getAllByRole("button", { name: "Open its chat" })[0]);
  expect(onOpenChat).toHaveBeenCalledWith("stuck");
});

test("a shop whose product wasn't found has Start its ad", async () => {
  const page = { url: "https://birch.example", words: "Open its site", shared: false };
  // The server gives this row an email's fields too, all blank.
  rows = [{ ...draft({ text: "" }), chats: [], kind: "no_page", draft: 8, page }];
  shown();
  expect(await screen.findByText("No product page found")).toBeTruthy();
  expect(screen.getByRole("button", { name: "Start its ad" })).toBeTruthy();
  expect(screen.getByRole("link", { name: "Open its site" })).toBeTruthy();
  expect(screen.queryByText(/goes out on/)).toBeNull();
});

test("the last Skip can be undone, or says why not", async () => {
  const { user } = shown();
  await user.click(await screen.findByRole("button", { name: "Skip" }));
  expect(await screen.findByText("Skipped the email to Oakridge Boards.")).toBeTruthy();
  refuse = "This shop has a newer email waiting.";
  await user.click(screen.getByRole("button", { name: "Undo" }));
  expect(await screen.findByText(refuse)).toBeTruthy();
  refuse = null;
  await user.click(screen.getByRole("button", { name: "Undo" }));
  await waitFor(() => expect(screen.queryByRole("button", { name: "Undo" })).toBeNull());
  expect(sent.map((one) => one.path)).toEqual([
    "/api/outreach/drafts/7/skip/",
    "/api/outreach/drafts/7/unskip/",
    "/api/outreach/drafts/7/unskip/",
  ]);
});

test("the line for a skipped row stands where the row was", async () => {
  const [above, his, below] = ["Above", "His", "Below"].map((shop, i) =>
    draft({ id: `draft-${i}`, draft: i, thread: i, shop }),
  );
  rows = [above, his, below];
  const { user } = shown();
  const row = within(await screen.findByRole("listitem", { name: "His" }));
  rows = [above, below];
  const letGo = holdList();
  await user.click(row.getByRole("button", { name: "Skip" }));
  const lines = () =>
    within(screen.getByRole("dialog"))
      .getAllByRole("listitem")
      .map((one) => one.textContent?.match(/^(Skipped the email to \w+|\w+?)(?=\.|Video)/)?.[0]);
  await screen.findByRole("button", { name: "Undo" });
  expect(lines()).toEqual(["Above", "Skipped the email to His", "Below"]);
  // That was before the list came again, and it says the same.
  letGo();
  // The row above goes too: the line stays on top of the one below.
  rows = [below];
  await user.click(
    within(screen.getByRole("listitem", { name: "Above" })).getByRole("button", { name: "Send" }),
  );
  await waitFor(() => expect(lines()).toEqual(["Skipped the email to His", "Below"]));
  rows = [his, below];
  await user.click(screen.getByRole("button", { name: "Undo" }));
  await waitFor(() => expect(lines()).toEqual(["His", "Below"]));
});

test("a row skipped while the last Undo is still loading keeps its own Undo", async () => {
  const [a, b, c] = ["Aaa", "Bbb", "Ccc"].map((shop, i) =>
    draft({ id: `draft-${i}`, draft: i, thread: i, shop }),
  );
  rows = [a, b, c];
  const { user } = shown();
  await screen.findByRole("listitem", { name: "Aaa" });
  rows = [b, c];
  await user.click(inRow("Aaa").getByRole("button", { name: "Skip" }));
  const undo = await screen.findByRole("button", { name: "Undo" });
  rows = [a, b, c];
  const letGo = holdList();
  await user.click(undo);
  await waitFor(() => expect(sent.at(-1)?.path).toContain("/0/unskip/"));
  rows = [a, c];
  await user.click(inRow("Bbb").getByRole("button", { name: "Skip" }));
  await screen.findByText("Skipped the email to Bbb.");
  letGo();
  await screen.findByRole("listitem", { name: "Aaa" });
  // Whatever the end of the first Undo does, it has done by then.
  await act(async () => new Promise((done) => setTimeout(done, 50)));
  expect(screen.getByText("Skipped the email to Bbb.")).toBeTruthy();
  expect(screen.queryByRole("listitem", { name: "Bbb" })).toBeNull();
});

test("a skipped question whose ads go is undone for the chats it showed", async () => {
  rows = [pick(["one", "two"])];
  const { user } = shown();
  await user.click(await screen.findByRole("button", { name: "Skip" }));
  await user.click(await screen.findByRole("button", { name: "Undo" }));
  await waitFor(() => expect(sent).toHaveLength(2));
  expect(sent[1]).toMatchObject({
    path: "/api/outreach/threads/4/unskip/",
    body: { shown: ["one", "two"] },
  });
});

test("the chat list says how many wait, the menu which mailbox isn't read, and To send why", async () => {
  notRead = ["hello@mail.example is not being read. Gmail said no."];
  const user = userEvent.setup();
  render(<App />);
  const button = await screen.findByRole("button", { name: "To send 1" });
  await user.click(screen.getByRole("button", { name: "Account options" }));
  expect(screen.getByRole("menuitem", { name: "Connections · 1 not read" })).toBeTruthy();
  await user.keyboard("{Escape}");
  await user.click(button);
  const dialog = within(await screen.findByRole("dialog", { name: "To send" }));
  expect(dialog.getByText(notRead[0])).toBeTruthy();
  expect(dialog.getByRole("button", { name: "Open Connections" })).toBeTruthy();
  rows = [];
  await user.click(dialog.getByRole("button", { name: "Close" }));
  expect(await screen.findByRole("button", { name: "To send" })).toBeTruthy();
});

test("a chat opened from To send has the way back, until another chat is picked", async () => {
  sessions = ["one", "two"].map((id) => ({
    id,
    name: `Chat ${id}`,
    created_at: "2026-12-20T18:00:00Z",
  }));
  window.history.replaceState(null, "", "/to-send");
  const user = userEvent.setup();
  render(<App />);
  const open = async () => user.click(await screen.findByRole("button", { name: "Open the chat" }));
  await open();
  await user.click(await screen.findByRole("button", { name: "Back to To send" }));
  expect(screen.queryByRole("button", { name: /Back to/ })).toBeNull();
  await open();
  expect(await screen.findByRole("button", { name: "Back to To send" })).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "Chat two" }));
  expect(screen.queryByRole("button", { name: /Back to/ })).toBeNull();
});

const OAKRIDGE: ChatAbout = {
  shop: "Oakridge Boards",
  email: "tom@oakridge.example",
  open_url: "https://mail.example/thread",
  person: 12,
  own: true,
};

test.each([
  [OAKRIDGE, "Oakridge Boards’ own chat · tom@oakridge.example", true],
  [{ ...OAKRIDGE, shop: "", open_url: "" }, "tom@oakridge.example’s own chat", false],
  [{ ...OAKRIDGE, own: false, person: null }, "For Oakridge Boards.", true],
])("a chat's line says whose it is: %#", (given, words, thread) => {
  const onActivity = vi.fn();
  render(<ShopEmailLine shop={null} about={given} problem={null} onActivity={onActivity} />);
  expect(screen.getByText(words)).toBeTruthy();
  expect(screen.queryByRole("link", { name: /Open thread/ }) !== null).toBe(thread);
  screen.queryByRole("button", { name: "Their activity" })?.click();
  expect(onActivity.mock.calls).toEqual(given.person === null ? [] : [[12]]);
});

test("a chat named with only its shop's thread link goes by the shop's name", async () => {
  const link = "https://mail.google.com/mail/?authuser=me@x.example#all/18f0000000000001";
  sessions = [{ id: "one", name: link, created_at: "2026-12-20T18:00:00Z" }];
  about = { one: { ...OAKRIDGE, own: false } };
  render(<App />);
  await userEvent.setup().click(await screen.findByRole("button", { name: "Untitled" }));
  expect(await screen.findByText("For Oakridge Boards.")).toBeTruthy();
  expect(screen.getByText("Oakridge Boards")).toBeTruthy();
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
      <ShopEmailLine shop={none} about={null} problem={null} />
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

const note = { id: 3, text: "He sells only oak.", at: "2026-12-20T18:00:00Z", older: false };
const noteBox = () => screen.findByRole<HTMLTextAreaElement>("textbox", { name: /^Tell AdForge/ });

test("what staff tell AdForge goes with Enter, and stays in the box when that failed", async () => {
  const { user } = shown();
  const box = await noteBox();
  refuse = "This email is on its way.";
  await user.type(box, "Say sorry{Shift>}{Enter}{/Shift}twice{Enter}");
  expect((await screen.findByRole("alert")).textContent).toBe(refuse);
  expect(box.value).toBe("Say sorry\ntwice");

  refuse = null;
  rows = [draft({ writing: true, notes: [{ ...note, text: "Say sorry" }] })];
  await user.click(screen.getByRole("button", { name: "Tell AdForge" }));
  await screen.findByText("You told AdForge:");
  expect(box.value).toBe("");
  expect(sent[1]).toEqual({
    method: "POST",
    path: "/api/outreach/drafts/7/notes/",
    body: { text: "Say sorry\ntwice" },
  });
});

test("closing with a typed note asks first", async () => {
  const { user, onClose } = shown();
  vi.spyOn(window, "confirm").mockReturnValue(false);
  await user.type(await noteBox(), "x");
  await user.click(screen.getByRole("button", { name: "Close" }));
  expect(onClose).not.toHaveBeenCalled();
});

test("Write again and Remove ask before they write over staff's own words", async () => {
  rows = [draft({ edited: true, notes: [note] })];
  const { user } = shown();
  const asked = vi.spyOn(window, "confirm").mockReturnValue(false);
  await user.click(await screen.findByRole("button", { name: "Write again" }));
  await user.click(screen.getByRole("button", { name: "Remove" }));
  expect(sent).toEqual([]);
  asked.mockReturnValue(true);
  await user.click(screen.getByRole("button", { name: "Write again" }));
  await user.click(screen.getByRole("button", { name: "Remove" }));
  expect(sent.map((one) => `${one.method} ${one.path}`)).toEqual([
    "POST /api/outreach/drafts/7/write-again/",
    "DELETE /api/outreach/drafts/7/notes/3/",
  ]);
});

test("a row says how long the shop waited and what changed since, and can still be sent", async () => {
  rows = [
    draft({
      kind: "asked_for",
      waited: "31 hours",
      old_words: ["Written before you changed your rules."],
      notes: [{ ...note, older: true }],
    }),
  ];
  shown();
  await screen.findByText("An email you asked for");
  expect(screen.getByText("Waited 31 hours")).toBeTruthy();
  expect(screen.getByText("Written before you changed your rules.")).toBeTruthy();
  expect(screen.getByRole("listitem", { name: "" }).textContent).toMatch(/^Told AdForge Dec 20: /);
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Send" }).disabled).toBe(false);
});

test("a note becomes a rule for every shop on How I write to shops", async () => {
  rows = [draft({ notes: [note] })];
  const { user, onUseForEvery, onClose } = shown();
  await user.click(await screen.findByRole("button", { name: "Use for every shop" }));
  expect(onUseForEvery).toHaveBeenCalledWith("video_ready", note.text);
  expect(onClose).toHaveBeenCalledOnce();
});
