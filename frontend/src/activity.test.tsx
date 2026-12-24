// Times on the Activity page are the viewer's own; these tests read them in UTC.
process.env.TZ = "UTC";

import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import type {
  ActivityLinks,
  ActivityPerson,
  ActivityRow,
  ActivityStep,
  SentVideo,
  SharedLinkRow,
  ShopGroup,
  ShopRow,
  Watcher,
  WholeShop,
} from "./activityApi";

const NOW = "2026-12-16T12:00:00Z";
const CSRF = "csrf-from-cookie";

const STEP_KEYS: [string, string][] = [
  ["signed_up", "Signed up"],
  ["first_message", "First message"],
  ["ideas_shown", "Ideas shown"],
  ["idea_picked", "Idea picked"],
  ["ad_finished", "Ad finished"],
  ["watched", "Watched"],
  ["took_it", "Downloaded or shared"],
  ["came_back", "Came back"],
  ["offer_seen", "Saw the offer"],
  ["card_tapped", "Tapped the card button"],
  ["card_saved", "Card saved"],
  ["paid", "Paid"],
];

/** The twelve steps, those named reached with their time taken, `unknown` ones with "?". */
function steps(
  reached: Record<string, { at: string; took: number | null }>,
  unknown: string[] = [],
): ActivityStep[] {
  return STEP_KEYS.map(([key, label]) => ({
    key,
    label,
    at: reached[key]?.at ?? null,
    took_seconds: reached[key]?.took ?? null,
    known: !unknown.includes(key),
  }));
}

const SHOP: ActivityPerson = {
  id: 12,
  email: "shop@example.com",
  joined_at: "2026-12-15T21:50:00Z",
  joined_by: "shared link",
  last_seen_at: "2026-12-16T09:00:00Z",
  on_now: false,
  device: "phone",
  visits: 3,
  days: 2,
  chats: 1,
  ads_finished: 1,
  steps: steps(
    {
      signed_up: { at: "2026-12-15T21:50:00Z", took: null },
      first_message: { at: "2026-12-15T21:50:09Z", took: 9 },
      ideas_shown: { at: "2026-12-15T21:56:20Z", took: 371 },
      idea_picked: { at: "2026-12-15T21:57:09Z", took: 49 },
      ad_finished: { at: "2026-12-15T22:09:09Z", took: 720 },
    },
    ["watched", "took_it"],
  ),
  stopped_at: "ad_finished",
};

function row(
  at: string,
  kind: string,
  label: string,
  more: Partial<ActivityRow> = {},
): ActivityRow {
  return {
    at,
    kind,
    by: "owner",
    label,
    text: null,
    session: null,
    details: {},
    gap: null,
    ...more,
  };
}

const CHAT = { id: "session-1", name: "Double Knot Ring", hidden: false };

/** The shop's newest rows: a visit, a click, a pick, gaps of each kind. */
const NEWEST: ActivityRow[] = [
  row("2026-12-15T21:50:00Z", "visit_started", "Opened the app on a phone in Safari", {
    details: { replay: "https://replay.example/r/1", recording: "load-1" },
  }),
  row("2026-12-15T21:50:12Z", "click", "Pressed “New chat” in Chat list", {
    text: "New chat",
    gap: { seconds: 12, on_page_seconds: 12 },
  }),
  row("2026-12-15T21:52:22Z", "message", "Sent a message", {
    text: "https://shop.example/products/ring",
    session: CHAT,
    gap: { seconds: 130, on_page_seconds: 130 },
  }),
  row("2026-12-15T21:57:09Z", "idea_picked", "Picked an idea on the Ideas card", {
    text: "Ad 1: “Sisters with matching knot rings”",
    session: CHAT,
    gap: { seconds: 287, on_page_seconds: 60 },
  }),
  row("2026-12-16T01:09:09Z", "failed_call", "The app answered 409 to sending a message", {
    by: "app",
    session: CHAT,
    gap: { seconds: 11520, on_page_seconds: 0 },
  }),
  row("2026-12-16T01:29:09Z", "ad_finished", "Showed finished ad 1", {
    by: "app",
    session: CHAT,
    gap: { seconds: 1200, on_page_seconds: null },
  }),
];

const OLDER: ActivityRow[] = [
  row("2026-12-14T08:00:00Z", "chat_opened", "Started a chat", { session: CHAT }),
];

