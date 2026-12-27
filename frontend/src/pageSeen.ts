/** The page's own record of what a shop owner does (specs #1766 and #2138): the queue, the
 * calls, and starting and stopping. What is recorded comes from page-wide listeners, each group
 * in its own module beside this one (`startGroups`), so the app's pieces only name their regions
 * (`data-area`), the thing they are about (`data-thing`) and what counts as seen (`data-seen`).
 *
 * It runs only for an account the server says to record (`records_activity`), and on a
 * shared video's page for its plays and downloads. Nothing typed is ever read: a text box
 * gives only its label and how many characters it holds. Any failure in here is swallowed, so
 * the app works as before.
 *
 * The address holds none of the words privacy blockers match (see the spec's Write API). */

import { csrfToken, type FounderVideo, type WrittenIn } from "./api";
import { pageId } from "./lastTouch";
import { startDoing, startScrolling, startSeen } from "./pageLooks";
import { forgetPageLoad, startPages } from "./pageLoads";
import { cutPath, queryKeys } from "./pagePaths";
import { startPresses } from "./pagePresses";
import { startCalls, startConnection, startErrors } from "./pageProblems";
import { startCopying, startFiles, startTyping } from "./pageTyping";
import { keepUnsent, ownerSign, takeUnsent } from "./pageUnsent";

/** One thing that happened. Its `id` is made for it when it has none; a row that grows (a play)
 * is queued again with the same one. */
export type Row = Record<string, unknown> & { kind: string; id?: string };
export type Queued = { row: Row; at: number };

/** Most rows one call carries (the server takes no more), and most kept after failed sends. */
const PER_CALL = 200;
const KEPT = 500;
const FLUSH_MS = 5_000;
const PING_MS = 30_000;

/** One recording: the app's (with visits), or another page's. */
export type Recording = {
  address: string;
  /** The app's recording pings and sends visits; a shared page sends only plays, downloads,
   * presses of the round play button, videos that failed to load, its question seen and the
   * steps in its feedback box. */
  app: boolean;
  /** This browser's viewer id, sent with every call: a shared page's says who watched (spec
   * #1971), the app's which account the same browser uses. */
  viewer: string;
  page: string;
  /** More that every call of this recording says. */
  extra: Record<string, unknown>;
  /** Whose unsent rows are kept for their next page load; null keeps none. */
  owner: string | null;
  /** Time doing something not told yet, or null when it isn't counted (`startDoing`). */
  activeMs: number | null;
  /** When the last call that went through was made. */
  calledAt: number;
  queue: Queued[];
  /** The chat each row that may grow began in, by its id: a later report keeps it. */
  chats: Map<string, unknown>;
  /** Rows of calls still on their way. */
  flying: Queued[];
  timer: ReturnType<typeof setTimeout> | null;
  sending: boolean;
  /** A call with `visible: false` went out and the tab has not come back since. */
  away: boolean;
  /** Stopped: nothing more may be queued for it. */
  over: boolean;
  /** Each group's last word before the page leaves the screen. */
  leaving: (() => void)[];
  stops: (() => void)[];
};

let recording: Recording | null = null;
/** The open chat, kept even while nothing records so a recording starts knowing it. */
let openChat: string | null = null;
/** The looks at the offer's box this page load, by place, chat and video (ticket #2116). */
const looks = new Map<string, Look>();
/** Chats whose out-of-ads stop box was already reported this page load. */
const stopsSeen = new Set<string>();
/** Shared pages whose question was already reported this page load. */
const questionsSeen = new Set<string>();
/** Boxes of a shared page already reported as written in this page load. */
const boxesWritten = new Set<string>();
/** Our videos already reported as failing to load this page load. */
const videosFailed = new Set<string>();

export function swallow<A extends unknown[]>(work: (...args: A) => void): (...args: A) => void {
  return (...args) => {
    try {
      work(...args);
    } catch {
      // Recording never breaks the app.
    }
  };
}

/** Where the watch page keeps its viewer id: no privacy-blocker words in the name. */
const VIEWER_KEY = "adforge.watcher";
let viewerThisLoad: string | null = null;

/** The random id of this browser on shared video pages (spec #1971): made once, kept in
 * localStorage and reused on every shared link of this site, so staff can tell one person from
 * another. Where storage is refused, one id for this page load. */
