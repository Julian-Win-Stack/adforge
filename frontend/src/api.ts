// The shapes Django's /api/sessions/ endpoints send back (backend/chat/api.py).
import { forgetSavedVideos } from "./savedVideos";
import { touched } from "./lastTouch";
import { whileSending } from "./newVersion";
import { heardVideoLimits } from "./videoLimits";
import { type OwnerWait, ownerWaitOf } from "./ownerWait";

/** A file a message carries: a photo the user attached, or something the agent made. A
 * scene's starting picture or clip carries the scene's number; every other file, null. */
export type Attachment = {
  ad?: number;
  position: number;
  kind: "picture" | "sound" | "video";
  url: string;
  scene: number | null;
  /** For a photo the owner sent with a scene's note, the number of that scene as the note
   * named it; null (or absent) for any other file. */
  note_scene?: number | null;
  /** For a scene's starting picture or clip, the label of the scene version it is shown as,
   * such as "v2 black toilet"; blank otherwise. */
  version?: string;
  /** For a scene's clip, what was sent to the video API to make it; the empty list for a
   * clip made before anything was recorded. Null (or absent) on any other file. */
  sent?: SentList | null;
  /** For a finished ad, where each scene plays in it, in seconds, in the order the scenes
   * start. Null (or absent) on any other file, and on an ad made before they were kept. */
  scene_times?: SceneTime[] | null;
  /** For a finished ad, how long the whole video plays, end card included. Null (or absent)
   * on any other file, and on an ad whose length wasn't kept. */
  seconds?: number | null;
  finished_ad?: boolean;
  /** For a finished ad, its version: the number "Version N" shows (spec #1974). */
  ad_version?: number;
  /** For a finished ad, in staff answers only: which machine and code made it (spec #1974). */
  made_on?: MadeOn;
};

/** Where a finished video was made: the machine, the branch and commit it ran, and when. */
export type MadeOn = { machine: string; branch: string; commit: string; at: string };

/** Where one scene plays in the finished ad, in seconds. */
export type SceneTime = {
  scene: number;
  start: number;
  end: number;
  /** The live scene number for this cut, or null when its scene has left the plan. */
  current_scene?: number | null;
};

/** A picture sent with a clip or left out of it (backend jobs/library.py `PictureRef`): a
 * library item, or one drawn for the clip (tier 3). `url` is a card-size copy of `file`. */
export type PictureRef = {
  tier: 1 | 2 | 3 | 4;
  library_number: number | null;
  drawn: string | null;
  for: string | null;
  label: string;
  file: string;
  url: string;
};

/** A picture sent with a clip, as Image N. */
export type SentPicture = PictureRef & { image: number };

/** A piece of one of the product's videos sent with a clip, as Video N: its moment's
 * seconds, and the seconds sent, inside them when it was trimmed to fit. */
export type SentPiece = {
  number: number;
  video: number;
  moment: number;
  moment_start: number;
  moment_end: number;
  start: number;
  end: number;
  trim: string | null;
  file: string;
  url: string;
};

/** A library item the clip's colour was put on, and whether that worked or the item went
 * in its own colour. */
export type SentRecolour = {
  of: number;
  colour: string;
  outcome: "done" | "fell_back";
  made: number | null;
};

/** A stretch of a video the owner attached in the chat, placed in the ad as it was filmed
 * (spec #1608): the owner video's chat number, its seconds, the part of the picture kept, in
 * plain words ("middle"), and whether its own sound plays. */
export type OwnerFootage = {
  video: number;
  start: number;
  end: number;
  part: string;
  sound: boolean;
};

/** What one clip was made from: the owner's own footage, or what was sent to the video API. */
export type SentList = PicturesSentList | { owner_footage: OwnerFootage };

/** What one filmed clip was made from (backend jobs/library.py `SentList`): the pictures in
 * the order sent (Image 1, Image 2, ...), the pieces, the pictures that didn't fit, the
 * recolours, and the words sent with them. */
export type PicturesSentList = {
  starting_picture?: { file: string; url: string };
  colour: string;
  pictures: SentPicture[];
  pieces: SentPiece[];
  left_out: PictureRef[];
  recolours: SentRecolour[];
  prompt: string;
};

/** What a message says of a scene's starting picture or clip: a notice that it started, the
 * message showing what it made, or a notice that it ended with nothing made. A scene's
 * picture or clip is being made from its "started" until the next message about it. */
export type SceneStep = {
  ad?: number;
  scene: number;
  kind: "starting_picture" | "clip";
  state: "started" | "made" | "not_made";
};

/** One try of a clip the clip judge failed every try of: its "Try 1" name, its scene
 * version label, and what the judge still sees wrong in it. */
export type TryClip = {
  clip: number;
  name: string;
  version: string;
  url: string;
  problem: string;
  /** What the try was sent to the video API, as a clip's attachment carries it. */
  sent?: SentList | null;
};

/** Every try of a scene's clip the clip judge failed every try of, for the owner to pick
 * from, and the one in the ad when the notice was read (null when none is). `on_offer` says
 * whether a try can be swapped in then: one is in the ad, or the app gave up on the scene
 * and none is yet. `picked` is the try the app would pick, and `reason` why it gave up. */
export type MessageTries = {
  scene: number;
  in_ad: number | null;
  on_offer?: boolean;
  picked?: number | null;
  reason?: string;
  clips: TryClip[];
};

/** Fixes marked on one video, with the server's scene numbers, stills and attachment positions. */
export type MessageFixes = {
  video: {
    label: string;
    finished_ad: boolean;
    ad: number;
    scene: number | null;
    length: number;
    newest: boolean;
  };
  fixes: {
    number: number;
    at: number;
    scene: number | null;
    words: string;
    boxes: { x: number; y: number; w: number; h: number }[];
    picture: string | null;
    photos: number[];
  }[];
};

/** One turn in a session, from the user or the agent, or a notice the server posts when a
 * step fell back or failed, or a scene's picture or clip started. Only a notice has a level:
 * a notice that needs the owner gets the brand colour's left edge (the ad waits on them). A message about a scene's picture or clip has its step. */
export type Message = {
  first_reply?: boolean;
  ad?: number;
  seq: number;
  change?: number;
  role: "user" | "agent" | "notice";
  level: "problem" | "info" | "";
  text: string;
  passages?: SavedPassage[];
  text_after_passages?: string;
  fixes?: MessageFixes | null;
  created_at: string;
  /** Told to staff only: the email of the staff account that wrote it in a shop's chat. */
  written_by?: string;
  attachments: Attachment[];
  step: SceneStep | null;
  /** A note the message suggests for a scene's card, as when the check of a fix found the
   * change missing; null for none. */
  suggested_note: { scene: number; text: string } | null;
  /** The exact clip a small watch notice opens on its scene card. */
  watch?: { scene: number; clip: number; owner_check?: OwnerCheck | null } | null;
  /** Code's notice showing every try of a clip the judge failed every try of; null for any
   * other message. */
  tries?: MessageTries | null;
  /** Code's line that the fixing agent asked the shop owner a question about a scene:
   * the scene, the agent's words, and whether it still waits for its answer as the message
   * was read. The answer comes through the producer, never the card. Null on any other
   * message. */
  question?: { scene: number; text: string; open: boolean } | null;
  /** True on code's notice that the page can't be read: the page panel is wanted, for the
   * shop owner to paste the page text and attach its photos. False on code's notice that a
   * new link was read while it was wanted. Null on any other message. */
  wants_pasted_page?: boolean | null;
  /** The shop owner's page text and photos, sent from the page panel, never typed. */
  pasted_page?: boolean;
  /** What code made of a pasted page: "accepted", or the one-line reason it can't be used.
   * On the pasted message once it is checked, and on code's notice saying so. Blank ("", or
   * null) while it is being checked, and on any other message. */
  pasted_page_result?: string | null;
  /** True on code's notice that a pasted page was kept with too few photos: the page panel
   * stays open for more photos until the shop owner answers. */
  wants_more_photos?: boolean;
  /** True on code's notice that the free ad limit stopped an ad (spec #1535): the stop box
   * shows under it while no ad can start in the chat. */
  wants_more_ads?: boolean;
  /** Another product the message is about, shown with the button that opens its chat; null on
   * any other message. */
  other_product?: OtherProduct | null;
  /** The plan card the producer's message shows (backend agents/plan_card.py:shown), as it
   * stood when the message was read; null on any other message. */
  plan_card?: PlanCard | null;
  /** On the shop owner's answer to a plan card: the card's id. */
  answers_plan_card?: number | null;
  /** The owner used Send now on it: the agent reads it at once, and it can't be changed. */
  sending_now?: boolean;
  /** The saved answer on a message that closes a card, even when the card was polled earlier. */
  plan_card_answer?: PlanCard["answer"];
};

/** Another product asked about in a chat (backend chat/models.py:OtherProduct). */
export type OtherProduct = {
  id: number;
  /** Blank when its page gave none. */
  name: string;
  /** The link of its page's photo, or "". */
  photo: string;
  link: string;
  /** It is this chat's own product: the chat is full, so it carries on in a new one. */
  full_chat: boolean;
  /** Its chat's id once that is open. */
  opened: string | null;
};

export type PassageReply = { message: number; text: string; comment: string };
type SavedPassage = PassageReply & { on_card: boolean };

/** An Idea, or a Plan on a historical card. */
export type CardPlan = (
  { kind: string; why: string; different_from_video?: string } | { style: string }
) & {
  seconds: number;
  title: string;
  built_on: string;
  /** The whole ad in one sentence; on a card saved before #1257, what its first seconds show. */
  opens: string;
  length_reason?: string;
  /** On a whole-ad idea: who is in it and whether a face shows, talking, and how many shots,
   * each part already worded; parts the idea has no box for are left out. */
  facts?: string[];
  /** On a whole-ad idea: what it sells, in a few plain words. */
  sells?: string;
  /** Each shot's line in playing order, without its timing. */
  shots?: { shows: string }[];
  /** Rewritten at the owner's ask on the card this one replaced. */
  changed?: boolean;
  gift_box_ask?: boolean;
};

/** A card question and its recommended choice, indexed from 0. */
export type CardQuestion =
  | { key: "plan"; asks: string; choices: CardPlan[]; pick: number }
  | {
      key: "length";
      asks: string;
      choices: string[];
      /** `null` is "the length the idea needs": each sent idea keeps its own `seconds`. */
      seconds: (number | null)[];
      tradeoffs: string[];
      pick: number;
    }
  | {
      key: "product_option" | "other" | `question_${number}`;
      asks: string;
      choices: string[];
      pick: number;
    };

/** The Ideas card the Producer shows once the page is read, or a historical Plan card.
 * `answer` holds the index chosen in each question, by key, once it is answered. */
