// Staff's Activity page (spec #1766, "Read API"): who did what in the app, and when.
import type { eventWithTime } from "@rrweb/types";
import { ApiError, apiFetch } from "./api";
import type { Pile } from "./outreachApi";

/** One of the twelve main steps, in the order the server gives them. */
export type ActivityStep = {
  key: string;
  label: string;
  at: string | null;
  took_seconds: number | null;
  /** False when the step has no time and may have happened before recording began. */
  known: boolean;
};

/** The shop a link was made for, and the email thread Julian wrote to it in, with the pile
 * of its reply there. */
export type ActivityShop = {
  name: string;
  switched_off: boolean;
  thread: {
    url: string;
    wrote_to: string;
    from: string;
    reply: { id: number; pile: Pile } | null;
    /** The answer the shop picked by letter in a follow-up email. */
    letter: { letter: string; says: string; at: string } | null;
    never_write: boolean;
  } | null;
};

export type ActivityPerson = {
  /** Null for a shop with its own link and no account yet. */
  id: number | null;
  email: string;
  joined_at: string | null;
  joined_by: string | null;
  last_seen_at: string | null;
  on_now: boolean;
  device: string | null;
  visits: number;
  days: number;
  chats: number;
  ads_finished: number;
  steps: ActivityStep[];
  stopped_at: string | null;
  /** Only for a shop with its own link (ticket #2016). */
  shop?: ActivityShop | null;
  /** The link's own id, on a shop with no account yet. */
  link?: number | null;
  /** The email thread's id, on a shop with no link that answered a follow-up by letter. */
  thread?: number | null;
};

/** The kinds of thing a row can be, each a chip that shows or hides them. */
export type RowGroup =
  | "videos"
  | "presses"
  | "typing"
  | "looking"
  | "messages"
  | "app"
  | "money"
  | "problems"
  | "staff"
  | "visitors";

type RowChat = { id: string; name: string; hidden: boolean };

/** A page load's kept screen recording, and the moment to open it at. */
export type RecordingMoment = { page: string; at: string };

/** One thing on the timeline (spec #2138, "K. Reading"). The keys with a `?` are missing only
 * from an older server's answer, while a deploy goes on. */
export type ActivityRow = {
  at: string;
  kind: string;
  by: "owner" | "app" | "staff" | "visitor";
  label: string;
  text: string | null;
  session: RowChat | null;
  details: Record<string, unknown>;
  /** From the end of the row before it. */
  gap: { seconds: number; on_page_seconds: number | null } | null;
  id?: string;
  group?: RowGroup;
  /** The `number` of its sitting. */
  sitting?: number | null;
  /** The page load it happened in. */
  page?: string | null;
  recording?: RecordingMoment | null;
  warn?: boolean;
  by_staff?: boolean;
  main_step?: boolean;
  /** The next three only on a row that folds others. */
  count?: number | null;
  over_seconds?: number | null;
  folded?: ActivityRow[] | null;
};

/** What was done with one video or sound, all visits together. */
export type ActivityVideo = {
  key: string;
  kind: "finished_ad" | "clip" | "own_video" | "sound" | "video";
  name: string;
  ad: number | null;
  scene: number | null;
  session: RowChat | null;
  shown_at: string | null;
  seen_at: string | null;
  plays: number;
  never_started: number;
  failed_loads: number;
  watched_seconds: number | null;
  furthest: number | null;
  length: number | null;
  to_the_end: number;
  first_played_at: string | null;
  last_played_at: string | null;
  downloads: string[];
  downloads_stopped: number;
  links_made: number;
  /** It wouldn't load or start, and never played after. */
  warn: boolean;
  /** Starts with the name and ": ", its parts joined by " · ". */
  sentence: string;
};

/** One stretch of using the app, with no 30 minutes away inside it. */
export type Sitting = {
  number: number;
  start: string;
  end: string;
  length_seconds: number;
  on_page_seconds: number | null;
  active_seconds: number | null;
  devices: string[];
  counts: Record<RowGroup, number>;
  sentence: string;
  recordings: RecordingMoment[];
  by_staff: boolean;
  live: boolean;
};

export type PersonActivity = {
  person: ActivityPerson;
  more: boolean;
  rows: ActivityRow[];
  videos?: ActivityVideo[];
  /** Oldest first, covering the whole history, also where `rows` doesn't reach yet. */
  sittings?: Sitting[];
  /** What in it can't be trusted, in words. */
  notes?: string[];
};