export function viewerId(): string {
  try {
    const kept = window.localStorage.getItem(VIEWER_KEY);
    if (kept && /^[A-Za-z0-9-]{1,64}$/.test(kept)) return kept;
    const made = pageId();
    window.localStorage.setItem(VIEWER_KEY, made);
    return made;
  } catch {
    viewerThisLoad ??= pageId();
    return viewerThisLoad;
  }
}

export function visible(): boolean {
  return document.visibilityState !== "hidden";
}

/** The chat now open, or null for none. */
export function chatOpen(): string | null {
  return openChat;
}

/** Puts a row in the queue, sent within 5 s, under its own `id`. The later report of a row that
 * grows takes the place of its earlier one still waiting, and keeps that one's time and chat. */
export function queue(row: Row, at = Date.now()) {
  const now = recording;
  if (!now) return;
  const id = row.id ?? pageId();
  const began = now.chats.has(id) ? now.chats.get(id) : (row.session ?? openChat);
  if (row.id !== undefined) now.chats.set(id, began);
  const fields = { ...row, id, session: began };
  const waiting = now.queue.findIndex((one) => one.row.id === id);
  if (waiting >= 0) {
    const [earlier] = now.queue.splice(waiting, 1);
    at = earlier.at;
  }
  // A row known late (a failed call's words) goes in at its own time.
  let place = now.queue.length;
  while (place > 0 && now.queue[place - 1].at > at) place -= 1;
  now.queue.splice(place, 0, { row: fields, at });
  if (now.queue.length > KEPT) now.queue.splice(0, now.queue.length - KEPT);
  sendSoon(now);
}

function sendSoon(now: Recording) {
  now.timer ??= setTimeout(
    swallow(() => {
      if (recording !== now) return;
      now.timer = null;
      if (visible()) void send(now);
    }),
    FLUSH_MS,
  );
}

/** Keeps what has not arrived yet for the account's next page load. */
function keep(now: Recording) {
  if (now.owner === null) return;
  keepUnsent(now.owner, now.page, [...now.flying, ...now.queue].slice(-KEPT));
}

/** Time doing something since the last call, never more than has passed since it. The rest of a
 * slice begun just now goes with the next call. */
function activeSince(now: Recording, sentAt: number): number {
  return Math.max(0, Math.min(now.activeMs ?? 0, sentAt - now.calledAt));
}

/** One call: a ping that the page is open (or, with `left`, why it no longer is), with the
 * waiting rows. Rows of a call that fails wait for the next. */
async function send(now: Recording, left: "hidden" | "closed" | null = null) {
  if (now.sending && left === null) return;
  if (!now.app && now.queue.length === 0) return;
  const taken = now.queue.splice(0, PER_CALL);
  now.flying.push(...taken);
  const sentAt = Date.now();
  const active = activeSince(now, sentAt);
  const body: Record<string, unknown> = {
    page: now.page,
    visible: left === null,
    ...(left !== null && { left }),
    width: window.innerWidth,
    height: window.innerHeight,
    ...(now.activeMs !== null && { active_ms: active }),
    session: openChat,
    viewer: now.viewer,
    ...now.extra,
    rows: taken.map(({ row, at }) => ({ ...row, ago_ms: Math.max(0, sentAt - at) })),
  };
  if (now.activeMs !== null) now.activeMs -= active;
  const calledBefore = now.calledAt;
  now.calledAt = sentAt;
  // The page may be gone before this call is answered.
  if (left !== null) keep(now);
  const token = csrfToken();
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (token !== null) headers["X-CSRFToken"] = token;
  now.sending = true;
  let ok = false;
  try {
    const response = await fetch(now.address, {
      method: "POST",
      headers,
      body: JSON.stringify(body),
      keepalive: left !== null,
    });
    // A call the server can't read or finds too long would be refused again: its rows go.
    ok = response.ok || response.status === 400 || response.status === 413;
  } catch {
    // Not sent: its rows wait for the next call.
  } finally {
    now.sending = false;
  }
  now.flying = now.flying.filter((one) => !taken.includes(one));
  if (!ok) {
    for (const one of taken.reverse()) {
      const grown = now.queue.find(({ row }) => row.id === one.row.id);
      // One that grew meanwhile already waits as it is now, but began when it began.
      if (grown) Object.assign(grown, { at: Math.min(grown.at, one.at) });
      else now.queue.unshift(one);
    }
    if (now.queue.length > KEPT) now.queue.splice(0, now.queue.length - KEPT);
    if (now.activeMs !== null && left === null) {
      now.activeMs += active;
      now.calledAt = calledBefore;
    }
  }
  keep(now);
  if (ok && now.queue.length > 0 && recording === now && visible()) void send(now);
}