export type PlanCard = {
  id: number;
  opening: string;
  questions: CardQuestion[];
  buy?: string;
  pick_why?: string;
  gift_box?: { url: string } | null;
  /** The ideas the owner had ticked when they asked for changes on the card before. */
  ticked?: number[] | null;
  /** The owner's own idea, as they had typed it when they asked for changes before. */
  own_idea?: string;
  /** Answers the owner had typed under questions, by key, when they asked for changes. */
  typed?: Record<string, string>;
  /** The choice the owner had chosen under each later question when they asked for changes,
   * by key; the length step only when they tapped it. */
  chosen?: Record<string, number>;
  /** The keys of the questions the owner had answered when they asked for changes. */
  answered?: string[];
  /** Whether `ticked` are the owner's own ticks; null on a draft from before it was kept. */
  own_ticks?: boolean | null;
  /** A whole new card that kept the answers to questions asked word for word as on the card
   * it replaced: those are listed as kept, not asked again. */
  answers_kept?: boolean;
  longer?: string;
  /** On an answered Ideas card: the indexes of its ideas an ad was started from, by its answer
   * or later in the chat. */
  made?: number[];
  state: "open" | "answered" | "replaced";
  /** Choice indices by question, with a list for selected Ideas. A typed idea is under "idea",
   * and answers typed under questions, by key, under "typed". */
  answer: Record<string, number | number[] | string | Record<string, string> | null> | null;
};

/** How a card stands in the chat: its own state, or closed when the app closed the newest
 * card because ads are being made. */
export type CardState = PlanCard["state"] | "closed";

/** What the plan card sends: every pick at once, or the choice in each question by key. */
export type PlanCardAnswer =
  | { use_picks: true }
  | {
      choices: Record<string, number>;
      ideas?: number[];
      idea?: string;
      answers?: Record<string, string>;
    };

/** The owner's notes on named ideas, by the idea's index, and what they had ticked and typed. */
/** What the owner has done on an open Ideas card so far: kept on the server before their
 * chat message, and sent with change notes. */
export type PlanCardDraft = {
  ideas: number[];
  idea?: string;
  answers?: Record<string, string>;
  /** The choice shown as chosen under each later question; the length only when tapped. */
  choices: Record<string, number>;
  /** The keys of the questions the owner has answered: tapped, typed or passed with Next. */
  answered: string[];
  /** Whether the ticks are the owner's own, not the agent's untouched pick. */
  own_ticks: boolean;
};

export type PlanCardChanges = PlanCardDraft & { notes: Record<string, string> };

/** One session, as the sidebar lists it. The name is blank until the first message names it. */
export type Session = {
  id: string;
  name: string;
  created_at: string;
  /** Whether the owner's pause holds: until their next message. The session itself and
   * a message sent say it; the list leaves it out. */
  paused?: boolean;
  /** The folder the owner filed it in, or null for none. */
  folder?: string | null;
  /** For staff, the email of the shop owner whose chat it is; null (or absent) for their own
   * chats and for chats nobody owns. */
  owner_email?: string | null;
  /** Whether the chat waits on the owner's answer (spec #1377). The list marks only chats
   * with a message in the last day; the open chat follows its poll's X-Waiting-On-Owner. */
  waiting?: boolean;
  /** What the chat's owner may still start in it under the free ad limit, or null (or absent)
   * when the chat isn't limited. */
  ad_limit?: FreeAdsLimit | null;
  /** The longest video the app watches and the safety stop on a video's bytes, the same for
   * every chat; older servers send none. */
  video_limits?: { most_seconds: number; most_bytes: number };
  /** The ids of staff's statuses on the chat (#1749), set by hand, in the menu's order; only
   * staff lists carry them. */
  staff_statuses?: number[];
  /** For staff, how many of the chat's ads have a finished video to copy a share link of
   * (#1755); only staff lists carry it. */
  copyable_ads?: number;
};

/** The colours a staff status can take. */
export const STATUS_TONES = ["amber", "green", "blue", "violet", "pink", "teal", "grey"] as const;
export type StatusTone = (typeof STATUS_TONES)[number];

/** One status staff can put on a chat, as Fixing or Ready to send (#1749). Staff make, rename,
 * recolour and remove them; only staff can read them. */
export type StaffStatus = { id: number; name: string; tone: StatusTone };

/** What a limited account may still start, in any of its chats (spec #1535). */
export type FreeAdsLimit = {
  /** Ads that can still start: free ones and any of a month of the founding offer. */
  left: number;
  free_left: number;
  /** How many free ads the account has in total (ticket #1988). */
  free_ads: number;
  /** Whether the account has asked for more ads and not been answered yet. */
  asked: boolean;
  /** Whether the account has reached the limit for what its ads may cost. */
  paused: boolean;
  /** The account's month of the founding offer (spec #1544), or null when it has none.
   * Absent while the offer is off. */
  month?: OfferMonth | null;
  /** Whether the account may download its videos (spec #2083); locked only when the server
   * says false. */
  download_open?: boolean;
  /** The founding offer the stop box shows in place of "Ask for more ads", or null. */
  offer?: ShopOffer | null;
};

/** A month of the founding offer: its ads left and when it ends. */
export type OfferMonth = {
  kind: "free_until_launch" | "paid";
  left: number;
  of: number;
  ends_at: string;
};

/** Julian's video in the offer's box (ticket #2116): its file and first frame, open to anyone. */
export type FounderVideo = { id: number; url: string; still: string; seconds: number };

/** The founding offer as a shop is shown it: every word filled on the server, except
 * {terms} in the small print, which the box turns into a link. The first line is the
 * headline; each other line is a row, "lead | detail". `founder_note` is Julian's own note
 * above the headline, `note` the quiet line under the rows and `button_note` the words beside
 * the button; each may be empty. */
export type ShopOffer = {
  kind: "card" | "pay" | "retry";
  founder_note: string;
  /** Julian's video beside his note; null when none is saved or the box has no note. */
  video: FounderVideo | null;
  lines: string[];
  note: string;
  button: string;
  button_note: string;
  small_print: string;
  terms_url: string;
};

/** A named folder the owner files sessions into in the sidebar, at the top or inside
 * another folder (its parent). */
export type Folder = {
  id: string;
  name: string;
  parent?: string | null;
  created_at: string;
  /** The ids of staff's statuses on the folder, in the menu's order; only staff get them. */
  staff_statuses?: number[];
};

/** What the server answers when a message is sent: the message, and the session it landed
 * in, whose name the first message may just have set. */
export type Sent = { session: Session; message: Message };

/** A request the server refused. The message is the server's reason, ready to show. */
export class ApiError extends Error {}

/** The chat asked for was deleted, or isn't this person's: asking again can't bring it back. */
export class ChatGone extends ApiError {}

/** A request refused because the chat's owner has no ads left to start, or is paused. */
export class LimitReachedError extends ApiError {
  constructor(
    message: string,
    readonly limit: FreeAdsLimit | null,
  ) {
    super(message);
  }
}

/** Methods that change something, so Django wants the CSRF token with them. */
const UNSAFE = new Set(["POST", "PUT", "PATCH", "DELETE"]);

const signedOutListeners = new Set<() => void>();

/** Calls `listener` whenever the server answers 401: the person's session has ended. Returns
 * a way to stop listening. */
export function onSignedOut(listener: () => void): () => void {
  signedOutListeners.add(listener);
  return () => signedOutListeners.delete(listener);
}

const failedCallListeners = new Set<
  (method: string, url: string, response: Response | null) => void
>();

/** Calls `listener` for each call that answers 400 or more (with the answer), or that gets
 * no answer at all (null). Returns a way to stop listening. */
export function onCallFailed(
  listener: (method: string, url: string, response: Response | null) => void,
): () => void {
  failedCallListeners.add(listener);
  return () => failedCallListeners.delete(listener);
}

function callFailed(method: string, url: string, response: Response | null) {
  failedCallListeners.forEach((listener) => {
    try {
      listener(method, url, response);
    } catch {
      // A listener never breaks the call.
    }
  });
}

const answeredListeners = new Set<
  (method: string, url: string, ms: number, status: number) => void
>();

/** Calls `listener` when each call that carried no file ends, with how long it took and its
 * answer's status (0 for no answer). Returns a way to stop listening. */
export function onCallAnswered(
  listener: (method: string, url: string, ms: number, status: number) => void,
): () => void {
  answeredListeners.add(listener);
  return () => answeredListeners.delete(listener);
}

function callAnswered(method: string, url: string, ms: number, status: number) {
  answeredListeners.forEach((listener) => {
    try {
      listener(method, url, ms, status);
    } catch {
      // A listener never breaks the call.
    }
  });
}

/** The CSRF token Django put in the `csrftoken` cookie, or null before it has. */
export function csrfToken(): string | null {
  for (const part of document.cookie.split(";")) {
    const [name, ...value] = part.trim().split("=");
    if (name === "csrftoken") return decodeURIComponent(value.join("="));
  }
  return null;
}

/** Every call to the server goes through here: a call that changes something carries the
 * CSRF token, and a 401 tells the page the person is signed out. */
export async function apiFetch(url: string, init?: RequestInit): Promise<Response> {
  const method = (init?.method ?? "GET").toUpperCase();
  const token = UNSAFE.has(method) ? csrfToken() : null;
  const send = () =>
    token === null
      ? fetch(url, init)
      : fetch(url, { ...init, headers: withHeader(init?.headers, "X-CSRFToken", token) });
  const began = Date.now();
  const ended = (status: number) => {
    if (init?.body instanceof FormData || init?.body instanceof Blob) return;
    callAnswered(method, url, Date.now() - began, status);
  };
  let response: Response;
  try {
    // A send or an upload holds off the reload after a deploy until it is done (newVersion.ts).
    response = init?.body != null ? await whileSending(send) : await send();
  } catch (error) {
    ended(0);
    callFailed(method, url, null);
    throw error;
  }
  ended(response.status);
  if (response.status >= 400) callFailed(method, url, response);
  if (response.status === 401) signedOutListeners.forEach((listener) => listener());
  return response;
}

/** An upload that stopped before the server answered: the connection was lost or the page
 * stopped it. Nothing was saved. */
export class UploadStopped extends ApiError {
  constructor() {
    super("The upload stopped before it finished. Your message is still here: send it again.");
  }
}

/** Posts `form` as `apiFetch` would, telling `onUpload` how much of it has gone up. `fetch`
 * can't say that, so this is the browser's older request, which can. */
async function uploadForm(
  url: string,
  form: FormData,
  onUpload: (sent: number, total: number) => void,
): Promise<Response> {
  const token = csrfToken();
  const send = () =>
    new Promise<Response>((resolve, reject) => {
      const request = new XMLHttpRequest();
      request.open("POST", url);
      if (token !== null) request.setRequestHeader("X-CSRFToken", token);
      request.upload.onprogress = (event) => {
        // A deploy would cut the upload off, and a long one needs no hand on the page.
        touched();
        if (event.lengthComputable) onUpload(event.loaded, event.total);
      };
      request.onload = () => {
        const empty = [101, 204, 205, 304].includes(request.status);
        const type = request.getResponseHeader("Content-Type");
        resolve(
          new Response(empty ? null : request.responseText, {
            status: request.status,
            headers: type ? { "Content-Type": type } : {},
          }),
        );
      };
      request.onerror = request.onabort = request.ontimeout = () => reject(new UploadStopped());
      request.send(form);
    });
  let response: Response;
  try {
    response = await whileSending(send);
  } catch (error) {
    callFailed("POST", url, null);
    throw error;
  }
  if (response.status >= 400) callFailed("POST", url, response);
  if (response.status === 401) signedOutListeners.forEach((listener) => listener());
  return response;
}