const LINKS: ActivityLinks = {
  sign_up_links: [
    {
      kind: "one-person link",
      email: null,
      made_at: "2026-12-14T10:00:00Z",
      working: true,
      opens: 2,
      last_opened_at: "2026-12-15T21:49:00Z",
      accounts_made: 1,
      opened: [{ at: "2026-12-15T21:49:00Z", device: "phone", browser: "Safari" }],
    },
  ],
};

/** Copperline watched to the end and signed up; Birch & Bloom was never opened. */
const COPPERLINE: ShopRow = {
  key: "shop:hello@copperline.example",
  account: 12,
  name: "Copperline",
  facts: ["hello@copperline.example", "1 video"],
  reason: null,
  groups: ["sent", "opened", "watched", "end", "watched_in_app", "in_app"],
  video: { words: "Watched to the end", more: ["Ad 1"], furthest: 19, length: 19 },
  note: null,
  app: { words: "Stopped at: ", bold: "Ad finished" },
  steps: SHOP.steps,
  stopped_at: "ad_finished",
  when: "2026-12-16T09:00:00Z",
  on_now: false,
  shop: null,
  search: "copperline hello@copperline.example rings chat",
};

const BIRCH: ShopRow = {
  ...COPPERLINE,
  key: "shop:info@birchbloom.example",
  account: null,
  name: "Birch & Bloom",
  facts: ["info@birchbloom.example", "1 video"],
  groups: ["sent"],
  video: { words: "Not opened", more: [], furthest: null, length: null },
  app: { words: "Not in the app", bold: "" },
  steps: [],
  stopped_at: null,
  when: null,
  search: "birch & bloom info@birchbloom.example candles chat",
};

const GROUPS: ShopGroup[] = [
  "sent",
  "opened",
  "watched",
  "part",
  "end",
  "downloaded",
  "saw_question",
  "answered",
  "watched_no_app",
  "watched_in_app",
  "in_app",
];

const OPENED: SharedLinkRow = {
  id: 40,
  at: "2026-12-16T08:00:00Z",
  what: "opened",
  device: "phone",
  browser: "Safari",
};

const WATCHER: Watcher = {
  name: "Person 1",
  device: "phone",
  browser: "Safari",
  who: { words: "shop@example.com, signed in on this browser", sure: true },
  steps: [
    ["opened", "Opened", "reached", "2026-12-16T08:00:00Z", null],
    ["watched", "Watched", "reached", "2026-12-16T08:01:00Z", "0:12 of 0:19"],
    ["downloaded", "Downloaded", "no", null, null],
    ["saw_question", "Saw the question", "unknown", null, null],
  ].map(([key, label, state, at, words]) => ({
    key: key!,
    label: label!,
    state: state as "reached" | "no" | "unknown",
    at,
    words,
    furthest: words ? 12 : null,
    length: words ? 19 : null,
    warn: false,
  })),
  answer: { words: "Not yet, the product looks wrong", text: "The clasp is too big." },
  rows: [OPENED],
};

const VIDEO: SentVideo = {
  id: 1,
  name: "Ad 1",
  length: 19,
  chat: CHAT,
  page: "https://app.example/watch/abc",
  file: "/media/ads/ad1.mp4",
  works: true,
  emailed_at: "2026-12-15T22:20:00Z",
  made_at: "2026-12-15T22:19:00Z",
  opened: true,
  said: "1 person opened it",
  not_recorded: null,
  people: [WATCHER],
  not_told_apart: null,
  mine: [],
};

const WHOLE: WholeShop = {
  key: COPPERLINE.key,
  account: 12,
  name: "Copperline",
  email: "hello@copperline.example",
  reason: null,
  shop: null,
  threads: [
    {
      url: "https://mail.example/thread-1",
      wrote_to: "hello@copperline.example",
      from: "Instantly",
      reply: null,
      letter: null,
      never_write: false,
    },
  ],
  ask: { state: "ask", thread: 4 },
  made_chats: [CHAT],
  own_chats: [],
  emailed_at: "2026-12-15T22:20:00Z",
  videos: [VIDEO],
  own_videos: [],
  person: SHOP,
  no_person: null,
  cant_know: ["A person who opened it on a phone and a laptop counts as two people."],
};

