// Times on the Activity page are the viewer's own; these tests read them in UTC.
process.env.TZ = "UTC";

import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import type {
  ActivityLinks,
  ActivityList,
  ActivityPerson,
  ActivityRow,
  ActivityStep,
  FeedbackPerson,
  FeedbackRow,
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

const OTHER: ActivityPerson = {
  ...SHOP,
  id: 13,
  email: "other@example.com",
  on_now: true,
  last_seen_at: NOW,
  device: "computer",
  steps: steps({ signed_up: { at: "2026-12-16T11:00:00Z", took: null } }),
  stopped_at: "signed_up",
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
    details: { replay: "https://replay.example/r/1" },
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
  shared_videos: [
    {
      session: { id: "session-1", name: "Double Knot Ring" },
      owner_email: "shop@example.com",
      made_by_email: "shop@example.com",
      video: "Ad 1",
      made_at: "2026-12-15T22:20:00Z",
      stopped_at: null,
      link: "https://app.example/watch/abc",
      opens: 3,
      people: 2,
      plays: 2,
      furthest: 19,
      length: 19,
      downloads: 1,
      last_opened_at: "2026-12-16T08:00:00Z",
      not_recorded_before: null,
      saw_question: 1,
      people_steps: [
        {
          person: "Person 1",
          steps: [
            ["opened", "Opened", "2026-12-16T08:00:00Z"],
            ["watched", "Watched to the end", "2026-12-16T08:01:00Z"],
            ["saw_question", "Saw the question", "2026-12-16T08:01:20Z"],
            ["answered", "Answered", null],
          ].map(([key, label, at]) => ({
            key: key!,
            label: label!,
            at,
            took_seconds: null,
            known: true,
          })),
        },
      ],
      answers: [
        {
          id: 7,
          at: "2026-12-16T08:02:00Z",
          person: "Person 1",
          answer: "Not yet, the product looks wrong",
          text: "The clasp is too big.",
        },
      ],
      seen: [
        {
          id: 41,
          at: "2026-12-16T08:01:00Z",
          kind: "shared_pressed",
          mine: false,
          person: "Person 2",
          what: "pressed play, but it never started",
          device: "computer",
          browser: "Chrome",
        },
        {
          id: 40,
          at: "2026-12-16T08:00:00Z",
          kind: "shared_opened",
          mine: false,
          person: "Person 1",
          what: "opened",
          device: "phone",
          browser: "Chrome",
        },
      ],
    },
    {
      session: { id: "session-2", name: "Old Ring" },
      owner_email: "shop@example.com",
      made_by_email: "staff@example.com",
      video: "Ad 2",
      made_at: "2026-12-10T22:20:00Z",
      stopped_at: null,
      link: "https://app.example/watch/old",
      opens: 0,
      people: 0,
      plays: 0,
      furthest: null,
      length: null,
      downloads: 0,
      last_opened_at: null,
      not_recorded_before: "Dec 16, 6:05 PM PT",
      saw_question: null,
      people_steps: [],
      answers: [],
      seen: [],
    },
  ],
};

const NO_STYLE: FeedbackRow = {
  id: 7,
  at: "2026-12-16T09:00:00Z",
  shop: "Oakridge",
  answer: "Not yet, it's not my style",
  text: "I like slower videos",
  video: "Ad 1",
  watched: "watched 2 times, to the end",
  downloaded: false,
  thread_url: "https://mail.example/thread-1",
  no_thread: null,
  session: CHAT,
};

const NO_THREAD: FeedbackRow = {
  ...NO_STYLE,
  id: 6,
  shop: "Fern Rings",
  answer: "Yes, I'd post it",
  text: "",
  thread_url: null,
  no_thread: "No email thread found",
  session: { ...CHAT, id: "session-2", hidden: true },
};

const OAKRIDGE_PERSON: FeedbackPerson = {
  ...NO_STYLE,
  video_file: "/media/ads/ad1.mp4",
  video_link: "https://app.example/watch/abc",
  video_stopped: false,
  wrote_to: "hello@oakridge.example",
  seen: [
    {
      id: 40,
      at: "2026-12-16T08:58:00Z",
      video: "Ad 1",
      what: "played to 0:19 of 0:19, to the end",
      device: "phone",
      browser: "Safari",
    },
  ],
  seen_in_all: 60,
  other_people: 1,
  other_answers: [],
  person: SHOP,
  no_person: null,
};

/** Stands in for the server: who is signed in, their chats, and the Activity reads. */
function fakeBackend({
  staff,
  people = [OTHER, SHOP],
}: {
  staff: boolean;
  people?: ActivityPerson[];
}) {
  const requests: string[] = [];
  const list: ActivityList = {
    recorded_from: "2026-12-16T00:00:00Z",
    people,
    not_confirmed: [{ email: "waiting@example.com", at: "2026-12-16T10:30:05Z" }],
  };
  let rows = [...NEWEST];
  const mine = new Set<number>();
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
    if (path === "/api/activity/") return Response.json(list);
    const marking = path.match(/^\/api\/activity\/rows\/(\d+)\/mine\/$/);
    if (marking && init?.method === "POST") {
      const said = JSON.parse(init.body as string) as { mine: boolean };
      if (said.mine) mine.add(Number(marking[1]));
      else mine.delete(Number(marking[1]));
      return new Response(null, { status: 204 });
    }
    if (path === "/api/activity/links/") {
      return Response.json({
        ...LINKS,
        shared_videos: LINKS.shared_videos.map((video) => ({
          ...video,
          seen: video.seen.map((one) => ({ ...one, mine: mine.has(one.id) })),
        })),
      });
    }
    if (path === "/api/activity/feedback/") {
      return Response.json({
        asked_from: "2026-12-14T00:00:00Z",
        watched_to_the_end: 8,
        saw_the_question: 5,
        saw_from: "2026-12-16T00:00:00Z",
        answered: 2,
        answers: [NO_STYLE, NO_THREAD],
      });
    }
    if (path === "/api/activity/feedback/7/") return Response.json(OAKRIDGE_PERSON);
    if (path === "/api/activity/12/") {
      const before = asked.searchParams.get("before");
      if (before) return Response.json({ person: SHOP, more: false, rows: OLDER });
      return Response.json({ person: SHOP, more: true, rows });
    }
    return Response.json({ detail: "Not found." }, { status: 404 });
  });
  return {
    requests,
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
  expect(await dialog.findByRole("button", { name: /shop@example\.com/ })).toBeTruthy();
});