function withHeader(headers: HeadersInit | undefined, name: string, value: string): HeadersInit {
  if (headers instanceof Headers) {
    const copy = new Headers(headers);
    copy.set(name, value);
    return copy;
  }
  if (Array.isArray(headers)) return [...headers, [name, value]];
  return { ...headers, [name]: value };
}

/** Who is signed in, and what the account may still start under the free ad limit (null,
 * or absent from older servers, when it isn't limited). */
export type Account = {
  email: string;
  is_staff: boolean;
  ad_limit?: FreeAdsLimit | null;
  /** Only for an account a shop's own link made that has no password yet (ticket #2026): it is
   * typed in the app, or chosen from a link mailed to the account's email. */
  set_password?: "here" | "by_email";
  /** The page records what this account does (spec #1766): never for staff. */
  records_activity?: boolean;
  /** The page records this account's screen too (screenKeeper.ts): never for staff. */
  records_screen?: boolean;
};

/** The account as the server sent it, its limit read as a chat's is. */
async function accountOf(response: Response): Promise<Account> {
  const body = await readJson<Account & { ad_limit?: unknown }>(response);
  return { ...body, ad_limit: freeAdsLimitOf(body.ad_limit) };
}

/** The signed-in person, or null when nobody is. Asking also gives the page its CSRF cookie. */
export async function me(): Promise<Account | null> {
  const response = await fetch("/api/auth/me/");
  if (response.status === 401) return null;
  return accountOf(response);
}

const TOO_MANY_TRIES = "Too many tries. Wait a minute, then try again.";

/** The account hasn't confirmed its email yet; the server just mailed `email` a fresh
 * link. The message is the server's words. */
export class ConfirmFirst extends ApiError {
  constructor(
    message: string,
    readonly email: string,
  ) {
    super(message);
  }
}

/** A confirm or reset link that is mangled, too old or already used. */
export class LinkExpired extends Error {}

/** The server's `detail` for a refusal that comes with one (a 403 or a mail that couldn't
 * be sent), else its status. */
export async function detailOf(response: Response): Promise<string> {
  try {
    const body = (await response.json()) as { detail?: unknown };
    if (typeof body.detail === "string") return body.detail;
  } catch {
    // No words came with it.
  }
  return `The server answered ${response.status}.`;
}

/** The refusals every email-sending call can get: too many tries, or a mail that couldn't
 * be sent. */
async function mailRefused(response: Response): Promise<void> {
  if (response.status === 429) throw new ApiError(TOO_MANY_TRIES);
  if (response.status === 503) throw new ApiError(await detailOf(response));
}

export async function signIn(email: string, password: string): Promise<Account> {
  const response = await apiFetch("/api/auth/sign-in/", jsonRequest("POST", { email, password }));
  if (response.status === 403 || response.status === 503) {
    // A sign-up still to confirm (its email may not have gone: 503); any other refusal,
    // such as a CSRF one, is said as it is.
    const said = (await response.json().catch(() => ({}))) as {
      detail?: unknown;
      confirm?: unknown;
    };
    const detail =
      typeof said.detail === "string" ? said.detail : `The server answered ${response.status}.`;
    if (said.confirm === true) throw new ConfirmFirst(detail, email.trim().toLowerCase());
    throw new ApiError(detail);
  }
  await mailRefused(response);
  return accountOf(response);
}

/** Send again: mails a fresh confirm link if `email` has an account still to confirm. */
export async function resendConfirm(email: string): Promise<void> {
  const response = await apiFetch("/api/auth/confirm/resend/", jsonRequest("POST", { email }));
  await mailRefused(response);
  if (!response.ok) await refused(response);
}

/** Opens a confirm link: the email is confirmed and the person signed in. The page opened
 * straight from the email may not have its CSRF cookie yet, so it asks for one first. */
export async function confirmEmail(token: string): Promise<Account> {
  if (csrfToken() === null) await fetch("/api/auth/me/");
  const response = await apiFetch(
    `/api/auth/confirm/${encodeURIComponent(token)}/`,
    jsonRequest("POST", {}),
  );
  if (response.status === 404) throw new LinkExpired();
  return accountOf(response);
}

/** Forgot password: mails a reset link if `email` has an account. */
export async function askPasswordReset(email: string): Promise<void> {
  const response = await apiFetch("/api/auth/password-reset/", jsonRequest("POST", { email }));
  await mailRefused(response);
  if (!response.ok) await refused(response);
}

function resetAddress(uid: string, token: string): string {
  return `/api/auth/password-reset/${encodeURIComponent(uid)}/${encodeURIComponent(token)}/`;
}

/** Whose password an emailed reset link sets, or null when the link no longer works. */
export type PasswordLink = {
  email: string;
  /** The account has no password yet. */
  first: boolean;
};

export async function readPasswordReset(uid: string, token: string): Promise<PasswordLink | null> {
  const response = await fetch(resetAddress(uid, token));
  if (response.status === 404) return null;
  return readJson<PasswordLink>(response);
}

/** Saves the first password of the signed-in account, which a shop's own link made. */
export async function setFirstPassword(password: string): Promise<Account> {
  const response = await apiFetch("/api/auth/password/", jsonRequest("POST", { password }));
  await mailRefused(response);
  return accountOf(response);
}

/** Mails the signed-in account a link to choose its first password; answers the address. */
export async function mailPasswordLink(): Promise<string> {
  const response = await apiFetch("/api/auth/password/", jsonRequest("POST", {}));
  await mailRefused(response);
  return (await readJson<{ mailed_to: string }>(response)).mailed_to;
}

/** Sets a new password through an emailed reset link; the person is then signed in. */
export async function resetPassword(uid: string, token: string, password: string) {
  const response = await apiFetch(resetAddress(uid, token), jsonRequest("POST", { password }));
  if (response.status === 404) throw new LinkExpired();
  if (response.status === 429) throw new ApiError(TOO_MANY_TRIES);
  return accountOf(response);
}

/** Signs out, and deletes the videos this browser kept for the person (spec #1754), so
 * they never stay for the next person. */
export async function signOut(): Promise<void> {
  const response = await apiFetch("/api/auth/sign-out/", jsonRequest("POST", {}));
  if (!response.ok && response.status !== 401) await refused(response);
  await forgetSavedVideos();
}

/** What an invite link opens: an emailed link for one person, the shared sign-up link
 * where the person types their own email, or a link that is unknown, used, expired or
 * replaced. */
export type InviteLink =
  { kind: "emailed"; email: string } | { kind: "sign-up" } | { kind: "dead" };

export async function readInvite(token: string): Promise<InviteLink> {
  const response = await fetch(`/api/auth/invites/${encodeURIComponent(token)}/`);
  if (response.status === 404) return { kind: "dead" };
  const { email } = await readJson<{ email: string | null }>(response);
  return email === null ? { kind: "sign-up" } : { kind: "emailed", email };
}

/** The invite link ran out between opening it and choosing a password. */
export class InviteExpired extends Error {}

/** What signing up through the shared link gives: an email to confirm before anything. */
export type CheckEmail = { checkEmail: string };

/** Chooses a password through an invite link. An emailed link signs the person in. On the
 * shared sign-up link `email` is the person's own: their account is made for it, and they
 * get in only after clicking the link we mail them. */
export async function acceptInvite(
  token: string,
  password: string,
  email?: string,
): Promise<Account | CheckEmail> {
  const response = await apiFetch(
    `/api/auth/invites/${encodeURIComponent(token)}/`,
    jsonRequest("POST", email === undefined ? { password } : { email, password }),
  );
  if (response.status === 404) throw new InviteExpired();
  await mailRefused(response);
  const answer = await readJson<Account | { email: string; confirm: true }>(response);
  return "confirm" in answer ? { checkEmail: answer.email } : answer;
}

/** Staff only: a one-use link that lets `email` choose a (new) password and sign in. */
export async function makeInvite(email: string): Promise<string> {
  const response = await apiFetch("/api/auth/invites/", jsonRequest("POST", { email }));
  return (await readJson<{ link: string }>(response)).link;
}

/** Staff only: the one shared sign-up link anyone can make an account with. */
export async function readSignUpLink(): Promise<string> {
  const response = await apiFetch("/api/auth/sign-up-link/");
  return (await readJson<{ link: string }>(response)).link;
}

/** Staff only: makes a new shared sign-up link; the old one stops working. */
export async function newSignUpLink(): Promise<string> {
  const response = await apiFetch("/api/auth/sign-up-link/", jsonRequest("POST", {}));
  return (await readJson<{ link: string }>(response)).link;
}

/** Staff only: makes a new one-person sign-up link: it works for one account, within 14
 * days. The shared link is left as it is. */
export async function newOnePersonLink(): Promise<string> {
  const response = await apiFetch("/api/auth/one-person-links/", jsonRequest("POST", {}));
  return (await readJson<{ link: string }>(response)).link;
}

/** A limited account asks staff for more ads from this chat (spec #1535): answers the chat's
 * limit, now marked as asked. Asking again while an ask is open sends nothing new. */
export async function askForMoreAds(sessionId: string): Promise<FreeAdsLimit | null> {
  const response = await apiFetch(
    "/api/auth/more-ads/",
    jsonRequest("POST", { session: sessionId }),
  );
  return freeAdsLimitOf((await readJson<{ ad_limit: unknown }>(response)).ad_limit);
}

/** The body naming the chat, or none when the shop is on the new-chat page. */
function chatBody(sessionId: string | null | undefined): Record<string, string> {
  return sessionId ? { session: sessionId } : {};
}

/** A limited account taps the founding offer's button in this chat, or with no chat open
 * (spec #1544, ticket #1585): answers the Stripe card page to send the browser to. It comes
 * back to the chat, or to the start page. */
export async function startCardPage(sessionId?: string | null): Promise<string> {
  const response = await apiFetch("/api/auth/card/", jsonRequest("POST", chatBody(sessionId)));
  return (await readJson<{ url: string }>(response)).url;
}

/** A limited account taps Pay in this chat or with no chat open, after launch or after a
 * failed charge (spec #1544): answers the Stripe pay page to send the browser to. It comes
 * back to the chat, or to the start page. */
export async function startPayPage(sessionId?: string | null): Promise<string> {
  const response = await apiFetch("/api/auth/pay/", jsonRequest("POST", chatBody(sessionId)));
  return (await readJson<{ url: string }>(response)).url;
}

/** Back from a Stripe card or pay page: the server keeps a card it saved or a payment it
 * took, and answers the line to show once (null unless an unpaid card is on file) and the
 * chat's limit, or the account's when no chat is given. */
export async function checkCard(
  sessionId?: string | null,
): Promise<{ savedLine: string | null; limit: FreeAdsLimit | null }> {
  const response = await apiFetch(
    "/api/auth/card/check/",
    jsonRequest("POST", chatBody(sessionId)),
  );
  const body = await readJson<{ saved_line: unknown; ad_limit: unknown }>(response);
  return {
    savedLine: typeof body.saved_line === "string" ? body.saved_line : null,
    limit: freeAdsLimitOf(body.ad_limit),
  };
}

/** The shop removes its own card; it is never charged. Answers the account's limit. */
export async function removeMyCard(): Promise<FreeAdsLimit | null> {
  const response = await apiFetch("/api/auth/card/remove/", jsonRequest("POST", {}));
  return freeAdsLimitOf((await readJson<{ ad_limit: unknown }>(response)).ad_limit);
}

