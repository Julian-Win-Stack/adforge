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
  ActivityVideo,
  CameShop,
  InTheApp,
  RowGroup,
  SentDays,
  SentRow,
  SentVideo,
  ShopChat,
  ShopChatMessage,
  SharedLinkRow,
  ShopGroup,
  ShopRow,
  ShopStory,
  Sitting,
  StoryBlock,
  StoryRow,
  Watcher,
  WholeShop,
} from "./activityApi";
import { sessionTitle } from "./sessionTitle";
import { ShopStoryView } from "./ShopStory";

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

const SENT_ROW: SentRow = {
  key: COPPERLINE.key,
  name: "Copperline",
  reason: null,
  nth: 2,
  typed_by_hand: true,
  sent: "3:48 PM · Instantly",
  app: null,
};
const QUIET_DAY = {
  sent: 1,
  opened: 0,
  watched: 0,
  end: 0,
  pressed_download: 0,
  answered: 0,
  started_after: 0,
};
const CAME: CameShop = {
  key: COPPERLINE.key,
  name: "Copperline",
  email: "hello@copperline.example",
  finished_ads: 1,
  how_far: { words: "Tapped the card button", money: true },
  on_now_since: null,
  day: "Today",
  lines: [
    { at: "1:01 AM", kind: "visit", tag: "18 min · 4 on screen", words: "Played finished ad 1" },
    { at: "12:56 AM", kind: "video", tag: "video you emailed", words: "Watched Ad 1 to the end" },
  ],
  more: 2,
  visits: "4 real visits on 2 days · before today: Dec 12",
  warnings: ["This browser also made Birch's account (Dec 14, 12:02 PM)"],
};
const IN_THE_APP: InTheApp = {
  counts: { shops: 2, finished: 1, tapped: 1, saved: 0, today: 1 },
  shops: [
    CAME,
    {
      ...CAME,
      key: "account:13",
      name: "second@example.com",
      email: "",
      on_now_since: "1:12 AM",
      finished_ads: 0,
      how_far: { words: "Signed up", money: false },
      day: "Today",
      lines: [{ at: "1:14 AM", kind: "now", tag: "now", words: "Played finished ad 1" }],
      more: 0,
      visits: "",
      warnings: [],
    },
  ],
  never_started: [
    { key: "shop:birch", name: "Birch & Bloom", email: "info@birch.example", opened: "Dec 14" },
  ],
  own: [{ account: 4, email: "staff@example.com", last_seen: "today, 1:10 AM" }],
};

/** Copperline opened Monday's video; eight shops didn't open Wednesday's. */
const DAYS: SentDays = {
  days: [
    {
      day: "2026-12-16",
      name: "Wed Dec 16",
      counts: { ...QUIET_DAY, sent: 8 },
      note: "",
      opened: [],
      not_opened: Array.from({ length: 8 }, (_, index) => ({
        ...SENT_ROW,
        key: `shop:${index}`,
        name: `Quiet shop ${index + 1}`,
        nth: 1,
        typed_by_hand: false,
      })),
    },
    {
      day: "2026-12-14",
      name: "Mon Dec 14",
      counts: { ...QUIET_DAY, opened: 1, watched: 1 },
      note: "Opens were not recorded before Dec 16.",
      opened: [
        {
          ...SENT_ROW,
          did: {
            words: "Watched 0:12 of 0:19",
            furthest: 12,
            length: 19,
            warn: false,
            more: ["2 people"],
          },
          first_open: { at: "4:39 PM", after: "51 min after", more: ["on a phone"] },
          app: { words: "In the app · stopped at ", bold: "Paid", after: "not since this email" },
          thread: "https://mail.example/thread-1",
          links: [{ name: "Ad 1", page: "https://app.example/watch/abc" }],
        },
      ],
      not_opened: [],
    },
  ],
  no_email: {
    videos: 2,
    shops: [{ name: "Birch & Bloom", made: "Dec 13", videos: 2, opened: 1 }],
  },
};

