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
export type WritingKind = "automatic_reply" | "video_ready" | "follow_up" | "unclear_reply";
export type Boxes = Record<WritingKind, string>;
export type Writing = {
  boxes: Boxes;
  automatic_reply_on: boolean;
  /** How many drafts wait on To send, and how many of them staff put in their own words. */
  drafts_waiting: number;
  drafts_edited: number;
};

export async function getWriting(): Promise<Writing> {
  const response = await apiFetch("/api/outreach/writing/");
  if (!response.ok) throw new ApiError(`The server answered ${response.status}.`);
  return (await response.json()) as Writing;
}

/** Saves the boxes given; they are live at once. Refused, with why in plain words, when the
 * automatic reply lost the shop's link. */
export async function saveWriting(boxes: Partial<Boxes>): Promise<Writing> {
  return (await (await send("PUT", "/api/outreach/writing/", { boxes })).json()) as Writing;
}

export async function switchAutomaticReply(on: boolean): Promise<void> {
  await send("POST", "/api/outreach/automatic-reply/", { on });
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

/** An email that waits for Send. */
export type DraftRow = Row & {
  kind: "video_ready" | "unclear_reply" | "follow_up";
  draft: number;
  text: string;
  /** AdForge is writing it now. */
  writing: boolean;
  edited: boolean;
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

/** A shop that said yes and has no video yet. There is no email to send. */
export type OwedRow = Row & {
  kind: "video_owed";
  draft: number;
  /** Where to make its ad from, with the button's words. */
  page: { url: string; words: string } | null;
};

export type ToSendRow = PickRow | DraftRow | OwedRow;

export async function listToSend(): Promise<ToSendRow[]> {
  return (await read<{ rows: ToSendRow[] }>("/api/outreach/to-send/")).rows;
}

/** Staff's own words for a draft. Refused, with why, when it changed since they started from
 * `from`: an ad finished meanwhile would be lost. */
export async function saveDraft(
  draft: number,
  text: string,
  from: { text: string; problem: string },
): Promise<void> {
  const body = { text, shown: from.text, problem: from.problem };
  await send("PUT", `/api/outreach/drafts/${draft}/`, body);
}

/** Sends the draft as the page shows it, or refuses, with why, when it has changed since.
 * `again` says staff looked for an email that may have gone already, and it isn't there. */
export async function sendDraft(draft: number, text: string, again: boolean): Promise<void> {
  await send("POST", `/api/outreach/drafts/${draft}/send/`, { text, again });
}

export async function skipDraft(draft: number): Promise<void> {
  await send("POST", `/api/outreach/drafts/${draft}/skip/`, {});
}

export async function writeDraftAgain(draft: number): Promise<void> {
  await send("POST", `/api/outreach/drafts/${draft}/write-again/`, {});
}

/** Every waiting draft, with the rules as saved. */
export async function writeAllAgain(): Promise<void> {
  await send("POST", "/api/outreach/drafts/write-again/", {});
}

/** Whose ads go in the shop's email, of the chats the page showed. None: no email. */
export async function pickChats(thread: number, chosen: string[], shown: string[]): Promise<void> {
  await send("POST", `/api/outreach/threads/${thread}/pick/`, { chosen, shown });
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

/** Null for a chat that isn't "Ready to send", or a shop's own. */
export async function chatShop(session: string): Promise<ChatShop | null> {
  return (await read<{ chat: ChatShop | null }>(`/api/outreach/chats/${session}/`)).chat;
}

export async function pickShop(session: string, thread: number): Promise<ChatShop | null> {
  const answer = await send("PUT", `/api/outreach/chats/${session}/`, { thread });
  return ((await answer.json()) as { chat: ChatShop | null }).chat;
}

async function read<T>(path: string): Promise<T> {
  const response = await apiFetch(path);
  if (!response.ok) throw new ApiError(`The server answered ${response.status}.`);
  return (await response.json()) as T;
}