/** Sends what waits at once, before the person signs out: afterwards it can't be. */
export function sendWaiting() {
  const now = recording;
  if (!now) return;
  try {
    now.leaving.forEach((tell) => swallow(tell)());
    void send(now);
  } catch {
    // Recording never breaks the app.
  }
}

// --- Plays ---------------------------------------------------------------------------------

type Play = { id: string; video: string; from: number; furthest: number };
const plays = new Map<HTMLVideoElement, Play>();

/** The video's address on this site, when it is one of ours (`/media/` or `/shared/`). A
 * player that plays a saved `blob:` copy names its real address in `data-video`. */
function ownVideo(video: HTMLVideoElement): string | null {
  // Julian's own video in the offer's box is no ad: its looks say how far it played.
  if (video.hasAttribute(FOUNDER_VIDEO)) return null;
  const raw =
    video.getAttribute("data-video") ||
    video.currentSrc ||
    video.getAttribute("src") ||
    video.querySelector("source")?.src;
  if (!raw) return null;
  let path = raw;
  try {
    const url = new URL(raw, window.location.href);
    if (url.origin === window.location.origin) path = url.pathname;
  } catch {
    // Kept as written.
  }
  return path.startsWith("/media/") || path.startsWith("/shared/") ? path : null;
}

function seconds(value: number): number | null {
  return Number.isFinite(value) ? Math.round(value * 10) / 10 : null;
}

function reportPlay(video: HTMLVideoElement, play: Play, ended: boolean) {
  play.furthest = Math.max(play.furthest, video.currentTime || 0);
  queue({
    kind: "play",
    id: play.id,
    video: play.video,
    from: seconds(play.from),
    furthest: seconds(ended && Number.isFinite(video.duration) ? video.duration : play.furthest),
    length: seconds(video.duration),
    ended,
  });
}

const onMedia = swallow((event: Event) => {
  const video = event.target;
  if (!(video instanceof HTMLVideoElement)) return;
  let play = plays.get(video);
  if (event.type === "timeupdate") {
    if (play) play.furthest = Math.max(play.furthest, video.currentTime || 0);
    return;
  }
  if (event.type === "play") {
    if (play) return;
    const address = ownVideo(video);
    if (address === null) return;
    const from = video.currentTime || 0;
    play = { id: pageId(), video: address, from, furthest: from };
    plays.set(video, play);
    reportPlay(video, play, false);
    return;
  }
  if (!play) return;
  reportPlay(video, play, event.type === "ended");
  if (event.type === "ended") plays.delete(video);
});

/** One of our videos failed to load (spec #1830): once per address per page load. An error
 * on a `<source>` is its video's. */
const onVideoError = swallow((event: Event) => {
  const target = event.target;
  const video =
    target instanceof HTMLVideoElement
      ? target
      : target instanceof HTMLSourceElement && target.parentElement instanceof HTMLVideoElement
        ? target.parentElement
        : null;
  if (!video) return;
  const address = ownVideo(video);
  if (address === null || videosFailed.has(address)) return;
  videosFailed.add(address);
  queue({ kind: "video_failed", video: address, error: video.error?.code ?? null });
});

/** Reports how far each play still going has reached, before the tab goes. */
function reportPlaysGoing() {
  looks.forEach(reportLook);
  plays.forEach((play, video) => reportPlay(video, play, false));
}

// --- Starting and stopping -------------------------------------------------------------------

/** Listens on the whole page until the recording stops. */
export function listen<K extends keyof DocumentEventMap>(
  now: Recording,
  kind: K,
  handler: (event: DocumentEventMap[K]) => void,
  options: boolean | AddEventListenerOptions = true,
) {
  document.addEventListener(kind, handler, options);
  now.stops.push(() => document.removeEventListener(kind, handler, options));
}