test("the /activity address opens Activity at once for staff", async () => {
  fakeBackend({ staff: true });
  window.history.replaceState(null, "", "/activity");
  render(<App />);

  const dialog = within(await screen.findByRole("dialog", { name: "Activity" }));
  expect(await dialog.findByRole("button", { name: /other@example\.com/ })).toBeTruthy();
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

test("the steps strip shows the time a reached step took, grey unreached ones and ? for unknown", async () => {
  fakeBackend({ staff: true });
  window.history.replaceState(null, "", "/activity");
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Activity" }));
  const shop = within(await dialog.findByRole("button", { name: "shop@example.com" }));

  const chip = (label: string) => shop.getByText(label).closest("li")!;
  expect(chip("Idea picked").textContent).toBe("Idea picked49 s");
  expect(chip("Idea picked").getAttribute("data-state")).toBe("reached");
  expect(chip("Ad finished").textContent).toBe("Ad finished12 min");
  expect(chip("Ad finished").getAttribute("data-stopped")).toBe("true");
  expect(chip("Watched").textContent).toBe("Watched?");
  expect(chip("Watched").getAttribute("data-state")).toBe("unknown");
  expect(chip("Came back").textContent).toBe("Came back");
  expect(chip("Came back").getAttribute("data-state")).toBe("unreached");
  expect(dialog.getByText(/recorded from/).textContent).toBe(
    "Visits, clicks, plays, downloads, offer views and link opens are recorded from Dec 16, 2026. " +
      "Before that, only what the app already saved is shown.",
  );
  const other = within(dialog.getByRole("button", { name: "other@example.com" }));
  expect(other.getByText("on now")).toBeTruthy();
  expect(shop.getByText("3 h ago").getAttribute("title")).toBe("Wed, Dec 16, 2026, 9:00:00 AM UTC");
  expect(dialog.getByText("waiting@example.com")).toBeTruthy();
});

test("a shop with its own link shows by name with Open thread, also before it has an account", async () => {
  const thread = {
    url: "https://mail.example/thread-1",
    wrote_to: "hello@copperline.example",
    from: "Instantly",
    reply: { id: 31, pile: "other" as const },
    letter: {
      letter: "B",
      says: "The ad wasn't good enough",
      at: "2026-12-16T09:00:00Z",
    },
    never_write: false,
  };
  const people = [
    { ...SHOP, shop: { name: "Copperline", switched_off: false, thread } },
    {
      ...SHOP,
      id: null,
      link: 7,
      email: "info@birchbloom.example",
      joined_at: null,
      last_seen_at: null,
      device: null,
      stopped_at: null,
      shop: { name: "Birch & Bloom", switched_off: true, thread: null },
    },
  ];
  fakeBackend({ staff: true, people });
  window.history.replaceState(null, "", "/activity");
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Activity" }));

  const started = await dialog.findByRole("button", { name: "Copperline, shop@example.com" });
  expect(
    within(started).getByText("You wrote to hello@copperline.example · Instantly"),
  ).toBeTruthy();
  expect(dialog.getByText(/^Answered/).textContent).toContain("“The ad wasn't good enough”");
  const open = dialog.getAllByRole("link", { name: /Open thread/ });
  expect(open.map((one) => one.getAttribute("href"))).toEqual([thread.url]);
  // No account yet: a row, with no timeline to open.
  expect(dialog.queryByRole("button", { name: /Birch & Bloom/ })).toBeNull();
  const waiting = within(dialog.getByText("Birch & Bloom").closest("li")!);
  expect(waiting.getByText("not started yet")).toBeTruthy();
  expect(waiting.getByText("link switched off")).toBeTruthy();
});

test("a shop that answered by letter and has no link shows by name, with no steps", async () => {
  const people = [
    {
      ...SHOP,
      id: null,
      link: null,
      thread: 4,
      steps: [],
      stopped_at: null,
      shop: {
        name: "Fern & Clay",
        switched_off: false,
        thread: {
          url: "https://mail.example/thread-4",
          wrote_to: "mia@fern.example",
          from: "Instantly",
          reply: { id: 40, pile: "other" as const },
          letter: { letter: "C", says: "The ads were fine", at: "2026-12-16T09:00:00Z" },
          never_write: false,
        },
      },
    },
  ];
  fakeBackend({ staff: true, people });
  window.history.replaceState(null, "", "/activity");
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Activity" }));
  const row = within((await dialog.findByText("Fern & Clay")).closest("li")!);
  expect(row.getByText(/^Answered/).textContent).toContain("“The ads were fine”");
  expect(row.queryByText("not started yet")).toBeNull();
  expect(row.queryByRole("list", { name: "Steps" })).toBeNull();
});

test("a person's timeline shows seconds, day headings, the gap lines and the replay link", async () => {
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

test("the Links tab lists sign-up links and shared videos, and a row unfolds its opens", async () => {
  fakeBackend({ staff: true });
  const user = setup();
  window.history.replaceState(null, "", "/activity");
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Activity" }));

  await user.click(dialog.getByRole("tab", { name: "Links" }));

  const videos = within(await dialog.findByRole("table", { name: "Shared videos" }));
  expect(videos.getByText("0:19 of 0:19")).toBeTruthy();
  expect(videos.getByRole("columnheader", { name: "People" })).toBeTruthy();
  expect(videos.queryByText(/Chrome/)).toBeNull();
  await user.click(videos.getByRole("button", { name: "Double Knot Ring" }));
  expect(videos.getByText(/Person 1 · opened · phone · Chrome/)).toBeTruthy();
  const steps = within(videos.getByRole("list", { name: "Steps of Person 1" }));
  expect(steps.getAllByRole("listitem").map((one) => [one.textContent, one.dataset.state])).toEqual(
    [
      ["Opened", "reached"],
      ["Watched to the end", "reached"],
      ["Saw the question", "reached"],
      ["Answered", "unreached"],
    ],
  );
  expect(videos.getByText("Not yet, the product looks wrong")).toBeTruthy();
  expect(
    videos.getByText(
      /Person 1 · answered “Not yet, the product looks wrong”: The clasp is too big\./,
    ),
  ).toBeTruthy();
  expect(
    videos.getByText(/Person 2 · pressed play, but it never started · computer · Chrome/),
  ).toBeTruthy();

  await user.click(videos.getByRole("button", { name: "Old Ring" }));
  expect(videos.getByText("Not recorded before Dec 16, 6:05 PM PT.")).toBeTruthy();

  const links = within(dialog.getByRole("table", { name: "Sign-up links" }));
  await user.click(links.getByRole("button", { name: "one-person link" }));
  expect(links.getByText(/phone · Safari/).textContent).toBe("Dec 15, 9:49:00 PM · phone · Safari");
});

test.each([
  [1, true, "1"],
  [0, false, "?"],
  [1, false, "1 or more"],
])("Saw question: %s seen, known %s, reads %s", async (saw, known, words) => {
  const video = LINKS.shared_videos[0];
  const step = { key: "saw_question", label: "Saw the question", at: null, took_seconds: null };
  fakeBackend({ staff: true });
  const answer = globalThis.fetch;
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) =>
    url === "/api/activity/links/"
      ? Promise.resolve(
          Response.json({
            sign_up_links: [],
            shared_videos: [
              {
                ...video,
                saw_question: saw,
                people_steps: [{ person: "Person 1", steps: [{ ...step, known }] }],
              },
            ],
          }),
        )
      : answer(url, init),
  );
  const user = setup();
  window.history.replaceState(null, "", "/activity");
  render(<App />);
  await user.click(await screen.findByRole("tab", { name: "Links" }));
  const table = within(await screen.findByRole("table", { name: "Shared videos" }));
  const at = table
    .getAllByRole("columnheader")
    .findIndex((one) => one.textContent === "Saw question");
  expect(table.getAllByRole("cell")[at].textContent).toBe(words);
});

test("This was me greys a shared link's row as yours, and Undo brings it back", async () => {
  const backend = fakeBackend({ staff: true });
  const user = setup();
  window.history.replaceState(null, "", "/activity");
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Activity" }));
  await user.click(dialog.getByRole("tab", { name: "Links" }));
  const videos = within(await dialog.findByRole("table", { name: "Shared videos" }));
  await user.click(videos.getByRole("button", { name: "Double Knot Ring" }));

  const opened = videos.getByText(/Person 1 · opened/).closest("li")!;
  await user.click(within(opened).getByRole("button", { name: "This was me" }));

  const mine = (await videos.findByText(/you · opened/)).closest("li")!;
  expect(mine.className).toBe("activity-mine");
  expect(backend.requests).toContain("/api/activity/rows/40/mine/");
  await user.click(within(mine).getByRole("button", { name: "Undo" }));
  expect(await videos.findByText(/Person 1 · opened/)).toBeTruthy();
});

test("the Feedback tab lists every answer, and a press opens all about that person", async () => {
  fakeBackend({ staff: true });
  const user = setup();
  window.history.replaceState(null, "", "/activity");
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Activity" }));
  await user.click(dialog.getByRole("tab", { name: "Feedback" }));

  const answers = within(await dialog.findByRole("list", { name: "Answers" }));
  expect(dialog.getByText(/watched to the end,/).textContent).toBe(
    "8 watched to the end, 5 saw the question, 2 answered",
  );
  const [oakridge, fern] = answers.getAllByRole("listitem");
  expect(oakridge.textContent).toContain("“I like slower videos”");
  expect(oakridge.textContent).toContain("Ad 1, watched 2 times, to the end");
  const thread = within(oakridge).getByRole("link", { name: "Open thread with Oakridge" });
  expect(thread.getAttribute("href")).toBe("https://mail.example/thread-1");
  expect(within(fern).getByText("No email thread found")).toBeTruthy();
  expect(within(fern).getByText("Its chat was deleted")).toBeTruthy();
  expect(within(fern).queryByRole("link")).toBeNull();

  await user.click(answers.getByRole("button", { name: /^Oakridge/ }));
  const person = within(await dialog.findByRole("region", { name: "Oakridge" }));
  expect(person.getByText("You wrote to hello@oakridge.example")).toBeTruthy();
  expect(person.getByLabelText("Ad 1").getAttribute("src")).toBe("/media/ads/ad1.mp4");
  expect(person.getByText(/to the end · phone · Safari/)).toBeTruthy();
  expect(person.getByText("Showing the newest 1 of 60.")).toBeTruthy();
  await user.click(person.getByRole("button", { name: "See everything they did in the app" }));
  expect(await dialog.findByRole("list", { name: "Timeline" })).toBeTruthy();

  await user.click(dialog.getByRole("tab", { name: "Feedback" }));
  await user.click(await dialog.findByRole("link", { name: "Open chat of Oakridge" }));
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Activity" })).toBeNull());
  await waitFor(() =>
    expect(document.querySelector(".chat-title")?.textContent).toBe("Double Knot Ring"),
  );

  await user.click(screen.getByRole("button", { name: "Back to Activity" }));
  const back = await screen.findByRole("tab", { name: "Feedback" });
  expect(back.getAttribute("aria-selected")).toBe("true");
});
