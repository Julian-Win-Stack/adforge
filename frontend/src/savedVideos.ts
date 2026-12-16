/**
 * The videos an owner has watched, kept by the app in the browser's Cache Storage so they
 * play at once when opened again (spec #1754). The browser's own store keeps only about
 * 320 MB of a site's files, and one chat can hold that much, so watched videos fell out of
 * it and downloaded again in full. Cache Storage has room for gigabytes and keeps what is
 * put in it until the app takes it out.
 *
 * A watched video is a video under `/media/` or `/shared/` that a player loaded to its end.
 * Its copy is read with a plain `fetch`, which the browser answers from its own store, so
 * nothing downloads twice. The newest 2 GB stay, by when each was last opened. Where Cache
 * Storage is missing or refuses (an old browser, some private windows) nothing is saved and
 * every video plays from its address as before.
 */

/** The Cache Storage store that holds the copies. */
const STORE = "adforge-watched-videos";
/** Where the list of saved videos is kept: each one's size and when it was last opened,
 * and whose they are. Read on every call, so open tabs share it. */
const LIST_KEY = "adforge-watched-videos";
/** All saved videos together stay within this, and within half the site's quota. */
const MOST_BYTES = 2 * 1024 ** 3;
/** A bigger video (an owner's own footage can be 2 GB) is never saved. */
const BIGGEST_BYTES = 200 * 1024 ** 2;

type SavedList = {
  /** Whose videos these are: the signed-in email, or absent before anyone signed in. */
  owner?: string;
  videos: Record<string, { bytes: number; opened: number }>;
};

/** The address a video is saved under: the whole address without any `#t=` part, or null
 * for a video the app does not serve (a blob, another site). */
function savedKey(url: string): string | null {
  try {
    const address = new URL(url, location.href);
    if (address.origin !== location.origin) return null;
    if (!address.pathname.startsWith("/media/") && !address.pathname.startsWith("/shared/"))
      return null;
    address.hash = "";
    return address.href;
  } catch {
    return null;
  }
}

function store(): CacheStorage | null {
  return typeof caches === "undefined" || !caches ? null : caches;
}

function readList(): SavedList {
  try {
    const kept: unknown = JSON.parse(localStorage.getItem(LIST_KEY) ?? "null");
    if (kept && typeof kept === "object" && "videos" in kept) return kept as SavedList;
  } catch {
    // A list that can't be read is an empty one.
  }
  return { videos: {} };
}

function writeList(list: SavedList) {
  try {
    localStorage.setItem(LIST_KEY, JSON.stringify(list));
  } catch {
    // A full or refused local store: the copies are then found missing and dropped.
  }
}

/** Whether `url`'s video has a saved copy, as far as the list knows. A player asks before
 * it sets its address, so a video with no copy loads exactly as before. */
export function isSavedVideo(url: string): boolean {
  const key = savedKey(url);
  return key !== null && store() !== null && key in readList().videos;
}

/** The saved copy of `url`'s video, or null when it has none. A player opening one counts
 * it as watched, so it stays longer; a first-frame picture passes `touch: false`. A copy the
 * store lost leaves the list. */
export async function openSavedVideo(
  url: string,
  { touch = true }: { touch?: boolean } = {},
): Promise<Blob | null> {
  const key = savedKey(url);
  const caches = store();
  if (key === null || caches === null || !(key in readList().videos)) return null;
  try {
    const copy = await (await caches.open(STORE)).match(key);
    if (copy) {
      const blob = await copy.blob();
      const list = readList();
      if (touch && key in list.videos) {
        list.videos[key].opened = Date.now();
        writeList(list);
      }
      return blob;
    }
  } catch {
    // A store that refuses is the same as one without the copy.
  }
  const list = readList();
  delete list.videos[key];
  writeList(list);
  return null;
}

