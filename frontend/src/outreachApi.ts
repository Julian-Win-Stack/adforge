// Staff's outreach pages (spec #2012).
import { ApiError, apiFetch, detailOf, jsonRequest } from "./api";

export type InstantlyConnection = {
  connected: boolean;
  /** Why it is not connected; blank when it is. */
  problem: string;
  inboxes: number;
  campaigns: string[];
  last_checked_at: string | null;
  threads: number;
};

export type GmailConnection = {
  id: number;
  address: string;
  connected: boolean;
  /** Why it is not connected; blank when it is. */
  problem: string;
  /** Null until its threads were read once. */
  last_checked_at: string | null;
  threads: number;
};

export type Connections = { instantly: InstantlyConnection; gmail: GmailConnection[] };

/** The mailboxes AdForge reads and answers shops in, and whether each works now. */
export async function listConnections(): Promise<Connections> {
  const response = await apiFetch("/api/outreach/connections/");
  if (!response.ok) throw new ApiError(`The server answered ${response.status}.`);
  return (await response.json()) as Connections;
}

/** What a shop's reply was sorted into. */
export type Pile = "not_sorted" | "yes" | "no" | "machine" | "other";

/** Put a shop's reply in another pile. Nothing is sent to the shop. */
export async function movePile(messageId: number, pile: Pile): Promise<void> {
  await send("POST", `/api/outreach/messages/${messageId}/pile/`, { pile });
}

/** One box of "How I write to shops" per kind of email. */
export type WritingKind =
  "automatic_reply" | "video_ready" | "follow_up" | "unclear_reply" | "asked_for";
export type Boxes = Record<WritingKind, string>;
export type Writing = {
  boxes: Boxes;
  automatic_reply_on: boolean;
  /** An older server, while a deploy goes on, has none. */
  automatic_follow_ups_on?: boolean;
  ad_by_itself_on: boolean;
  /** An email to a shop that waited longer says sorry. */
  late_after_hours: number;
};
/** A Save's answer: how many waiting drafts are written again with the new words, and how many
 * were left because staff changed them. */
export type SavedWriting = Writing & { written_again: number; left_edited: number };

export async function getWriting(): Promise<Writing> {
  const response = await apiFetch("/api/outreach/writing/");
  if (!response.ok) throw new ApiError(`The server answered ${response.status}.`);
  return (await response.json()) as Writing;
}

/** Saves what is given; it is live at once. Refused, with why in plain words, when the automatic
 * reply lost the shop's link or the hours are no whole number from 1 to 720. */
export async function saveWriting(changes: {
  boxes?: Partial<Boxes>;
  /** As typed when it is no number, for the server to say what is wrong. */
  late_after_hours?: number | string;
}): Promise<SavedWriting> {
  return (await (await send("PUT", "/api/outreach/writing/", changes)).json()) as SavedWriting;
}

export async function switchAutomaticReply(on: boolean): Promise<void> {
  await send("POST", "/api/outreach/automatic-reply/", { on });
}

export async function switchAutomaticFollowUps(on: boolean): Promise<void> {
  await send("POST", "/api/outreach/automatic-follow-ups/", { on });
}

export async function switchAdByItself(on: boolean): Promise<void> {
  await send("POST", "/api/outreach/ad-by-itself/", { on });
}

async function send(method: "POST" | "PUT", path: string, body: unknown): Promise<Response> {
  const response = await apiFetch(path, jsonRequest(method, body));
  if (!response.ok) throw new ApiError(await detailOf(response));
  return response;
}

/** Connects a Gmail account by its app password, once Gmail let AdForge in; or says why not. */
export async function connectGmail(address: string, password: string): Promise<void> {
  await send("POST", "/api/outreach/gmail/", { address, password });
}

/** Removes a Gmail account; its app password is deleted. */
export async function removeGmail(id: number): Promise<void> {
  const response = await apiFetch(`/api/outreach/gmail/${id}/`, { method: "DELETE" });
  // 404: it was removed already, in another tab.
  if (!response.ok && response.status !== 404) {
    throw new ApiError(`The server answered ${response.status}.`);
  }
}

/** A shop's email thread, and where an answer to it goes out: "Instantly" or "Gmail, me@…". */
export type ShopThread = { thread: number; shop: string; open_url: string; goes_out_on: string };

/** A chat staff made for a shop, with its finished ads. */
export type ShopChat = {
  session: string;
  name: string;
  made_at: string;
  videos: { number: number; video: string; finished_at: string }[];
};