/** What the public pay link, `/pay`, shows (ticket #1989): whether paying is open, the
 * account it is for (a limited account signed in, with no email in the link), the box, and
 * a sentence when the account is offered nothing. */
export type PayLinkPage =
  | { open: false; detail: string }
  | { open: true; account: string | null; box: ShopOffer | null; detail?: string | null };

export async function readPayLink(email: string | null): Promise<PayLinkPage> {
  const query = email ? `?email=${encodeURIComponent(email)}` : "";
  const response = await apiFetch(`/api/auth/pay-link/${query}`);
  // The pay link isn't there while the founding offer is off.
  if (response.status === 404) return { open: false, detail: "Paying isn't open right now." };
  return readJson<PayLinkPage>(response);
}

/** Taps the pay link's button for `email` (empty: the signed-in account): the Stripe page to
 * send the browser to, or the sentence saying the email is offered nothing. */
export async function startPayLink(
  email: string,
  viewer: string,
): Promise<{ url: string; detail?: undefined } | { url: null; detail: string }> {
  if (csrfToken() === null) await fetch("/api/auth/me/");
  const response = await apiFetch("/api/auth/pay-link/", jsonRequest("POST", { email, viewer }));
  return readJson(response);
}

/** The pay link's done page, back from Stripe: "account" (Open AdForge), "make_account"
 * (choose a password), "later" (make it from the emailed link),
 * "set_password" (the emailed link gives its account a password, and the card with it) or "not_finished". */
export type PayDone = {
  state: "account" | "make_account" | "later" | "set_password" | "not_finished";
  email: string;
  line: string;
};

export async function readPayDone(token: string): Promise<PayDone | null> {
  const response = await apiFetch(`/api/auth/pay-link/done/${encodeURIComponent(token)}/`);
  if (response.status === 404) return null;
  return readJson<PayDone>(response);
}

/** Makes the account for the done page's email with this password, and signs in. */
export async function makePaidAccount(token: string, password: string): Promise<void> {
  if (csrfToken() === null) await fetch("/api/auth/me/");
  const response = await apiFetch(
    `/api/auth/pay-link/done/${encodeURIComponent(token)}/`,
    jsonRequest("POST", { password }),
  );
  await readJson<unknown>(response);
}

/** A card kept from the pay link for an email with no account yet, as People shows it. */
export type WaitingCard = {
  email: string;
  /** Dollars its card is charged. */
  price: number;
  card: PaymentCard;
};

/** Staff only: cards waiting for an account, one per email. */
export async function listWaitingCards(): Promise<WaitingCard[]> {
  return readJson<WaitingCard[]>(await apiFetch("/api/auth/people/waiting/"));
}

/** Staff only: removes the card waiting for `email`; it is never charged. */
export async function removeWaitingCard(
  email: string,
): Promise<{ waiting: WaitingCard[]; detail?: string }> {
  const response = await apiFetch(
    "/api/auth/people/waiting/remove/",
    jsonRequest("POST", { email }),
  );
  return readJson(response);
}

/** Staff only: charges the card waiting for `email` the `price` staff confirmed, now. */
export async function chargeWaitingCard(
  email: string,
  price: number,
): Promise<{ waiting: WaitingCard[]; detail?: string }> {
  const response = await apiFetch(
    "/api/auth/people/waiting/charge/",
    jsonRequest("POST", { email, price }),
  );
  return readJson(response);
}

/** The pay link staff copy for a shop: filled with its email, or plain. */
export function payLinkFor(email?: string): string {
  const base = `${window.location.origin}/pay`;
  return email ? `${base}?email=${encodeURIComponent(email)}` : base;
}

/** An account's card for the founding offer, as staff see it on People. */
export type PaymentCard = {
  state: "on_file" | "paid" | "failed" | "removed";
  brand: string;
  last4: string;
  /** When it got this state: saved, paid, failed or removed. */
  at: string;
  /** Stripe's reason, for a failed payment. */
  reason: string;
};

/** The top of People while the founding offer is on. */
export type CardTotals = {
  on_file: number;
  spots: number;
  taken: number;
  paid: number;
  failed: number;
  paid_usd: number;
};

/** One account as staff see it on People (spec #1535). */
export type Person = {
  id: number;
  email: string;
  /** The shop its own link was made for; blank for an account without one. */
  shop: string;
  joined_at: string;
  ads_started: number;
  ads_left: number;
  /** Its free ads in total, and how many of them it has started. */
  free_ads: number;
  free_used: number;
  /** Dollars, as "12.40". */
  spent_usd: string;
  ceiling_usd: string;
  paused: boolean;
  /** When its open ask for more ads was made, or null when it has none. */
  asked_at: string | null;
  /** Its founding offer card; absent for an account that never had one. */
  card?: PaymentCard | null;
  /** Dollars it pays for the founding offer: its card's price once it has one, else the price
   * staff set for it alone (`own_price`, null when none), else everyone's (`normal_price`).
   * All three are absent while the offer is off. */
  price?: number;
  own_price?: number | null;
  normal_price?: number;
  /** A note on the last action, such as a removal Stripe didn't answer. */
  detail?: string;
};

/** Staff only: every account that is not staff, open asks first. */
export async function listPeople(): Promise<Person[]> {
  return readJson<Person[]>(await apiFetch("/api/auth/people/"));
}

/** Staff only: the card totals for the top of People, or null while the offer is off. */
export async function cardTotals(): Promise<CardTotals | null> {
  const response = await apiFetch("/api/auth/people/cards/");
  if (response.status === 404) return null;
  return readJson<CardTotals>(response);
}

/** What one press of Charge the cards charges (spec #1544), and whether a run is going. */
export type ChargePreview = {
  cards: number;
  total_usd: number;
  running: boolean;
  launched_at: string | null;
};

/** Staff only: what a press of Charge the cards would charge, or null while the founding
 * offer is off. */
export async function chargePreview(): Promise<ChargePreview | null> {
  const response = await apiFetch("/api/auth/people/charge/");
  if (response.status === 404) return null;
  return readJson<ChargePreview>(response);
}

/** Staff only: charges every card on file once, in the background. */
export async function chargeTheCards(): Promise<ChargePreview> {
  const response = await apiFetch("/api/auth/people/charge/", jsonRequest("POST", {}));
  return readJson<ChargePreview>(response);
}

/** Staff only: charges one account's card the `price` staff confirmed, now. Answers its new row:
 * nothing is charged when its price is another by then. */
export async function chargeCard(id: number, price: number): Promise<Person> {
  const response = await apiFetch(
    `/api/auth/people/${id}/charge-card/`,
    jsonRequest("POST", { price }),
  );
  return readJson<Person>(response);
}

/** Staff only: removes an account's card; it is never charged. Answers its new row. */
export async function removeCard(id: number): Promise<Person> {
  const response = await apiFetch(`/api/auth/people/${id}/remove-card/`, jsonRequest("POST", {}));
  return readJson<Person>(response);
}

/** Staff change an account's free ads by 1, up or down (ticket #1988). */
export async function changeFreeAds(id: number, by: 1 | -1): Promise<Person> {
  const response = await apiFetch(`/api/auth/people/${id}/free-ads/`, jsonRequest("POST", { by }));
  return readJson<Person>(response);
}

/** Staff give an account a price of its own, or with null everyone's price again. */
export async function setPrice(id: number, price: number | null): Promise<Person> {
  const response = await apiFetch(`/api/auth/people/${id}/price/`, jsonRequest("POST", { price }));
  return readJson<Person>(response);
}

/** The founding offer's numbers and words as staff edit them on the Offer page (spec
 * #1544). Texts keep their placeholders, such as {ads} and {price}. */
export type OfferSettings = {
  ads_a_month: number;
  price: number;
  spots: number;
  before_founder_note: string;
  before_lines: string;
  before_note: string;
  before_button: string;
  before_button_note: string;
  before_small_print: string;
  after_founder_note: string;
  after_lines: string;
  after_note: string;
  after_button: string;
  after_button_note: string;
  after_small_print: string;
  saved_line: string;
  failed_line: string;
  failed_button: string;
  receipt_subject: string;
  receipt_body: string;
  failed_subject: string;
  failed_body: string;
  terms: string;
  /** People with no card get the finished ads with "AdForge preview" across them. */
  preview_mark: boolean;
};

export type Offer = {
  settings: OfferSettings;
  terms_version: number;
  terms_saved_at: string;
  launched_at: string | null;
  /** The free ads every account gets: what {free_ads} becomes. */
  free_ads: number;
};

/** How many people did each thing with Julian's video from one place, or in all. */
export type WatchedRow = {
  place: string;
  saw: number;
  silent: number;
  sound: number;
  half: number;
  end: number;
  card: number;
};

/** Staff's view of Julian's video: the saved one, whether a newer one is being made ready, why
 * the newest one couldn't be, and who watched the saved one. */
export type FounderVideoState = {
  saved: FounderVideo | null;
  making: boolean;
  problem: string;
  watched: WatchedRow[];
};

const FOUNDER_VIDEO = "/api/auth/offer/video/";

export async function readFounderVideo(): Promise<FounderVideoState> {
  return readJson<FounderVideoState>(await apiFetch(FOUNDER_VIDEO));
}

export async function sendFounderVideo(
  video: File,
  onUpload: (sent: number, total: number) => void,
): Promise<FounderVideoState> {
  const form = new FormData();
  form.append("video", video);
  return readJson<FounderVideoState>(await uploadForm(FOUNDER_VIDEO, form, onUpload));
}

export async function removeFounderVideo(): Promise<FounderVideoState> {
  return readJson<FounderVideoState>(await apiFetch(FOUNDER_VIDEO, { method: "DELETE" }));
}

/** A save the server refused: which field, and a sentence saying why. */
export class OfferRefused extends ApiError {
  constructor(
    message: string,
    readonly field: string | null,
  ) {
    super(message);
  }
}

/** Staff only: the founding offer as it is now. */
export async function readOffer(): Promise<Offer> {
  return readJson<Offer>(await apiFetch("/api/auth/offer/"));
}

/** Staff only: saves the fields that changed; live for every shop at once. `termsVersion`
 * is the Terms version the page opened with: the server refuses Terms saved over a newer
 * one. */
export async function saveOffer(
  changes: Partial<OfferSettings>,
  termsVersion: number,
): Promise<Offer> {
  const body = { ...changes, terms_version: termsVersion };
  const response = await apiFetch("/api/auth/offer/", jsonRequest("PUT", body));
  if (response.status === 400) {
    const body = (await response.json().catch(() => ({}))) as { detail?: unknown; field?: unknown };
    throw new OfferRefused(
      typeof body.detail === "string" ? body.detail : "That didn't save. Try again.",
      typeof body.field === "string" ? body.field : null,
    );
  }
  return readJson<Offer>(response);
}

/** The Terms anyone can read, with no sign-in: filled, with when they were last updated.
 * `price` is the signed price in the link of the offer box they were opened from. */
export async function readTerms(
  price: string | null,
): Promise<{ text: string; updated_at: string }> {
  const query = price ? `?price=${encodeURIComponent(price)}` : "";
  return readJson<{ text: string; updated_at: string }>(await fetch(`/api/auth/terms/${query}`));
}