/** Stands in for the server: who is signed in, their chats, and the Activity reads. */
function fakeBackend({ staff }: { staff: boolean }) {
  const requests: string[] = [];
  const shops = [COPPERLINE, BIRCH];
  const count = (group: ShopGroup) => shops.filter((one) => one.groups.includes(group)).length;
  let rows = [...NEWEST];
  const mine = new Set<number>();
  let ask = WHOLE.ask;
  const asks: { path: string; body: unknown }[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    requests.push(url);
    const asked = new URL(url, "http://app.example");
    const path = asked.pathname;
    if (path === "/api/auth/me/") {
      return Response.json({
        email: staff ? "staff@example.com" : "shop@example.com",
        is_staff: staff,
      });
    }
    if (path === "/api/sessions/") {
      return Response.json([
        {
          id: "session-1",
          name: "Double Knot Ring",
          created_at: NOW,
          owner_email: staff ? "shop@example.com" : null,
        },
      ]);
    }
    if (path === "/api/folders/" || path === "/api/staff-statuses/") return Response.json([]);
    if (path.match(/^\/api\/sessions\/[\w-]+\/messages\/$/)) {
      return Response.json([], {
        headers: { "X-Session-Name": encodeURIComponent("Double Knot Ring") },
      });
    }
    if (path.match(/^\/api\/sessions\/[\w-]+\/scenes\/$/)) return Response.json([]);
    if (!staff && path.startsWith("/api/activity/")) {
      return Response.json({ detail: "Staff only." }, { status: 403 });
    }
    if (path === "/api/activity/shops/") {
      return Response.json({
        shops,
        counts: {
          all: shops.length,
          ...Object.fromEntries(GROUPS.map((group) => [group, count(group)])),
        },
        notes: ["Opens are recorded from Dec 16, 2026."],
        not_confirmed: [{ email: "waiting@example.com", at: "2026-12-16T10:30:05Z" }],
      });
    }
    if (path === "/api/activity/shops/one/") {
      if (![COPPERLINE.key, "account:12"].includes(asked.searchParams.get("key")!)) {
        return Response.json({ detail: "Not found." }, { status: 404 });
      }
      const seen = mine.has(OPENED.id)
        ? { ...VIDEO, opened: false, said: "not opened yet", people: [], mine: [OPENED] }
        : VIDEO;
      return Response.json({ ...WHOLE, ask, videos: [seen] });
    }
    if (path === "/api/outreach/threads/4/ask/") {
      asks.push({ path, body: JSON.parse(init?.body as string) });
      if (ask?.state !== "ask") return Response.json({ detail: "It said no." }, { status: 409 });
      ask = { ...ask, state: "waiting" };
      return new Response(null, { status: 204 });
    }
    if (path === "/api/outreach/to-send/") return Response.json({ rows: [] });
    const marking = path.match(/^\/api\/activity\/rows\/(\d+)\/mine\/$/);
    if (marking && init?.method === "POST") {
      const said = JSON.parse(init.body as string) as { mine: boolean };
      if (said.mine) mine.add(Number(marking[1]));
      else mine.delete(Number(marking[1]));
      return new Response(null, { status: 204 });
    }
    if (path === "/api/activity/links/") return Response.json(LINKS);
    if (path === "/api/activity/12/") {
      const before = asked.searchParams.get("before");
      if (before) return Response.json({ person: SHOP, more: false, rows: OLDER });
      return Response.json({ person: SHOP, more: true, rows });
    }
    return Response.json({ detail: "Not found." }, { status: 404 });
  });
  return {
    requests,
    asks,
    /** Whether an email can be asked for is this from the next look on. */
    askIs(state: NonNullable<WholeShop["ask"]>["state"] | null) {
      ask = state && { state, thread: 4 };
    },
    /** The next look at the shop's timeline has this row at its end. */
    addRow(one: ActivityRow) {
      rows = [...rows, one];
    },
  };
}

function setup() {
  return userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
}

