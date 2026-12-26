/** The page's own record of what a shop owner does (spec #1766, "What the page records"):
 * each visit, every click and tap, the first keystroke in a text box, calls that failed,
 * video plays and how far, downloads, and the founding offer coming on screen. Page-wide
 * listeners do it all, so the app's pieces only name their regions (`data-area`).
 *
 * It runs only for an account the server says to record (`records_activity`), and on a
 * shared video's page for its plays and downloads. Nothing typed is ever read: a text box
 * gives only its label. Any failure in here is swallowed, so the app works as before.
 *
 * The address holds none of the words privacy blockers match (see the spec's Write API). */

import { csrfToken, onCallFailed, type FounderVideo, type WrittenIn } from "./api";
import { pageId } from "./lastTouch";

type Row = Record<string, unknown> & { kind: string };
type Queued = { row: Row; at: number };

/** Most rows one call carries (the server takes no more), and most kept after failed sends. */
const PER_CALL = 200;
const KEPT = 500;
const FLUSH_MS = 5_000;
const PING_MS = 30_000;
const TYPING_QUIET_MS = 60_000;
const NAME_LIMIT = 80;
const SAID_LIMIT = 200;

const CONTROLS = [
  "button",
  "a[href]",
  "input",
  "select",
  "textarea",
  "label",
  "summary",
  ...["button", "link", "menuitem", "tab", "checkbox", "radio", "switch", "option"].map(
    (role) => `[role="${role}"]`,
  ),
].join(",");

/** Input types that take typed words: a press or a keystroke in one gives only its label. */
const TYPED = new Set([
  "",
  "text",
  "search",
  "email",
  "url",
  "tel",
  "password",
  "number",
  "date",
  "time",
  "datetime-local",
  "month",
  "week",
]);

/** One recording: the app's (with visits and clicks), or a shared video page's. */
type Recording = {
  address: string;
  /** The app's recording pings and sends visits; a shared page sends only plays, downloads,
   * presses of the round play button, videos that failed to load, its question seen and the
   * steps in its feedback box. */
  app: boolean;
  /** This browser's viewer id, sent with every call: a shared page's says who watched (spec
   * #1971), the app's which account the same browser uses. */
  viewer: string;
  page: string;
  queue: Queued[];
  timer: ReturnType<typeof setTimeout> | null;
  sending: boolean;
  /** A call with `visible: false` went out and the tab has not come back since. */
  away: boolean;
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

function swallow<A extends unknown[]>(work: (...args: A) => void): (...args: A) => void {
  return (...args) => {
    try {
      work(...args);
    } catch {
      // Recording never breaks the app.
    }
  };
}

function cut(words: string | null | undefined, limit: number): string {
  return (words ?? "").replace(/\s+/g, " ").trim().slice(0, limit);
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

function visible(): boolean {
  return document.visibilityState !== "hidden";
}

/** Puts a row in the queue, sent within 5 s. The later report of a play, or of a look at the
 * offer's box, takes the place of its earlier one still waiting. */
function queue(row: Row, at = Date.now()) {
  const now = recording;
  if (!now) return;
  const fields = { ...row, session: row.session ?? openChat };
  if (row.play !== undefined) {
    const earlier = now.queue.findIndex((one) => one.row.play === row.play);
    if (earlier >= 0) now.queue.splice(earlier, 1);
  }
  // A row known late (a failed call's words) goes in at its own time.
  let place = now.queue.length;
  while (place > 0 && now.queue[place - 1].at > at) place -= 1;
  now.queue.splice(place, 0, { row: fields, at });
  if (now.queue.length > KEPT) now.queue.splice(0, now.queue.length - KEPT);
  now.timer ??= setTimeout(
    swallow(() => {
      if (recording !== now) return;
      now.timer = null;
      if (visible()) void send(now, true);
    }),
    FLUSH_MS,
  );
}

/** One call: a ping that the page is open (or, with `shown` false, that it was hidden), with
 * the waiting rows. Rows of a call that fails wait for the next. */
async function send(now: Recording, shown: boolean, keepalive = false) {
  if (now.sending && !keepalive) return;
  if (!now.app && now.queue.length === 0) return;
  const taken = now.queue.splice(0, PER_CALL);
  const sentAt = Date.now();
  const body: Record<string, unknown> = {
    page: now.page,
    visible: shown,
    width: window.innerWidth,
    session: openChat,
    viewer: now.viewer,
    rows: taken.map(({ row, at }) => ({ ...row, ago_ms: Math.max(0, sentAt - at) })),
  };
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
      keepalive,
    });
    ok = response.ok;
  } catch {
    // Not sent: its rows wait for the next call.
  } finally {
    now.sending = false;
  }
  if (!ok) {
    now.queue.unshift(...taken);
    if (now.queue.length > KEPT) now.queue.splice(0, now.queue.length - KEPT);
  } else if (now.queue.length > 0 && recording === now && visible()) {
    void send(now, true);
  }
}