function shareAddress(sessionId: string, message: number, position: number): string {
  return `/api/sessions/${sessionId}/messages/${message}/attachments/${position}/share/`;
}

/** The link anyone can open, with no account, to watch a video the Producer
 * made (spec #1330): the one that already works for it, or a new one. */
export async function shareVideo(
  sessionId: string,
  message: number,
  position: number,
): Promise<string> {
  const response = await apiFetch(shareAddress(sessionId, message, position), { method: "POST" });
  return (await readJson<{ link: string }>(response)).link;
}

/** Staff only: the share link of each ad's newest video in the chat, in ad-number order,
 * made now for any not shared yet (#1755). */
export async function copyableAdLinks(sessionId: string): Promise<string[]> {
  const response = await apiFetch(`/api/sessions/${sessionId}/ad-links/`, { method: "POST" });
  return (await readJson<{ links: string[] }>(response)).links;
}

/** Ends the video's link for good: sharing it again makes a new one. */
export async function stopSharing(
  sessionId: string,
  message: number,
  position: number,
): Promise<void> {
  const response = await apiFetch(shareAddress(sessionId, message, position), {
    method: "DELETE",
  });
  if (!response.ok) await refused(response);
}

/** The answers to the question under a shared video (ticket #2015): one of four picks, or
 * `own_words`, words sent with no pick (ticket #2072). */
export type SharedAnswerPick =
  "yes" | "product_wrong" | "not_my_style" | "no_video_ads" | "own_words";

/** What this viewer answered under a shared video so far. `shop_link` is the shop's own link,
 * when it has one. `seen_before`: this viewer played the video, or answered, on an earlier
 * visit, so the page asks at once. */
export type SharedQuestion = {
  answer: SharedAnswerPick | null;
  text_sent: boolean;
  /** The words they sent, with a pick or without one, else empty. */
  own_words: string;
  /** The shop's own link, only for a viewer it may be given to. */
  shop_link: string | null;
  /** The shop has a link that this viewer isn't given: they open it from Julian's email. */
  link_in_email: boolean;
  seen_before: boolean;
};

/** Whether a shared video's page offers Download (spec #2083): not at all ("none": watch only),
 * the file ("open"), or a press that asks for the shop's card ("ask"), with the offer box and
 * the shop's own link when this viewer may have it. Back from the card page, `card` says how it
 * ended ("unknown": Stripe couldn't be asked) and `line` that the card is saved. */
export type SharedDownload = (
  | { state: "none"; app_link?: string }
  | { state: "open" }
  | { state: "ask"; box: ShopOffer; shop_link: string | null }
) & { card?: "saved" | "not_finished" | "unknown"; line?: string };

/** `question` is there only when the page asks: a link from a staff account's session. Staff
 * are asked too, but nothing they answer is kept. */
export type OpenedLink = { video: string; download: SharedDownload; question?: SharedQuestion };

/** A shared link's video, Download and question, or null when the link was stopped or never was.
 * Asked with no sign-in: the watch page is for anyone holding the link. `card` is the card page
 * the viewer comes back from, whose card the server then keeps. */
export async function openSharedLink(
  code: string,
  viewer: string,
  card: string | null = null,
): Promise<OpenedLink | null> {
  const asked = new URLSearchParams({ viewer, ...(card && { card }) });
  const response = await fetch(`/api/shared/${encodeURIComponent(code)}/?${asked}`);
  if (response.status === 404) return null;
  return readJson<OpenedLink>(response);
}

/** Opens the card page for the shop a shared ad was sent to: its address, or null when the link
 * asks for no card (any more). */
export async function openSharedCardPage(code: string, viewer: string): Promise<string | null> {
  if (csrfToken() === null) await fetch("/api/auth/me/");
  const response = await apiFetch(
    `/api/shared/${encodeURIComponent(code)}/card/`,
    jsonRequest("POST", { viewer }),
  );
  if (response.status === 404) return null;
  return (await readJson<{ url: string }>(response)).url;
}

/** The watch page's code of the video in a chat whose "ad is ready" email had the chat's address
 * on its button, for a shop that is signed out and has no password; null for any other chat. */
export async function emailedVideo(chat: string): Promise<string | null> {
  const response = await fetch(
    `/api/sessions/${encodeURIComponent(chat)}/emailed-video/`,
    jsonRequest("POST", {}),
  );
  if (response.status === 404) return null;
  return (await readJson<{ code: string }>(response)).code;
}

/** The box words were written in: the row under the four answers, or the one after an answer. */
export type WrittenIn = "own_words" | "follow_up";

/** Where an answer was given: the page load, how many seconds into the video, and the box its
 * words were written in. */
export type SharedAnswerLook = {
  page?: string;
  video_at: number | null;
  box?: WrittenIn;
};

/** Keeps the viewer's answer under a shared video (a different one replaces it, null takes it
 * off), or with `text` the words they sent after it, blank to take those back. Answers what is
 * kept. */
export async function answerSharedVideo(
  code: string,
  viewer: string,
  answer: SharedAnswerPick | null,
  text: string | undefined,
  look: SharedAnswerLook,
): Promise<SharedQuestion> {
  const response = await fetch(
    `/api/shared/${encodeURIComponent(code)}/answer/`,
    jsonRequest("POST", { viewer, answer, text, ...look }),
  );
  return readJson<SharedQuestion>(response);
}

/** What a shop's own link shows before the shop has started (ticket #2016). */
export type ShopLinkPage = {
  state: "ready";
  shop: string;
  email: string;
  product: {
    search: "looking" | "found" | "not_found";
    page: string;
    name: string;
    photo: string;
  };
};

/** What opening a shop's own link gives: its page, the account it signed this browser into,
 * a word to staff, who stay staff, the way to sign in once the account is its email's owner's,
 * a locked link's ask for the shop's email (`detail` says the last one was wrong), or a link
 * that is off. */
export type ShopLinkAnswer =
  | ShopLinkPage
  | { state: "in"; account: Account; session: string | null }
  | { state: "staff"; detail: string }
  | { state: "sign_in"; detail: string }
  | { state: "locked"; detail: string }
  | { state: "off" };

/** The email typed on a shop's own page has an account that page can't open. */
export class EmailTakenError extends ApiError {}

/** The link's product is no longer the one the page showed. */
export class ProductChangedError extends ApiError {}

const SHOP_LINK_ERRORS: Record<string, typeof ApiError | undefined> = {
  email_taken: EmailTakenError,
  product_changed: ProductChangedError,
};

function shopLinkUrl(token: string, what = ""): string {
  return `/api/shop-links/${encodeURIComponent(token)}/${what}`;
}

/** The answer to a call on a shop's own link, or null when the link is off. */
async function shopLinkJson<T>(response: Response): Promise<T | null> {
  if (response.status === 404) return null;
  if (response.status === 429) throw new ApiError(TOO_MANY_TRIES);
  if (response.status === 409) {
    const { code, detail } = (await response.json()) as { code: string; detail: string };
    throw new (SHOP_LINK_ERRORS[code] ?? ApiError)(detail);
  }
  return readJson<T>(response);
}

/** Says this browser opened a shop's own link; once the shop has started, that signs it in.
 * `email` is what was typed on a locked one. */
export async function openShopLink(
  token: string,
  viewer: string,
  email?: string,
): Promise<ShopLinkAnswer> {
  const body = email === undefined ? { viewer } : { viewer, email };
  const response = await apiFetch(shopLinkUrl(token, "open/"), jsonRequest("POST", body));
  return (await shopLinkJson<ShopLinkAnswer>(response)) ?? { state: "off" };
}

/** The product as a shop's own link has it now, or null when its page is over (started, locked
 * or switched off). */
export async function readShopLink(token: string): Promise<ShopLinkPage["product"] | null> {
  const page = await shopLinkJson<ShopLinkPage | { state: "started" | "locked" }>(
    await fetch(shopLinkUrl(token)),
  );
  return page?.state === "ready" ? page.product : null;
}

const LINK_OFF = "This link is off. Reply to the email it came in and ask for a new one.";

/** Puts the product on the pasted page in place of the link's. */
export async function pasteShopProduct(
  token: string,
  page: string,
): Promise<ShopLinkPage["product"]> {
  const response = await apiFetch(shopLinkUrl(token, "product/"), jsonRequest("POST", { page }));
  const now = await shopLinkJson<ShopLinkPage>(response);
  if (now === null) throw new ApiError(LINK_OFF);
  return now.product;
}

/** Make my ad: makes the shop's account and starts its first session about `productPage`, the
 * product the page shows. `otherEmail` is the
 * other spelling of an email that looks mistyped, or blank. */
export async function startShopLink(
  token: string,
  productPage: string,
  email: string,
  otherEmail: string,
  viewer: string,
): Promise<{ account: Account; session: string | null }> {
  const response = await apiFetch(
    shopLinkUrl(token, "start/"),
    jsonRequest("POST", { product_page: productPage, email, other_email: otherEmail, viewer }),
  );
  const started = await shopLinkJson<{ account: Account; session: string | null }>(response);
  if (started === null) throw new ApiError(LINK_OFF);
  return started;
}

async function readJson<T>(response: Response): Promise<T> {
  if (response.ok) return (await response.json()) as T;
  return refused(response);
}

async function refused(response: Response): Promise<never> {
  const serverSaid = `The server answered ${response.status}.`;
  // A 400 is something wrong with what was sent, and a 409 another session making an ad:
  // both come with a reason to show.
  if (response.status !== 400 && response.status !== 409) throw new ApiError(serverSaid);
  let body: unknown;
  try {
    body = await response.json();
  } catch {
    throw new ApiError(serverSaid);
  }
  if (typeof body !== "object" || body === null) throw new ApiError(serverSaid);
  if ("code" in body && (body.code === "ad_limit" || body.code === "account_paused")) {
    const detail = "detail" in body && typeof body.detail === "string" ? body.detail : serverSaid;
    throw new LimitReachedError(detail, "ad_limit" in body ? freeAdsLimitOf(body.ad_limit) : null);
  }
  // A refusal with a code (chats_at_once) says everything in its sentence.
  if ("code" in body && "detail" in body && typeof body.detail === "string") {
    throw new ApiError(body.detail);
  }
  // Every reason the server gave, whichever field it was about: the text, the photos or
  // a session's name.
  const reasons = Object.values(body)
    .flatMap((value) => (Array.isArray(value) ? value : [value]))
    .map(String);
  throw new ApiError(reasons.join(" ") || serverSaid);
}