type Begin = {
  /** It keeps visits: it says so every 30 s, and when the page leaves the screen. */
  app: boolean;
  extra?: Record<string, unknown>;
  owner?: string | null;
};

function begin(address: string, { app, extra = {}, owner = null }: Begin): Recording {
  stopRecording();
  looks.clear();
  const now: Recording = {
    address,
    app,
    viewer: viewerId(),
    page: pageId(),
    extra,
    owner,
    activeMs: null,
    calledAt: Date.now(),
    queue: [],
    chats: new Map(),
    flying: [],
    timer: null,
    sending: false,
    away: false,
    over: false,
    leaving: [],
    stops: [],
  };
  recording = now;
  for (const kind of ["play", "pause", "ended", "timeupdate"] as const) {
    listen(now, kind, onMedia);
  }
  now.leaving.push(reportPlaysGoing);
  watchLeaving(now);
  return now;
}

/** Tells when the page leaves the screen, and why, and when it is back. */
function watchLeaving(now: Recording) {
  let closed = false;
  const leave = (left: "hidden" | "closed") => {
    now.away = true;
    now.leaving.forEach((tell) => swallow(tell)());
    if (now.timer !== null) clearTimeout(now.timer);
    now.timer = null;
    void send(now, left);
    if (now.activeMs !== null) now.activeMs = 0;
  };
  const back = () => {
    if (!now.away && !closed) return;
    now.away = false;
    closed = false;
    now.calledAt = Date.now();
    if (now.activeMs !== null) now.activeMs = 0;
    void send(now);
  };
  listen(
    now,
    "visibilitychange",
    swallow(() => {
      if (visible()) back();
      else if (!now.away) leave("hidden");
    }),
    false,
  );
  // Some browsers say "hidden" just before a tab closes: the page going is told all the same.
  const going = swallow(() => {
    if (closed) return;
    closed = true;
    leave("closed");
  });
  // Out of the browser's back-forward store, the page carries on.
  const returned = swallow((event: PageTransitionEvent) => {
    if (event.persisted && visible()) back();
  });
  window.addEventListener("pagehide", going);
  window.addEventListener("pageshow", returned);
  now.stops.push(() => window.removeEventListener("pagehide", going));
  now.stops.push(() => window.removeEventListener("pageshow", returned));
}

/** Everything a page records beside plays and visits. One that can't start stops no other. */
export function startGroups(now: Recording) {
  for (const start of [
    startPages,
    startPresses,
    startTyping,
    startFiles,
    startCopying,
    startScrolling,
    startSeen,
    startCalls,
    startErrors,
    startConnection,
  ]) {
    swallow(start)(now);
  }
}

/** Starts recording the app for an account the server says to record. What an earlier page load
 * of the same `email` could not send goes first. Returns a way to stop. */
export function startRecording(email?: string): () => void {
  try {
    const owner = email ? ownerSign(email) : null;
    const now = begin("/api/seen/", { app: true, owner });
    if (owner !== null) {
      now.queue = takeUnsent(owner).slice(-KEPT);
      keep(now);
    }
    startGroups(now);
    swallow(startDoing)(now);
    listen(now, "error", onVideoError);
    const ping = setInterval(
      swallow(() => {
        if (recording === now && visible()) void send(now);
      }),
      PING_MS,
    );
    now.stops.push(() => clearInterval(ping));
    if (openChat !== null) queue({ kind: "chat_shown", session: openChat });
    if (visible()) void send(now);
    else now.away = true;
    return () => stopIf(now);
  } catch {
    return () => undefined;
  }
}

/** Records the pay link's page, for anyone: only its looks at the offer's box are kept (ticket
 * #2116). Returns a way to stop. */
export function startPayRecording(): () => void {
  try {
    const now = begin("/api/pay/seen/", { app: false });
    return () => stopIf(now);
  } catch {
    return () => undefined;
  }
}

/** Starts recording on a shared video's page: plays, presses of the round play button (once
 * per video per page load) and a video that fails to load, each with the browser's viewer id.
 * Downloads come through `sharedVideoTaken`. Returns a way to stop. */