async function openMenu(user: ReturnType<typeof setup>) {
  const sidebar = within(await screen.findByRole("navigation", { name: "Chats" }));
  await user.click(sidebar.getByRole("button", { name: "Account options" }));
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  vi.setSystemTime(new Date(NOW));
  localStorage.clear();
  document.cookie = `csrftoken=${CSRF}; path=/`;
  window.history.replaceState(null, "", "/");
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

test("staff open Activity from the menu, before Free ads and cards", async () => {
  fakeBackend({ staff: true });
  const user = setup();
  render(<App />);

  await openMenu(user);
  const items = screen.getAllByRole("menuitem").map((item) => item.textContent);
  expect(items.indexOf("Activity")).toBe(items.indexOf("Free ads and cards") - 1);
  await user.click(screen.getByRole("menuitem", { name: "Activity" }));

  const dialog = within(await screen.findByRole("dialog", { name: "Activity" }));
  expect(await dialog.findByRole("button", { name: "Open Copperline" })).toBeTruthy();
});

test("the /activity address opens Activity at once for staff", async () => {
  fakeBackend({ staff: true });
  window.history.replaceState(null, "", "/activity");
  render(<App />);

  const dialog = within(await screen.findByRole("dialog", { name: "Activity" }));
  expect(await dialog.findByRole("button", { name: "Open Birch & Bloom" })).toBeTruthy();
});

test("a shop owner has no Activity in the menu, and /activity shows the normal app", async () => {
  const backend = fakeBackend({ staff: false });
  window.history.replaceState(null, "", "/activity");
  const user = setup();
  render(<App />);

  await openMenu(user);
  expect(screen.queryByRole("menuitem", { name: "Activity" })).toBeNull();
  expect(screen.queryByRole("dialog", { name: "Activity" })).toBeNull();
  expect(backend.requests.some((url) => url.startsWith("/api/activity/"))).toBe(false);
});

/** The shop's timeline, opened from its address. */
async function shopTimeline() {
  window.history.replaceState(null, "", "/activity/12");
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Activity" }));
  const timeline = within(await dialog.findByRole("list", { name: "Timeline" }));
  return { dialog, timeline };
}

/** Activity on its list of shops. */
async function shopsList() {
  window.history.replaceState(null, "", "/activity");
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Activity" }));
  await dialog.findByRole("list", { name: "Shops" });
  const names = () =>
    within(dialog.getByRole("list", { name: "Shops" }))
      .getAllByRole("button", { name: /^Open / })
      .map((one) => one.getAttribute("aria-label"));
  return { dialog, names };
}

test("a pressed number shows exactly its shops, together with the search", async () => {
  fakeBackend({ staff: true });
  const user = setup();
  const { dialog, names } = await shopsList();
  const both = ["Open Copperline", "Open Birch & Bloom"];
  expect(names()).toEqual(both);
  expect(dialog.getByText("Opens are recorded from Dec 16, 2026.")).toBeTruthy();
  expect(dialog.getByText("waiting@example.com")).toBeTruthy();

  const watched = dialog.getByRole("button", { name: "1 Watched" });
  await user.click(watched);
  expect(watched.getAttribute("aria-pressed")).toBe("true");
  expect(names()).toEqual(["Open Copperline"]);

  const search = dialog.getByRole("searchbox", { name: "Search the shops" });
  await user.type(search, "birch");
  expect(dialog.getByText("No shop fits.")).toBeTruthy();
  await user.click(watched);
  expect(names()).toEqual(["Open Birch & Bloom"]);
  await user.clear(search);
  expect(names()).toEqual(both);
});

test("a shop opens on its videos, with each person's steps and what they said", async () => {
  fakeBackend({ staff: true });
  const user = setup();
  const { dialog } = await shopsList();
  await user.click(dialog.getByRole("button", { name: "Open Copperline" }));

  const shop = within(await dialog.findByRole("region", { name: "Copperline" }));
  expect(shop.getByRole("link", { name: /Open thread/ }).getAttribute("href")).toBe(
    "https://mail.example/thread-1",
  );
  expect(shop.getByLabelText("Ad 1, the video").getAttribute("src")).toBe("/media/ads/ad1.mp4");
  const person = within(shop.getByRole("group", { name: "Person 1" }));
  expect(person.getByText("shop@example.com, signed in on this browser")).toBeTruthy();
  const steps = within(person.getByRole("list", { name: "Steps of Person 1" }));
  expect(steps.getAllByRole("listitem").map((one) => one.textContent)).toEqual([
    "OpenedDec 16, 8:00 AM",
    "Watched0:12 of 0:19",
    "DownloadedNo",
    "Saw the question?",
  ]);
  expect(person.getByText("Not yet, the product looks wrong")).toBeTruthy();
  expect(person.getByText(/The clasp is too big/)).toBeTruthy();

  await user.click(shop.getByRole("button", { name: "See everything they did in the app" }));
  await dialog.findByRole("list", { name: "Timeline" });
  await user.click(dialog.getByRole("button", { name: "Back to Copperline" }));
  await user.click(await dialog.findByRole("link", { name: "Open the chat you made for it" }));
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Activity" })).toBeNull());
  await user.click(await screen.findByRole("button", { name: "Back to Activity" }));
  expect(await screen.findByRole("region", { name: "Copperline" })).toBeTruthy();
});

test("staff say what an email to the shop should do, and it waits on To send", async () => {
  const backend = fakeBackend({ staff: true });
  const user = setup();
  const { dialog } = await shopsList();
  await user.click(dialog.getByRole("button", { name: "Open Copperline" }));
  const box = await dialog.findByRole("textbox", { name: /What should this email to Copperline/ });
  await user.type(box, "Ask what looked wrong{Enter}");
  await dialog.findByText(/Its email waits on To send/);
  expect(backend.asks.map((one) => one.body)).toEqual([{ text: "Ask what looked wrong" }]);
  await user.click(dialog.getByRole("button", { name: "Open To send" }));
  expect(await screen.findByRole("dialog", { name: "To send" })).toBeTruthy();
  expect(screen.queryByRole("dialog", { name: "Activity" })).toBeNull();
});

test.each([
  ["said_no", /This shop said no/],
  [null, null],
] as const)("a shop that is %s has no box to ask for an email", async (state, words) => {
  const backend = fakeBackend({ staff: true });
  backend.askIs(state);
  const user = setup();
  const { dialog } = await shopsList();
  await user.click(dialog.getByRole("button", { name: "Open Copperline" }));
  await dialog.findByText("Ad 1");
  expect(dialog.queryByRole("textbox", { name: /What should this email/ })).toBeNull();
  expect(dialog.queryByText(/said no|waits on To send/)?.textContent ?? null).toEqual(
    words && expect.stringMatching(words),
  );
});

test("This was me takes a row out of the shop's people, and Undo brings it back", async () => {
  const backend = fakeBackend({ staff: true });
  const user = setup();
  const { dialog } = await shopsList();
  await user.click(dialog.getByRole("button", { name: "Open Copperline" }));
  const shop = within(await dialog.findByRole("region", { name: "Copperline" }));

  await user.click(shop.getByRole("button", { name: /Every row/ }));
  await user.click(shop.getByRole("button", { name: "This was me" }));

  expect(await shop.findByText(/not opened yet/)).toBeTruthy();
  expect(backend.requests).toContain("/api/activity/rows/40/mine/");
  await user.click(shop.getByRole("button", { name: "Open" }));
  await user.click(shop.getByRole("button", { name: /Marked as you \(1\)/ }));
  await user.click(shop.getByRole("button", { name: "Undo" }));
  expect(await shop.findByRole("group", { name: "Person 1" })).toBeTruthy();
});

test("the steps strip shows the time a reached step took, grey unreached ones and ? for unknown", async () => {
  fakeBackend({ staff: true });
  const { dialog } = await shopTimeline();
  const strip = within(dialog.getByRole("list", { name: "Steps" }));

  const chip = (label: string) => strip.getByText(label).closest("li")!;
  expect(chip("Idea picked").textContent).toBe("Idea picked49 s");
  expect(chip("Idea picked").getAttribute("data-state")).toBe("reached");
  expect(chip("Ad finished").textContent).toBe("Ad finished12 min");
  expect(chip("Ad finished").getAttribute("data-stopped")).toBe("true");
  expect(chip("Watched").textContent).toBe("Watched?");
  expect(chip("Watched").getAttribute("data-state")).toBe("unknown");
  expect(chip("Came back").textContent).toBe("Came back");
  expect(chip("Came back").getAttribute("data-state")).toBe("unreached");
});

test("a person's timeline shows seconds, day headings, the gap lines and the links to watch", async () => {
  fakeBackend({ staff: true });
  const { timeline } = await shopTimeline();

  expect(timeline.getByText("9:57:09 PM").getAttribute("title")).toBe(
    "Tue, Dec 15, 2026, 9:57:09 PM UTC",
  );
  expect(timeline.getAllByRole("heading").map((one) => one.textContent)).toEqual([
    "Tue Dec 15",
    "Wed Dec 16",
  ]);
  expect(timeline.getByText("+12 s")).toBeTruthy();
  expect(timeline.getByText("2 min 10 s on the page")).toBeTruthy();
  expect(timeline.getByText("4 min 47 s, 1 min of it on the page")).toBeTruthy();
  expect(timeline.getByText("3 h 12 min away")).toBeTruthy();
  expect(timeline.getByText("20 min")).toBeTruthy();
  expect(timeline.getByRole("link", { name: "Watch replay" }).getAttribute("href")).toBe(
    "https://replay.example/r/1",
  );
  expect(timeline.getByRole("link", { name: "Watch recording" }).getAttribute("href")).toMatch(
    /^\/activity\/\d+\/recordings\/load-1\?at=2026-12-15T/,
  );
  expect(timeline.getByText("Ad 1: “Sisters with matching knot rings”")).toBeTruthy();
});

test("a row's chat name opens that chat, and its way back opens the same shop", async () => {
  fakeBackend({ staff: true });
  const user = setup();
  const { timeline } = await shopTimeline();

  await user.click(timeline.getAllByRole("link", { name: "Double Knot Ring" })[0]);

  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Activity" })).toBeNull());
  await waitFor(() =>
    expect(document.querySelector(".chat-title")?.textContent).toBe("Double Knot Ring"),
  );

  await user.click(screen.getByRole("button", { name: "Back to Activity" }));
  expect(await screen.findByRole("list", { name: "Timeline" })).toBeTruthy();
});

test("Main steps hides clicks and visits, and adds their gaps to the next row", async () => {
  fakeBackend({ staff: true });
  const user = setup();
  const { dialog, timeline } = await shopTimeline();
  expect(timeline.getByText("Pressed “New chat” in Chat list")).toBeTruthy();

  await user.click(dialog.getByRole("button", { name: "Main steps" }));

  expect(timeline.queryByText("Pressed “New chat” in Chat list")).toBeNull();
  expect(timeline.queryByText("Opened the app on a phone in Safari")).toBeNull();
  expect(timeline.getByText("Sent a message")).toBeTruthy();
  expect(timeline.queryByText("+12 s")).toBeNull();

  await user.click(dialog.getByRole("button", { name: "Everything" }));
  expect(timeline.getByText("Pressed “New chat” in Chat list")).toBeTruthy();
});

test("Show earlier loads older rows above, and goes once there are no more", async () => {
  const backend = fakeBackend({ staff: true });
  const user = setup();
  const { dialog, timeline } = await shopTimeline();
  expect(timeline.queryByText("Started a chat")).toBeNull();

  await user.click(dialog.getByRole("button", { name: "Show earlier" }));

  expect(await timeline.findByText("Started a chat")).toBeTruthy();
  expect(
    backend.requests.includes(`/api/activity/12/?before=${encodeURIComponent(NEWEST[0].at)}`),
  ).toBe(true);
  const labels = timeline
    .getAllByText(/Started a chat|Opened the app/)
    .map((one) => one.textContent);
  expect(labels).toEqual(["Started a chat", "Opened the app on a phone in Safari"]);
  expect(dialog.queryByRole("button", { name: "Show earlier" })).toBeNull();
  expect(timeline.getAllByRole("heading").map((one) => one.textContent)).toEqual([
    "Mon Dec 14",
    "Tue Dec 15",
    "Wed Dec 16",
  ]);
});

test("the timeline asks again every 30 s while open, keeping the earlier rows", async () => {
  const backend = fakeBackend({ staff: true });
  const user = setup();
  const { dialog, timeline } = await shopTimeline();
  await user.click(dialog.getByRole("button", { name: "Show earlier" }));
  await timeline.findByText("Started a chat");

  backend.addRow(row("2026-12-16T11:59:00Z", "play", "Played finished ad 1 to 0:12 of 0:19"));
  await act(() => vi.advanceTimersByTimeAsync(30_000));

  expect(await timeline.findByText("Played finished ad 1 to 0:12 of 0:19")).toBeTruthy();
  expect(timeline.getByText("Started a chat")).toBeTruthy();
});

test("the Sign-up links tab lists each link, and a row unfolds its opens", async () => {
  fakeBackend({ staff: true });
  const user = setup();
  const { dialog } = await shopsList();
  await user.click(dialog.getByRole("tab", { name: "Sign-up links" }));

  const links = within(await dialog.findByRole("table", { name: "Sign-up links" }));
  await user.click(links.getByRole("button", { name: "one-person link" }));
  expect(links.getByText(/phone · Safari/).textContent).toBe("Dec 15, 9:49:00 PM · phone · Safari");
});