/** Saves run one at a time, in the order asked. */
let saving: Promise<void> = Promise.resolve();
/** Addresses waiting to be saved, so one asked twice is saved once. */
const waiting = new Set<string>();
/** Goes up each time everything is forgotten, so a save already under way puts nothing back. */
let generation = 0;

/** Puts `url`'s video in the store once a player has loaded it to its end. Asking again for
 * a saved video, a bigger one than 200 MB, or one whose answer is not a whole 200 does
 * nothing. Never throws. */
export function saveWatchedVideo(url: string) {
  const key = savedKey(url);
  if (key === null || store() === null || waiting.has(key) || key in readList().videos) return;
  waiting.add(key);
  saving = saving
    .then(() => save(key))
    .catch(() => undefined)
    .finally(() => waiting.delete(key));
}

/** Waits for every save asked so far (for tests). */
export function savedVideosSettled(): Promise<void> {
  return saving;
}

async function save(key: string) {
  const caches = store();
  if (caches === null || key in readList().videos) return;
  const started = generation;
  const cache = await caches.open(STORE);
  // The browser answers this from its own store: the player has just loaded all of it.
  const answer = await fetch(key);
  if (answer.status !== 200) return void answer.body?.cancel();
  const said = answer.headers.get("Content-Length");
  let body: Response | Blob = answer;
  let bytes = said === null ? NaN : Number(said);
  if (!Number.isFinite(bytes)) {
    body = await answer.blob();
    bytes = body.size;
  }
  if (bytes <= 0 || bytes > BIGGEST_BYTES) return void answer.body?.cancel();
  if (!(await makeRoom(cache, bytes)) || generation !== started) return void answer.body?.cancel();
  try {
    await cache.put(
      key,
      body instanceof Response
        ? body
        : new Response(body, { headers: { "Content-Type": body.type || "video/mp4" } }),
    );
  } catch {
    // Over the quota after all: not saved, and nothing to tell anyone.
    await cache.delete(key).catch(() => false);
    return;
  }
  if (generation !== started) {
    await cache.delete(key);
    return;
  }
  const list = readList();
  list.videos[key] = { bytes, opened: Date.now() };
  writeList(list);
}

/** Drops the least recently opened videos until `bytes` more fit within 2 GB and under half
 * the site's quota; false when they never can. Copies the list lost track of go too. */
async function makeRoom(cache: Cache, bytes: number): Promise<boolean> {
  let limit = MOST_BYTES;
  try {
    const { quota } = (await navigator.storage?.estimate?.()) ?? {};
    if (quota) limit = Math.min(limit, quota / 2);
  } catch {
    // No estimate: the 2 GB limit alone.
  }
  if (bytes > limit) return false;
  const list = readList();
  for (const request of await cache.keys())
    if (!(request.url in list.videos)) await cache.delete(request);
  const oldestFirst = Object.entries(list.videos).sort(([, a], [, b]) => a.opened - b.opened);
  let total = oldestFirst.reduce((sum, [, video]) => sum + video.bytes, 0);
  for (const [key, video] of oldestFirst) {
    if (total + bytes <= limit) break;
    await cache.delete(key);
    delete list.videos[key];
    total -= video.bytes;
  }
  writeList(list);
  return true;
}

/** Deletes every saved video: on sign-out, so one person's videos never stay for the next
 * person on the same browser. Never throws. */
export async function forgetSavedVideos(): Promise<void> {
  generation++;
  writeList({ videos: {} });
  try {
    await store()?.delete(STORE);
  } catch {
    // Nothing kept, or a store that refuses: nothing to delete.
  }
}

/** Marks the saved videos as `email`'s. Any saved under someone else, or under nobody (a tab
 * that kept saving after another tab signed out), are deleted first. */
export async function keepSavedVideosFor(email: string): Promise<void> {
  const before = readList();
  if (before.owner !== email && (before.owner !== undefined || Object.keys(before.videos).length))
    await forgetSavedVideos();
  const list = readList();
  if (list.owner === email) return;
  list.owner = email;
  writeList(list);
}
