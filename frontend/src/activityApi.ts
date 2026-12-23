// Staff's Activity page (spec #1766, "Read API"): who did what in the app, and when.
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

export type ActivityList = {
  recorded_from: string;
  people: ActivityPerson[];
  not_confirmed: { email: string; at: string }[];
};

export type ActivityRow = {
  at: string;
  kind: string;
  by: "owner" | "app" | "staff" | "visitor";
  label: string;
  text: string | null;
  session: { id: string; name: string; hidden: boolean } | null;
  details: Record<string, unknown>;
  gap: { seconds: number; on_page_seconds: number | null } | null;
};

export type PersonActivity = {
  person: ActivityPerson;
  more: boolean;
  rows: ActivityRow[];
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

export type SharedVideoActivity = {
  session: { id: string; name: string };
  owner_email: string;
  made_by_email: string;
  video: string;
  made_at: string;
  stopped_at: string | null;
  link: string;
  opens: number;
  /** Distinct viewer ids among the link's rows that count (spec #1971). */
  people: number;
  plays: number;
  furthest: number | null;
  length: number | null;
  downloads: number;
  last_opened_at: string | null;
  /** How many people surely saw the question under it; null when it asks none. */
  saw_question: number | null;
  /** Each viewer's steps, on a link that asks. */
  people_steps: { person: string; steps: ActivityStep[] }[];
  /** For a link made before recording began: that time, in Pacific words. */
  not_recorded_before: string | null;
  /** What viewers answered under the video, newest first (ticket #2015). */
  answers: SharedLinkAnswer[];
  seen: SharedLinkRow[];
};

/** One viewer's answer to "Is it good enough to post?" and what they sent under it. */
export type SharedLinkAnswer = {
  id: number;
  at: string;
  person: string | null;
  answer: string;
  text: string;
};

/** One thing that happened on a shared link: "Person 2 · played to 0:22 of 0:22". A `mine`
 * row is staff's own (This was me) and counts nowhere. */
export type SharedLinkRow = {
  id: number;
  at: string;
  kind: string;
  mine: boolean;
  person: string | null;
  what: string;
  device: string;
  browser: string;
};

export type ActivityLinks = {
  sign_up_links: SignUpLinkActivity[];
  shared_videos: SharedVideoActivity[];
};

/** One answer to the question under a shared video, as the Feedback tab lists it. */
export type FeedbackRow = {
  id: number;
  at: string;
  shop: string;
  answer: string;
  text: string;
  /** "Ad 2". */
  video: string;
  /** "watched 2 times, to the end". */
  watched: string;
  downloaded: boolean;
  thread_url: string | null;
  /** Why there is no thread to open, in words. */
  no_thread: string | null;
  session: { id: string; name: string; hidden: boolean };
};

export type Feedback = {
  asked_from: string;
  watched_to_the_end: number;
  /** Everyone who answered, and since `saw_from` everyone it came on screen for. */
  saw_the_question: number;
  saw_from: string;
  answered: number;
  answers: FeedbackRow[];
};

/** One answer with all there is about the person who gave it. */
export type FeedbackPerson = FeedbackRow & {
  /** Null once the file is no longer kept. */
  video_file: string | null;
  video_link: string;
  video_stopped: boolean;
  wrote_to: string | null;
  /** What they did with every video we sent, newest first. */
  seen: {
    id: number;
    at: string;
    video: string;
    what: string;
    device: string;
    browser: string;
  }[];
  /** How many there are; `seen` holds the newest. */
  seen_in_all: number;
  other_people: number;
  other_answers: FeedbackRow[];
  person: ActivityPerson | null;
  /** Why there is no person, in words. */
  no_person: string | null;
};

async function answer<T>(response: Response): Promise<T> {
  if (!response.ok) throw new ApiError(`The server answered ${response.status}.`);
  return (await response.json()) as T;
}

/** Every account that is not staff, with its steps. */
export async function listActivity(): Promise<ActivityList> {
  return answer<ActivityList>(await apiFetch("/api/activity/"));
}

/** One person's rows, oldest first: the newest `limit` older than `before` (default now). */
export async function personActivity(
  id: number,
  page: { before?: string; limit?: number } = {},
): Promise<PersonActivity> {
  const query = new URLSearchParams();
  if (page.before) query.set("before", page.before);
  if (page.limit) query.set("limit", String(page.limit));
  const asked = query.size > 0 ? `?${query.toString()}` : "";
  return answer<PersonActivity>(await apiFetch(`/api/activity/${id}/${asked}`));
}

/** Sign-up links and shared videos, with their opens. */
export async function activityLinks(): Promise<ActivityLinks> {
  return answer<ActivityLinks>(await apiFetch("/api/activity/links/"));
}

/** Every answer to the question under a shared video, newest first. */
export async function listFeedback(): Promise<Feedback> {
  return answer<Feedback>(await apiFetch("/api/activity/feedback/"));
}

export async function feedbackPerson(id: number): Promise<FeedbackPerson> {
  return answer<FeedbackPerson>(await apiFetch(`/api/activity/feedback/${id}/`));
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