export type SignUpLinkActivity = {
  kind: string;
  email: string | null;
  made_at: string;
  working: boolean;
  opens: number;
  last_opened_at: string | null;
  accounts_made: number;
  opened: { at: string; device: string; browser: string }[];
};

export type ActivityLinks = { sign_up_links: SignUpLinkActivity[] };

/** How far a shop got, each one a number to press (backend/activity/shops.py:GROUPS). */
export type ShopGroup =
  | "sent"
  | "opened"
  | "watched"
  | "part"
  | "end"
  | "downloaded"
  | "saw_question"
  | "answered"
  | "watched_no_app"
  | "watched_in_app"
  | "in_app";

/** One row of the Shops tab. Its sentences are the server's. */
export type ShopRow = {
  key: string;
  /** The shop's account, if it has one. */
  account: number | null;
  name: string;
  /** Its email, how many videos, when they were sent. */
  facts: string[];
  /** Why this is a chat and not a shop. */
  reason: string | null;
  groups: ShopGroup[];
  video: { words: string; more: string[]; furthest: number | null; length: number | null };
  note: { words: string; warn: boolean } | null;
  app: { words: string; bold: string };
  steps: ActivityStep[];
  stopped_at: string | null;
  when: string | null;
  on_now: boolean;
  shop: ActivityShop | null;
  /** What the search looks in, in small letters. */
  search: string;
};

export type ShopList = {
  shops: ShopRow[];
  counts: Record<ShopGroup | "all", number>;
  /** The sentences under the list. */
  notes: string[];
  not_confirmed: { email: string; at: string }[];
};

export type DayCount =
  "sent" | "opened" | "watched" | "end" | "pressed_download" | "answered" | "started_after";

/** Where a shop is in the app: `words`, then `bold`, then `after`. */
export type AppLine = { words: string; bold: string; after: string };

/** A shop on one day of By day, whose videos of that day nobody opened. Its sentences are the
 * server's. */
export type SentRow = {
  key: string;
  name: string;
  /** Why this is a chat and not a shop. */
  reason: string | null;
  /** Which of the days it was sent videos on this is, from 1. */
  nth: number;
  typed_by_hand: boolean;
  /** "3:48 PM · Gmail · mr.phyonyanwin". */
  sent: string;
  /** Null when it has no account; on an opened row there is always one. */
  app: AppLine | null;
};

export type OpenedRow = SentRow & {
  did: {
    words: string;
    furthest: number | null;
    length: number | null;
    warn: boolean;
    more: string[];
  };
  first_open: { at: string; after: string; more: string[] };
  app: AppLine;
  /** The email thread's page. */
  thread: string | null;
  links: { name: string; page: string }[];
};

export type SentDay = {
  /** "2026-12-30". */
  day: string;
  /** "Wed Dec 30". */
  name: string;
  counts: Record<DayCount, number>;
  /** That opens were not recorded yet, or nothing. */
  note: string;
  opened: OpenedRow[];
  not_opened: SentRow[];
};

/** Every day a video was sent, newest first, and the videos no email was found for. */
export type SentDays = {
  days: SentDay[];
  no_email: {
    videos: number;
    shops: { name: string; made: string; videos: number; opened: number }[];
  };
};

export type ChatOfShop = { id: string; name: string; hidden: boolean };

/** One thing that happened on a shared link: "played to 0:22 of 0:22, to the end". */
export type SharedLinkRow = {
  id: number;
  at: string;
  what: string;
  device: string;
  browser: string;
};

export type WatcherStep = {
  key: string;
  label: string;
  state: "reached" | "no" | "unknown";
  at: string | null;
  /** What to say in place of the time. */
  words: string | null;
  furthest: number | null;
  length: number | null;
  warn: boolean;
};

/** One browser that opened a video we sent. */
export type Watcher = {
  name: string;
  device: string;
  browser: string;
  /** Who it is, and whether anything proves it. */
  who: { words: string; sure: boolean } | null;
  steps: WatcherStep[];
  answer: { words: string; text: string } | null;
  rows: SharedLinkRow[];
};

export type SentVideo = {
  id: number;
  name: string;
  length: number | null;
  chat: ChatOfShop;
  /** The page the shop saw. */
  page: string;
  /** Null once the file is no longer kept. */
  file: string | null;
  works: boolean;
  emailed_at: string | null;
  made_at: string;
  opened: boolean;
  /** "2 people opened it", "not opened yet". */
  said: string;
  not_recorded: string | null;
  people: Watcher[];
  not_told_apart: { words: string; rows: SharedLinkRow[] } | null;
  /** Staff's own looks, which count nowhere. */
  mine: SharedLinkRow[];
};