type Row = ShopThread & {
  id: string;
  /** What the shop last wrote. */
  said: { id: number; pile: Pile; at: string; text: string } | null;
  chats: ShopChat[];
  /** What AdForge knows of a silent shop; `end` stands out. */
  known?: { words: string; end: string } | null;
};

/** A shop with several chats ready: whose ads go in its email is staff's pick. */
export type PickRow = Row & { kind: "pick" };

/** `older`: typed for an email that went out since, and now only background. */
export type ShopNote = { id: number; text: string; at: string; older: boolean };

/** An email that waits for Send. */
export type DraftRow = Row & {
  kind: "video_ready" | "unclear_reply" | "follow_up" | "asked_for";
  draft: number;
  text: string;
  /** AdForge is writing it now. */
  writing: boolean;
  edited: boolean;
  /** What its words are for, handed back with staff's own. An older server, while a deploy goes
   * on, has none. */
  basis?: string;
  /** False while it waits for a new video's link or for the shop's newer email: words typed now
   * would be for the old ones. An older server doesn't say. */
  may_edit?: boolean;
  /** How long the shop has waited for it, "31 hours"; null when it waits for nothing. */
  waited: string | null;
  /** What changed since staff put it in their own words, a line each. It can be sent all the
   * same. */
  old_words: string[];
  /** What staff told AdForge about the shop, oldest first. */
  notes: ShopNote[];
  /** Why it can't be sent as it stands; blank when it can. */
  problem: string;
  /** Says that its ad is being changed, so it can't be sent now; blank otherwise. */
  being_changed: string;
  sending: boolean;
  /** Why the last Send didn't work; blank otherwise. */
  send_problem: string;
  /** Nobody knows if the last Send went out: the thread tells. */
  may_have_gone: boolean;
};

export type OwedPage = { url: string; words: string; shared: boolean };

/** A shop that said yes and has no video yet, or whose product AdForge couldn't find to make its
 * ad by itself. There is no email to send. Once its ad was started, `chats` has that chat. */
export type OwedRow = Row & {
  kind: "video_owed" | "no_page";
  draft: number;
  /** Where to make its ad from, with the button's words. `shared`: many shops sell on that
   * site, so another page there can be another shop's. */
  page: OwedPage | null;
};

/** An ad AdForge makes by itself, in the one chat in `chats`. `reason` says why it needs a
 * person; blank while it needs none. */
export type ByItselfRow = Row & { kind: "being_made" | "needs_you"; reason: string };

export type ToSendRow = PickRow | DraftRow | OwedRow | ByItselfRow;

/** One shop's link in staff's email to another. Nothing is locked or sent before a press. */
export type WrongLink = {
  id: number;
  words: string;
  /** The shop that got it. */
  shop: string;
  open_url: string;
  at: string;
  /** False for a video's link, which signs nobody in. */
  can_lock: boolean;
  locked: boolean;
};

export type ToSendList = { rows: ToSendRow[]; wrongLinks: WrongLink[] };

export async function listToSend(signal: AbortSignal): Promise<ToSendList> {
  const found = await read<{ rows: ToSendRow[]; wrong_links?: WrongLink[] }>(
    "/api/outreach/to-send/",
    signal,
  );
  return { rows: found.rows, wrongLinks: found.wrong_links ?? [] };
}

/** `lock`: the link asks for its shop's email from now on. `write`: an email with the right link
 * waits on To send. `dismiss`: the line goes, and a lock stays. */
export async function decideWrongLink(
  id: number,
  what: "lock" | "unlock" | "write" | "dismiss",
): Promise<void> {
  await send("POST", `/api/outreach/wrong-links/${id}/${what}/`, {});
}

/** How many rows of To send wait for staff, and a sentence for each mailbox whose replies don't come in. */
export type OutreachSummary = { to_send: number; not_read: string[] };

export async function outreachSummary(): Promise<OutreachSummary> {
  const found = await read<Partial<OutreachSummary>>("/api/outreach/summary/");
  return { to_send: found.to_send ?? 0, not_read: found.not_read ?? [] };
}

/** Staff's own words for a draft. Refused, with why, when it is for something else since they
 * started from `from`: an ad finished meanwhile would be lost. Other words alone don't count.
 * Returns the row's new `basis`; an older server gives none. */
