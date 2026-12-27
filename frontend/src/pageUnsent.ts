/** Rows not sent yet, kept in the browser for the next page load of the same account (spec
 * #2138, "Nothing lost, nothing twice"). Every row has its own id, so one that did arrive is
 * stored once all the same. The key holds no word privacy blockers match. */

import type { Queued } from "./pageSeen";

const KEY = "adforge.later.";
const DAY_MS = 24 * 60 * 60_000;

type Kept = { owner: string; page: string; rows: Queued[] };

/** A short sign of whose rows these are, so no email is kept in the clear. */
export function ownerSign(email: string): string {
  let one = 0xdeadbeef;
  let two = 0x41c6ce57;
  for (const letter of email.trim().toLowerCase()) {
    const code = letter.codePointAt(0)!;
    one = Math.imul(one ^ code, 2654435761);
    two = Math.imul(two ^ code, 1597334677);
  }
  one = Math.imul(one ^ (one >>> 16), 2246822507) ^ two;
  two = Math.imul(two ^ (two >>> 13), 3266489909) ^ one;
  return (two >>> 0).toString(36) + (one >>> 0).toString(36);
}

/** Keeps the page load's unsent rows, in place of what it kept before; none clears them. */
export function keepUnsent(owner: string, page: string, rows: Queued[]) {
  try {
    if (rows.length === 0) window.localStorage.removeItem(KEY + page);
    else window.localStorage.setItem(KEY + page, JSON.stringify({ owner, page, rows }));
  } catch {
    // Storage refused or full: they still wait in this page.
  }
}

/** Takes what earlier page loads of `owner` could not send, oldest first, each row with the
 * page load it happened in. Rows of anyone else, or older than a day, are dropped. */
export function takeUnsent(owner: string): Queued[] {
  const taken: Queued[] = [];
  try {
    const keys = Object.keys(window.localStorage).filter((key) => key.startsWith(KEY));
    for (const key of keys) {
      const text = window.localStorage.getItem(key);
      window.localStorage.removeItem(key);
      taken.push(...readable(text, owner));
    }
  } catch {
    // Storage refused: nothing was kept.
  }
  return taken.sort((a, b) => a.at - b.at);
}

function readable(text: string | null, owner: string): Queued[] {
  try {
    const kept = JSON.parse(text ?? "") as Kept;
    if (kept.owner !== owner) return [];
    const from = Date.now() - DAY_MS;
    return kept.rows
      .filter(({ row, at }) => typeof row?.kind === "string" && at > from)
      .map(({ row, at }) => ({ row: { ...row, page: row.page ?? kept.page }, at }));
  } catch {
    return [];
  }
}