/** The shops with an account, by when each last really came. Days and times are Pacific. */
export type InTheApp = {
  counts: { shops: number; finished: number; tapped: number; saved: number; today: number };
  /** Whoever is on now first, then the newest first. */
  shops: CameShop[];
  /** Opened their own link and have no account, the newest open first. */
  never_started: { key: string; name: string; email: string; opened: string }[];
  /** Staff's own accounts, which count nowhere. */
  own: { account: number; email: string; last_seen: string | null }[];
};

export type CameShop = {
  key: string;
  name: string;
  /** Empty when it is the name. */
  email: string;
  finished_ads: number;
  /** The furthest step it reached; `money` for one about its card or a payment. */
  how_far: { words: string; money: boolean };
  on_now_since: string | null;
  /** The last day it came: "Today", "Wed Dec 23". */
  day: string;
  /** What it did that day, newest first, and how many lines were left out. */
  lines: CameLine[];
  more: number;
  /** Its visits so far: "4 real visits on 2 days · before today: Dec 22". */
  visits: string;
  warnings: string[];
};

export type CameLine = {
  at: string;
  kind: "now" | "visit" | "video";
  /** How long the visit was, or which kind of line it is. */
  tag: string;
  words: string;
};

/** What one shop did, told from the start: the videos it was sent, and each time it came. */
export type ShopStory = {
  videos: StoryVideo[];
  /** Newest first. */
  blocks: StoryBlock[];
};

export type StoryVideo = {
  id: number;
  name: string;
  sent_at: string;
  /** False when its link was made and no email of ours carried it. */
  emailed: boolean;
  /** Said when nobody is known to have opened it. */
  not_opened: string | null;
  /** Each browser that opened it, first come first. */
  people: {
    opened_at: string;
    device: string;
    /** From before one person was told apart from another. */
    not_told_apart: boolean;
    watched: string;
    to_the_end: boolean;
    warn: boolean;
    did: string[];
  }[];
};

/** One time the shop came to the app: a stretch with no 10 minutes away. */
export type StoryBlock = {
  start: string;
  end: string;
  length_seconds: number;
  /** How long it was away before; null for the first time. */
  away_seconds: number | null;
  devices: string[];
  sentence: string;
  by_staff: boolean;
  live: boolean;
  /** The shop did something, or had the app on its screen for 30 seconds; else a quick look. */
  real: boolean;
  /** Other shops this browser is known to be too, with what shows it. */
  also: { name: string; email: string; did: { what: string; at: string }[] }[];
  rows: StoryRow[];
};

export type StoryRow = {
  id: string;
  at: string;
  who: "shop" | "agent" | "app" | "staff";
  what: string;
  /** Words that were written, cut short; `whole` has them all when they were. */
  said: string;
  whole: string | null;
  /** What follows the words: "with 1 photo". */
  after: string;
  chat: ChatOfShop | null;
  warn: boolean;
};

/** A row of staff's Chats tab: a chat of a shop's account. */
export type ShopChat = {
  chat: ChatOfShop;
  account: number;
  email: string;
  started_at: string;
  /** When the shop last wrote in it. */
  last_at: string | null;
  /** How many messages the shop sent. */
  sent: number;
  /** Staff said this account is their own. */
  own: boolean;
};

export type ShopChatMessage = {
  id: number;
  at: string;
  what: string;
  /** Null on one the shop took back: its words are gone. */
  text: string | null;
  by_staff: boolean;
};

/** Everything about one shop. */
export type WholeShop = {
  key: string;
  account: number | null;
  name: string;
  email: string;
  reason: string | null;
  shop: ActivityShop | null;
  threads: NonNullable<ActivityShop["thread"]>[];
  /** Whether staff can have an email written to it now, and in which thread. Null with none. */
  ask: { state: "ask" | "waiting" | "said_no"; thread: number } | null;
  made_chats: ChatOfShop[];
  own_chats: ChatOfShop[];
  emailed_at: string | null;
  /** When AdForge sent its follow-up by itself. An older server, while a deploy goes on, has none. */
  follow_up_at?: string | null;
  videos: SentVideo[];
  own_videos: {
    id: number;
    name: string;
    made_at: string;
    people: number;
    plays: number;
    watched: string;
    downloads: number;
  }[];
  person: ActivityPerson | null;
  /** Why there is no person, in words. */
  no_person: string | null;
  cant_know: string[];
  /** What the shop did, told first on its panel. An older server, while a deploy goes on, has none. */
  story?: ShopStory;
  /** What was done on its own link's page, while it has no account. */
  link_page_rows?: ActivityRow[];
};