export async function saveDraft(
  draft: number,
  text: string,
  from: { text: string; problem: string; basis?: string },
): Promise<string | undefined> {
  const body = { text, shown: from.text, problem: from.problem, basis: from.basis };
  const response = await send("PUT", `/api/outreach/drafts/${draft}/`, body);
  if (response.status === 204) return undefined;
  return ((await response.json()) as { basis?: string }).basis;
}

/** Sends the draft as the page shows it, or refuses, with why, when it has changed since.
 * `again` says staff looked for an email that may have gone already, and it isn't there. */
export async function sendDraft(draft: number, text: string, again: boolean): Promise<void> {
  await send("POST", `/api/outreach/drafts/${draft}/send/`, { text, again });
}

export async function skipDraft(draft: number): Promise<void> {
  await send("POST", `/api/outreach/drafts/${draft}/skip/`, {});
}

/** Undoes a Skip; refused, with why, when the shop has a newer email waiting. */
export async function unskipDraft(draft: number): Promise<void> {
  await send("POST", `/api/outreach/drafts/${draft}/unskip/`, {});
}

export async function writeDraftAgain(draft: number): Promise<void> {
  await send("POST", `/api/outreach/drafts/${draft}/write-again/`, {});
}

/** Tells AdForge something about the draft's shop, and has the draft changed by it. */
export async function addNote(draft: number, text: string): Promise<void> {
  await send("POST", `/api/outreach/drafts/${draft}/notes/`, { text });
}

/** Takes a note away, and has the draft written again without it. */
export async function removeNote(draft: number, note: number): Promise<void> {
  const path = `/api/outreach/drafts/${draft}/notes/${note}/`;
  const response = await apiFetch(path, { method: "DELETE" });
  if (!response.ok) throw new ApiError(await detailOf(response));
}

/** Has an email written to a shop that does what `text` says. It waits on To send. */
export async function askForEmail(thread: number, text: string): Promise<void> {
  await send("POST", `/api/outreach/threads/${thread}/ask/`, { text });
}

/** Whose ads go in the shop's email, of the chats the page showed. None: no email. */
export async function pickChats(thread: number, chosen: string[], shown: string[]): Promise<void> {
  await send("POST", `/api/outreach/threads/${thread}/pick/`, { chosen, shown });
}

/** Undoes a Skip of that question, for the chats its row showed. */
export async function unskipPick(thread: number, shown: string[]): Promise<void> {
  await send("POST", `/api/outreach/threads/${thread}/unskip/`, { shown });
}

export type ShopChoice = ShopThread & { email: string };

export async function findShops(words: string): Promise<ShopChoice[]> {
  const asked = `/api/outreach/shops/?q=${encodeURIComponent(words)}`;
  return (await read<{ shops: ShopChoice[] }>(asked)).shops;
}

/** The shop a chat's ads are for, and where its email stands. */
export type ChatShop = {
  shop: ShopChoice | null;
  /** The shops that fit, when more than one does. */
  may_be: ShopChoice[];
  state: "no_shop" | "held" | "waiting";
  /** Where its email stands, in plain words. */
  why: string;
  /** The newer chat that keeps the email from being written. */
  newer?: string;
};

/** The shop any chat is about, with the ways to its email thread and its activity. */
export type ChatAbout = {
  /** Blank for a shop that signed up without a link of its own. */
  shop: string;
  email: string;
  /** Blank with no email thread known. */
  open_url: string;
  /** The shop's account; null when it has none. */
  person: number | null;
  /** The shop's own chat, not one staff made for it. */
  own: boolean;
};

export type ChatShopAnswer = {
  /** Null for a chat that isn't "Ready to send", or a shop's own. */
  chat: ChatShop | null;
  /** Null when the chat is about no known shop. */
  about: ChatAbout | null;
};

export async function chatShop(session: string): Promise<ChatShopAnswer> {
  return read<ChatShopAnswer>(`/api/outreach/chats/${session}/`);
}

export async function pickShop(session: string, thread: number): Promise<ChatShopAnswer> {
  const answer = await send("PUT", `/api/outreach/chats/${session}/`, { thread });
  return (await answer.json()) as ChatShopAnswer;
}

async function read<T>(path: string, signal?: AbortSignal): Promise<T> {
  const response = await apiFetch(path, { signal });
  if (!response.ok) throw new ApiError(`The server answered ${response.status}.`);
  return (await response.json()) as T;
}