const SHOP_CHATS: Omit<ShopChat, "own">[] = [
  {
    chat: CHAT,
    account: 12,
    email: "hello@copperline.example",
    started_at: "2026-12-15T21:50:00Z",
    last_at: "2026-12-16T09:33:14Z",
    sent: 2,
  },
  {
    chat: { id: "session-9", name: "Birch Lamp", hidden: true },
    account: 13,
    email: "second@example.com",
    started_at: "2026-12-14T08:00:00Z",
    last_at: "2026-12-14T08:00:05Z",
    sent: 1,
  },
];
const SHOP_CHAT_MESSAGES: ShopChatMessage[] = [
  { id: 1, at: "2026-12-15T21:50:09Z", what: "Shop wrote", text: "video", by_staff: false },
  { id: 2, at: "2026-12-16T09:33:14Z", what: "Sent, then removed", text: null, by_staff: false },
];

const STORY_ROW: StoryRow = {
  id: "row-1",
  at: "2026-12-16T09:00:05Z",
  who: "shop",
  what: "Shop wrote",
  said: "yes",
  whole: null,
  after: "with 1 photo",
  chat: null,
  warn: false,
};
const STORY_BLOCK: StoryBlock = {
  start: "2026-12-16T09:00:05Z",
  end: "2026-12-16T09:01:10Z",
  length_seconds: 65,
  away_seconds: 7200,
  devices: ["computer, Chrome"],
  sentence: "Sent a message",
  by_staff: false,
  live: false,
  real: true,
  also: [
    {
      name: "Birch",
      email: "info@birch.example",
      did: [{ what: "opened its video Ad 2", at: "2026-12-16T08:53:58Z" }],
    },
  ],
  rows: [
    STORY_ROW,
    {
      ...STORY_ROW,
      id: "row-2",
      at: "2026-12-16T09:01:00Z",
      who: "agent",
      what: "Agent answered",
      said: "Which would you like?…",
      whole: "Which would you like? A or B",
      after: "",
    },
  ],
};
const STORY: ShopStory = {
  videos: [
    {
      id: 2,
      name: "Ad 2",
      sent_at: "2026-12-16T06:37:49Z",
      emailed: true,
      not_opened: "Not opened",
      people: [],
    },
    {
      id: 1,
      name: "Ad 1",
      sent_at: "2026-12-15T22:20:00Z",
      emailed: true,
      not_opened: null,
      people: [
        {
          opened_at: "2026-12-15T22:21:05Z",
          device: "phone",
          not_told_apart: false,
          watched: "watched to the end",
          to_the_end: true,
          warn: false,
          did: ["played twice", "downloaded"],
        },
        {
          opened_at: "2026-12-16T07:00:01Z",
          device: "computer",
          not_told_apart: false,
          watched: "watched to 0:05 of 0:19",
          to_the_end: false,
          warn: false,
          did: [],
        },
      ],
    },
  ],
  blocks: [
    STORY_BLOCK,
    {
      ...STORY_BLOCK,
      start: "2026-12-15T21:50:00Z",
      end: "2026-12-15T21:59:00Z",
      length_seconds: 540,
      away_seconds: null,
      sentence: "Made their account",
      by_staff: true,
      also: [],
    },
  ],
};

/** A row as the server gives it now, with its id, group and sitting. */
function told(
  id: string,
  at: string,
  group: RowGroup,
  label: string,
  more: Partial<ActivityRow> = {},
): ActivityRow {
  return {
    ...row(at, "click", label),
    id,
    group,
    sitting: 2,
    page: "load-2",
    recording: null,
    warn: false,
    by_staff: false,
    main_step: false,
    count: null,
    over_seconds: null,
    folded: null,
    ...more,
  };
}

const NEXT_PRESSES = ["09:00:05", "09:00:08"].map((time, index) =>
  told(`row-${index}`, `2026-12-16T${time}Z`, "presses", "Pressed “Next” in Ideas card"),
);
const FIRST_SITTING = [
  told("row-10", "2026-12-15T21:50:00Z", "looking", "Opened the app at /", { sitting: 1 }),
  told("row-11", "2026-12-15T21:51:00Z", "problems", "The app answered 502", {
    sitting: 1,
    warn: true,
  }),
];
const SECOND_SITTING = [
  told("fold-1", "2026-12-16T09:00:05Z", "presses", "Pressed “Next” 2 times in Ideas card", {
    by_staff: true,
    count: 2,
    over_seconds: 3,
    folded: NEXT_PRESSES,
  }),
  told("row-12", "2026-12-16T09:01:00Z", "videos", "Played scene 1's clip of ad 1 to 0:02", {
    kind: "play",
    details: { furthest: 2, length: 5, sound: true, rate: null },
    recording: { page: "load-2", at: "2026-12-16T09:01:00Z" },
    main_step: true,
  }),
];

