// Staff's outreach pages (spec #2012).
import { ApiError, apiFetch } from "./api";

export type InstantlyConnection = {
  connected: boolean;
  /** Why it is not connected; blank when it is. */
  problem: string;
  inboxes: number;
  campaigns: string[];
  last_checked_at: string | null;
  threads: number;
};

export type Connections = { instantly: InstantlyConnection };

/** The mailboxes AdForge reads and answers shops in, and whether each works now. */
export async function listConnections(): Promise<Connections> {
  const response = await apiFetch("/api/outreach/connections/");
  if (!response.ok) throw new ApiError(`The server answered ${response.status}.`);
  return (await response.json()) as Connections;
}