// --- What a press landed on -------------------------------------------------------------

function typedBox(element: Element): boolean {
  if (element instanceof HTMLTextAreaElement) return true;
  if (element instanceof HTMLInputElement) return TYPED.has(element.type);
  return element instanceof HTMLElement && element.isContentEditable;
}

/** A text box's label: never what is in it. */
function boxLabel(element: Element): string {
  const aria = element.getAttribute("aria-label");
  if (aria) return aria;
  if (element instanceof HTMLInputElement || element instanceof HTMLTextAreaElement) {
    const label = element.labels?.[0];
    if (label) return labelWords(label);
    if (element.placeholder) return element.placeholder;
  }
  if (element instanceof HTMLSelectElement) {
    const label = element.labels?.[0];
    if (label) return labelWords(label);
  }
  return element.getAttribute("title") ?? "";
}

/** A label's own words, leaving out any box inside it. */
function labelWords(label: HTMLLabelElement): string {
  const copy = label.cloneNode(true) as HTMLElement;
  copy.querySelectorAll("input, textarea, select").forEach((box) => box.remove());
  return copy.textContent ?? "";
}

function controlName(control: Element): string {
  if (typedBox(control) || control instanceof HTMLSelectElement) return boxLabel(control);
  if (control instanceof HTMLInputElement) {
    if (control.type === "file") return boxLabel(control);
    if (["button", "submit", "reset"].includes(control.type)) {
      return control.getAttribute("aria-label") || control.value;
    }
    return boxLabel(control);
  }
  if (control instanceof HTMLLabelElement) {
    return control.getAttribute("aria-label") || labelWords(control);
  }
  return (
    control.getAttribute("aria-label") ||
    cut(control.textContent, NAME_LIMIT) ||
    control.getAttribute("title") ||
    ""
  );
}

function controlRole(control: Element): string {
  const role = control.getAttribute("role");
  if (role) return role;
  if (control instanceof HTMLInputElement) {
    if (["button", "submit", "reset", "image"].includes(control.type)) return "button";
    if (["checkbox", "radio", "file", "range", "color"].includes(control.type)) {
      return control.type;
    }
    return "textbox";
  }
  if (control instanceof HTMLTextAreaElement) return "textbox";
  if (control instanceof HTMLSelectElement) return "select";
  if (control instanceof HTMLAnchorElement) return "link";
  return control.tagName.toLowerCase();
}

/** The region a press landed in: its `data-area`, or a dialog's title. */
function areaOf(element: Element): string {
  const region = element.closest(
    '[data-area], dialog, [role="dialog"], [role="alertdialog"], [role="menu"]',
  );
  if (!region) return "";
  const named = region.getAttribute("data-area");
  if (named) return named;
  const label = region.getAttribute("aria-label");
  if (label) return label;
  const by = region.getAttribute("aria-labelledby");
  const title = by ? document.getElementById(by) : region.querySelector("h1, h2, h3");
  return title?.textContent ?? "";
}

/** The words of the pressed element itself: its own text, or all of it when that is short,
 * so a press on a wide region doesn't name everything in it. */
function ownWords(element: Element): string {
  const own = [...element.childNodes]
    .filter((node) => node.nodeType === Node.TEXT_NODE)
    .map((node) => node.textContent)
    .join(" ");
  if (own.trim()) return own;
  const all = cut(element.textContent, NAME_LIMIT + 1);
  return all.length <= NAME_LIMIT ? all : "";
}

const onClick = swallow((event: MouseEvent) => {
  const target = event.target;
  if (!(target instanceof Element)) return;
  const area = cut(areaOf(target), NAME_LIMIT);
  if (target instanceof HTMLVideoElement) {
    queue({ kind: "click", name: "video", role: "video", area, control: false });
    return;
  }
  const control = target.closest(CONTROLS);
  if (!control) {
    const own = typedBox(target) ? "" : ownWords(target);
    queue({ kind: "click", name: cut(own, NAME_LIMIT), role: "", area, control: false });
    return;
  }
  const row: Row = {
    kind: "click",
    name: cut(controlName(control), NAME_LIMIT),
    role: controlRole(control),
    area,
    control: true,
  };
  if (control instanceof HTMLAnchorElement && control.hasAttribute("download")) {
    row.download = control.getAttribute("href") ?? "";
  }
  queue(row);
});