async function answer<T>(response: Response): Promise<T> {
  if (!response.ok) throw new ApiError(`The server answered ${response.status}.`);
  return (await response.json()) as T;
}

/** One person's rows, oldest first: the newest `limit` older than `before` (default now).
 * `raw` gives every stored row, none folded into another. */
export async function personActivity(
  id: number,
  page: { before?: string; limit?: number; raw?: boolean } = {},
): Promise<PersonActivity> {
  const query = new URLSearchParams();
  if (page.before) query.set("before", page.before);
  if (page.limit) query.set("limit", String(page.limit));
  if (page.raw) query.set("raw", "1");
  const asked = query.size > 0 ? `?${query.toString()}` : "";
  return answer<PersonActivity>(await apiFetch(`/api/activity/${id}/${asked}`));
}

/** Where the browser shows the timeline's own JSON. */
export function activityJsonAddress(id: number, raw: boolean): string {
  return `/api/activity/${id}/${raw ? "?raw=1" : ""}`;
}

/** The whole timeline as plain text, to paste to an agent. */
export async function activityText(id: number, raw: boolean): Promise<string> {
  const response = await apiFetch(`/api/activity/${id}/?as=text${raw ? "&raw=1" : ""}`);
  if (!response.ok) throw new ApiError(`The server answered ${response.status}.`);
  return response.text();
}

/** Parts of a recording fetched at once. */
const PARTS_AT_ONCE = 6;

/** Every event of one screen recording, a page load of the app (screenKeeper.ts). */
export async function recordingEvents(id: number, page: string): Promise<eventWithTime[]> {
  const base = `/api/activity/${id}/recordings/${encodeURIComponent(page)}/`;
  const { parts } = await answer<{ parts: { number: number }[] }>(await apiFetch(base));
  const events: eventWithTime[][] = [];
  let next = 0;
  const work = async () => {
    while (next < parts.length) {
      const place = next++;
      events[place] = await answer<eventWithTime[]>(
        await apiFetch(`${base}${parts[place].number}/`),
      );
    }
  };
  await Promise.all(Array.from({ length: PARTS_AT_ONCE }, work));
  return events.flat();
}

/** Sign-up links, with their opens. */
export async function activityLinks(): Promise<ActivityLinks> {
  return answer<ActivityLinks>(await apiFetch("/api/activity/links/"));
}

/** Every shop with how far it got, and how many got to each step. */
export async function listShops(): Promise<ShopList> {
  return answer<ShopList>(await apiFetch("/api/activity/shops/"));
}

/** Every shop with an account, with the last day it came and what it did then. */
export async function inTheApp(): Promise<InTheApp> {
  return answer<InTheApp>(await apiFetch("/api/activity/in-the-app/"));
}

/** Every day videos were sent, with what each shop did with that day's. */
export async function sentDays(): Promise<SentDays> {
  return answer<SentDays>(await apiFetch("/api/activity/shops/days/"));
}

/** Everything about the shop with this key, or with this account ("account:12"). */
export async function wholeShop(key: string): Promise<WholeShop> {
  const response = await apiFetch(`/api/activity/shops/one/?key=${encodeURIComponent(key)}`);
  if (response.status === 404) throw new ApiError("This shop isn't on the list any more.");
  return answer<WholeShop>(response);
}

/** This was me (`mine`) or Undo on one shared link's row (spec #1971). */
export async function markMine(id: number, mine: boolean): Promise<void> {
  const response = await apiFetch(`/api/activity/rows/${id}/mine/`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ mine }),
  });
  if (!response.ok) throw new ApiError(`The server answered ${response.status}.`);
}

/** Every chat of a shop's account, the shop's newest message first. */
export async function shopChats(): Promise<ShopChat[]> {
  return (await answer<{ chats: ShopChat[] }>(await apiFetch("/api/activity/chats/"))).chats;
}

/** All the shop wrote in one chat, oldest first. */
export async function shopChatMessages(id: string): Promise<ShopChatMessage[]> {
  const response = await apiFetch(`/api/activity/chats/${id}/`);
  return (await answer<{ messages: ShopChatMessage[] }>(response)).messages;
}

/** Says an account is staff's own, or isn't. */
export async function markOwnAccount(account: number, own: boolean): Promise<void> {
  const response = await apiFetch(`/api/activity/accounts/${account}/own/`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ own }),
  });
  if (!response.ok) throw new ApiError(`The server answered ${response.status}.`);
}