export function startSharedRecording(token: string): () => void {
  try {
    const now = begin(`/api/shared/${encodeURIComponent(token)}/seen/`, { app: false });
    const pressed = new Set<string>();
    listen(now, "error", onVideoError);
    listen(
      now,
      "click",
      swallow((event: MouseEvent) => {
        const target = event.target;
        if (!(target instanceof Element)) return;
        const button = target.closest('button[aria-label="Play video"]');
        const video = button?.closest(".play-through-frame")?.querySelector("video");
        const address = video ? ownVideo(video) : null;
        if (address === null || pressed.has(address)) return;
        pressed.add(address);
        queue({ kind: "pressed", video: address });
      }),
    );
    return () => stopIf(now);
  } catch {
    return () => undefined;
  }
}

function stopIf(now: Recording) {
  if (recording === now) stopRecording();
}

function stopRecording() {
  const now = recording;
  if (!now) return;
  now.leaving.forEach((tell) => swallow(tell)());
  keep(now);
  recording = null;
  now.over = true;
  if (now.timer !== null) clearTimeout(now.timer);
  now.stops.forEach((stop) => {
    try {
      stop();
    } catch {
      // Recording never breaks the app.
    }
  });
  plays.clear();
}

/** The page now shown that is not a chat, or null while a chat is. */
let openPage: string | null = null;

/** The page is at `path`, with nothing to tell. */
export function pageIs(path: string) {
  openPage = openChat === null ? path : null;
}

/** The app moved to a page that is not a chat, by its address. */
export function showPage(address: string) {
  try {
    const [path, search = ""] = address.split("#")[0].split("?");
    if (path === openPage) return;
    openPage = path;
    queue({ kind: "page_shown", path: cutPath(path), keys: queryKeys(search) });
  } catch {
    // Recording never breaks the app.
  }
}

/** The chat now open (null for none, which is the new chat's page). A change, and the open chat
 * when recording starts, makes a `chat_shown` row. */
export function showChat(sessionId: string | null) {
  try {
    if (sessionId === openChat) return;
    openChat = sessionId;
    if (sessionId === null) {
      showPage("/");
      return;
    }
    openPage = null;
    queue({ kind: "chat_shown", session: sessionId });
  } catch {
    // Recording never breaks the app.
  }
}

/** The page load the app's recording is under, or null while nothing records the app. */
export function pageRecorded(): string | null {
  return recording?.app ? recording.page : null;
}

/** Where a shop can see the founding offer's box: the out-of-ads stop, the Pricing window
 * opened from the usage meter, that window opened by a press on a locked Download, the page of an
 * ad staff sent, or the pay link's page. */
export type OfferPlace = "stop" | "meter" | "download" | "sent_ad" | "pay";

/** On Julian's video in the offer's box, so nothing here takes it for an ad played. */
export const FOUNDER_VIDEO = "data-founder-video";

/** One look at the offer's box: a page load, a place and a chat, and what Julian's video did in
 * it. The same `id` each time it is reported updates one row. */
type Look = {
  id: string;
  where: OfferPlace;
  session: string | null;
  video: FounderVideo | null;
  /** Seconds it played with no sound while on screen. */
  silent: number;
  /** They tapped to hear it; how far it got with sound, and whether to its end. */
  sound: boolean;
  furthest: number;
  ended: boolean;
  /** How it stood when it was last reported. */
  told: string;
};

/** This many more seconds played are worth telling the server before the box closes. */
const LOOK_STEP = 5;

function lookAt(where: OfferPlace, video: FounderVideo | null): Look {
  const key = `${where}:${openChat ?? ""}:${video?.id ?? ""}`;
  let look = looks.get(key);
  if (!look) {
    const nothing = { silent: 0, sound: false, furthest: 0, ended: false, told: "" };
    look = { id: pageId(), where, session: openChat, video, ...nothing };
    looks.set(key, look);
    reportLook(look);
  }
  return look;
}

function reportLook(look: Look) {
  const did = look.video && {
    founder_video: look.video.id,
    silent: seconds(look.silent),
    sound: look.sound,
    furthest: seconds(look.furthest),
    ended: look.ended,
    length: look.video.seconds,
  };
  const told = JSON.stringify(did);
  if (told === look.told) return;
  look.told = told;
  queue({ kind: "offer_seen", id: look.id, where: look.where, session: look.session, ...did });
}

/** The founding offer's box was at least half on screen: one row per page load, place and
 * chat. */