const NO_COUNTS: Sitting["counts"] = {
  videos: 0,
  presses: 0,
  typing: 0,
  looking: 0,
  messages: 0,
  app: 0,
  money: 0,
  problems: 0,
  staff: 0,
  visitors: 0,
};
const SITTINGS: Sitting[] = [
  {
    number: 1,
    start: "2026-12-15T21:50:00Z",
    end: "2026-12-15T22:12:00Z",
    length_seconds: 1320,
    on_page_seconds: 900,
    active_seconds: 125,
    devices: ["phone, Safari"],
    counts: { ...NO_COUNTS, looking: 1, problems: 1 },
    sentence: "Looked around",
    recordings: [{ page: "load-1", at: "2026-12-15T21:50:00Z" }],
    by_staff: false,
    live: false,
  },
  {
    number: 2,
    start: "2026-12-16T09:00:05Z",
    end: "2026-12-16T09:01:10Z",
    length_seconds: 70,
    on_page_seconds: 70,
    active_seconds: null,
    devices: ["computer, Chrome"],
    counts: { ...NO_COUNTS, presses: 1, videos: 1 },
    sentence: "Played scene 1's clip of ad 1",
    recordings: [],
    by_staff: true,
    live: false,
  },
];
const FINISHED: ActivityVideo = {
  key: "finished_ad:1",
  kind: "finished_ad",
  name: "Finished ad 1",
  ad: 1,
  scene: null,
  session: CHAT,
  shown_at: "2026-12-15T22:09:00Z",
  seen_at: null,
  plays: 0,
  never_started: 0,
  failed_loads: 0,
  watched_seconds: null,
  furthest: null,
  length: 21.4,
  to_the_end: 0,
  first_played_at: null,
  last_played_at: null,
  downloads: ["2026-12-15T22:09:06Z"],
  downloads_stopped: 0,
  links_made: 0,
  warn: false,
  sentence: "Finished ad 1: never played in the app · downloaded Dec 15, 2:09 PM",
};

/** The server's whole answer now. `paged` gives the first sitting's rows only when asked. */
function story(asked: URL, paged: boolean) {
  const raw = asked.searchParams.has("raw");
  const before = asked.searchParams.has("before");
  const second = raw ? [...NEXT_PRESSES, SECOND_SITTING[1]] : SECOND_SITTING;
  return {
    person: SHOP,
    videos: [FINISHED],
    sittings: SITTINGS,
    notes: ["Nothing came from their browser for 12 min: it may block the app's records."],
    more: paged && !before,
    rows: before ? FIRST_SITTING : paged ? second : [...FIRST_SITTING, ...second],
  };
}

