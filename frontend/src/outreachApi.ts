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
export type Writing = { boxes: Boxes; automatic_reply_on: boolean };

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