export function jsonRequest(method: "POST" | "PUT" | "PATCH", body: unknown): RequestInit {
  return { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
}

/** Every session, newest first. */
export async function listSessions(): Promise<Session[]> {
  const sessions = await readJson<Session[]>(await apiFetch("/api/sessions/"));
  if (sessions.length > 0) heardVideoLimits(sessions[0].video_limits);
  return sessions;
}

export async function startSession(): Promise<Session> {
  const session = await readJson<Session>(
    await apiFetch("/api/sessions/", jsonRequest("POST", {})),
  );
  heardVideoLimits(session.video_limits);
  return session;
}

export async function renameSession(sessionId: string, name: string): Promise<Session> {
  return readJson<Session>(
    await apiFetch(`/api/sessions/${sessionId}/`, jsonRequest("PATCH", { name })),
  );
}

/** Files a session in a folder, or in none with null. */
export async function moveSession(sessionId: string, folder: string | null): Promise<Session> {
  return readJson<Session>(
    await apiFetch(`/api/sessions/${sessionId}/`, jsonRequest("PATCH", { folder })),
  );
}

/** Every folder, oldest first. */
export async function listFolders(): Promise<Folder[]> {
  return readJson<Folder[]>(await apiFetch("/api/folders/"));
}

/** Makes a folder at the top, or inside the folder given. */
export async function makeFolder(name: string, parent: string | null = null): Promise<Folder> {
  return readJson<Folder>(
    await apiFetch("/api/folders/", jsonRequest("POST", parent ? { name, parent } : { name })),
  );
}

/** Puts a folder inside another, or at the top with null. */
export async function moveFolder(folderId: string, parent: string | null): Promise<Folder> {
  return readJson<Folder>(
    await apiFetch(`/api/folders/${folderId}/`, jsonRequest("PATCH", { parent })),
  );
}

export async function renameFolder(folderId: string, name: string): Promise<Folder> {
  return readJson<Folder>(
    await apiFetch(`/api/folders/${folderId}/`, jsonRequest("PATCH", { name })),
  );
}

/** Staff only: the folder's statuses become these ids (an empty list clears them). Answers
 * the statuses saved, in the menu's order. */
export async function setFolderStatuses(folderId: string, statuses: number[]): Promise<number[]> {
  const saved = await readJson<{ statuses: number[] }>(
    await apiFetch(`/api/folders/${folderId}/staff-statuses/`, jsonRequest("PUT", { statuses })),
  );
  return saved.statuses;
}

export async function deleteSession(sessionId: string): Promise<void> {
  const response = await apiFetch(`/api/sessions/${sessionId}/`, { method: "DELETE" });
  if (!response.ok) await refused(response);
}

/** Removes a folder and moves what was inside it up one level, or hides every session
 * inside it, at any depth, when asked. */
export async function removeFolder(folderId: string, withSessions = false): Promise<void> {
  const query = withSessions ? "?sessions=delete" : "";
  const response = await apiFetch(`/api/folders/${folderId}/${query}`, { method: "DELETE" });
  if (!response.ok) await refused(response);
}

/** The current action and its ad or scene, when it has one. */
export type StepLine = { place: string; action: string };

/** Where the round of picked ads is, as the server works it out (spec #1475). */
export type AdsStage = "writing" | "pictures" | "filming" | "joining";

/** What the owner waits for while the ads they picked are made for the first time: how many
 * ads, since the pick, the stage and, past writing, how far it is; and the address the ready
 * email will go to, or null when the server sends none (spec #1787). */
export type AdsWait = {
  for: "ads";
  since: string;
  ads: number;
  stage: AdsStage;
  done: number | null;
  of: number | null;
  email: string | null;
};

const ADS_STAGES: readonly string[] = ["writing", "pictures", "filming", "joining"];

/** The poll's X-Owner-Wait header for the ads wait. No header, another wait or a value this
 * page can't read means no wait for ads. */
export function adsWaitOf(header: string | null): AdsWait | null {
  if (!header) return null;
  let wait: unknown;
  try {
    wait = JSON.parse(header);
  } catch {
    return null;
  }
  if (typeof wait !== "object" || wait === null) return null;
  const sent = wait as Record<string, unknown>;
  const count = (value: unknown) =>
    Number.isSafeInteger(value) && (value as number) >= 0 ? (value as number) : null;
  const ads = count(sent.ads);
  if (
    sent.for !== "ads" ||
    typeof sent.since !== "string" ||
    Number.isNaN(Date.parse(sent.since)) ||
    ads === null ||
    ads < 1 ||
    typeof sent.stage !== "string" ||
    !ADS_STAGES.includes(sent.stage)
  ) {
    return null;
  }
  return {
    for: "ads",
    since: sent.since,
    ads,
    stage: sent.stage as AdsStage,
    done: count(sent.done),
    of: count(sent.of),
    email: typeof sent.email === "string" && sent.email.trim() !== "" ? sent.email : null,
  };
}

/** New messages and the current pause, read mark, pending pages, and Step line. */
export type Polled = {
  messages: Message[];
  sessionName: string | null;
  paused: boolean;
  /** What the chat's owner may still start in it, or null when the chat isn't limited. */
  freeAds: FreeAdsLimit | null;
  /** The ads the owner said not to make, kept out of the Your ads panel. */
  dropped: readonly number[];
  producerWorking: boolean;
  /** Whether the chat waits on the owner, as the server works it out (spec #1377). */
  waitingOnOwner: boolean;
  sceneCardVersion: number;
  producerReadUpTo: number | null;
  pendingPastedPages: readonly number[];
  stepLine: StepLine | null;
  /** The wait for the ads the owner picked, while they are made for the first time. */
  adsWait: AdsWait | null;
  /** What the owner waits for, from X-Owner-Wait; null with no header (spec #1475). */
  ownerWait: OwnerWait | null;
  pictureProgress: PictureProgressReport;
  change: number | null;
  removed: readonly number[];
  taken: readonly number[];
  scenePlan: ScenePlanRevision;
};

export type DrawingPicture = {
  key: string;
  elapsed_seconds: number;
  usual_seconds: number;
  width: number;
  height: number;
  caption: string | null;
};

export type PictureProgressReport = {
  active: DrawingPicture[];
  landed: { key: string; seq: number }[];
};

function pictureProgressOf(response: Response): PictureProgressReport {
  const header = response.headers.get("X-Picture-Progress");
  const empty: PictureProgressReport = { active: [], landed: [] };
  if (!header) return empty;
  try {
    const report = JSON.parse(header) as Partial<PictureProgressReport> | null;
    if (!report || !Array.isArray(report.active) || !Array.isArray(report.landed)) return empty;
    return {
      active: report.active.filter(
        (item) =>
          item &&
          typeof item.key === "string" &&
          Number.isFinite(item.elapsed_seconds) &&
          item.elapsed_seconds >= 0 &&
          Number.isFinite(item.usual_seconds) &&
          item.usual_seconds > 0 &&
          Number.isFinite(item.width) &&
          item.width > 0 &&
          Number.isFinite(item.height) &&
          item.height > 0 &&
          (item.caption === null || typeof item.caption === "string"),
      ),
      landed: report.landed.filter(
        (item) => item && typeof item.key === "string" && Number.isSafeInteger(item.seq),
      ),
    };
  } catch {
    return empty;
  }
}

export async function getMessagesSince(
  sessionId: string,
  after: number,
  changedAfter: number | null = null,
  pictureKeys: readonly string[] = [],
): Promise<Polled> {
  const changes = changedAfter === null ? "" : `&changed_after=${changedAfter}`;
  const trackedPictures =
    pictureKeys.length > 0 ? `&picture_keys=${encodeURIComponent(pictureKeys.join(","))}` : "";
  const response = await apiFetch(
    `/api/sessions/${sessionId}/messages/?after=${after}${changes}&picture_progress=1${trackedPictures}`,
    {
      headers: { "X-Step-Line-Format": "parts" },
    },
  );
  if (response.status === 404) throw new ChatGone("This chat was deleted.");
  const messages = await readJson<Message[]>(response);
  const readUpTo = response.headers.get("X-Producer-Read-Up-To");
  const line = JSON.parse(response.headers.get("X-Step-Line") ?? "null") as
    StepLine | string | null;
  const change = response.headers.get("X-Message-Change");
  const name = response.headers.get("X-Session-Name");
  return {
    messages,
    sessionName: name === null ? null : decodeURIComponent(name),
    paused: response.headers.get("X-Session-Paused") === "true",
    freeAds: freeAdsLimitOf(parsedHeader(response, "X-Ad-Limit")),
    // Older servers send no header: then no ad is dropped.
    dropped: numbersIn(response, "X-Dropped-Ads"),
    producerWorking: response.headers.get("X-Producer-Working") === "true",
    waitingOnOwner: response.headers.get("X-Waiting-On-Owner") === "true",
    sceneCardVersion: Number(response.headers.get("X-Scene-Card-Version") ?? 0),
    producerReadUpTo: readUpTo === null ? null : Number(readUpTo),
    pendingPastedPages: numbersIn(response, "X-Pending-Pasted-Pages"),
    change: change === null ? null : Number(change),
    removed: numbersIn(response, "X-Removed-Messages"),
    taken: numbersIn(response, "X-Taken-Messages"),
    stepLine: typeof line === "string" ? { place: "", action: line } : line,
    // Older servers send no header: then there is no wait for ads.
    adsWait: adsWaitOf(response.headers.get("X-Owner-Wait")),
    ownerWait: ownerWaitOf(response.headers.get("X-Owner-Wait")),
    pictureProgress: pictureProgressOf(response),
    scenePlan: scenePlanOf(response),
  };
}

function parsedHeader(response: Response, header: string): unknown {
  try {
    return JSON.parse(response.headers.get(header) ?? "null");
  } catch {
    return null;
  }
}

/** The limit the server sent, or null for none or a shape this page can't read. */
export function freeAdsLimitOf(value: unknown): FreeAdsLimit | null {
  if (typeof value !== "object" || value === null) return null;
  const limit = value as Record<string, unknown>;
  if (
    !Number.isSafeInteger(limit.left) ||
    !Number.isSafeInteger(limit.free_left) ||
    typeof limit.asked !== "boolean" ||
    typeof limit.paused !== "boolean"
  )
    return null;
  const read: FreeAdsLimit = {
    left: limit.left as number,
    free_left: limit.free_left as number,
    asked: limit.asked,
    paused: limit.paused,
    // Older servers had 3 for every account and sent no number.
    free_ads: Number.isSafeInteger(limit.free_ads) ? (limit.free_ads as number) : 3,
  };
  // Left out by servers from before the download lock.
  if (typeof limit.download_open === "boolean") read.download_open = limit.download_open;
  // Sent only while the founding offer is on: then both keys come, each maybe null.
  if ("month" in limit || "offer" in limit) {
    read.month = offerMonthOf(limit.month);
    read.offer = shopOfferOf(limit.offer);
  }
  return read;
}

function offerMonthOf(value: unknown): OfferMonth | null {
  if (typeof value !== "object" || value === null) return null;
  const month = value as Record<string, unknown>;
  if (
    (month.kind !== "free_until_launch" && month.kind !== "paid") ||
    !Number.isSafeInteger(month.left) ||
    !Number.isSafeInteger(month.of) ||
    typeof month.ends_at !== "string"
  )
    return null;
  return {
    kind: month.kind,
    left: month.left as number,
    of: month.of as number,
    ends_at: month.ends_at,
  };
}

function founderVideoOf(value: unknown): FounderVideo | null {
  if (typeof value !== "object" || value === null) return null;
  const { id, url, still, seconds } = value as Record<string, unknown>;
  return typeof id === "number" &&
    typeof url === "string" &&
    typeof still === "string" &&
    typeof seconds === "number"
    ? { id, url, still, seconds }
    : null;
}

function shopOfferOf(value: unknown): ShopOffer | null {
  if (typeof value !== "object" || value === null) return null;
  const offer = value as Record<string, unknown>;
  if (
    (offer.kind !== "card" && offer.kind !== "pay" && offer.kind !== "retry") ||
    !Array.isArray(offer.lines) ||
    !offer.lines.every((line) => typeof line === "string") ||
    typeof offer.button !== "string" ||
    typeof offer.small_print !== "string" ||
    typeof offer.terms_url !== "string"
  )
    return null;
  return {
    kind: offer.kind,
    // An older server sends none of the notes: the box then draws nothing for them.
    founder_note: typeof offer.founder_note === "string" ? offer.founder_note : "",
    video: founderVideoOf(offer.video),
    lines: offer.lines as string[],
    note: typeof offer.note === "string" ? offer.note : "",
    button: offer.button,
    button_note: typeof offer.button_note === "string" ? offer.button_note : "",
    small_print: offer.small_print,
    terms_url: offer.terms_url,
  };
}

function numbersIn(response: Response, header: string): readonly number[] {
  const numbers = response.headers.get(header);
  return numbers ? numbers.split(",").map(Number) : [];
}

export async function editWaitingMessage(sessionId: string, seq: number, text: string) {
  const response = await apiFetch(
    `/api/sessions/${sessionId}/messages/${seq}/`,
    jsonRequest("PATCH", { text }),
  );
  return readJson<Message>(response);
}

/** Send now: the agent reads this waiting message at once, cutting what it is deciding;
 * work being made keeps running. */
export async function sendWaitingMessageNow(sessionId: string, seq: number) {
  const response = await apiFetch(
    `/api/sessions/${sessionId}/messages/${seq}/send-now/`,
    jsonRequest("POST", {}),
  );
  return readJson<Message>(response);
}

export async function removeWaitingMessage(sessionId: string, seq: number) {
  const response = await apiFetch(`/api/sessions/${sessionId}/messages/${seq}/`, {
    method: "DELETE",
  });
  if (!response.ok) await refused(response);
}

export type ScenePlanRevision = {
  version: number;
  byAd: Readonly<Record<number, number>> | null;
};

export const INITIAL_SCENE_PLAN: ScenePlanRevision = { version: 0, byAd: null };

export function revisionOf(plan: ScenePlanRevision, ad: number): number {
  return plan.byAd === null ? plan.version : (plan.byAd[ad] ?? 0);
}

export function sameScenePlan(a: ScenePlanRevision, b: ScenePlanRevision): boolean {
  if (a.version !== b.version) return false;
  if (a.byAd === b.byAd) return true;
  if (a.byAd === null || b.byAd === null) return a.version === 0;
  const entries = Object.entries(a.byAd);
  return (
    entries.length === Object.keys(b.byAd).length &&
    entries.every(([ad, version]) => b.byAd?.[Number(ad)] === version)
  );
}

function scenePlanOf(response: Response): ScenePlanRevision {
  const perAd = response.headers.get("X-Scene-Plan-Versions");
  return {
    version: Number(response.headers.get("X-Scene-Plan-Version") ?? 0),
    byAd: perAd === null ? null : (JSON.parse(perAd) as Record<number, number>),
  };
}

export type FixVideo = { message: number; position: number } | { clip: number };
export type FixBox = { x: number; y: number; w: number; h: number };
export type FixesRequest = {
  video: FixVideo;
  fixes: { at: number; words: string; boxes: FixBox[] }[];
};

/** What a message is besides its words: the page panel's Done sends the page text and photos
 * as a `pastedPage`, never typed. Scene notes name the scene of each file's note, with
 * `photoScenes` and `videoScenes` each in its kind's file order, and in a chat with several
 * ads its ad beside it, with `photoAds` and `videoAds`. */
export type SendAs = {
  ad?: number;
  pastedPage?: boolean;
  photoScenes?: number[];
  videoScenes?: number[];
  photoAds?: number[];
  videoAds?: number[];
  passages?: PassageReply[];
  fixes?: FixesRequest;
  photoFixes?: number[];
  /** Send now: the agent reads it at once instead of after what it is deciding. */
  sendNow?: boolean;
  /** Told how many bytes of the message have gone up, of how many, while a message with a
   * video uploads. */
  onUpload?: (sent: number, total: number) => void;
};

/** Whether a file the owner added is a video; anything else they add is a photo. */
export const isVideoFile = (file: File) => file.type.startsWith("video/");

/** Say something in a session, with photos or videos when there are any. The server takes it
 * straight away, even while the agent is working. */
export async function sendMessage(
  sessionId: string,
  text: string,
  photos: File[],
  {
    ad,
    pastedPage,
    photoScenes,
    videoScenes,
    photoAds,
    videoAds,
    passages,
    fixes,
    photoFixes,
    sendNow,
    onUpload,
  }: SendAs = {},
): Promise<Sent> {
  const replies = passages?.length ? passages : undefined;
  let request: RequestInit;
  if (photos.length > 0 || pastedPage) {
    const form = new FormData();
    form.append("text", text);
    if (replies) form.append("passages", JSON.stringify(replies));
    if (fixes) {
      form.append("fixes", JSON.stringify(fixes));
      for (const fix of photoFixes ?? []) form.append("photo_fixes", String(fix));
    }
    if (ad !== undefined) form.append("ad", String(ad));
    // A video goes as a video, so the fixing agent's question can be answered with one.
    for (const photo of photos) form.append(isVideoFile(photo) ? "videos" : "photos", photo);
    for (const scene of photoScenes ?? []) form.append("photo_scenes", String(scene));
    for (const scene of videoScenes ?? []) form.append("video_scenes", String(scene));
    for (const ad of photoAds ?? []) form.append("photo_ads", String(ad));
    for (const ad of videoAds ?? []) form.append("video_ads", String(ad));
    if (pastedPage) form.append("pasted_page", "true");
    if (sendNow) form.append("send_now", "true");
    // A video can take minutes to go up: the owner sees how far it has got.
    if (onUpload && photos.some(isVideoFile)) {
      const url = `/api/sessions/${sessionId}/messages/`;
      return readJson<Sent>(await uploadForm(url, form, onUpload));
    }
    request = { method: "POST", body: form };
  } else {
    request = jsonRequest("POST", {
      text,
      ad,
      passages: replies,
      fixes,
      ...(sendNow ? { send_now: true } : {}),
    });
  }
  return readJson<Sent>(await apiFetch(`/api/sessions/${sessionId}/messages/`, request));
}

/** Answers a plan card: the shop owner's message saying what was chosen comes back, and the
 * producer starts on it. */
export async function answerPlanCard(
  sessionId: string,
  card: number,
  answer: PlanCardAnswer,
): Promise<Sent> {
  return readJson<Sent>(
    await apiFetch(
      `/api/sessions/${sessionId}/plan-cards/${card}/answer/`,
      jsonRequest("POST", answer),
    ),
  );
}

/** Sends the owner's notes on named ideas of an open Ideas card: their message comes back, and
 * the producer rewrites only those ideas. Nothing is made. */
export async function changePlanCard(
  sessionId: string,
  card: number,
  changes: PlanCardChanges,
): Promise<Sent> {
  return readJson<Sent>(
    await apiFetch(
      `/api/sessions/${sessionId}/plan-cards/${card}/changes/`,
      jsonRequest("POST", changes),
    ),
  );
}

/** Keeps what the owner has done on an open Ideas card before their chat message goes, so a
 * card that replaces it keeps their answers. Posts nothing and wakes nobody. */
export async function savePlanCardDraft(
  sessionId: string,
  card: number,
  draft: PlanCardDraft,
): Promise<void> {
  const response = await apiFetch(
    `/api/sessions/${sessionId}/plan-cards/${card}/draft/`,
    jsonRequest("PUT", draft),
  );
  if (!response.ok) await refused(response);
}

/** Add the owner's gift-box photo to an Ideas card, or clear the card's photo. */
export async function setCardGiftBox(
  sessionId: string,
  cardId: number,
  photo: File | null,
): Promise<PlanCard> {
  const url = `/api/sessions/${sessionId}/plan-cards/${cardId}/gift-box/`;
  if (!photo) {
    return (await readJson<{ card: PlanCard }>(await apiFetch(url, { method: "DELETE" }))).card;
  }
  const body = new FormData();
  body.append("photo", photo);
  return (await readJson<{ card: PlanCard }>(await apiFetch(url, { method: "POST", body }))).card;
}

/** One clip of a scene as its card shows it (backend jobs/card_versions.py): every clip the
 * scene was shown, tries included, in one numbering, with what the clip judge said of it,
 * whether it is the one in the ad, and whether it can go in the ad for nothing (`free`: it
 * can return with its original row and current voice/presenter). `picture` is its first frame, null for a clip made from no
 * starting picture. */
export type OwnerCheck = "right" | "wrong";

export type Caption = { text: string; start: number; end: number };

export type CardVersion = {
  captions?: Caption[];
  owner_check?: OwnerCheck | null;
  clip?: number;
  number: number;
  label: string;
  url: string;
  picture: string | null;
  verdict: "pass" | "fail" | "unsure" | "not_checked";
  /** The clip's progress while the scene runs, or whether the scene uses it now. */
  status?: "checking" | "redoing" | "kept" | null;
  /** What the judge saw wrong, when it failed the clip; blank otherwise. */
  problem: string;
  still_wrong?: string;
  in_ad: boolean;
  free: boolean;
  line?: string;
  shows?: string;
  refilm?: string;
  sent?: SentList | null;
};

export type CardPicture = { number: number; url: string; clips: number[] };
export type CardStartingPicture = CardPicture & { ends: CardPicture[] };
export type SceneGiveUp = { reason: string; alternative: string; kept_earlier?: boolean };

/** A scene's clips and saved pictures, as its card shows them. */
export type SceneVersions = {
  ad?: number;
  scene: number;
  picture?: string;
  versions: CardVersion[];
  pictures?: CardStartingPicture[];
  gave_up?: SceneGiveUp;
};

/** Each scene's clips as they stand now, for its card. */
export async function getSceneVersions(
  sessionId: string,
): Promise<{ scenes: SceneVersions[]; scenePlan: ScenePlanRevision; stale: boolean }> {
  const response = await apiFetch(`/api/sessions/${sessionId}/scenes/`);
  return {
    scenes: await readJson<SceneVersions[]>(response),
    scenePlan: scenePlanOf(response),
    stale: response.headers.get("X-Scene-Plan-Stale") === "true",
  };
}

/** Put a scene's version in the ad, for nothing: the server swaps it in, tells the producer
 * and assembles the ad again once one was shown. Gives the scene's clips as they stand
 * after. Refused, with the server's reason, when it can't be. */
export async function putVersionInAd(
  sessionId: string,
  scene: number,
  version: number,
  ad?: number,
): Promise<SceneVersions> {
  return readJson<SceneVersions>(
    await apiFetch(sceneAction(sessionId, scene, "use", ad), jsonRequest("POST", { version })),
  );
}

/** The pause button: the producer's turn in flight is cut and nothing new starts until the
 * owner writes. Steps waiting to start are cancelled and the running ones finish; the chat is
 * told by a notice, and each poll says the pause holds until the owner's next message. */
export async function pauseSession(sessionId: string): Promise<void> {
  await readJson<{ paused: boolean }>(
    await apiFetch(`/api/sessions/${sessionId}/pause/`, jsonRequest("POST", {})),
  );
}

/** Open the chat of another product shown in this one, and say which chat it is. Refused, with
 * the reason, when it can't start now. */
export async function openOtherProduct(sessionId: string, product: number): Promise<string> {
  const opened = await readJson<{ session: string }>(
    await apiFetch(
      `/api/sessions/${sessionId}/other-products/${product}/open/`,
      jsonRequest("POST", {}),
    ),
  );
  return opened.session;
}

/** Make a copy (#566): a new session holding everything this one does, so notes can be tried
 * on the copy while this one stays as it was. Refused, with the reason, while anything in it
 * is still being made. */
export async function copySession(sessionId: string): Promise<Session> {
  return readJson<Session>(
    await apiFetch(`/api/sessions/${sessionId}/copy/`, jsonRequest("POST", {})),
  );
}

/** An optional owner check of the exact clip; a wrong choice sends an ordinary scene note. */
export async function checkClip(
  sessionId: string,
  scene: number,
  clip: number,
  choice: OwnerCheck,
  note: string,
  ad?: number,
): Promise<SceneVersions & { sent: Sent | null }> {
  return readJson(
    await apiFetch(
      sceneAction(sessionId, scene, "check", ad),
      jsonRequest("POST", { clip, choice, note }),
    ),
  );
}

function sceneAction(sessionId: string, scene: number, action: "use" | "check", ad?: number) {
  return `/api/sessions/${sessionId}/scenes/${scene}/${action}/${ad === undefined ? "" : `?ad=${ad}`}`;
}

/** Where one step of the first ideas wait stands (spec #1567). */
export type IdeasWaitState = "waiting" | "active" | "done";

/** One picked photo while the first ideas are made: a small version of it, and whether the
 * app has noted what it shows. */
export type IdeasWaitPhoto = { url: string; noted: boolean };

/** One idea as the agent writes it: each box only once the agent has started it, its text
 * possibly cut mid-word; `facts` only once the idea is finished. */
export type IdeasWaitIdea = {
  title?: string;
  kind?: string;
  opens?: string;
  sells?: string;
  facts?: string[];
  shots?: { shows: string }[];
};

/** The Ideas card as the agent writes it: only boxes the owner sees on the finished card. */
export type IdeasWaitCard = {
  opening?: string;
  ideas: IdeasWaitIdea[];
  /** The agent has closed the ideas list and writes its pick and questions. */
  ideas_done: boolean;
};

/** What the app has right now while the first Ideas card is made, step by step: every value
 * is what the server really holds, never a guess (spec #1567, "One new endpoint"). */
export type IdeasWait = {
  page: { state: IdeasWaitState; site: string; name: string };
  text: { state: IdeasWaitState; facts: string[] };
  photos: {
    state: IdeasWaitState;
    on_page: number | null;
    picked: number | null;
    shown: IdeasWaitPhoto[];
  };
  ideas: { state: IdeasWaitState };
  card: IdeasWaitCard | null;
};

const IDEAS_WAIT_STATES: readonly unknown[] = ["waiting", "active", "done"];

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function stepOf(value: unknown): Record<string, unknown> | null {
  return isRecord(value) && IDEAS_WAIT_STATES.includes(value.state) ? value : null;
}

const isCount = (value: unknown) =>
  value === null || (typeof value === "number" && Number.isInteger(value) && value >= 0);

/** The answer when it has the endpoint's shape, else null (an older or newer server, or a
 * proxy's page). */
export function ideasWaitOf(body: unknown): IdeasWait | null {
  if (!isRecord(body)) return null;
  const page = stepOf(body.page);
  const text = stepOf(body.text);
  const photos = stepOf(body.photos);
  const ideas = stepOf(body.ideas);
  if (!page || !text || !photos || !ideas) return null;
  if (typeof page.site !== "string" || typeof page.name !== "string") return null;
  if (!Array.isArray(text.facts) || !text.facts.every((fact) => typeof fact === "string")) {
    return null;
  }
  if (!isCount(photos.on_page) || !isCount(photos.picked) || !Array.isArray(photos.shown)) {
    return null;
  }
  const shownOk = photos.shown.every(
    (photo) => isRecord(photo) && typeof photo.url === "string" && typeof photo.noted === "boolean",
  );
  if (!shownOk) return null;
  if (body.card !== null && !(isRecord(body.card) && Array.isArray(body.card.ideas))) return null;
  return body as IdeasWait;
}

/** What the app has now while the chat's first Ideas card is made, or null when there is
 * nothing to show (204). Throws when the ask fails or answers with another shape. */
export async function getIdeasWait(sessionId: string): Promise<IdeasWait | null> {
  const response = await apiFetch(`/api/sessions/${sessionId}/ideas-wait/`);
  if (response.status === 204) return null;
  const wait = ideasWaitOf(await readJson<unknown>(response));
  if (wait === null) throw new ApiError("The ideas wait answered in another shape.");
  return wait;
}

/** A staff account's private note on one chat (#1749): blank, with no time, when it has none.
 * Only staff may read or write it; the shop owner and the agent never see it. */
export type StaffNote = { text: string; statuses: number[]; updated_at: string | null };

export async function getStaffNote(sessionId: string): Promise<StaffNote> {
  return readJson<StaffNote>(await apiFetch(`/api/sessions/${sessionId}/notes/`));
}

/** Saves the note's text, its statuses (by id; the list sent replaces the chat's, and an
 * empty one clears them) or both; what is left out stays as it was.
 * `keepalive` lets the save finish while the page closes. */
export async function saveStaffNote(
  sessionId: string,
  changes: { text?: string; statuses?: number[] },
  { keepalive = false } = {},
): Promise<StaffNote> {
  return readJson<StaffNote>(
    await apiFetch(`/api/sessions/${sessionId}/notes/`, {
      ...jsonRequest("PUT", changes),
      keepalive,
    }),
  );
}

/** Staff's one private note on a chat's ads (spec #1974), by the chat's id. `ad`, `version`,
 * `stamp` and the links are those of the video on screen at the last typing: `version` is null
 * for an ad with no video yet, `ad` too when that isn't known. Neither the shop owner nor the
 * agent ever sees it. */
export type DevNote = {
  id: string;
  machine: string;
  chat: { id: string; name: string; owner_email: string | null };
  ad: number | null;
  version: number | null;
  text: string;
  created_at: string;
  updated_at: string;
  stamp: MadeOn | null;
  links: { page: string; chat: string; video: string; clip: string; picture: string };
};

/** An ad and one of its finished videos (null before one): what was on screen when a dev note
 * was typed, and what a dev note's chat link opens. */
export type AdOnScreen = { ad: number; version: number | null };

export async function getChatDevNote(sessionId: string): Promise<DevNote | null> {
  const response = await apiFetch(`/api/sessions/${sessionId}/dev-note/`);
  return (await readJson<{ note?: DevNote | null }>(response)).note ?? null;
}

/** Saves the chat's note, made the first time; blank text leaves the list. */
export async function saveChatDevNote(
  sessionId: string,
  text: string,
  onScreen: AdOnScreen,
  { keepalive = false } = {},
): Promise<DevNote> {
  const response = await apiFetch(`/api/sessions/${sessionId}/dev-note/`, {
    ...jsonRequest("PUT", { ...onScreen, text }),
    keepalive,
  });
  return (await readJson<{ note: DevNote }>(response)).note;
}

/** Every chat's dev note with text on this machine, newest first. */
export async function listDevNotes(): Promise<DevNote[]> {
  return readJson<DevNote[]>(await apiFetch("/api/dev-notes/"));
}

/** One note, by its chat's id or, from an old link, its number from before each chat had one. */
export async function getDevNote(id: string): Promise<DevNote> {
  return readJson<DevNote>(await apiFetch(`/api/dev-notes/${id}/`));
}

/** Removes a dev note for good, its link with it. A note already gone counts as deleted. */
export async function deleteDevNote(id: string): Promise<void> {
  const response = await apiFetch(`/api/dev-notes/${id}/`, { method: "DELETE" });
  if (!response.ok && response.status !== 404) await refused(response);
  window.dispatchEvent(new CustomEvent(DEV_NOTE_DELETED, { detail: id }));
}

/** Told on `window` with the note's id once a dev note is deleted, so an open chat drops it. */
export const DEV_NOTE_DELETED = "adforge:dev-note-deleted";

/** Every status staff can put on a chat, in order. */
export async function listStaffStatuses(): Promise<StaffStatus[]> {
  return readJson<StaffStatus[]>(await apiFetch("/api/staff-statuses/"));
}

/** Adds a status at the end; the server picks a colour no other status has. */
export async function addStaffStatus(name: string): Promise<StaffStatus> {
  return readJson<StaffStatus>(
    await apiFetch("/api/staff-statuses/", jsonRequest("POST", { name })),
  );
}

export async function changeStaffStatus(
  id: number,
  changes: { name?: string; tone?: StatusTone },
): Promise<StaffStatus> {
  return readJson<StaffStatus>(
    await apiFetch(`/api/staff-statuses/${id}/`, jsonRequest("PATCH", changes)),
  );
}

/** Removes a status; the chats that had it have none. */
export async function removeStaffStatus(id: number): Promise<void> {
  const response = await apiFetch(`/api/staff-statuses/${id}/`, { method: "DELETE" });
  if (!response.ok) await refused(response);
}

/** How the owner ended the pointer at Mark a fix on an ad (ticket #1807). */
export type FixPointerEnd = "marked_fix" | "closed";

/** The chat's finished ads that still show the pointer at Mark a fix to its signed-in owner;
 * none for anyone else. */
export async function readFixPointer(sessionId: string): Promise<number[]> {
  const response = await apiFetch(`/api/sessions/${sessionId}/fix-pointer/`);
  const said = await readJson<{ ads?: number[] }>(response);
  return Array.isArray(said?.ads) ? said.ads : [];
}

/** Ends the pointer on one ad for good, on every device. */
export async function endFixPointer(
  sessionId: string,
  ad: number,
  how: FixPointerEnd,
): Promise<void> {
  await apiFetch(`/api/sessions/${sessionId}/fix-pointer/`, jsonRequest("POST", { ad, how }));
}

/** An ad of the chat still to be asked “Would you post this ad?” (ticket #1774), and whether
 * a recorded play of its finished video already reached half (`watched_again`: a second one
 * did too). `first`: it is the account's first ad, asked in Julian's words (ticket #2074). */
export type PostQuestionAd = {
  ad: number;
  watched: boolean;
  first: boolean;
  watched_again: boolean;
};
export type PostAnswerPick = "yes" | "not_yet";

/** The chat's ads still to be asked about for its signed-in owner; none for anyone else. */
export async function readPostQuestion(sessionId: string): Promise<PostQuestionAd[]> {
  const response = await apiFetch(`/api/sessions/${sessionId}/post-question/`);
  const said = await readJson<{ ads?: PostQuestionAd[] }>(response);
  return Array.isArray(said?.ads) ? said.ads : [];
}

/** Saves a pick (no `why`), a Send (`why`, blank allowed) or a close. Only staff read it. */
export async function answerPostQuestion(
  sessionId: string,
  ad: number,
  answer: PostAnswerPick | "closed",
  why?: string,
): Promise<void> {
  const body = why === undefined ? { ad, answer } : { ad, answer, why };
  await apiFetch(`/api/sessions/${sessionId}/post-question/`, jsonRequest("POST", body));
}