// --- Typing --------------------------------------------------------------------------------

const lastKey = new WeakMap<Element, number>();

const onInput = swallow((event: Event) => {
  const box = event.target;
  if (!(box instanceof Element) || !typedBox(box)) return;
  const now = Date.now();
  const before = lastKey.get(box);
  lastKey.set(box, now);
  if (before !== undefined && now - before < TYPING_QUIET_MS) return;
  queue({
    kind: "typing",
    name: cut(boxLabel(box), NAME_LIMIT),
    area: cut(areaOf(box), NAME_LIMIT),
  });
});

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
    play: play.id,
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

// --- Failed calls ----------------------------------------------------------------------------

function reportFailedCall(method: string, url: string, response: Response | null) {
  const path = url.split(/[?#]/)[0];
  const status = response?.status ?? 0;
  if (status === 401 && path === "/api/auth/me/") return;
  const at = Date.now();
  const row: Row = { kind: "failed_call", method: method.toUpperCase(), path, status, said: "" };
  const now = recording;
  const put = () => {
    if (recording === now) queue(row, at);
  };
  if (!response) {
    put();
    return;
  }
  response
    .clone()
    .json()
    .then(
      (answer: { detail?: unknown; code?: unknown }) => {
        if (typeof answer?.detail === "string") row.said = cut(answer.detail, SAID_LIMIT);
        if (typeof answer?.code === "string") row.code = cut(answer.code, NAME_LIMIT);
      },
      () => undefined,
    )
    .finally(swallow(put));
}

// --- Starting and stopping -------------------------------------------------------------------

function listen<K extends keyof DocumentEventMap>(
  now: Recording,
  kind: K,
  handler: (event: DocumentEventMap[K]) => void,
  capture = true,
) {
  document.addEventListener(kind, handler, capture);
  now.stops.push(() => document.removeEventListener(kind, handler, capture));
}

function begin(address: string, app: boolean): Recording {
  stopRecording();
  looks.clear();
  const now: Recording = {
    address,
    app,
    viewer: viewerId(),
    page: pageId(),
    queue: [],
    timer: null,
    sending: false,
    away: false,
    stops: [],
  };
  recording = now;
  for (const kind of ["play", "pause", "ended", "timeupdate"] as const) {
    listen(now, kind, onMedia);
  }
  const hidden = swallow(() => {
    if (now.away) return;
    now.away = true;
    reportPlaysGoing();
    if (now.timer !== null) clearTimeout(now.timer);
    now.timer = null;
    void send(now, false, true);
  });
  listen(
    now,
    "visibilitychange",
    swallow(() => {
      if (visible()) {
        now.away = false;
        void send(now, true);
      } else {
        hidden();
      }
    }),
    false,
  );
  window.addEventListener("pagehide", hidden);
  now.stops.push(() => window.removeEventListener("pagehide", hidden));
  return now;
}

/** Starts recording the app for an account the server says to record. Returns a way to stop. */
export function startRecording(): () => void {
  try {
    const now = begin("/api/seen/", true);
    listen(now, "click", onClick);
    listen(now, "input", onInput);
    listen(now, "error", onVideoError);
    now.stops.push(onCallFailed(swallow(reportFailedCall)));
    const ping = setInterval(
      swallow(() => {
        if (recording === now && visible()) void send(now, true);
      }),
      PING_MS,
    );
    now.stops.push(() => clearInterval(ping));
    if (openChat !== null) queue({ kind: "chat_shown", session: openChat });
    if (visible()) void send(now, true);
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
    const now = begin("/api/pay/seen/", false);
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
    const now = begin(`/api/shared/${encodeURIComponent(token)}/seen/`, false);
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
  recording = null;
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

/** The chat now open (null for none). A change, and the open chat when recording starts,
 * makes a `chat_shown` row. */
export function showChat(sessionId: string | null) {
  try {
    if (sessionId === openChat) return;
    openChat = sessionId;
    if (sessionId !== null) queue({ kind: "chat_shown", session: sessionId });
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
 * it. The same `play` id each time it is reported updates one row. */
type Look = {
  play: string;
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
    look = { play: pageId(), where, session: openChat, video, ...nothing };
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
  queue({ kind: "offer_seen", play: look.play, where: look.where, session: look.session, ...did });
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
  looks.clear();
  stopsSeen.clear();
  questionsSeen.clear();
  boxesWritten.clear();
  videosFailed.clear();
  viewerThisLoad = null;
}