/** Stands in for the server: who is signed in, their chats, and the Activity reads. */
function fakeBackend({ staff, now }: { staff: boolean; now?: "whole" | "paged" }) {
  const requests: string[] = [];
  const shops = [COPPERLINE, BIRCH];
  const count = (group: ShopGroup) => shops.filter((one) => one.groups.includes(group)).length;
  let rows = [...NEWEST];
  const mine = new Set<number>();
  const owned = new Set<number>();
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
    if (path === "/api/activity/in-the-app/") return Response.json(IN_THE_APP);
    if (path === "/api/activity/shops/days/") return Response.json(DAYS);
    if (path === "/api/activity/shops/one/") {
      if (![COPPERLINE.key, "account:12"].includes(asked.searchParams.get("key")!)) {
        return Response.json({ detail: "Not found." }, { status: 404 });
      }
      const seen = mine.has(OPENED.id)
        ? { ...VIDEO, opened: false, said: "not opened yet", people: [], mine: [OPENED] }
        : VIDEO;
      const told = now ? { story: STORY } : {};
      const link_page_rows = now ? FIRST_SITTING.map((one) => ({ ...one, sitting: null })) : [];
      return Response.json({ ...WHOLE, ...told, ask, videos: [seen], link_page_rows });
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
    if (path === "/api/activity/chats/") {
      return Response.json({
        chats: SHOP_CHATS.map((one) => ({ ...one, own: owned.has(one.account) })),
      });
    }
    if (path === `/api/activity/chats/${CHAT.id}/`) {
      return Response.json({ messages: SHOP_CHAT_MESSAGES });
    }
    const owning = path.match(/^\/api\/activity\/accounts\/(\d+)\/own\/$/);
    if (owning && init?.method === "POST") {
      const said = JSON.parse(init.body as string) as { own: boolean };
      if (said.own) owned.add(Number(owning[1]));
      else owned.delete(Number(owning[1]));
      return new Response(null, { status: 204 });
    }
    if (path === "/api/activity/links/") return Response.json(LINKS);
    if (path === "/api/activity/12/" && now) {
      if (asked.searchParams.get("as") === "text") return new Response("Finished ad 1: never");
      return Response.json(story(asked, now === "paged"));
    }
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
  vi.restoreAllMocks();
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
  expect(await dialog.findByRole("button", { name: "Open second@example.com" })).toBeTruthy();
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

/** Activity as its address opens it. */
async function activity() {
  window.history.replaceState(null, "", "/activity");
  render(<App />);
  return within(await screen.findByRole("dialog", { name: "Activity" }));
}

/** Activity on its list of shops. */
async function shopsList() {
  const dialog = await activity();
  act(() => dialog.getByRole("tab", { name: "Shops" }).click());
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

test("an open shop starts with its story, to the second, and opens the timeline at a stretch", async () => {
  fakeBackend({ staff: true, now: "whole" });
  const user = setup();
  const { dialog } = await shopsList();
  await user.click(dialog.getByRole("button", { name: "Open Copperline" }));

  const story = within(await dialog.findByRole("region", { name: "What they did" }));
  const videos = within(story.getByRole("list", { name: "Videos you sent, in short" }));
  expect(
    videos
      .getAllByRole("listitem")
      .map((one) => [...one.children].flatMap((part) => [part, ...part.querySelectorAll("p")]))
      .map((parts) => parts.filter((one) => one.tagName !== "DIV").map((one) => one.textContent)),
  ).toEqual([
    ["Ad 2 · sent Wed Dec 16, 6:37:49 AM", "Not opened"],
    [
      "Ad 1 · sent Tue Dec 15, 10:20:00 PM",
      "Watched to the end · opened Tue Dec 15, 10:21:05 PM on a phone · played twice · downloaded",
      "Opened again Wed Dec 16, 7:00:01 AM on a computer · watched to 0:05 of 0:19",
    ],
  ]);

  expect(story.getByText("Each time they came to the app · 2 times on 2 days")).toBeTruthy();
  const today = within(
    story.getByRole("region", { name: "Today, Wed Dec 16 · 9:00:05 AM to 9:01:10 AM" }),
  );
  expect(today.getByText("came back after 2 h")).toBeTruthy();
  expect(today.getByText(/This browser is also info@birch.example/).textContent).toBe(
    "This browser is also info@birch.example: opened its video Ad 2, Wed Dec 16, 8:53:58 AM",
  );
  expect(today.getAllByRole("listitem")[0].textContent).toBe(
    "9:00:05 AMShop wrote: “yes” with 1 photo",
  );
  await user.click(today.getByRole("button", { name: "Show all" }));
  expect(today.getByText("“Which would you like? A or B”")).toBeTruthy();

  // An older day is one line until it is pressed.
  const older = within(
    story.getByRole("region", { name: "Tue Dec 15 · 9:50:00 PM to 9:59:00 PM" }),
  );
  expect(older.getByText("Made their account")).toBeTruthy();
  expect(older.getByText("(probably you)")).toBeTruthy();
  expect(older.queryByRole("list")).toBeNull();
  await user.click(older.getByRole("button", { name: /Tue Dec 15/ }));
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    const first = this.matches(".activity-row") && this.textContent!.includes("9:50:00 PM");
    return new DOMRect(0, first ? 500 : 0, 0, 0);
  });
  await user.click(older.getByRole("button", { name: /Show every tap and scroll/ }));

  const sitting = await dialog.findByRole("region", { name: "Sitting 1" });
  await waitFor(() => expect(sitting.getAttribute("data-open")).toBe("true"));
  // The timeline stands on the moment the block began, not on its newest row.
  await waitFor(() => expect(sitting.closest("section.activity-whole")!.scrollTop).toBe(500));
  expect(dialog.getByRole("region", { name: "Sitting 2" }).getAttribute("data-open")).toBeNull();
});

test("Chats lists shops' chats with exact times, and staff's own go under one line", async () => {
  fakeBackend({ staff: true });
  const user = setup();
  const { dialog } = await shopsList();
  await user.click(dialog.getByRole("tab", { name: "Chats" }));

  const shops = within(await dialog.findByRole("table", { name: "Shops' chats" }));
  expect(shops.getByText("Today, 9:33:14 AM")).toBeTruthy();
  expect(shops.getByText("Mon Dec 14, 8:00:05 AM")).toBeTruthy();
  expect(shops.getByText("deleted by the shop")).toBeTruthy();

  await user.click(shops.getByRole("button", { name: "Birch Lamp" }));
  expect(shops.queryByRole("link", { name: "Open chat" })).toBeNull();
  await user.click(shops.getByRole("switch", { name: "This account is mine" }));
  await user.click(await dialog.findByRole("button", { name: "Yours · 1 chat" }));
  expect(
    within(dialog.getByRole("table", { name: "Your chats" })).getByText("second@example.com"),
  ).toBeTruthy();
  expect(shops.queryByText("second@example.com")).toBeNull();

  await user.click(shops.getByRole("button", { name: sessionTitle(CHAT, { staff: true }) }));
  const messages = within(await shops.findByRole("list", { name: "Messages" }));
  expect(messages.getAllByRole("listitem").map((one) => one.textContent)).toEqual([
    "Tue Dec 15, 9:50:09 PMShop wrote: “video”",
    "Wed Dec 16, 9:33:14 AMSent, then removed",
  ]);
  await user.click(shops.getByRole("link", { name: "Open chat" }));
  await waitFor(() => expect(screen.queryByRole("dialog", { name: "Activity" })).toBeNull());
  await user.click(await screen.findByRole("button", { name: "Back to Activity" }));
  expect(await screen.findByRole("list", { name: "Messages" })).toBeTruthy();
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

/** The page of a shop whose server tells sittings and videos. */
async function wholeStory(now: "whole" | "paged" = "whole") {
  const backend = fakeBackend({ staff: true, now });
  window.history.replaceState(null, "", "/activity/12");
  const user = setup();
  render(<App />);
  const dialog = within(await screen.findByRole("dialog", { name: "Activity" }));
  await dialog.findByRole("region", { name: "Sitting 2" });
  const sitting = (number: number) =>
    within(dialog.getByRole("region", { name: `Sitting ${number}` }));
  const heading = (number: number) =>
    within(sitting(number).getByRole("heading", { name: /#/ })).getByRole("button");
  return { backend, user, dialog, sitting, heading };
}

test("a video's line says what was done with it, and the notes say what can't be told", async () => {
  const { dialog } = await wholeStory();
  const videos = within(dialog.getByRole("list", { name: "Videos" }));
  expect(videos.getByText("Finished ad 1")).toBeTruthy();
  expect(videos.getByText("never played in the app")).toBeTruthy();
  expect(videos.getByText(/downloaded Dec 15, 2:09 PM/)).toBeTruthy();
  expect(dialog.getByText(/Nothing came from their browser for 12 min/)).toBeTruthy();
});

test("the newest sitting is open, and one the reader opens stays open", async () => {
  const { dialog, sitting, heading, user } = await wholeStory();
  expect(
    sitting(1).getByText(/22 min · 15 min on the page · 2 min 5 s doing something/),
  ).toBeTruthy();
  expect(sitting(1).getByText("1 problem", { exact: false })).toBeTruthy();
  expect(dialog.getByText("10 h 48 min away")).toBeTruthy();
  expect(sitting(1).getByRole("link", { name: "Watch recording" }).getAttribute("href")).toBe(
    "/activity/12/recordings/load-1?at=2026-12-15T21%3A50%3A00Z",
  );
  expect(sitting(1).queryByText("Opened the app at /")).toBeNull();
  expect(sitting(2).getByText("Pressed “Next” 2 times in Ideas card")).toBeTruthy();
  expect(sitting(2).getAllByText("probably you")).toHaveLength(2);

  await user.click(heading(1));
  await user.click(heading(2));
  await act(() => vi.advanceTimersByTimeAsync(30_000));

  expect(sitting(1).getByText("Opened the app at /")).toBeTruthy();
  expect(heading(2).getAttribute("aria-expanded")).toBe("false");
});

test("a folded row opens to its rows, and any row to what is stored about it", async () => {
  const { sitting, user } = await wholeStory();
  const writeText = vi.spyOn(navigator.clipboard, "writeText");
  await user.click(sitting(2).getByRole("button", { name: /^Show the 2 rows inside/ }));
  const inside = within(sitting(2).getByRole("list", { name: "Rows inside" }));
  expect(inside.getAllByText("Pressed “Next” in Ideas card")).toHaveLength(2);

  await user.click(sitting(2).getByRole("button", { name: /^Details of “Played/ }));
  const details = sitting(2).getByLabelText("Stored details");
  expect([...details.children].map((one) => one.textContent)).toEqual([
    "furthest2",
    "length5",
    "soundtrue",
    "ratenull",
  ]);
  const facts = sitting(2).getByLabelText("The row").textContent;
  for (const fact of ["row-12", "load-2", "2026-12-16T09:01:00.000Z"])
    expect(facts).toContain(fact);
  for (const link of sitting(2).getAllByRole("link", { name: "Watch from here" })) {
    expect(link.getAttribute("href")).toBe(
      "/activity/12/recordings/load-2?at=2026-12-16T09%3A01%3A00Z",
    );
  }

  await user.click(sitting(2).getByRole("button", { name: "Copy JSON" }));
  expect(await sitting(2).findByText("Copied")).toBeTruthy();
  expect(JSON.parse(await copied(writeText))).toMatchObject({ id: "row-12", kind: "play" });
});

/** What was put on the clipboard, by whichever way the browser offers. */
async function copied(writeText: { mock: { calls: unknown[][] } }): Promise<string> {
  const written = writeText.mock.calls.at(-1)?.[0];
  return typeof written === "string" ? written : navigator.clipboard.readText();
}

test("a kind's chip hides its rows, and the search narrows every sitting by words", async () => {
  const { dialog, sitting, user } = await wholeStory();
  await user.click(dialog.getByRole("button", { name: "Presses 1" }));
  expect(sitting(2).queryByText(/^Pressed “Next”/)).toBeNull();
  expect(sitting(2).getByText(/^Played scene 1's clip of ad 1 to/)).toBeTruthy();
  await user.click(dialog.getByRole("button", { name: "Presses 1" }));
  expect(sitting(2).getByText(/^Pressed “Next”/)).toBeTruthy();

  const search = dialog.getByRole("searchbox", { name: "Search the timeline" });
  await user.type(search, "OPENED the app");
  expect(sitting(1).getByText("Opened the app at /")).toBeTruthy();
  expect(dialog.queryByRole("region", { name: "Sitting 2" })).toBeNull();
  await user.type(search, " nowhere");
  expect(dialog.getByText("Nothing fits.")).toBeTruthy();
});

test("Problems only and a sitting opened late bring the rows not loaded yet", async () => {
  const { backend, dialog, sitting, heading, user } = await wholeStory("paged");
  const earlier = () => backend.requests.filter((url) => url.includes("before=")).length;
  expect(earlier()).toBe(0);
  await user.click(heading(1));
  expect(await sitting(1).findByText("Opened the app at /")).toBeTruthy();
  expect(earlier()).toBe(1);

  await user.click(dialog.getByRole("button", { name: "Problems only" }));
  expect(sitting(1).getByText("The app answered 502")).toBeTruthy();
  expect(sitting(1).queryByText("Opened the app at /")).toBeNull();
  expect(dialog.queryByRole("region", { name: "Sitting 2" })).toBeNull();
});

test("a look for something goes through the rows not loaded yet", async () => {
  const { dialog, user } = await wholeStory("paged");
  await user.click(dialog.getByRole("button", { name: "Problems only" }));
  expect(await dialog.findByText("The app answered 502")).toBeTruthy();
});

test("a shop's panel lists what was done on its own link's page", async () => {
  fakeBackend({ staff: true, now: "whole" });
  const user = setup();
  const { dialog } = await shopsList();
  await user.click(dialog.getByRole("button", { name: "Open Copperline" }));
  const done = within(await dialog.findByRole("list", { name: "On its own link's page" }));
  expect(done.getByText("Opened the app at /")).toBeTruthy();
});

test("Raw rows shows every stored row, and the whole can be copied as text", async () => {
  const { dialog, sitting, user } = await wholeStory();
  const writeText = vi.spyOn(navigator.clipboard, "writeText");
  const json = () => dialog.getByRole("link", { name: "Open JSON" }).getAttribute("href");
  expect(json()).toBe("/api/activity/12/");
  await user.click(dialog.getByRole("button", { name: "Copy as text" }));
  expect(await dialog.findByText("Copied")).toBeTruthy();
  expect(await copied(writeText)).toBe("Finished ad 1: never");

  await user.click(dialog.getByRole("button", { name: "Raw rows" }));
  await waitFor(() =>
    expect(sitting(2).getAllByText("Pressed “Next” in Ideas card")).toHaveLength(2),
  );
  expect(json()).toBe("/api/activity/12/?raw=1");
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

/** Activity on By day. */
async function byDay(user: ReturnType<typeof setup>) {
  const { dialog } = await shopsList();
  await user.click(dialog.getByRole("tab", { name: "By day" }));
  return dialog;
}

test("By day opens on the newest day, and a press on a day's head opens or closes it", async () => {
  fakeBackend({ staff: true });
  const user = setup();
  const dialog = await byDay(user);

  const quiet = () =>
    within(dialog.getByRole("list", { name: "Not opened yet, Wed Dec 16" })).getAllByRole(
      "listitem",
    ).length;
  const newest = await dialog.findByRole("button", { name: /Wed Dec 16 8 shops/ });
  expect(newest.getAttribute("aria-expanded")).toBe("true");
  expect(quiet()).toBe(6);
  await user.click(dialog.getByRole("button", { name: "Show 2 more" }));
  expect(quiet()).toBe(8);

  const older = dialog.getByRole("button", { name: /Mon Dec 14 1 shop$/ });
  expect(older.getAttribute("aria-expanded")).toBe("false");
  expect(dialog.queryByText("Copperline")).toBeNull();
  await user.click(older);
  const row = within(dialog.getByRole("list", { name: "Opened it, Mon Dec 14" }));
  expect(row.getByText("2nd video")).toBeTruthy();
  expect(row.getByText("typed by hand")).toBeTruthy();
  expect(row.getByText("sent 3:48 PM · Instantly")).toBeTruthy();
  expect(row.getByText(/not since this email/).textContent).toBe(
    "In the app · stopped at Paid (not since this email)",
  );
  expect(row.getByRole("link", { name: "Watch link ↗" }).getAttribute("href")).toBe(
    "https://app.example/watch/abc",
  );

  await user.click(newest);
  await act(async () => vi.advanceTimersByTime(30_000));
  expect(newest.getAttribute("aria-expanded")).toBe("false");
});

test("a shop opened from By day leads back to its day, also from its chat", async () => {
  fakeBackend({ staff: true });
  const user = setup();
  const dialog = await byDay(user);
  await user.click(await dialog.findByRole("button", { name: /Mon Dec 14/ }));
  const everything = dialog.getByRole("button", { name: "Everything it did, Copperline" });
  await user.click(everything);
  const shop = within(await dialog.findByRole("region", { name: "Copperline" }));
  await user.click(await shop.findByRole("button", { name: "Back to Mon Dec 14" }));
  expect(dialog.queryByRole("region", { name: "Copperline" })).toBeNull();
  await waitFor(() => expect(document.activeElement).toBe(everything));

  await user.click(everything);
  await user.click(await dialog.findByRole("link", { name: "Open the chat you made for it" }));
  await user.click(await screen.findByRole("button", { name: "Back to Activity" }));
  await screen.findByRole("button", { name: "Back to Mon Dec 14" });
  expect(
    screen.getByRole("button", { name: /Mon Dec 14 1 shop/ }).getAttribute("aria-expanded"),
  ).toBe("true");
});

test("By day lists the videos no email was found for", async () => {
  fakeBackend({ staff: true });
  const user = setup();
  const dialog = await byDay(user);
  await user.click(await dialog.findByRole("button", { name: "Show them" }));
  expect(dialog.getByRole("list", { name: "Videos with no email found" }).textContent).toBe(
    "Birch & Bloom · link made Dec 13 · 2 videos · 1 opened",
  );
});

test("In the app tells the last day each shop came, how far it got and who it may be", async () => {
  fakeBackend({ staff: true });
  const dialog = await activity();
  const shops = within(await dialog.findByRole("list", { name: "Shops in the app" }));
  const [first, second] = shops
    .getAllByRole("listitem")
    .filter((one) => one.classList.contains("came-row"));
  expect(dialog.getByText("2 shops have an account.").parentElement!.textContent).toContain(
    "1 finished an ad · 1 tapped the card button · none saved a card · 1 came today.",
  );
  for (const words of [
    "1 ad",
    "Tapped the card button",
    "Today",
    "1:01 AM 18 min · 4 on screen Played finished ad 1",
    "12:56 AM video you emailed Watched Ad 1 to the end",
    "+2 more that day",
    "4 real visits on 2 days · before today: Dec 12",
    "This browser also made Birch's account (Dec 14, 12:02 PM)",
  ]) {
    expect(first.textContent).toContain(words);
  }
  expect(second.textContent).toBe(
    "second@example.com0 ads Signed upOn now · since 1:12 AM1:14 AM now Played finished ad 1",
  );
});

test("a shop opened from In the app leads back to it, and an open group stays open", async () => {
  const backend = fakeBackend({ staff: true });
  const user = setup();
  const dialog = await activity();
  const group = await dialog.findByRole("button", {
    name: /Opened their own link, never started · 1 · newest: Dec 14/,
  });
  await user.click(group);
  const asks = () => backend.requests.filter((url) => url === "/api/activity/in-the-app/").length;
  const before = asks();
  await act(async () => vi.advanceTimersByTime(30_000));
  await waitFor(() => expect(asks()).toBe(before + 1));
  expect(dialog.getByRole("button", { name: "Open Birch & Bloom" })).toBeTruthy();

  await user.click(dialog.getByRole("button", { name: "Open Copperline" }));
  await user.click(await dialog.findByRole("button", { name: "Back to In the app" }));
  expect(dialog.queryByRole("region", { name: "Copperline" })).toBeNull();
  await waitFor(() =>
    expect(document.activeElement).toBe(dialog.getByRole("button", { name: "Open Copperline" })),
  );
});

test("quick looks next to each other are one line, which opens to show them", async () => {
  const user = setup();
  const look = (day: number, more: Partial<StoryBlock> = {}): StoryBlock => ({
    ...STORY_BLOCK,
    start: `2026-12-${day}T09:00:05Z`,
    end: `2026-12-${day}T09:00:09Z`,
    real: false,
    also: [],
    ...more,
  });
  render(
    <ShopStoryView
      story={{
        videos: [],
        blocks: [look(14), look(13, { by_staff: true }), look(12), look(11), look(10)],
      }}
      noPerson={null}
      onOpenChat={() => {}}
      onOpenTimeline={() => {}}
    />,
  );
  const shown = () => screen.getAllByRole("region", { name: /9:00:05 AM/ }).length;
  expect(shown()).toBe(2);
  await user.click(screen.getByRole("button", { name: "3 quick looks · Dec 10 to Dec 12" }));
  expect(shown()).toBe(5);
});