export function offerSeen(where: OfferPlace, video: FounderVideo | null = null) {
  try {
    if (recording) lookAt(where, video);
  } catch {
    // Recording never breaks the app.
  }
}

/** What Julian's video just did in the box at `where`: played `silent` more seconds with no
 * sound, was tapped for sound, got to `heard` seconds with sound, or to its end. Told to the
 * server every few seconds; `now` tells it at once. */
export function founderVideoDid(
  where: OfferPlace | undefined,
  video: FounderVideo,
  did: { silent?: number; heard?: number; ended?: boolean; now?: boolean },
) {
  try {
    if (!recording || !where) return;
    const look = lookAt(where, video);
    const before = Math.floor((look.silent + look.furthest) / LOOK_STEP);
    look.silent += did.silent ?? 0;
    if (did.heard !== undefined) {
      look.sound = true;
      look.furthest = Math.max(look.furthest, did.heard);
    }
    look.ended ||= did.ended ?? false;
    if (did.now || Math.floor((look.silent + look.furthest) / LOOK_STEP) > before) reportLook(look);
  } catch {
    // Recording never breaks the app.
  }
}

/** The shared video at `address` was handed over: the browser took its download link, or the
 * phone's share menu finished with it. Never for a share menu that was only closed. */
export function sharedVideoTaken(address: string) {
  try {
    if (!recording || recording.app) return;
    queue({ kind: "click", name: "Download", role: "link", control: true, download: address });
  } catch {
    // Recording never breaks the app.
  }
}

/** A press of Download on a shared ad whose shop has no card, which asks for the card. */
export function lockedDownloadPressed() {
  try {
    if (!recording || recording.app) return;
    queue({ kind: "download_locked" });
  } catch {
    // Recording never breaks the app.
  }
}

/** The question under a shared video was at least half on screen: once per page load. */
export function questionSeen() {
  try {
    if (!recording || recording.app || questionsSeen.has(recording.address)) return;
    questionsSeen.add(recording.address);
    queue({ kind: "question_seen" });
  } catch {
    // Recording never breaks the app.
  }
}

/** How many seconds into the shared video its viewer is, or null before it played. */
function sharedVideoAt(): number | null {
  const at = document.querySelector<HTMLVideoElement>(".watch-video")?.currentTime;
  return at ? seconds(at) : null;
}

/** The page load and the place in the video, sent with an answer under a shared video. */
export function sharedLook(): { page?: string; video_at: number | null } {
  const page = recording && !recording.app ? recording.page : undefined;
  return { page, video_at: sharedVideoAt() };
}

/** A step on a shared page that no saved answer tells: how its feedback box came on the page,
 * and the buttons pressed (ticket #2112), or its card box closed (ticket #2115). */
export type BoxStep =
  | "opened"
  | "give_feedback"
  | "change"
  | "watch_again"
  | "keep_watching"
  | "fix_free"
  | "make_another"
  | "change_free"
  | "card_closed";

export function boxStep(step: BoxStep) {
  reportBoxStep({ step });
}

/** They wrote in one of the feedback box's two boxes: once per box per page load, and never the
 * words. */
export function wroteIn(box: WrittenIn) {
  if (boxesWritten.has(box)) return;
  boxesWritten.add(box);
  reportBoxStep({ step: "writing", box });
}

function reportBoxStep(said: { step: string; box?: string }) {
  try {
    if (!recording || recording.app) return;
    queue({ kind: "box_step", video_at: sharedVideoAt(), ...said });
  } catch {
    // Recording never breaks the app.
  }
}

/** The out-of-ads stop box came on screen (spec #1830): once per page load per chat. */
export function outOfAdsSeen() {
  try {
    if (!recording?.app) return;
    const key = openChat ?? "";
    if (stopsSeen.has(key)) return;
    stopsSeen.add(key);
    queue({ kind: "out_of_ads_shown" });
  } catch {
    // Recording never breaks the app.
  }
}

/** Forgets everything this page load knew, for tests. */
export function forgetForTests() {
  stopRecording();
  openChat = null;
  openPage = null;
  forgetPageLoad();
  looks.clear();
  stopsSeen.clear();
  questionsSeen.clear();
  boxesWritten.clear();
  videosFailed.clear();
  viewerThisLoad = null;
}
