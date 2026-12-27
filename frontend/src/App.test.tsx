import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import type { Attachment, CardVersion, Folder, Message, SceneStep, Session } from "./api";

const NOW = "2026-09-20T10:00:00Z";

type StoredSession = Session & { messages: Message[]; producerWorking: boolean };

/** Stands in for Django's /api/sessions/ endpoints, keeping sessions and their messages
 * the way the server does: numbered in order, named from the first thing the user says. */
function fakeBackend() {
  const sessions: StoredSession[] = [];
  const folders: Folder[] = [];
  const requests: string[] = [];
  const sent: {
    text: string;
    photos: string[];
    videos?: string[];
    photo_scenes?: number[];
    video_scenes?: number[];
  }[] = [];
  // Each session's scenes' clips, as /scenes/ gives them, and each version put in the ad.
  const versions = new Map<string, Map<number, CardVersion[]>>();
  const used: { scene: number; version: number }[] = [];
  let heldUses: Promise<void> | null = null;
  let heldPolls: Promise<void> | null = null;
  let heldSends: Promise<void> | null = null;
  let heldCopies: Promise<void> | null = null;
  let pollsFail = false;
  let nextSendDrops = false;
  let listingFails = false;
  let refusal: { status: number; body: Record<string, unknown> } | null = null;

  const summary = ({ id, name, created_at, folder, waiting }: StoredSession): Session => ({
    id,
    name,
    created_at,
    folder,
    waiting: waiting ?? false,
  });

  function find(id: string) {
    const session = sessions.find((one) => one.id === id);
    if (session === undefined) throw new Error(`No session ${id}`);
    return session;
  }

  function add(
    session: StoredSession,
    role: Message["role"],
    text: string,
    attachments: Attachment[] = [],
    level?: Message["level"],
    step: SceneStep | null = null,
    suggested_note: Message["suggested_note"] = null,
    tries: Message["tries"] = null,
  ) {
    const message = {
      seq: session.messages.length + 1,
      role,
      level: level ?? ("" as const),
      text,
      created_at: NOW,
      attachments,
      step,
      suggested_note,
      tries,
    };
    session.messages.push(message);
    if (role === "user" && session.name === "" && text) session.name = text.slice(0, 80);
    return message;
  }

  function start(name = ""): StoredSession {
    const session = {
      id: `session-${sessions.length + 1}`,
      name,
      created_at: NOW,
      messages: [],
      producerWorking: false,
    };
    sessions.unshift(session);
    return session;
  }

  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    requests.push(`${method} ${url}`);

    // Signed in as a shop owner, as /api/auth/me/ answers.
    if (url === "/api/auth/me/")
      return Response.json({ email: "owner@shop.example", is_staff: false });

    if (url === "/api/folders/" && method === "GET") return Response.json(folders);

    if (url === "/api/sessions/") {
      if (method === "POST") return Response.json(summary(start()), { status: 201 });
      if (listingFails) throw new TypeError("Failed to fetch");
      return Response.json(sessions.map(summary));
    }

    const requested = new URL(url, "http://chat.example");
    const messages = requested.pathname.match(/^\/api\/sessions\/([\w-]+)\/messages\/$/);
    if (messages) {
      if (!sessions.some((one) => one.id === messages[1]))
        return Response.json({ detail: "Not found." }, { status: 404 });
      const session = find(messages[1]);
      if (method === "POST") {
        if (heldSends) await heldSends;
        if (nextSendDrops) {
          nextSendDrops = false;
          throw new TypeError("Failed to fetch");
        }
        if (refusal !== null) {
          const { status, body } = refusal;
          refusal = null;
          return Response.json(body, { status });
        }
        // The owner's message ends the pause, as chat/api.py does.
        session.paused = false;
        session.producerWorking = true;
        session.waiting = false;
        let text: string;
        const photos: string[] = [];
        const videos: string[] = [];
        const photoScenes: number[] = [];
        const videoScenes: number[] = [];
        if (init?.body instanceof FormData) {
          text = String(init.body.get("text"));
          for (const photo of init.body.getAll("photos")) photos.push((photo as File).name);
          for (const video of init.body.getAll("videos")) videos.push((video as File).name);
          for (const scene of init.body.getAll("photo_scenes")) photoScenes.push(Number(scene));
          for (const scene of init.body.getAll("video_scenes")) videoScenes.push(Number(scene));
        } else {
          ({ text } = JSON.parse(String(init?.body)));
        }
        sent.push({
          text,
          photos,
          ...(videos.length > 0 && { videos }),
          ...(photoScenes.length > 0 && { photo_scenes: photoScenes }),
          ...(videoScenes.length > 0 && { video_scenes: videoScenes }),
        });
        // As chat/api.py keeps each photo sent with a scene's note with that scene.
        const carried = photos.map((name, i) => ({
          position: i + 1,
          kind: "picture" as const,
          url: `/media/${name}`,
          scene: null,
          note_scene: photoScenes[i] ?? null,
        }));
        const message = add(session, "user", text, carried);
        return Response.json({ session: summary(session), message }, { status: 201 });
      }
      if (heldPolls) await heldPolls;
      if (pollsFail) throw new TypeError("Failed to fetch");
      const after = Number(requested.searchParams.get("after") ?? 0);
      return Response.json(
        session.messages.filter((message) => message.seq > after),
        {
          headers: {
            "X-Session-Paused": String(session.paused ?? false),
            "X-Producer-Working": String(session.producerWorking),
            "X-Waiting-On-Owner": String(session.waiting ?? false),
          },
        },
      );
    }

    const scenes = url.match(/^\/api\/sessions\/([\w-]+)\/scenes\/$/);
    if (scenes && method === "GET") {
      const shown = versions.get(scenes[1]) ?? new Map();
      return Response.json([...shown].map(([scene, versions]) => ({ scene, versions })));
    }

    const use = url.match(/^\/api\/sessions\/([\w-]+)\/scenes\/(\d+)\/use\/$/);
    if (use && method === "POST") {
      if (heldUses) await heldUses;
      if (refusal !== null) {
        const { status, body } = refusal;
        refusal = null;
        return Response.json(body, { status });
      }
      const scene = Number(use[2]);
      const { version } = JSON.parse(String(init?.body));
      used.push({ scene, version });
      // As jobs/card_versions.py does: the version is the one in the ad now.
      const had = versions.get(use[1])?.get(scene) ?? [];
      const after = had.map((one) => ({ ...one, in_ad: one.number === version }));
      versions.get(use[1])?.set(scene, after);
      return Response.json({ scene, versions: after });
    }

    const paused = url.match(/^\/api\/sessions\/([\w-]+)\/pause\/$/);
    if (paused && method === "POST") {
      // As agents/pause.py does: a notice the chat shows until the owner writes again.
      const session = find(paused[1]);
      session.paused = true;
      session.producerWorking = false;
      add(session, "notice", "Paused. Nothing new is started until you write.", [], "info");
      return Response.json({ paused: true });
    }

    const copied = url.match(/^\/api\/sessions\/([\w-]+)\/copy\/$/);
    if (copied && method === "POST") {
      if (heldCopies) await heldCopies;
      if (refusal !== null) {
        const { status, body } = refusal;
        refusal = null;
        return Response.json(body, { status });
      }
      // As chat/session_copy.py does: the whole chat, named after the original.
      const original = find(copied[1]);
      const copy = start(`Copy of ${original.name}`);
      copy.folder = original.folder;
      copy.messages.push(...original.messages.map((message) => ({ ...message })));
      return Response.json(summary(copy), { status: 201 });
    }

    const renamed = url.match(/^\/api\/sessions\/([\w-]+)\/$/);
    if (renamed && method === "PATCH") {
      const session = find(renamed[1]);
      session.name = JSON.parse(String(init?.body)).name;
      return Response.json(summary(session));
    }

    throw new Error(`Unexpected request: ${method} ${url}`);
  });

  return {
    requests,
    sent,
    used,
    /** The newest session's scene `scene` has these clips, as the server reads them. */
    sceneVersions(scene: number, shown: CardVersion[]) {
      const id = sessions[0].id;
      if (!versions.has(id)) versions.set(id, new Map());
      versions.get(id)?.set(scene, shown);
    },
    /** The next swap from a card is refused with this reason, as Django answers a 409. */
    refuseNextUse(detail: string) {
      refusal = { status: 409, body: { detail } };
    },
    /** The next Make a copy is refused with this reason, as Django answers a 409. */
    refuseNextCopy(detail: string) {
      refusal = { status: 409, body: { detail } };
    },
    /** Keeps every Make a copy waiting until the returned function runs. */
    holdCopies() {
      let release = () => {};
      heldCopies = new Promise((resolve) => {
        release = () => {
          heldCopies = null;
          resolve();
        };
      });
      return release;
    },
    /** Keeps every swap from a card waiting until the returned function runs. */
    holdUses() {
      let release = () => {};
      heldUses = new Promise((resolve) => {
        release = () => {
          heldUses = null;
          resolve();
        };
      });
      return release;
    },
    /** A session that already exists when the page loads. */
    existing(name: string, said: [Message["role"], string][], folder: string | null = null) {
      const session = start(name);
      session.folder = folder;
      for (const [role, text] of said) add(session, role, text);
      return session.id;
    },
    /** The session called `name` is deleted from another tab: the server has it no more. */
    deletedElsewhere(name: string) {
      const at = sessions.findIndex((one) => one.name === name);
      return sessions.splice(at, 1)[0].id;
    },
    setWorking(sessionId: string, working: boolean) {
      find(sessionId).producerWorking = working;
    },
    /** Whether the server works out that the chat waits on the owner (spec #1377). */
    setWaiting(sessionId: string, waiting: boolean) {
      find(sessionId).waiting = waiting;
    },
    folder(name: string) {
      const folder = { id: `folder-${folders.length + 1}`, name, created_at: NOW };
      folders.push(folder);
      return folder.id;
    },
    /** The session called `name`, to add to after another session was made. */
    sessionNamed(name: string) {
      const session = sessions.find((one) => one.name === name);
      if (session === undefined) throw new Error(`No session ${name}`);
      return session;
    },
    /** Someone says something in a given session; a notice can carry its scene's step. */
    say(
      session: StoredSession,
      role: Message["role"],
      text: string,
      step: SceneStep | null = null,
    ) {
      add(session, role, text, [], role === "notice" ? "info" : undefined, step);
    },
    /** The agent says something in the newest session, as it would while the page polls. A
     * scene's picture or clip comes with what it says of that scene's step. */
    agentSays(text: string, attachments: Attachment[] = [], step: SceneStep | null = null) {
      const session = sessions[0];
      add(session, "agent", text, attachments, undefined, step);
      if (step === null) session.producerWorking = false;
    },
    /** Code posts a notice in the newest session: a step fell back or failed, or a scene's
     * picture or clip started. */
    notice(text: string, level: "problem" | "info", step: SceneStep | null = null) {
      add(sessions[0], "notice", text, [], level, step);
    },
    /** Code posts a notice in the newest session that suggests a note for a scene, as when
     * the check of a fix found the change missing. */
    suggestNote(text: string, attachments: Attachment[], scene: number, note: string) {
      add(sessions[0], "notice", text, attachments, "problem", null, { scene, text: note });
    },
    /** Code posts a notice in the newest session showing every try of a scene's clip the
     * judge failed every try of. */
    showTries(tries: NonNullable<Message["tries"]>) {
      add(
        sessions[0],
        "notice",
        "The clip judge found a problem in all 3 tries at scene 2's clip.",
        [],
        "info",
        null,
        null,
        tries,
      );
    },
    /** The next message sent is refused with these reasons, as Django answers a 400. */
    refuseNextSend(reasons: Record<string, string[]>) {
      refusal = { status: 400, body: reasons };
    },
    /** The next message sent is refused because another session is working, as Django
     * answers a 409. */
    refuseNextSendAsBusy(detail: string) {
      refusal = { status: 409, body: { detail } };
    },
    /** Keeps every poll waiting, as if the server were busy, until the returned function runs. */
    holdPolls() {
      let release = () => {};
      heldPolls = new Promise((resolve) => {
        release = () => {
          heldPolls = null;
          resolve();
        };
      });
      return release;
    },
    /** Keeps every message sent waiting, as if the server were slow, until the returned
     * function runs; the message lands then. */
    holdSends() {
      let release = () => {};
      heldSends = new Promise((resolve) => {
        release = () => {
          heldSends = null;
          resolve();
        };
      });
      return release;
    },
    /** Every poll fails to reach the server, as when the network drops, until the returned
     * function runs. */
    failPolls() {
      pollsFail = true;
      return () => {
        pollsFail = false;
      };
    },
    /** The next message sent never reaches the server, as when the network drops. */
    dropNextSend() {
      nextSendDrops = true;
    },
    /** The sessions can't be listed, as when the server is down while the page loads. */
    cantListSessions() {
      listingFails = true;
    },
  };
}

/** Renders the app and waits until it has asked who is signed in and shows the chats. */
async function renderApp() {
  const shown = render(<App />);
  await screen.findByRole("navigation", { name: "Chats" });
  return shown;
}

beforeEach(() => {
  // The clock still moves on its own (Testing Library waits on it); tests jump it ahead.
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"], shouldAdvanceTime: true });
});

afterEach(() => {
  cleanup();
  Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
  vi.useRealTimers();
  vi.unstubAllGlobals();
  localStorage.clear();
});

function conversation() {
  return within(screen.getByRole("list", { name: "Conversation" }))
    .queryAllByRole("listitem")
    .filter((item) => within(item).queryByRole("list", { name: "Routine notices" }) === null)
    .map((item) => `${WHO[item.getAttribute("aria-label") ?? ""] ?? ""}${item.textContent}`);
}

/** Who wrote a row, by its accessible name, as `conversation` prefixes it. */
const WHO: Record<string, string> = { "Your message": "You: ", "The agent's message": "Agent: " };

/** Waits until the conversation shows `text`. The list is looked up afresh each try,
 * since a new session's first message swaps the chat for the saved session's. */
function findSaid(text: string) {
  return waitFor(() => within(screen.getByRole("list", { name: "Conversation" })).getByText(text));
}

function sessionNames() {
  return within(screen.getByRole("navigation", { name: "Chats" }))
    .getAllByRole("listitem")
    .map((item) => item.querySelector("button")?.textContent);
}

test("the first message starts a session, names it, and the agent's replies arrive as it polls", async () => {
  const backend = fakeBackend();
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();

  await user.type(screen.getByLabelText("Message"), "Make me an ad for https://shop.example/p/mug");
  await user.click(screen.getByRole("button", { name: "Send" }));

  await findSaid("Make me an ad for");
  expect(sessionNames()).toEqual(["Make me an ad for https://shop.example/p/mug"]);
  expect(screen.getByLabelText("Message")).toHaveProperty("value", "");

  backend.agentSays("Reading the product page");
  backend.agentSays("How long should the ad be?");
  await act(() => vi.advanceTimersByTimeAsync(2000));
  await findSaid("How long should the ad be?");

  expect(conversation()).toEqual([
    "You: Make me an ad forshop.example › …mug",
    "Agent: Reading the product page",
    "Agent: How long should the ad be?",
  ]);
  const polls = backend.requests.filter((request) => request.includes("?after="));
  expect(polls.slice(0, 2)).toEqual([
    "GET /api/sessions/session-1/messages/?after=0&picture_progress=1",
    "GET /api/sessions/session-1/messages/?after=1&picture_progress=1",
  ]);

  // Nothing new since: another poll shows nothing twice.
  await act(() => vi.advanceTimersByTimeAsync(2000));
  expect(conversation()).toHaveLength(3);
  expect(backend.requests.at(-1)).toBe(
    "GET /api/sessions/session-1/messages/?after=3&picture_progress=1",
  );
});

test("shows a picture, plays a sound and plays a video the agent made", async () => {
  const backend = fakeBackend();
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await user.type(screen.getByLabelText("Message"), "Make me an ad for my mug");
  await user.click(screen.getByRole("button", { name: "Send" }));
  await findSaid("Make me an ad for my mug");

  backend.agentSays("Here's who will present it, and how they sound.", [
    { position: 1, kind: "picture", url: "/media/jobs/1/person.png", scene: null },
    { position: 2, kind: "sound", url: "/media/jobs/1/voice.mp3", scene: null },
  ]);
  backend.agentSays("Here's the ad.", [
    { position: 1, kind: "video", url: "/media/jobs/1/ad.mp4", scene: null },
  ]);
  await act(() => vi.advanceTimersByTimeAsync(2000));
  await findSaid("Here's the ad.");

  expect(screen.getByAltText("Picture the agent made (1)").getAttribute("src")).toBe(
    "/media/jobs/1/person.png",
  );
  const sound = screen.getByLabelText("Sound the agent made");
  expect(sound.tagName).toBe("AUDIO");
  expect(sound.hasAttribute("controls")).toBe(true);
  expect(sound.getAttribute("src")).toBe("/media/jobs/1/voice.mp3");
  // The finished ad plays in the ads panel; the chat holds a small card for it.
  const video = within(screen.getByRole("region", { name: "Your ads" })).getByLabelText(
    "Your ad's video",
  );
  expect(video.tagName).toBe("VIDEO");
  // Before its first start the round button plays it; the browser's controls come after.
  expect(video.hasAttribute("controls")).toBe(false);
  expect(video.getAttribute("src")).toBe("/media/jobs/1/ad.mp4");
  expect(
    within(screen.getByRole("list", { name: "Conversation" })).getByRole("button", {
      name: /^Your ad/,
    }),
  ).toBeTruthy();
});

test("shows a scene's clip as it is made, after the notice that it started", async () => {
  const backend = fakeBackend();
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await user.type(screen.getByLabelText("Message"), "Make scene 1's clip");
  await user.click(screen.getByRole("button", { name: "Send" }));
  await findSaid("Make scene 1's clip");

  backend.notice("Making scene 1's clip.", "info", { scene: 1, kind: "clip", state: "started" });
  backend.agentSays("I've started scene 1's clip.");
  backend.agentSays(
    "",
    [{ position: 1, kind: "video", url: "/media/jobs/1/clip-1.mp4", scene: 1 }],
    { scene: 1, kind: "clip", state: "made" },
  );
  backend.agentSays("Scene 1's clip is ready.");
  await act(() => vi.advanceTimersByTimeAsync(2000));
  await findSaid("Scene 1's clip is ready.");

  expect(screen.getByText("Making scene 1's clip.")).toBeTruthy();
  expect(screen.getByLabelText("Video the agent made").getAttribute("src")).toBe(
    "/media/jobs/1/clip-1.mp4",
  );
});

test("keeps the working dots going when a scene's clip lands before the agent answers", async () => {
  const backend = fakeBackend();
  const mug = backend.existing("Mug ad", [["user", "Is scene 1 done yet?"]]);
  backend.setWorking(mug, true);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await user.click(await screen.findByRole("button", { name: "Mug ad" }));
  await findSaid("Is scene 1 done yet?");

  backend.agentSays(
    "",
    [{ position: 1, kind: "video", url: "/media/jobs/1/clip-1.mp4", scene: 1 }],
    { scene: 1, kind: "clip", state: "made" },
  );
  await act(() => vi.advanceTimersByTimeAsync(2000));
  await screen.findByLabelText("Video the agent made");

  // The clip isn't the agent's answer to what the user asked, so it is still working.
  expect(screen.getByText("The agent is working")).toBeDefined();
});

test("attaches photos to a message", async () => {
  const backend = fakeBackend();
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();

  await user.type(screen.getByLabelText("Message"), "This is my mug");
  await user.upload(screen.getByLabelText("Photos"), [
    new File(["front"], "front.png", { type: "image/png" }),
    new File(["side"], "side.png", { type: "image/png" }),
  ]);
  await user.click(screen.getByRole("button", { name: "Send" }));

  await screen.findByAltText("Photo you attached (2)");
  expect(backend.sent).toEqual([{ text: "This is my mug", photos: ["front.png", "side.png"] }]);
  expect(screen.getByAltText("Photo you attached (1)").getAttribute("src")).toBe(
    "/media/front.png",
  );
});

test("sends an attached video as a video", async () => {
  const backend = fakeBackend();
  const { revoke } = previewUrls();
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();

  await user.type(screen.getByLabelText("Message"), "Here is how the lid goes on");
  await user.upload(screen.getByLabelText("Photos"), [
    new File(["lid"], "lid.mp4", { type: "video/mp4" }),
    new File(["front"], "front.png", { type: "image/png" }),
  ]);
  const video = screen.getByRole("img", { name: "lid.mp4" });
  expect(video.getAttribute("title")).toBe("lid.mp4");
  fireEvent.loadedData(video.querySelector("video")!);
  expect(video.querySelector("svg")).not.toBeNull();
  expect(video.querySelector("video")?.autoplay).toBe(false);
  await user.click(screen.getByRole("button", { name: "Send" }));

  await waitFor(() =>
    expect(backend.sent).toEqual([
      { text: "Here is how the lid goes on", photos: ["front.png"], videos: ["lid.mp4"] },
    ]),
  );
  await waitFor(() => expect(screen.queryByRole("img", { name: "lid.mp4" })).toBeNull());
  expect(revoke).toHaveBeenCalledWith("blob:1");
});

test("sends videos and photos dropped on the message box", async () => {
  const backend = fakeBackend();
  previewUrls();
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();

  await user.type(screen.getByLabelText("Message"), "Here is how the lid goes on");
  const box = screen.getByRole("form", { name: "Message box" });
  fireEvent.dragEnter(box, { dataTransfer: { types: ["Files"] } });
  expect(box.classList.contains("drop-target")).toBe(true);
  fireEvent.dragEnter(screen.getByLabelText("Message"), { dataTransfer: { types: ["Files"] } });
  fireEvent.dragLeave(box, { dataTransfer: { types: ["Files"] } });
  expect(box.classList.contains("drop-target")).toBe(true);
  fireEvent.drop(box, {
    dataTransfer: {
      types: ["Files"],
      files: [
        new File(["lid"], "lid.mov", { type: "video/quicktime" }),
        new File(["front"], "front.png", { type: "image/png" }),
      ],
    },
  });
  expect(box.classList.contains("drop-target")).toBe(false);
  // A video goes in once its length is read.
  expect(await screen.findByRole("img", { name: "lid.mov" })).toBeDefined();
  await user.click(screen.getByRole("button", { name: "Send" }));

  await waitFor(() =>
    expect(backend.sent).toEqual([
      { text: "Here is how the lid goes on", photos: ["front.png"], videos: ["lid.mov"] },
    ]),
  );
});

test("leaves out a dropped file that is neither a photo nor a video, and says so", async () => {
  fakeBackend();
  previewUrls();
  await renderApp();

  fireEvent.drop(screen.getByRole("form", { name: "Message box" }), {
    dataTransfer: {
      types: ["Files"],
      files: [
        new File(["notes"], "notes.pdf", { type: "application/pdf" }),
        new File(["lid"], "lid.webm", { type: "video/webm" }),
      ],
    },
  });

  expect(await screen.findByRole("img", { name: "lid.webm" })).toBeDefined();
  expect(screen.queryByRole("img", { name: "notes.pdf" })).toBeNull();
  expect(screen.getByRole("alert").textContent).toBe(
    "notes.pdf isn't a photo or video the app can use (JPG, PNG, WebP, GIF, MP4, MOV or WebM).",
  );
});

test("leaves dragged text to the message box to write in", async () => {
  fakeBackend();
  await renderApp();

  const box = screen.getByRole("form", { name: "Message box" });
  const text = { dataTransfer: { types: ["text/plain"] } };
  fireEvent.dragEnter(box, text);
  expect(box.classList.contains("drop-target")).toBe(false);
  // Not prevented, so the browser drops the words into the box as it always has.
  expect(fireEvent.dragOver(box, text)).toBe(true);
  expect(fireEvent.drop(box, text)).toBe(true);
});

test("renames a chat from its menu", async () => {
  const backend = fakeBackend();
  backend.existing("Make me an ad for my mug", [["user", "Make me an ad for my mug"]]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();

  await user.click(await screen.findByRole("button", { name: "Make me an ad for my mug" }));
  const row = screen.getByRole("button", { name: "Make me an ad for my mug" }).closest("li")!;
  await user.click(within(row).getByRole("button", { name: "Chat options" }));
  await user.click(screen.getByRole("menuitem", { name: "Rename" }));
  await user.clear(screen.getByLabelText("Chat name"));
  await user.type(screen.getByLabelText("Chat name"), "Kiln & Co mug");
  await user.click(screen.getByRole("button", { name: "Save" }));

  await screen.findByRole("button", { name: "Kiln & Co mug" });
  expect(backend.requests).toContain("PATCH /api/sessions/session-1/");
  expect(sessionNames()).toEqual(["Kiln & Co mug"]);
});

test("lists sessions newest first and reopens one with its whole history", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [
    ["user", "Make me an ad for my mug"],
    ["agent", "How long should it be?"],
    ["user", "15 seconds"],
  ]);
  backend.existing("Kettle ad", [["user", "Make me an ad for my kettle"]]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();

  await screen.findByRole("button", { name: "Kettle ad" });
  expect(sessionNames()).toEqual(["Kettle ad", "Mug ad"]);
  expect(conversation()).toEqual([]);

  await user.click(screen.getByRole("button", { name: "Mug ad" }));
  await findSaid("15 seconds");
  expect(conversation()).toEqual([
    "You: Make me an ad for my mug",
    "Agent: How long should it be?",
    "You: 15 seconds",
  ]);

  await user.click(screen.getByRole("button", { name: "Kettle ad" }));
  await findSaid("Make me an ad for my kettle");
  expect(conversation()).toEqual(["You: Make me an ad for my kettle"]);

  // A session started now is the newest of all, so it goes to the top of the list.
  await user.click(screen.getByRole("button", { name: "New chat" }));
  await user.type(screen.getByLabelText("Message"), "Make me an ad for my teapot");
  await user.click(screen.getByRole("button", { name: "Send" }));

  await findSaid("Make me an ad for my teapot");
  expect(sessionNames()).toEqual(["Make me an ad for my teapot", "Kettle ad", "Mug ad"]);
});

test("says a chat waits on the owner on its page, its row and the tab, until they send", async () => {
  const backend = fakeBackend();
  const mug = backend.existing("Mug ad", [
    ["user", "Make the mug blue"],
    ["agent", "Done. Should I carry on with these three ads?"],
  ]);
  backend.existing("Kettle ad", [["user", "Make me an ad for my kettle"]]);
  backend.setWaiting(mug, true);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();

  // The list marks the waiting chat with a word, before it is opened.
  const row = await screen.findByRole("button", { name: "Mug ad Waiting" });
  expect(within(row).getByText("Waiting").className).toBe("session-waiting");
  expect(screen.getByRole("button", { name: "Kettle ad" })).toBeTruthy();
  expect(document.title).toBe("AdForge");

  await user.click(row);
  await findSaid("Done. Should I carry on with these three ads?");
  await screen.findByText("Waiting for your answer");
  expect(document.title).toBe("Waiting for you · AdForge");

  // Sending ends the wait at once, before the next poll.
  const release = backend.holdPolls();
  await act(() => vi.advanceTimersByTimeAsync(2000));
  backend.setWaiting(mug, true);
  await user.type(screen.getByLabelText("Message"), "Yes, carry on");
  await user.click(screen.getByRole("button", { name: "Send" }));
  await findSaid("Yes, carry on");
  expect(screen.queryByText("Waiting for your answer")).toBeNull();
  expect(document.title).toBe("AdForge");
  expect(screen.getByRole("button", { name: "Mug ad" })).toBeTruthy();
  // The poll held while the message was sent doesn't bring the line back.
  release();
  await act(() => vi.advanceTimersByTimeAsync(0));
  expect(screen.queryByText("Waiting for your answer")).toBeNull();

  // The open chat's row and the tab follow the poll.
  backend.setWaiting(mug, true);
  backend.setWorking(mug, false);
  await act(() => vi.advanceTimersByTimeAsync(2000));
  await screen.findByText("Waiting for your answer");
  expect(screen.getByRole("button", { name: "Mug ad Waiting" })).toBeTruthy();
  expect(document.title).toBe("Waiting for you · AdForge");

  // Another chat that doesn't wait: the tab goes back.
  await user.click(screen.getByRole("button", { name: "Kettle ad" }));
  await findSaid("Make me an ad for my kettle");
  expect(screen.queryByText("Waiting for your answer")).toBeNull();
  expect(document.title).toBe("AdForge");
});

/** The browser tab goes to the background (`hidden`) or comes back (`visible`). */
function tabIs(state: DocumentVisibilityState) {
  Object.defineProperty(document, "visibilityState", { value: state, configurable: true });
  act(() => {
    document.dispatchEvent(new Event("visibilitychange"));
  });
}

/** A finished video of ad `ad`, as the agent sends it when the ad is joined. */
function finishedVideo(ad: number): Attachment[] {
  return [{ position: 1, kind: "video", url: `/media/ad-${ad}.mp4`, scene: null, ad }];
}

/** The agent sends ad `ad`'s finished video in `session`, which needn't be the newest. */
function finishes(session: { messages: Message[] }, text: string, ad: number) {
  const seq = session.messages.length + 1;
  session.messages.push({
    seq,
    role: "agent",
    level: "",
    text,
    created_at: NOW,
    attachments: finishedVideo(ad),
    step: null,
    suggested_note: null,
    tries: null,
  });
}

test("the tab says the ads are ready when they finish while the owner is on another tab", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me three ads for my mug"]]);
  backend.existing("Kettle ad", [["user", "Make me an ad for my kettle"]]);
  const mug = backend.sessionNamed("Mug ad");
  const user = await openSession("Mug ad");
  expect(document.title).toBe("AdForge");

  tabIs("hidden");
  finishes(mug, "Ad 1 is ready.", 1);
  await nextPoll();
  await findSaid("Ad 1 is ready.");
  expect(document.title).toBe("Your ad is ready · AdForge");

  // A new version of the same ad is still one ad.
  finishes(mug, "Ad 1 again.", 1);
  await nextPoll();
  await findSaid("Ad 1 again.");
  expect(document.title).toBe("Your ad is ready · AdForge");

  finishes(mug, "Ad 2 is ready.", 2);
  await nextPoll();
  await findSaid("Ad 2 is ready.");
  expect(document.title).toBe("Your ads are ready · AdForge");

  // Back on the tab: the usual title.
  tabIs("visible");
  expect(document.title).toBe("AdForge");

  // An ad that finishes while the owner is looking leaves the title alone.
  finishes(mug, "Ad 3 is ready.", 3);
  await nextPoll();
  await findSaid("Ad 3 is ready.");
  expect(document.title).toBe("AdForge");

  // Hidden again, a fix's new version counts like any finished ad; another chat clears it.
  tabIs("hidden");
  finishes(mug, "Ad 2 with its fix.", 2);
  await nextPoll();
  await waitFor(() => expect(document.title).toBe("Your ad is ready · AdForge"));
  await user.click(await screen.findByRole("button", { name: "Kettle ad" }));
  await findSaid("Make me an ad for my kettle");
  expect(document.title).toBe("AdForge");
});

test("the ready title wins over waiting while the tab is hidden, and waiting comes back on return", async () => {
  const backend = fakeBackend();
  const mug = backend.existing("Mug ad", [
    ["user", "Make me an ad for my mug"],
    ["agent", "Should I make the other two as well?"],
  ]);
  backend.setWaiting(mug, true);
  await openSession("Mug ad Waiting");
  await findSaid("Should I make the other two as well?");
  expect(document.title).toBe("Waiting for you · AdForge");

  tabIs("hidden");
  finishes(backend.sessionNamed("Mug ad"), "Here's ad 1.", 1);
  backend.setWaiting(mug, true);
  await nextPoll();
  await findSaid("Here's ad 1.");
  expect(document.title).toBe("Your ad is ready · AdForge");

  tabIs("visible");
  expect(document.title).toBe("Waiting for you · AdForge");
});

test("a chat opened while the tab is hidden doesn't call its old finished ads ready", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  finishes(backend.sessionNamed("Mug ad"), "Here's ad 1.", 1);
  tabIs("hidden");
  await openSession("Mug ad");
  await findSaid("Here's ad 1.");
  await nextPoll();
  expect(document.title).toBe("AdForge");
});

test("takes a message while the agent is still working", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [
    ["user", "Make me an ad for my mug"],
    ["agent", "Planning the ad"],
  ]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await user.click(await screen.findByRole("button", { name: "Mug ad" }));
  await findSaid("Planning the ad");

  // The agent is busy and the next poll hasn't come back, but the box stays open.
  const release = backend.holdPolls();
  await act(() => vi.advanceTimersByTimeAsync(2000));
  await user.type(screen.getByLabelText("Message"), "Make it 10 seconds instead");
  await user.click(screen.getByRole("button", { name: "Send" }));

  await findSaid("Make it 10 seconds instead");
  expect(backend.sent).toEqual([{ text: "Make it 10 seconds instead", photos: [] }]);

  backend.agentSays("Changing it to 10 seconds");
  release();
  await findSaid("Changing it to 10 seconds");
  expect(conversation()).toEqual([
    "You: Make me an ad for my mug",
    "Agent: Planning the ad",
    "You: Make it 10 seconds instead",
    "Agent: Changing it to 10 seconds",
  ]);
});

test("a message posted just before the owner sends still shows, in its place", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [
    ["user", "Make me an ad for my mug"],
    ["agent", "Planning the ad"],
  ]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await user.click(await screen.findByRole("button", { name: "Mug ad" }));
  await findSaid("Planning the ad");

  // Code posts a notice after the last poll, and the owner sends before the next one.
  backend.notice("Making scene 2's clip.", "info");
  await user.type(screen.getByLabelText("Message"), "Make it 10 seconds instead");
  await user.click(screen.getByRole("button", { name: "Send" }));

  await findSaid("Making scene 2's clip.");
  expect(conversation()).toEqual([
    "You: Make me an ad for my mug",
    "Agent: Planning the ad",
    "Making scene 2's clip.",
    "You: Make it 10 seconds instead",
  ]);
});

test("a message posted while a poll is on its way, before the owner sends, still shows", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [
    ["user", "Make me an ad for my mug"],
    ["agent", "Planning the ad"],
  ]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await user.click(await screen.findByRole("button", { name: "Mug ad" }));
  await findSaid("Planning the ad");

  const release = backend.holdPolls();
  await act(() => vi.advanceTimersByTimeAsync(2000));
  backend.agentSays("Which colour should the mug be?");
  await user.type(screen.getByLabelText("Message"), "Make it 10 seconds instead");
  await user.click(screen.getByRole("button", { name: "Send" }));
  await findSaid("Make it 10 seconds instead");
  release();

  await findSaid("Which colour should the mug be?");
  expect(conversation()).toEqual([
    "You: Make me an ad for my mug",
    "Agent: Planning the ad",
    "Agent: Which colour should the mug be?",
    "You: Make it 10 seconds instead",
  ]);
});

test("shows a notice as its own line, marked or plain grey, never red, and keeps the working dots going", async () => {
  const backend = fakeBackend();
  const mug = backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  backend.setWorking(mug, true);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await user.click(await screen.findByRole("button", { name: "Mug ad" }));
  await findSaid("Make me an ad for my mug");

  backend.notice("Firecrawl couldn't open the page. Read it with the plain download.", "problem");
  backend.notice("No official record of the product was found, which is normal.", "info");
  await act(() => vi.advanceTimersByTimeAsync(2000));
  await findSaid("No official record of the product was found, which is normal.");

  // Neither notice is labelled as the user's or the agent's words.
  expect(conversation()).toEqual([
    "You: Make me an ad for my mug",
    "Firecrawl couldn't open the page. Read it with the plain download.",
    "No official record of the product was found, which is normal.",
  ]);
  const [problem, info] = screen.getAllByRole("status");
  expect(problem.className).toBe("notice needs-you");
  expect(info.className).toBe("notice info");
  // The producer hasn't answered yet, so it is still working.
  expect(screen.getByText("The agent is working")).toBeDefined();

  backend.agentSays("I read your mug's page.");
  await act(() => vi.advanceTimersByTimeAsync(2000));
  await findSaid("I read your mug's page.");
  expect(screen.queryByText("The agent is working")).toBeNull();
});

test.each([
  {
    field: "text",
    reason: "Ensure this field has no more than 10000 characters.",
    photo: null,
  },
  {
    field: "photos",
    reason: "mug.png is over 15 MB.",
    photo: new File(["a very big mug"], "mug.png", { type: "image/png" }),
  },
])(
  "says why the server refused a message about its $field, and trying again stays in one session",
  async ({ field, reason, photo }) => {
    const backend = fakeBackend();
    backend.refuseNextSend({ [field]: [reason] });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    await renderApp();

    await user.type(screen.getByLabelText("Message"), "This is my mug");
    if (photo) await user.upload(screen.getByLabelText("Photos"), photo);
    await user.click(screen.getByRole("button", { name: "Send" }));

    expect(await screen.findByText(reason)).toBeDefined();
    expect(backend.sent).toEqual([]);
    if (photo) expect(screen.getByRole("img", { name: photo.name })).toBeDefined();

    // What was typed and picked is still there, so sending again is one click.
    await user.click(screen.getByRole("button", { name: "Send" }));
    await findSaid("This is my mug");
    expect(backend.sent).toEqual([{ text: "This is my mug", photos: photo ? ["mug.png"] : [] }]);
    expect(backend.requests.filter((request) => request === "POST /api/sessions/")).toHaveLength(1);
    expect(sessionNames()).toEqual(["This is my mug"]);
  },
);

test("says so when another session is making an ad, and keeps what was typed", async () => {
  const backend = fakeBackend();
  const busy = "Another ad is being made right now. Please try again once it's finished.";
  backend.refuseNextSendAsBusy(busy);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();

  await user.type(screen.getByLabelText("Message"), "This is my mug");
  await user.click(screen.getByRole("button", { name: "Send" }));

  expect(await screen.findByText(busy)).toBeDefined();
  expect(backend.sent).toEqual([]);
  expect((screen.getByLabelText("Message") as HTMLTextAreaElement).value).toBe("This is my mug");
});

test("says so when a message can't reach the server, keeps it, and sends it on the next try", async () => {
  const backend = fakeBackend();
  backend.dropNextSend();
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();

  await user.type(screen.getByLabelText("Message"), "This is my mug");
  await user.click(screen.getByRole("button", { name: "Send" }));

  const told = await screen.findByText("Couldn't reach the server. Try again.");
  expect(told.getAttribute("role")).toBe("alert");
  // Plain grey, never red: a lost connection mustn't look like a crash.
  expect(told.className).toBe("notice info inline");
  expect(backend.sent).toEqual([]);
  expect((screen.getByLabelText("Message") as HTMLTextAreaElement).value).toBe("This is my mug");

  await user.click(screen.getByRole("button", { name: "Send" }));
  await findSaid("This is my mug");
  expect(backend.sent).toEqual([{ text: "This is my mug", photos: [] }]);
  expect(screen.queryByText("Couldn't reach the server. Try again.")).toBeNull();
  expect(backend.requests.filter((request) => request === "POST /api/sessions/")).toHaveLength(1);
});

test("the send button is off while a message is on its way, so a second tap sends nothing", async () => {
  // The agent has yet to answer, so a message sent now waits for it.
  const send = { name: "Send, the agent reads it next" };
  const backend = fakeBackend();
  const mug = backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  backend.setWorking(mug, true);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await user.click(await screen.findByRole("button", { name: "Mug ad" }));
  await findSaid("Make me an ad for my mug");
  await user.type(screen.getByLabelText("Message"), "Faster");

  const release = backend.holdSends();
  await user.click(screen.getByRole("button", send));
  expect(screen.getByRole("button", send).hasAttribute("disabled")).toBe(true);
  await user.click(screen.getByRole("button", send));
  await user.type(screen.getByLabelText("Message"), "{Enter}");
  expect(backend.requests.filter((request) => request.startsWith("POST"))).toHaveLength(1);

  release();
  await findSaid("Faster");
  await waitFor(() =>
    expect((screen.getByLabelText("Message") as HTMLTextAreaElement).value).toBe(""),
  );
  expect(backend.sent).toEqual([{ text: "Faster", photos: [] }]);
  // Sent, the box takes the next message.
  await user.type(screen.getByLabelText("Message"), "Slower");
  expect(screen.getByRole("button", send).hasAttribute("disabled")).toBe(false);
});

test("says when polling loses the server, and stops saying so once it answers again", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await user.click(await screen.findByRole("button", { name: "Mug ad" }));
  await findSaid("Make me an ad for my mug");

  const recover = backend.failPolls();
  await act(() => vi.advanceTimersByTimeAsync(2000));
  const told = await screen.findByText("Lost contact with the server. Still trying...");
  expect(told.getAttribute("role")).toBe("status");
  expect(told.className).toBe("notice info thread-notice");
  expect(conversation()).toEqual(["You: Make me an ad for my mug"]);

  // Still trying: the next poll gets through, with what was said meanwhile.
  backend.agentSays("I read your mug's page.");
  recover();
  await act(() => vi.advanceTimersByTimeAsync(2000));
  await findSaid("I read your mug's page.");
  expect(screen.queryByText("Lost contact with the server. Still trying...")).toBeNull();
});

test("an open chat deleted elsewhere is left for a new chat, and never asked for again", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  backend.existing("Kettle ad", [["user", "Make me an ad for my kettle"]]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await user.click(await screen.findByRole("button", { name: "Mug ad" }));
  await findSaid("Make me an ad for my mug");

  const gone = backend.deletedElsewhere("Mug ad");
  await act(() => vi.advanceTimersByTimeAsync(2000));
  await screen.findByRole("heading", { name: "What are we making today?" });
  expect(sessionNames()).toEqual(["Kettle ad"]);
  expect(screen.queryByText("Lost contact with the server. Still trying...")).toBeNull();

  const asked = () => backend.requests.filter((one) => one.includes(gone)).length;
  const before = asked();
  await act(() => vi.advanceTimersByTimeAsync(60_000));
  expect(asked()).toBe(before);
});

test("a poll still on its way when another session is opened doesn't land in it", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  backend.existing("Kettle ad", [["user", "Make me an ad for my kettle"]]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await user.click(await screen.findByRole("button", { name: "Mug ad" }));
  await findSaid("Make me an ad for my mug");

  // The mug session's poll is held; the agent speaks there meanwhile.
  const release = backend.holdPolls();
  await act(() => vi.advanceTimersByTimeAsync(2000));
  backend.say(backend.sessionNamed("Mug ad"), "agent", "Planning the mug ad");
  await user.click(screen.getByRole("button", { name: "Kettle ad" }));
  release();

  await findSaid("Make me an ad for my kettle");
  expect(conversation()).toEqual(["You: Make me an ad for my kettle"]);
  backend.say(backend.sessionNamed("Kettle ad"), "agent", "Planning the kettle ad");
  await act(() => vi.advanceTimersByTimeAsync(2000));
  await findSaid("Planning the kettle ad");
  expect(conversation()).toEqual([
    "You: Make me an ad for my kettle",
    "Agent: Planning the kettle ad",
  ]);
  expect(screen.queryByText("Planning the mug ad")).toBeNull();
});

test("shift and enter start a new line without sending; enter alone sends", async () => {
  const backend = fakeBackend();
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();

  await user.type(
    screen.getByLabelText("Message"),
    "Make me an ad{Shift>}{Enter}{/Shift}for my mug",
  );
  expect((screen.getByLabelText("Message") as HTMLTextAreaElement).value).toBe(
    "Make me an ad\nfor my mug",
  );
  expect(backend.sent).toEqual([]);

  await user.type(screen.getByLabelText("Message"), "{Enter}");
  await findSaid("Make me an ad for my mug");
  expect(backend.sent).toEqual([{ text: "Make me an ad\nfor my mug", photos: [] }]);
});

test("a photo taken off its chip isn't sent", async () => {
  const backend = fakeBackend();
  const { revoke } = previewUrls();
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();

  await user.type(screen.getByLabelText("Message"), "This is my mug");
  await user.upload(screen.getByLabelText("Photos"), [
    new File(["front"], "front.png", { type: "image/png" }),
    new File(["side"], "side.png", { type: "image/png" }),
    new File(["top"], "top.png", { type: "image/png" }),
  ]);
  screen.getByRole("button", { name: "Remove side.png" }).focus();
  await user.keyboard("{Enter}");
  expect(screen.queryByRole("img", { name: "side.png" })).toBeNull();
  expect(screen.getByRole("img", { name: "front.png" })).toBeDefined();
  expect(screen.getByRole("img", { name: "top.png" })).toBeDefined();
  expect(revoke.mock.calls).toEqual([["blob:2"]]);

  const release = backend.holdSends();
  await user.click(screen.getByRole("button", { name: "Send" }));
  expect(screen.getByRole("img", { name: "front.png" })).toBeDefined();
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Remove front.png" }).disabled).toBe(
    true,
  );
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Attach photos" }).disabled).toBe(
    true,
  );
  await user.upload(screen.getByLabelText("Photos"), photoFile("another.png"));
  pastePhotos(screen.getByLabelText("Message"), photoFile("pasted.png"));
  expect(screen.queryByRole("img", { name: "another.png" })).toBeNull();
  expect(screen.queryByRole("img", { name: "pasted.png" })).toBeNull();
  release();

  await screen.findByAltText("Photo you attached (1)");
  expect(backend.sent).toEqual([{ text: "This is my mug", photos: ["front.png", "top.png"] }]);
  expect(screen.queryByRole("img", { name: "front.png" })).toBeNull();
  expect(screen.queryByRole("img", { name: "top.png" })).toBeNull();
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "Attach photos" }).disabled).toBe(
    false,
  );
  expect(revoke.mock.calls).toEqual([["blob:2"], ["blob:1"], ["blob:3"]]);
});

test("a video keeps its name visible until its first frame has loaded", async () => {
  fakeBackend();
  previewUrls();
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();

  await user.upload(
    screen.getByLabelText("Photos"),
    new File(["clip"], "lid.mp4", { type: "video/mp4" }),
  );
  const preview = screen.getByRole("img", { name: "lid.mp4" });
  const video = preview.querySelector("video")!;
  expect(video.preload).toBe("auto");
  fireEvent.loadedMetadata(video);
  expect(within(preview).getByText("lid.mp4")).toBeDefined();
  expect(preview.querySelector("svg")).toBeNull();

  fireEvent.loadedData(video);
  expect(within(preview).queryByText("lid.mp4")).toBeNull();
  expect(preview.querySelector("svg")).not.toBeNull();
});

test("a video the browser cannot picture shows its file name", async () => {
  fakeBackend();
  previewUrls();
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();

  await user.upload(
    screen.getByLabelText("Photos"),
    new File(["mov"], "camera.mov", { type: "video/quicktime" }),
  );
  const preview = screen.getByRole("img", { name: "camera.mov" });
  fireEvent.error(preview.querySelector("video")!);
  expect(screen.getByText("camera.mov")).toBe(screen.getByRole("img", { name: "camera.mov" }));
});

function previewUrls() {
  let last = 0;
  const revoke = vi.fn();
  vi.stubGlobal(
    "URL",
    class extends URL {
      static createObjectURL = () => `blob:${++last}`;
      static revokeObjectURL = revoke;
    },
  );
  return { revoke };
}

test("the start screen offers one suggestion, and it fills the box", async () => {
  fakeBackend();
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();

  expect(
    screen.queryByRole("button", { name: "Show the price and a promo code on screen" }),
  ).toBeNull();
  expect(screen.queryByRole("button", { name: "End with “Shop now”" })).toBeNull();
  await user.click(
    screen.getByRole("button", { name: "Make a 15-second TikTok ad for a product page" }),
  );
  expect((screen.getByLabelText("Message") as HTMLTextAreaElement).value).toBe(
    "Make a 15-second TikTok ad for a product page",
  );
});

test("a suggestion goes after words already in the box", async () => {
  fakeBackend();
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();

  await user.type(screen.getByLabelText("Message"), "https://shop.example/mug");
  await user.click(
    screen.getByRole("button", { name: "Make a 15-second TikTok ad for a product page" }),
  );
  expect((screen.getByLabelText("Message") as HTMLTextAreaElement).value).toBe(
    "https://shop.example/mug Make a 15-second TikTok ad for a product page",
  );
});

function chatTitle() {
  return document.querySelector(".chat-title")?.textContent;
}

test("the chat is titled with the open session's name, Untitled without one, or New chat before there is one", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  backend.existing("", []);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  expect(chatTitle()).toBe("New chat");

  await user.click(await screen.findByRole("button", { name: "Mug ad" }));
  expect(chatTitle()).toBe("Mug ad");
  await user.click(screen.getByRole("button", { name: "Untitled" }));
  expect(chatTitle()).toBe("Untitled");
  await user.click(screen.getByRole("button", { name: "New chat" }));
  expect(chatTitle()).toBe("New chat");
});

test.each([
  [
    "https://www.allbirds.com/products/mens-tree-runners",
    "Mens Tree Runners · allbirds.com",
    " · allbirds.com",
  ],
  ["https://müller.de/products/mug", "Mug · müller.de", " · müller.de"],
  ["http://localhost:8080/products/mug", "Mug · localhost", " · localhost"],
  ["http://[::1]:8080/products/mug", "Mug · [::1]", " · [::1]"],
  ["https://shop.example/", "shop.example", null],
  [
    "https://shop.example/products/mug · Fits the cup holder",
    "Mug · Fits the cup holder · shop.example",
    " · shop.example",
  ],
  ["Campaign · v2.0", "Campaign · v2.0", null],
])(
  "shows the session named %s with the original title parts in the chat",
  async (name, heading, site) => {
    const backend = fakeBackend();
    backend.existing(name, [["user", "Make me an ad"]]);
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    await renderApp();
    await user.click(await screen.findByRole("button", { name: heading }));
    expect(chatTitle()).toBe(heading);
    expect(document.querySelector(".chat-title-site")?.textContent ?? null).toBe(site);
  },
);

test("says so when the sessions can't be listed", async () => {
  const backend = fakeBackend();
  backend.cantListSessions();
  await renderApp();

  const told = await screen.findByRole("alert");
  expect(told.textContent).toBe("Couldn't load your chats.");
  expect(told.className).toBe("notice info app-error");
  expect(
    within(screen.getByRole("navigation", { name: "Chats" })).queryAllByRole("listitem"),
  ).toEqual([]);
});

/** The ads panel on the right, where the owner works on an ad's scenes. */
function scenesArea() {
  return screen.getByRole("region", { name: "Your ads" });
}

/** The scene bar under the ad in the panel. */
function sceneBar() {
  return within(scenesArea()).getByRole("group", { name: /scenes$/ });
}

/** The scenes on the bar, in play order. */
function scenesOnBar() {
  return within(sceneBar())
    .getAllByRole("button")
    .map((one) => one.getAttribute("aria-label"));
}

/** A scene opened in the panel by its button on the bar, pressed when it isn't open. */
function sceneCard(scene: number) {
  const button = within(sceneBar()).getByRole("button", {
    name: new RegExp(`^Scene ${scene}\\b`),
  });
  if (button.getAttribute("aria-pressed") !== "true") fireEvent.click(button);
  return within(scenesArea()).getByRole("article", { name: `Scene ${scene}` });
}

function scene(n: number, kind: Attachment["kind"], url: string): Attachment[] {
  return [{ position: 1, kind, url, scene: n }];
}

/** Opens the session called `name`, as the owner would from the sidebar. */
async function openSession(name: string) {
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await user.click(await screen.findByRole("button", { name }));
  return user;
}

async function nextPoll() {
  await act(() => vi.advanceTimersByTimeAsync(2000));
}

function adsShown() {
  return screen.queryByRole("region", { name: "Your ads" });
}

test("while the ad is made its clips land in the chat with no panel; finished, its scenes are on the bar in order", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  await openSession("Mug ad");
  await findSaid("Make me an ad for my mug");

  for (const n of [3, 1, 2]) {
    backend.agentSays("", scene(n, "video", `/media/c${n}.mp4`), {
      scene: n,
      kind: "clip",
      state: "made",
    });
  }
  await nextPoll();

  const thread = screen.getByRole("list", { name: "Conversation" });
  await waitFor(() =>
    expect(
      within(thread)
        .getAllByLabelText("Video the agent made")
        .map((clip) => clip.getAttribute("src")),
    ).toEqual(["/media/c3.mp4", "/media/c1.mp4", "/media/c2.mp4"]),
  );
  expect(adsShown()).toBeNull();
  expect(screen.getByRole("button", { name: /^Your ads/ }).getAttribute("aria-expanded")).toBe(
    "false",
  );

  backend.agentSays("Here's the ad.", [
    { position: 1, kind: "video", url: "/media/ad.mp4", scene: null },
  ]);
  await nextPoll();
  await findSaid("Here's the ad.");
  await waitFor(() => expect(adsShown()).not.toBeNull());
  expect(scenesOnBar()).toEqual(["Scene 1", "Scene 2", "Scene 3"]);
});

test("a step not made tells only its scene: the wordless notice isn't shown in the chat", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  await openSession("Mug ad");
  backend.notice("Making scene 2's clip.", "info", { scene: 2, kind: "clip", state: "started" });
  await nextPoll();
  await findSaid("Making scene 2's clip.");
  const before = conversation().length;

  backend.notice("", "info", { scene: 2, kind: "clip", state: "not_made" });
  await nextPoll();
  await nextPoll();

  expect(conversation()).toHaveLength(before);
});

test("the finished ad, the portrait and the voice make no scene: an ad without scenes has no bar", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  await openSession("Mug ad");
  backend.agentSays("Here's who will present it.", [
    { position: 1, kind: "picture", url: "/media/person.png", scene: null },
    { position: 2, kind: "sound", url: "/media/voice.mp3", scene: null },
  ]);
  backend.agentSays("Here's the ad.", [
    { position: 1, kind: "video", url: "/media/ad.mp4", scene: null },
  ]);
  await nextPoll();
  await findSaid("Here's the ad.");
  await waitFor(() => expect(adsShown()).not.toBeNull());
  expect(within(scenesArea()).queryByRole("group", { name: /scenes$/ })).toBeNull();
  expect(within(scenesArea()).queryByText(/^Tap a scene/)).toBeNull();
});

test("reopening a session shows its ads at once, built from the whole history", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  backend.agentSays("", scene(1, "video", "/media/c1-a.mp4"), {
    scene: 1,
    kind: "clip",
    state: "made",
  });
  backend.agentSays("", scene(2, "picture", "/media/p2.png"), {
    scene: 2,
    kind: "starting_picture",
    state: "made",
  });
  backend.agentSays("", scene(1, "video", "/media/c1-b.mp4"), {
    scene: 1,
    kind: "clip",
    state: "made",
  });
  backend.agentSays("Here's the ad.", [
    { position: 1, kind: "video", url: "/media/ad.mp4", scene: null },
  ]);
  backend.existing("Kettle ad", [["user", "Make me an ad for my kettle"]]);

  const user = await openSession("Mug ad");
  await waitFor(() => expect(adsShown()).not.toBeNull());
  expect(scenesOnBar()).toEqual(["Scene 1", "Scene 2"]);

  await user.click(screen.getByRole("button", { name: "Kettle ad" }));
  await findSaid("Make me an ad for my kettle");
  expect(adsShown()).toBeNull();

  await user.click(screen.getByRole("button", { name: "Mug ad" }));
  await waitFor(() => expect(adsShown()).not.toBeNull());
  expect(scenesOnBar()).toEqual(["Scene 1", "Scene 2"]);
});

/** An ad whose scenes 1 to 4 each have a clip, opened as the owner would. */
async function openFinishedAd() {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  for (const n of [1, 2, 3, 4]) {
    backend.agentSays("", scene(n, "video", `/media/c${n}.mp4`), {
      scene: n,
      kind: "clip",
      state: "made",
    });
  }
  backend.agentSays("Here's the ad.", [
    { position: 1, kind: "video", url: "/media/ad.mp4", scene: null },
  ]);
  const user = await openSession("Mug ad");
  await findSaid("Here's the ad.");
  return { backend, user };
}

function noteBox(n: number) {
  return within(sceneCard(n)).getByRole("textbox", { name: `Note for scene ${n}` });
}

/** Scene `n`'s Add, which moves its note box to the message box. */
function addButton(n: number) {
  return within(sceneCard(n)).getByRole("button", { name: "Add" });
}

/** Writes a note on scene `n` and adds it to the message box. */
async function addNote(user: ReturnType<typeof userEvent.setup>, n: number, text: string) {
  await user.type(noteBox(n), text);
  await user.click(addButton(n));
}

/** The message box's one send button. */
function sendButton() {
  return screen.getByRole("button", { name: /^Send/ });
}

/** The rows of the message box's list of scene notes. */
function noteRows() {
  const list = screen.queryByRole("list", { name: /scene notes?$/ });
  return list
    ? within(list)
        .getAllByRole("listitem")
        .map((row) => row.textContent)
    : [];
}

test("notes on two scenes go as one message, one line per note in scene order", async () => {
  const { backend, user } = await openFinishedAd();

  await addNote(user, 4, "Show the handle");
  await addNote(user, 2, "The hand just hovers, it should scrub the tile");
  await user.click(sendButton());

  // The thread shows it like any message the owner typed.
  await findSaid(
    "Scene 2: The hand just hovers, it should scrub the tile Scene 4: Show the handle",
  );
  expect(backend.sent.map((one) => one.text)).toEqual([
    "Scene 2: The hand just hovers, it should scrub the tile\nScene 4: Show the handle",
  ]);
  await waitFor(() => expect(noteRows()).toEqual([]));
  expect((noteBox(2) as HTMLTextAreaElement).value).toBe("");
  expect((noteBox(4) as HTMLTextAreaElement).value).toBe("");
});

function photoFile(name: string) {
  return new File([name], name, { type: "image/png" });
}

/** Pastes `files` into `box`, as a photo copied from elsewhere is pasted. */
function pastePhotos(box: HTMLElement, ...files: File[]) {
  fireEvent.paste(box, { clipboardData: { files, getData: () => "" } });
}

function notePhotos(n: number) {
  return within(sceneCard(n))
    .queryAllByRole("img", { name: /^Photo for scene/ })
    .map((photo) => photo.getAttribute("alt"));
}

test("a photo added to a scene's note goes with that scene, and the chat labels it with the scene", async () => {
  const { backend, user } = await openFinishedAd();

  await user.upload(within(sceneCard(2)).getByLabelText("Photos or videos for scene 2"), [
    photoFile("lid.png"),
  ]);
  expect(notePhotos(2)).toEqual(["Photo for scene 2: lid.png"]);
  await user.type(noteBox(2), "Lid on, like this");
  await user.click(addButton(2));
  // Added, the note's photos leave the note box with it.
  expect(notePhotos(2)).toEqual([]);
  await user.type(noteBox(4), "Show the handle");
  pastePhotos(noteBox(4), photoFile("handle.png"), photoFile("grip.png"));
  expect(notePhotos(4)).toEqual(["Photo for scene 4: handle.png", "Photo for scene 4: grip.png"]);
  await user.click(addButton(4));
  expect(noteRows()).toEqual(["Scene 2Lid on, like this1 photo", "Scene 4Show the handle2 photos"]);
  await user.click(sendButton());

  await findSaid("Scene 2: Lid on, like this Scene 4: Show the handle");
  expect(backend.sent).toEqual([
    {
      text: "Scene 2: Lid on, like this\nScene 4: Show the handle",
      photos: ["lid.png", "handle.png", "grip.png"],
      photo_scenes: [2, 4, 4],
    },
  ]);
  const thread = screen.getByRole("list", { name: "Conversation" });
  expect(
    within(thread)
      .getAllByAltText(/^Photo you attached/)
      .map((photo) => photo.closest("figure")?.querySelector("figcaption")?.textContent),
  ).toEqual(["Scene 2", "Scene 4", "Scene 4"]);
  // The list is empty again, photos included.
  await waitFor(() => expect(noteRows()).toEqual([]));
});

test.each(["picker", "drop"])(
  "a video added to a scene note by %s is sent with its scene",
  async (way) => {
    const { backend, user } = await openFinishedAd();
    const video = new File(["opening"], "opening.mp4", { type: "video/mp4" });
    if (way === "picker") {
      await user.upload(within(sceneCard(2)).getByLabelText("Photos or videos for scene 2"), video);
    } else {
      fireEvent.drop(noteBox(2), { dataTransfer: { files: [video] } });
    }
    await user.type(noteBox(2), "Open it with this movement{Enter}");
    pastePhotos(noteBox(4), photoFile("handle.png"));
    await addNote(user, 4, "Show this handle");
    expect(noteRows()).toEqual([
      "Scene 2Open it with this movement1 video",
      "Scene 4Show this handle1 photo",
    ]);
    await user.click(sendButton());

    await findSaid("Scene 2: Open it with this movement Scene 4: Show this handle");
    expect(backend.sent).toEqual([
      {
        text: "Scene 2: Open it with this movement\nScene 4: Show this handle",
        photos: ["handle.png"],
        photo_scenes: [4],
        videos: ["opening.mp4"],
        video_scenes: [2],
      },
    ]);
    await waitFor(() => expect(noteRows()).toEqual([]));
  },
);

test.each([
  {
    name: "wrong.txt",
    type: "text/plain",
    field: "photos",
    reason: "wrong.txt isn't a JPEG, PNG, WebP or GIF image.",
  },
  {
    name: "large.mp4",
    type: "video/mp4",
    field: "videos",
    reason: "large.mp4 is over 2 GB, the most the app takes.",
  },
])(
  "a refused scene note attachment keeps the note and shows the server's reason: $name",
  async ({ name, type, field, reason }) => {
    const { backend, user } = await openFinishedAd();
    const file = new File(["file"], name, { type });
    fireEvent.drop(noteBox(2), { dataTransfer: { files: [file] } });
    await addNote(user, 2, "Use this movement");
    backend.refuseNextSend({ [field]: [reason] });
    await user.click(sendButton());

    const form = sendButton().closest("form") as HTMLElement;
    expect((await within(form).findByRole("alert")).textContent).toBe(reason);
    expect(noteRows()).toEqual([
      `Scene 2Use this movement1 ${type.startsWith("video/") ? "video" : "photo"}`,
    ]);
  },
);

test("pasting a video into a note keeps pasting photos only", async () => {
  const { backend, user } = await openFinishedAd();
  pastePhotos(noteBox(2), new File(["video"], "movement.mp4", { type: "video/mp4" }));
  await addNote(user, 2, "Show the handle");
  await user.click(sendButton());
  await findSaid("Scene 2: Show the handle");
  expect(backend.sent).toEqual([{ text: "Scene 2: Show the handle", photos: [] }]);
});

test("a scene's notes take up to 3 photos: the photo button is off then, and videos still come in", async () => {
  const { user } = await openFinishedAd();

  await user.upload(within(sceneCard(1)).getByLabelText("Photos or videos for scene 1"), [
    photoFile("a.png"),
    photoFile("b.png"),
  ]);
  pastePhotos(noteBox(1), photoFile("c.png"), photoFile("d.png"));

  expect(notePhotos(1)).toEqual([
    "Photo for scene 1: a.png",
    "Photo for scene 1: b.png",
    "Photo for scene 1: c.png",
  ]);
  const button = () =>
    within(sceneCard(1)).getByRole("button", { name: "Add a photo or video to scene 1" });
  expect(button().hasAttribute("disabled")).toBe(true);
  expect(button().getAttribute("title")).toBe("Up to 3 photos per scene");

  // Added to the list, the three still count for the scene's next note.
  await addNote(user, 1, "These three angles");
  expect(notePhotos(1)).toEqual([]);
  expect(button().hasAttribute("disabled")).toBe(true);
  pastePhotos(noteBox(1), photoFile("e.png"));
  expect(notePhotos(1)).toEqual([]);
  fireEvent.drop(noteBox(1), {
    dataTransfer: { files: [new File(["video"], "movement.mp4", { type: "video/mp4" })] },
  });
  expect(within(sceneCard(1)).getByRole("button", { name: "Remove movement.mp4" })).toBeDefined();
});

test("two pasted screenshots with the same name are two photos", async () => {
  await openFinishedAd();
  const errors = vi.spyOn(console, "error");

  const image = (content: string) => new File([content], "image.png", { type: "image/png" });
  pastePhotos(noteBox(2), image("aaaa"));
  pastePhotos(noteBox(2), image("bbbb"));

  expect(notePhotos(2)).toEqual(["Photo for scene 2: image.png", "Photo for scene 2: image.png"]);
  // React tells two of the same key apart only by complaining.
  expect(errors).not.toHaveBeenCalled();
  errors.mockRestore();
});

test("a photo with no words in its note can't be added, and Add says what to write", async () => {
  const { user } = await openFinishedAd();

  pastePhotos(noteBox(3), photoFile("tile.png"));
  expect(addButton(3).hasAttribute("disabled")).toBe(true);
  expect(addButton(3).getAttribute("title")).toBe("Say in the note what to take from its files.");
  await user.click(addButton(3));
  fireEvent.keyDown(noteBox(3), { key: "Enter" });
  expect(noteRows()).toEqual([]);

  await user.type(noteBox(3), "This tile, not the white one");
  expect(addButton(3).hasAttribute("disabled")).toBe(false);
  await user.click(addButton(3));
  expect(noteRows()).toEqual(["Scene 3This tile, not the white one1 photo"]);
});

test("a photo taken off a scene's note isn't sent", async () => {
  const { backend, user } = await openFinishedAd();

  pastePhotos(noteBox(2), photoFile("old.png"), photoFile("new.png"));
  await user.click(within(sceneCard(2)).getByRole("button", { name: "Remove old.png" }));
  await addNote(user, 2, "Use this one");
  await user.click(sendButton());

  await findSaid("Scene 2: Use this one");
  expect(backend.sent).toEqual([
    { text: "Scene 2: Use this one", photos: ["new.png"], photo_scenes: [2] },
  ]);
});

test("pasting text into a note box pastes the text, not a photo", async () => {
  const { user } = await openFinishedAd();

  await user.click(noteBox(2));
  await user.paste("Brighter please");

  expect((noteBox(2) as HTMLTextAreaElement).value).toBe("Brighter please");
  expect(notePhotos(2)).toEqual([]);
});

test("two photos pasted into the chat box with the same name can be removed separately", async () => {
  const backend = fakeBackend();
  previewUrls();
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();

  await user.type(screen.getByLabelText("Message"), "This is my mug");
  pastePhotos(screen.getByLabelText("Message"), photoFile("front.png"));
  pastePhotos(screen.getByLabelText("Message"), photoFile("front.png"));
  expect(screen.getAllByRole("img", { name: "front.png" })).toHaveLength(2);
  await user.click(screen.getAllByRole("button", { name: "Remove front.png" })[0]);
  expect(screen.getByRole("img", { name: "front.png" }).getAttribute("src")).toBe("blob:2");
  await user.click(screen.getByRole("button", { name: "Send" }));

  await screen.findByAltText("Photo you attached (1)");
  expect(backend.sent).toEqual([{ text: "This is my mug", photos: ["front.png"] }]);
});

test("with no note in the list nothing can be sent, and spaces alone aren't a note", async () => {
  const { backend, user } = await openFinishedAd();

  expect(sendButton().hasAttribute("disabled")).toBe(true);
  await user.type(noteBox(3), "   ");
  expect(addButton(3).hasAttribute("disabled")).toBe(true);
  // Written but not added, a note isn't something to send.
  expect(sendButton().hasAttribute("disabled")).toBe(true);
  await user.click(sendButton());
  expect(backend.sent).toEqual([]);

  await user.type(noteBox(3), "Brighter");
  await user.click(addButton(3));
  expect(sendButton().hasAttribute("disabled")).toBe(false);
  expect(screen.getByRole("button", { name: "1 scene note" })).toBeDefined();
  await addNote(user, 1, "Slower");
  expect(screen.getByRole("button", { name: "2 scene notes" })).toBeDefined();
});

test("a note of several lines goes whole, its line breaks kept inside its scene's entry", async () => {
  const { backend, user } = await openFinishedAd();

  // Enter adds a note; Shift+Enter starts a new line in it.
  await addNote(
    user,
    3,
    "The cloth should move.{Shift>}{Enter}{Enter}{/Shift}And the tile should shine after.  ",
  );
  await addNote(user, 1, "  Slower");
  await user.click(sendButton());

  await waitFor(() =>
    expect(backend.sent.map((one) => one.text)).toEqual([
      "Scene 1: Slower\nScene 3: The cloth should move.\n\nAnd the tile should shine after.",
    ]),
  );
});

test("the producer's report on the notes offers no yes: the owner answers in the chat box", async () => {
  const { backend, user } = await openFinishedAd();
  await addNote(user, 2, "Scrub the tile");
  await user.click(sendButton());
  await findSaid("Scene 2: Scrub the tile");

  backend.agentSays("Scene 2's hand now scrubs the tile. That cost $0.40.");
  await nextPoll();
  await findSaid("Scene 2's hand now scrubs the tile. That cost $0.40.");

  expect(screen.queryByRole("button", { name: /^Yes/ })).toBeNull();
  expect(screen.queryByRole("group", { name: "Confirm the fix" })).toBeNull();
  expect(screen.queryByRole("group", { name: "Plan for your notes" })).toBeNull();
  // What comes next is typed like anything else.
  await user.type(screen.getByRole("textbox", { name: "Message" }), "Now a bit brighter{Enter}");
  await findSaid("Now a bit brighter");
  expect(backend.sent.map((one) => one.text)).toEqual([
    "Scene 2: Scrub the tile",
    "Now a bit brighter",
  ]);
});

/** The owner sends notes on scenes 2 and 4 and the producer says it is on them. */
async function noteScenes() {
  const ad = await openFinishedAd();
  await addNote(ad.user, 2, "Scrub the tile");
  await addNote(ad.user, 4, "Show the handle");
  await ad.user.click(sendButton());
  ad.backend.agentSays("Scene 2 scrubs the tile, scene 4 shows the handle.");
  await nextPoll();
  await findSaid("Scene 2 scrubs the tile, scene 4 shows the handle.");
  return ad;
}

/** What scene `n`, opened in the panel, says of itself: being fixed, or waiting. */
function statusOf(n: number) {
  const opened = sceneCard(n).closest(".panel-scene") as HTMLElement;
  return opened.querySelector(".panel-scene-mark.busy, .scene-status")?.textContent ?? null;
}

test("after the notes, a scene being redone says so until its new clip lands, the ad and its panel staying", async () => {
  const { backend } = await noteScenes();

  // Scene 2's clip is redone; scene 4's picture first, then its clip.
  backend.notice("Remaking scene 2's clip.", "info", { scene: 2, kind: "clip", state: "started" });
  backend.notice("Making scene 4's starting picture.", "info", {
    scene: 4,
    kind: "starting_picture",
    state: "started",
  });
  await nextPoll();
  await waitFor(() => expect(statusOf(2)).toBe("Being fixed"));
  expect(statusOf(4)).toBe("Being fixed");
  expect([statusOf(1), statusOf(3)]).toEqual([null, null]);
  expect(within(scenesArea()).getByLabelText("Your ad's video").getAttribute("src")).toBe(
    "/media/ad.mp4",
  );

  // Scene 4's new picture lands: its clip is still to be remade.
  backend.agentSays("", scene(4, "picture", "/media/p4-b.png"), {
    scene: 4,
    kind: "starting_picture",
    state: "made",
  });
  await nextPoll();
  await waitFor(() =>
    expect(
      screen
        .getAllByAltText("Picture the agent made (1)")
        .map((picture) => picture.getAttribute("src")),
    ).toContain("/media/p4-b.png"),
  );
  expect(statusOf(4)).toBe("Being fixed");
  backend.notice("Remaking scene 4's clip.", "info", { scene: 4, kind: "clip", state: "started" });
  backend.agentSays("", scene(2, "video", "/media/c2-b.mp4"), {
    scene: 2,
    kind: "clip",
    state: "made",
  });
  await nextPoll();
  await waitFor(() => expect(statusOf(2)).toBeNull());
  expect(statusOf(4)).toBe("Being fixed");

  backend.agentSays("", scene(4, "video", "/media/c4-b.mp4"), {
    scene: 4,
    kind: "clip",
    state: "made",
  });
  await nextPoll();
  await waitFor(() => expect(statusOf(4)).toBeNull());
  expect(adsShown()).not.toBeNull();
});

test("a redo that fails clears 'being remade' and says so, with the old clip kept", async () => {
  const { backend } = await noteScenes();
  backend.notice("Remaking scene 2's clip.", "info", { scene: 2, kind: "clip", state: "started" });
  backend.notice("Making scene 4's starting picture.", "info", {
    scene: 4,
    kind: "starting_picture",
    state: "started",
  });
  await nextPoll();
  await waitFor(() => expect(statusOf(2)).toBe("Being fixed"));

  // Scene 2's clip fails; scene 4's new picture lands, then its clip fails.
  backend.notice("Scene 2's clip couldn't be made.", "problem", {
    scene: 2,
    kind: "clip",
    state: "not_made",
  });
  backend.agentSays("", scene(4, "picture", "/media/p4-b.png"), {
    scene: 4,
    kind: "starting_picture",
    state: "made",
  });
  backend.notice("Remaking scene 4's clip.", "info", { scene: 4, kind: "clip", state: "started" });
  backend.notice("Scene 4's clip couldn't be made.", "problem", {
    scene: 4,
    kind: "clip",
    state: "not_made",
  });
  await nextPoll();
  // Nothing is being made: no scene of the ad is being fixed.
  await waitFor(() => expect(statusOf(2)).toBeNull());
  expect(within(scenesArea()).queryByText("Being fixed")).toBeNull();
});

test("reopening mid-way rebuilds the scenes being remade", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  for (const n of [1, 2]) {
    backend.agentSays("", scene(n, "video", `/media/c${n}.mp4`), {
      scene: n,
      kind: "clip",
      state: "made",
    });
  }
  backend.agentSays("Here's the ad.", [
    { position: 1, kind: "video", url: "/media/ad.mp4", scene: null },
  ]);
  backend.existing("Kettle ad", [["user", "Make me an ad for my kettle"]]);
  const mug = backend.sessionNamed("Mug ad");
  backend.say(mug, "user", "Scene 2: Scrub the tile");
  backend.say(mug, "agent", "I'll make the hand scrub the tile.");

  const user = await openSession("Mug ad");
  await findSaid("I'll make the hand scrub the tile.");
  backend.say(mug, "notice", "Remaking scene 2's clip.", {
    scene: 2,
    kind: "clip",
    state: "started",
  });
  await user.click(screen.getByRole("button", { name: "Kettle ad" }));
  await findSaid("Make me an ad for my kettle");
  await user.click(screen.getByRole("button", { name: "Mug ad" }));

  await waitFor(() => expect(statusOf(2)).toBe("Being fixed"));
  expect(statusOf(1)).toBeNull();
});

test("a clip that lands while the owner writes on its scene keeps the note and the cursor", async () => {
  const { backend, user } = await openFinishedAd();
  await user.type(noteBox(2), "Scrub");

  backend.agentSays("", scene(2, "video", "/media/c2-b.mp4"), {
    scene: 2,
    kind: "clip",
    state: "made",
  });
  await nextPoll();
  await nextPoll();
  expect(document.activeElement).toBe(noteBox(2));
  await user.keyboard(" the tile");

  expect((noteBox(2) as HTMLTextAreaElement).value).toBe("Scrub the tile");
});

test("a new picture whose clip isn't being made says it's waiting, without claiming work", async () => {
  const { backend } = await noteScenes();
  backend.notice("Remaking scene 2's starting picture.", "info", {
    scene: 2,
    kind: "starting_picture",
    state: "started",
  });
  backend.agentSays("", scene(2, "picture", "/media/p2-b.png"), {
    scene: 2,
    kind: "starting_picture",
    state: "made",
  });
  // The run stops before scene 2's clip starts: nothing is running any more.
  backend.notice("Scene 3's picture kept failing its check.", "problem");
  await nextPoll();
  // Nothing is being made: the scene isn't being fixed, and the opened scene says it waits,
  // beside the new picture.
  await waitFor(() => expect(statusOf(2)).toBe("Waiting to finish"));
  expect(within(scenesArea()).queryByText("Being fixed")).toBeNull();
  expect(sceneCard(2).classList.contains("busy")).toBe(false);
  expect(within(sceneCard(2)).getByAltText("Scene 2's new starting picture")).toBeDefined();

  backend.notice("Remaking scene 2's clip.", "info", { scene: 2, kind: "clip", state: "started" });
  await nextPoll();
  await waitFor(() => expect(statusOf(2)).toBe("Being fixed"));
});

test("a failed fix check fills its scene's note box with the reason, ready to send or change", async () => {
  const { backend, user } = await openFinishedAd();
  const reason = "The mug's handle still faces away from the camera.";

  backend.suggestNote(
    `Scene 2's new starting picture may not have your change: ${reason}`,
    [
      { position: 1, kind: "picture", url: "/media/old.png", scene: null },
      { position: 2, kind: "picture", url: "/media/new.png", scene: null },
    ],
    2,
    reason,
  );

  await nextPoll();
  await waitFor(() => expect((noteBox(2) as HTMLTextAreaElement).value).toBe(reason));
  // The notice shows the old picture and the new one.
  const notice = screen.getByText(/may not have your change/).closest("li") as HTMLElement;
  expect(
    within(notice)
      .getAllByRole("img")
      .map((shown) => shown.getAttribute("src")),
  ).toEqual(["/media/old.png", "/media/new.png"]);
  expect((noteBox(1) as HTMLTextAreaElement).value).toBe("");
  // Waiting in its box, the suggestion isn't in the list until the owner adds it.
  expect(noteRows()).toEqual([]);

  await addNote(user, 2, " Turn it round.");
  await user.click(sendButton());
  await waitFor(() =>
    expect(backend.sent.map((one) => one.text)).toEqual([`Scene 2: ${reason} Turn it round.`]),
  );
  // Answered, the suggestion fills the box no more.
  await findSaid(`Scene 2: ${reason} Turn it round.`);
  await nextPoll();
  expect((noteBox(2) as HTMLTextAreaElement).value).toBe("");
});

test("the owner can clear a suggested note and add nothing for that scene", async () => {
  const { backend, user } = await openFinishedAd();
  backend.suggestNote(
    "Scene 3's new clip may not have your change: still hovers",
    [],
    3,
    "still hovers",
  );
  await nextPoll();
  await waitFor(() => expect((noteBox(3) as HTMLTextAreaElement).value).toBe("still hovers"));

  await user.clear(noteBox(3));

  expect((noteBox(3) as HTMLTextAreaElement).value).toBe("");
  expect(addButton(3).hasAttribute("disabled")).toBe(true);
  expect(sendButton().hasAttribute("disabled")).toBe(true);
});

test("a newer failed check fills a box the owner cleared for an earlier one", async () => {
  const { backend, user } = await openFinishedAd();
  backend.suggestNote("Scene 2's new starting picture may not have your change: a", [], 2, "a");
  await nextPoll();
  await waitFor(() => expect((noteBox(2) as HTMLTextAreaElement).value).toBe("a"));
  await user.clear(noteBox(2));

  // The owner answers in the chat, not the cards; the next fix fails its check too.
  await user.type(screen.getByRole("textbox", { name: "Message" }), "Go ahead{Enter}");
  await findSaid("Go ahead");
  backend.suggestNote("Scene 2's new starting picture may not have your change: b", [], 2, "b");
  await nextPoll();

  await waitFor(() => expect((noteBox(2) as HTMLTextAreaElement).value).toBe("b"));
});

type Backend = ReturnType<typeof fakeBackend>;

test.each([
  {
    why: "about what was written",
    reason: "Ensure this field has no more than 10000 characters.",
    refuse: (backend: Backend) =>
      backend.refuseNextSend({ text: ["Ensure this field has no more than 10000 characters."] }),
  },
  {
    why: "because another ad is being made",
    reason: "Another ad is being made right now. Please try again once it's finished.",
    refuse: (backend: Backend) =>
      backend.refuseNextSendAsBusy(
        "Another ad is being made right now. Please try again once it's finished.",
      ),
  },
])(
  "notes the server refused $why stay in the list and marked, with the reason, to send again",
  async ({ reason, refuse }) => {
    const { backend, user } = await openFinishedAd();
    refuse(backend);

    await addNote(user, 2, "Scrub the tile");
    await user.click(sendButton());

    const told = await screen.findByText(reason);
    expect(told.getAttribute("role")).toBe("alert");
    expect(told.closest("form")).toBe(sendButton().closest("form"));
    expect(backend.sent).toEqual([]);
    expect(noteRows()).toEqual(["Scene 2Scrub the tile"]);
    expect(
      within(sceneBar())
        .getByRole("button", { name: /^Scene 2\b/ })
        .classList.contains("noted"),
    ).toBe(true);
    expect(sendButton().hasAttribute("disabled")).toBe(false);

    await user.click(sendButton());
    await findSaid("Scene 2: Scrub the tile");
    expect(backend.sent.map((one) => one.text)).toEqual(["Scene 2: Scrub the tile"]);
    expect(screen.queryByText(reason)).toBeNull();
    await waitFor(() => expect(noteRows()).toEqual([]));
  },
);

function postsTo(backend: Backend, session: string) {
  return backend.requests.filter(
    (request) => request === `POST /api/sessions/${session}/messages/`,
  );
}

test("the send button is off while the notes are on their way, so a second tap sends nothing", async () => {
  const { backend, user } = await openFinishedAd();
  await addNote(user, 2, "Scrub the tile");

  const release = backend.holdSends();
  await user.click(sendButton());
  expect(sendButton().hasAttribute("disabled")).toBe(true);
  await user.click(sendButton());
  expect(postsTo(backend, "session-1")).toHaveLength(1);

  release();
  await findSaid("Scene 2: Scrub the tile");
  await waitFor(() => expect(noteRows()).toEqual([]));
  expect(backend.sent.map((one) => one.text)).toEqual(["Scene 2: Scrub the tile"]);
  // Sent, the message box takes the next notes.
  await addNote(user, 4, "Show the handle");
  expect(sendButton().hasAttribute("disabled")).toBe(false);
});

test("opening another scene under the ad keeps the note being written", async () => {
  const { user } = await openFinishedAd();
  await user.type(noteBox(2), "Scrub the tile");

  await user.click(within(scenesArea()).getByRole("button", { name: /^Scene 3\b/ }));
  expect(within(scenesArea()).queryByRole("textbox", { name: "Note for scene 2" })).toBeNull();

  expect((noteBox(2) as HTMLTextAreaElement).value).toBe("Scrub the tile");
  expect(noteRows()).toEqual([]);
});

test("a scene whose new picture failed its check waits for the owner while another scene is still being made", async () => {
  const { backend } = await noteScenes();
  backend.notice("Remaking scene 2's starting picture.", "info", {
    scene: 2,
    kind: "starting_picture",
    state: "started",
  });
  backend.agentSays("", scene(2, "picture", "/media/p2-b.png"), {
    scene: 2,
    kind: "starting_picture",
    state: "made",
  });
  backend.notice("Remaking scene 4's clip.", "info", { scene: 4, kind: "clip", state: "started" });
  backend.suggestNote(
    "Scene 2's new starting picture may not have your change: still hovers",
    [],
    2,
    "still hovers",
  );
  await nextPoll();

  await waitFor(() => expect(statusOf(2)).toBe("Waiting to finish"));
  expect(sceneCard(2).classList.contains("busy")).toBe(false);
  expect(statusOf(4)).toBe("Being fixed");
  expect(sceneCard(4).classList.contains("busy")).toBe(true);
  expect((noteBox(2) as HTMLTextAreaElement).value).toBe("still hovers");
});

test("a scene with only a picture says it is being fixed when its picture starts again", async () => {
  const { backend } = await openFinishedAd();
  backend.agentSays("", scene(5, "picture", "/media/p5.png"), {
    scene: 5,
    kind: "starting_picture",
    state: "made",
  });
  await nextPoll();
  await waitFor(() =>
    expect(within(scenesArea()).getByRole("button", { name: /^Scene 5\b/ })).toBeDefined(),
  );

  backend.notice("Remaking scene 5's starting picture.", "info", {
    scene: 5,
    kind: "starting_picture",
    state: "started",
  });
  await nextPoll();
  await waitFor(() => expect(statusOf(5)).toBe("Being fixed"));
  expect(sceneCard(5).classList.contains("busy")).toBe(true);
  expect(
    (sceneCard(5).closest(".panel-scene") as HTMLElement).querySelector("img")?.getAttribute("src"),
  ).toBe("/media/p5.png");
});

test("a failed clip check shows both clips in its notice, and fills the scene's note", async () => {
  const { backend } = await openFinishedAd();
  backend.agentSays("", scene(3, "video", "/media/c3-b.mp4"), {
    scene: 3,
    kind: "clip",
    state: "made",
  });
  backend.suggestNote(
    "Scene 3's new clip may not have your change: the hand still hovers",
    [
      { position: 1, kind: "video", url: "/media/old.mp4", scene: null },
      { position: 2, kind: "video", url: "/media/new.mp4", scene: null },
    ],
    3,
    "the hand still hovers",
  );
  await nextPoll();

  const notice = (await screen.findByText(/may not have your change/)).closest("li") as HTMLElement;
  expect(
    within(notice)
      .getAllByLabelText("Video the agent made")
      .map((shown) => shown.getAttribute("src")),
  ).toEqual(["/media/old.mp4", "/media/new.mp4"]);
  expect((noteBox(3) as HTMLTextAreaElement).value).toBe("the hand still hovers");
});

// --- Every try of a clip the judge failed every try of (#180) ------------------------------

function threeTries(inAd: number | null = 11): NonNullable<Message["tries"]> {
  return {
    scene: 2,
    in_ad: inAd,
    on_offer: inAd !== null,
    picked: null,
    reason: "",
    clips: [
      { clip: 11, name: "First clip", version: "v1", url: "/media/t1.mp4", problem: "It floats." },
      { clip: 12, name: "Try 1", version: "v2", url: "/media/t2.mp4", problem: "It spins." },
      { clip: 13, name: "Try 2", version: "v3", url: "/media/t3.mp4", problem: "It flips." },
    ],
  };
}

/** The tries of a scene the app gave up on: none in the ad, every one on offer. */
function givenUp(): NonNullable<Message["tries"]> {
  return { ...threeTries(null), on_offer: true, picked: 12, reason: "Each try spins the mug." };
}

function triesShown() {
  return screen.getByRole("group", { name: "Every try at scene 2's clip" });
}

function aTry(name: string) {
  return within(triesShown()).getByRole("listitem", { name });
}

async function showTheTries(tries = threeTries()) {
  const ad = await openFinishedAd();
  ad.backend.showTries(tries);
  await nextPoll();
  await waitFor(() => triesShown());
  return ad;
}

test("every try is shown with what the judge saw and the app's pick, and is picked on the card", async () => {
  await showTheTries(givenUp());

  const tries = within(triesShown()).getAllByRole("listitem");
  expect(tries.map((one) => one.getAttribute("aria-label"))).toEqual([
    "First clip",
    "Try 1",
    "Try 2",
  ]);
  expect(within(tries[0]).getByLabelText("Scene 2, First clip").getAttribute("src")).toBe(
    "/media/t1.mp4",
  );
  expect(tries[0].textContent).toContain("The judge saw: It floats.");
  expect(triesShown().textContent).toContain("Why it stopped trying: Each try spins the mug.");
  expect(aTry("Try 1").textContent).toContain("App's pick");
  expect(aTry("First clip").textContent).not.toContain("App's pick");
  // Each try can be watched full screen and marked here. Picking a try still happens on the
  // scene's card.
  expect(
    within(triesShown())
      .getAllByRole("button")
      .map((button) => button.getAttribute("aria-label")),
  ).toEqual([
    "Watch Scene 2, First clip full screen",
    "Mark a fix on First clip",
    "Watch Scene 2, Try 1 full screen",
    "Mark a fix on Try 1",
    "Watch Scene 2, Try 2 full screen",
    "Mark a fix on Try 2",
  ]);
});

// --- The clip version picker on the scene cards ---------------------------------------------

function version(number: number, more: Partial<CardVersion> = {}): CardVersion {
  return {
    number,
    label: `v${number}`,
    url: `/media/c2-v${number}.mp4`,
    picture: `/media/p2-v${number}.png`,
    verdict: "fail",
    problem: `Problem ${number}.`,
    in_ad: false,
    free: true,
    ...more,
  };
}

/** A finished ad whose scene 2 has `versions`, its card showing them. */
async function openScene2(versions: CardVersion[]) {
  const ad = await openFinishedAd();
  ad.backend.sceneVersions(2, versions);
  ad.backend.agentSays("One moment.");
  await nextPoll();
  return ad;
}

function strip() {
  return within(sceneCard(2)).getByRole("list", { name: "Scene 2's clips" });
}

function thumb(name: RegExp) {
  return within(strip()).getByRole("button", { name });
}

/** The clip scene 2's opened row plays: only a version being previewed. The one in the ad
 * plays in the ad above, so the row then has no player. */
function playing() {
  return sceneCard(2).querySelector(".scene-media video")?.getAttribute("src") ?? null;
}

test("a card shows every clip in a strip with what the check said, the one in the ad marked", async () => {
  await openScene2([
    version(1),
    version(2, { verdict: "pass", problem: "", label: "v2 black toilet" }),
    version(3, { verdict: "not_checked", problem: "", in_ad: true, free: false }),
  ]);

  await waitFor(() => strip());
  expect(
    within(strip())
      .getAllByRole("button")
      .map((one) => one.getAttribute("aria-label")),
  ).toEqual(["v1, failed the check", "v2, passed the check", "v3, not checked, in the ad"]);
  expect(thumb(/^v3/).classList.contains("in-final")).toBe(true);
  // The one in the ad plays in the ad itself, not again in the row.
  expect(playing()).toBeNull();
  // One passed, so the owner isn't asked to pick.
  expect(within(sceneCard(2)).queryByText(/No version passed/)).toBeNull();
});

test("a tap previews a clip with what the check saw, Back returns to the one in the ad", async () => {
  const { user } = await openScene2([version(1), version(2, { in_ad: true, free: false })]);
  await waitFor(() => strip());

  await user.click(thumb(/^v1/));

  expect(playing()).toBe("/media/c2-v1.mp4");
  const preview = within(sceneCard(2)).getByRole("group", { name: "Previewing v1" });
  expect(preview.textContent).toContain("Failed the check: Problem 1.");
  expect(within(sceneCard(2)).getByText("Previewing v1")).toBeDefined();
  expect(thumb(/^v1/).getAttribute("aria-pressed")).toBe("true");

  await user.click(within(preview).getByRole("button", { name: "Back" }));

  expect(playing()).toBeNull();
  expect(within(sceneCard(2)).queryByRole("group", { name: /Previewing/ })).toBeNull();
});

test("Use this in the ad swaps the previewed clip in, and Undo swaps the one before back", async () => {
  const { backend, user } = await openScene2([
    version(1),
    version(2, { in_ad: true, free: false }),
  ]);
  await waitFor(() => strip());
  await user.click(thumb(/^v1/));

  await user.click(within(sceneCard(2)).getByRole("button", { name: "Use this in the ad" }));

  await within(sceneCard(2)).findByText("v1 is in the ad now");
  expect(backend.used).toEqual([{ scene: 2, version: 1 }]);
  expect(playing()).toBeNull();
  expect(thumb(/^v1/).getAttribute("aria-label")).toBe("v1, failed the check, in the ad");

  await user.click(within(sceneCard(2)).getByRole("button", { name: "Undo" }));

  await waitFor(() =>
    expect(thumb(/^v2/).getAttribute("aria-label")).toBe("v2, failed the check, in the ad"),
  );
  expect(backend.used).toEqual([
    { scene: 2, version: 1 },
    { scene: 2, version: 2 },
  ]);
  expect(within(sceneCard(2)).queryByText(/is in the ad now/)).toBeNull();
});

test("when no clip passed the check, the card asks for the best one in amber", async () => {
  await openScene2([version(1), version(2, { in_ad: true, free: false })]);

  const asked = await within(sceneCard(2)).findByRole("note");
  expect(asked.textContent).toBe("No version passed the check. Pick the best one.");
  expect(asked.classList.contains("scene-none-passed")).toBe(true);
});

test("version previews show the words and action that will return", async () => {
  const { user } = await openScene2([
    version(1, { line: "Tea stays warm.", shows: "Tea pours into the mug." }),
    version(2, {
      in_ad: true,
      free: false,
      line: "A mug for every day.",
      shows: "The mug stands on a shelf.",
    }),
  ]);
  await user.click(thumb(/^v1/));
  const preview = within(sceneCard(2)).getByRole("group", { name: "Previewing v1" });
  expect(preview.textContent).toContain("Tea stays warm.");
  expect(preview.textContent).toContain("Tea pours into the mug.");
  expect(within(preview).getByRole("button", { name: "Use this in the ad" })).toBeTruthy();
});

test("an old voice version explains its refilm cost and offers a note", async () => {
  const { user } = await openScene2([
    version(1, { free: false, refilm: "Made with the old voice. Refilm for about $0.60?" }),
    version(2, { in_ad: true, free: false }),
  ]);
  await waitFor(() => strip());

  const old = thumb(/^v1/);
  expect(old.getAttribute("aria-label")).toBe("v1, failed the check, needs refilming");
  expect(old.classList.contains("old")).toBe(true);
  expect(old.textContent).toContain("Needs refilm");

  await user.click(old);

  const preview = within(sceneCard(2)).getByRole("group", { name: "Previewing v1" });
  expect(preview.textContent).toContain("Made with the old voice. Refilm for about $0.60?");
  expect(within(preview).queryByRole("button", { name: "Use this in the ad" })).toBeNull();
  await user.click(within(preview).getByRole("button", { name: "Ask to refilm this version" }));
  expect(noteRows()).toEqual(["Scene 2Please refilm v1 of scene 2."]);
});

test("a refused swap says why on the card and the clip stays on preview", async () => {
  const { backend, user } = await openScene2([
    version(1),
    version(2, { in_ad: true, free: false }),
  ]);
  await waitFor(() => strip());
  await user.click(thumb(/^v1/));
  backend.refuseNextUse(
    "Scene 2's picture or clip is being made right now. Try again once it's ready.",
  );

  await user.click(within(sceneCard(2)).getByRole("button", { name: "Use this in the ad" }));

  const told = await within(sceneCard(2)).findByRole("alert");
  expect(told.textContent).toBe(
    "Scene 2's picture or clip is being made right now. Try again once it's ready.",
  );
  expect(playing()).toBe("/media/c2-v1.mp4");
});

test("a swap on its way can't be sent twice", async () => {
  const { backend, user } = await openScene2([
    version(1),
    version(2, { in_ad: true, free: false }),
  ]);
  await waitFor(() => strip());
  await user.click(thumb(/^v1/));
  const release = backend.holdUses();

  await user.click(within(sceneCard(2)).getByRole("button", { name: "Use this in the ad" }));
  const button = within(sceneCard(2)).getByRole("button", { name: "Putting it in…" });
  expect(button.hasAttribute("disabled")).toBe(true);
  await user.click(button);
  release();

  await within(sceneCard(2)).findByText("v1 is in the ad now");
  expect(backend.used).toHaveLength(1);
});

test("a clip can't be put in the ad while the scene's clip is being made", async () => {
  const { backend, user } = await openScene2([
    version(1),
    version(2, { in_ad: true, free: false }),
  ]);
  await waitFor(() => strip());
  backend.notice("Remaking scene 2's clip.", "info", { scene: 2, kind: "clip", state: "started" });
  await nextPoll();
  await waitFor(() => expect(statusOf(2)).toBe("Being fixed"));

  await user.click(thumb(/^v1/));

  const button = within(sceneCard(2)).getByRole("button", { name: "Use this in the ad" });
  expect(button.hasAttribute("disabled")).toBe(true);
  expect(button.getAttribute("title")).toBe("Wait until the new clip is made.");
});

test("a swap when no clip was in the ad says so, with nothing to undo", async () => {
  const { backend, user } = await openScene2([version(1), version(2)]);
  await waitFor(() => strip());
  await user.click(thumb(/^v1/));

  await user.click(within(sceneCard(2)).getByRole("button", { name: "Use this in the ad" }));

  await within(sceneCard(2)).findByText("v1 is in the ad now");
  expect(backend.used).toEqual([{ scene: 2, version: 1 }]);
  expect(within(sceneCard(2)).queryByRole("button", { name: "Undo" })).toBeNull();
});

test("a scene with one clip has no strip", async () => {
  await openScene2([version(1, { in_ad: true, free: false, verdict: "pass", problem: "" })]);
  await nextPoll();

  expect(within(sceneCard(2)).queryByRole("list", { name: "Scene 2's clips" })).toBeNull();
  // One version is no version to tell apart: the card names none.
  expect(within(sceneCard(2)).queryByText("v1")).toBeNull();
});

test("the pause button stops the producer until the owner writes, and is offered again then", async () => {
  const backend = fakeBackend();
  const mug = backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  backend.setWorking(mug, true);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await user.click(await screen.findByRole("button", { name: "Mug ad" }));
  await findSaid("Make me an ad for my mug");
  // A scene is still being made as the owner presses Pause.
  backend.notice("Making scene 1's clip.", "info", { scene: 1, kind: "clip", state: "started" });
  await act(() => vi.advanceTimersByTimeAsync(2000));
  expect(screen.getByRole("group", { name: "The agent's turn" })).toBeDefined();

  await user.click(await screen.findByRole("button", { name: "Pause" }));

  // Paused at once: no working sign, though the scene is still being made, and nothing to
  // press again. The chat's paused line is code's; the producer says nothing of its own.
  expect(screen.queryByRole("group", { name: "The agent's turn" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Pause" })).toBeNull();
  expect(backend.requests).toContain("POST /api/sessions/session-1/pause/");
  await act(() => vi.advanceTimersByTimeAsync(2000));
  await findSaid("Paused. Nothing new is started until you write.");
  expect(screen.queryByRole("group", { name: "The agent's turn" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Pause" })).toBeNull();
  expect(screen.getByRole("button", { name: "Send" })).toBeDefined();

  // The owner's message ends the pause: the producer works again, and can be paused again.
  await user.type(screen.getByLabelText("Message"), "Only make scene 2");
  await user.click(screen.getByRole("button", { name: "Send" }));
  await findSaid("Only make scene 2");
  expect(await screen.findByRole("button", { name: "Pause" })).toBeDefined();
});

/** Opens the ⋯ menu on the session list row of the chat named so, and returns the row. */
async function openRowMenu(user: ReturnType<typeof userEvent.setup>, name: string) {
  const row = (await screen.findByRole("button", { name })).closest("li")!;
  await user.hover(row);
  await user.click(within(row).getByRole("button", { name: "Chat options" }));
  return row;
}

test("a chat's row has one ⋯ button and no copy icon or pencil; its menu offers Duplicate", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await user.click(await screen.findByRole("button", { name: "Mug ad" }));
  await findSaid("Make me an ad for my mug");

  const row = await openRowMenu(user, "Mug ad");
  expect(
    within(row)
      .getAllByRole("button")
      .map((b) => b.getAttribute("aria-label")),
  ).toEqual([null, "Chat options"]);
  expect(screen.queryByRole("button", { name: "Make a copy" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Rename" })).toBeNull();
  await waitFor(() =>
    expect(
      within(screen.getByRole("menu"))
        .getAllByRole("menuitem")
        .map((item) => item.textContent),
    ).toEqual(["Rename", "Duplicate", "Delete"]),
  );
});

test("a new chat with nothing said has nothing to copy", async () => {
  fakeBackend();
  await renderApp();
  await screen.findByRole("heading", { name: "What are we making today?" });

  expect(screen.queryByRole("button", { name: "Make a copy" })).toBeNull();
  expect(screen.queryByRole("menuitem", { name: "Duplicate" })).toBeNull();
});

test("Duplicate asks nothing, shows it is working, and opens the copy below its original", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [
    ["user", "Make me an ad for my mug"],
    ["agent", "Here's your mug ad."],
  ]);
  backend.existing("Kettle ad", [["user", "Make me an ad for my kettle"]]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await user.click(await screen.findByRole("button", { name: "Kettle ad" }));
  await findSaid("Make me an ad for my kettle");

  const original = await openRowMenu(user, "Mug ad");
  const release = backend.holdCopies();
  await user.click(await screen.findByRole("menuitem", { name: "Duplicate" }));
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByText(/Make a copy of this chat/)).toBeNull();
  expect(backend.requests).toContain("POST /api/sessions/session-1/copy/");
  expect(within(original).getByRole("img", { name: "Duplicating" })).toBeDefined();
  // Pressed again while the copy is made, the entry does nothing.
  await user.click(within(original).getByRole("button", { name: "Chat options" }));
  const again = screen.getByRole("menuitem", { name: "Duplicate" });
  expect(again.getAttribute("aria-disabled")).toBe("true");
  await user.click(again);
  await user.keyboard("{Escape}");
  expect(document.querySelector(".chat-title")?.textContent).toBe("Kettle ad");
  release();

  await waitFor(() => expect(sessionNames()).toEqual(["Kettle ad", "Mug ad", "Copy of Mug ad"]));
  expect(backend.requests.filter((r) => r.endsWith("/copy/"))).toHaveLength(1);
  expect(within(original).queryByRole("img", { name: "Duplicating" })).toBeNull();
  expect(document.querySelector(".chat-title")?.textContent).toBe("Copy of Mug ad");
  expect(screen.getByRole("status").textContent).toContain("This is a copy of “Mug ad”");
  await findSaid("Here's your mug ad.");
  await user.type(screen.getByLabelText("Message"), "Change only the copy");
  await user.click(screen.getByRole("button", { name: "Send" }));
  await findSaid("Change only the copy");

  await user.click(screen.getByRole("button", { name: "Mug ad" }));
  await findSaid("Here's your mug ad.");
  expect(conversation()).toEqual(["You: Make me an ad for my mug", "Agent: Here's your mug ad."]);
  expect(screen.queryByRole("status")).toBeNull();
  expect(document.querySelector(".chat-title")?.textContent).toBe("Mug ad");
});

test("the menu only offers Duplicate for chats with messages, even when their names suggest otherwise", async () => {
  const backend = fakeBackend();
  backend.existing("Named but empty", []);
  backend.existing("", [["agent", "Send a product link when you're ready."]]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await openRowMenu(user, "Named but empty");
  await waitFor(() =>
    expect(backend.requests).toContain(
      "GET /api/sessions/session-1/messages/?after=0&picture_progress=1",
    ),
  );
  expect(screen.queryByRole("menuitem", { name: "Duplicate" })).toBeNull();
  await user.keyboard("{Escape}");

  await openRowMenu(user, "Untitled");
  expect(await screen.findByRole("menuitem", { name: "Duplicate" })).toBeDefined();
});

test("duplicating an older chat keeps the copy in its source's day group", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me a mug ad"]]);
  backend.sessionNamed("Mug ad").created_at = "2026-09-19T10:00:00Z";
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"], shouldAdvanceTime: true });
  vi.setSystemTime(new Date(NOW));
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await openRowMenu(user, "Mug ad");
  await user.click(await screen.findByRole("menuitem", { name: "Duplicate" }));

  await findSaid("Make me a mug ad");
  expect(sessionNames()).toEqual(["Mug ad", "Copy of Mug ad"]);
  expect(screen.getByRole("button", { name: "Copy of Mug ad" }).closest("ul")).toBe(
    screen.getByRole("button", { name: "Mug ad" }).closest("ul"),
  );
});

test("a refused Duplicate shows the server's reason in the session list and changes nothing", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me a mug ad"]]);
  backend.existing("Kettle ad", [["user", "Make me a kettle ad"]]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await user.click(await screen.findByRole("button", { name: "Kettle ad" }));
  await findSaid("Make me a kettle ad");
  const original = await openRowMenu(user, "Mug ad");
  backend.refuseNextCopy("This chat is still working on the ad. Make a copy once it has finished.");
  await user.click(await screen.findByRole("menuitem", { name: "Duplicate" }));

  const list = within(screen.getByRole("navigation", { name: "Chats" }));
  expect((await list.findByRole("alert")).textContent).toBe(
    "This chat is still working on the ad. Make a copy once it has finished.",
  );
  expect(within(original).queryByRole("img", { name: "Duplicating" })).toBeNull();
  expect(sessionNames()).toEqual(["Kettle ad", "Mug ad"]);
  expect(document.querySelector(".chat-title")?.textContent).toBe("Kettle ad");
  expect(conversation()).toEqual(["You: Make me a kettle ad"]);
  await user.click(screen.getByRole("button", { name: "Mug ad" }));
  await findSaid("Make me a mug ad");
  expect(conversation()).toEqual(["You: Make me a mug ad"]);
});

test("a chat can be duplicated by keyboard from its row's ⋯ button", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me a mug ad"]]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await screen.findByRole("button", { name: "Mug ad" });
  // Hide chats, New chat, New folder, then the chat and its ⋯ button.
  for (let i = 0; i < 5; i++) await user.tab();
  const row = screen.getByRole("button", { name: "Mug ad" }).closest("li")!;
  expect(document.activeElement).toBe(within(row).getByRole("button", { name: "Chat options" }));
  await user.keyboard("{Enter}");
  await screen.findByRole("menuitem", { name: "Duplicate" });
  expect(document.activeElement?.textContent).toBe("Rename");
  await user.keyboard("{ArrowDown}");
  expect(document.activeElement?.textContent).toBe("Duplicate");
  await user.keyboard("{Enter}");

  await findSaid("Make me a mug ad");
  expect(document.querySelector(".chat-title")?.textContent).toBe("Copy of Mug ad");
});

test("on a phone a chat can be duplicated inside its folder without hovering or opening it first", async () => {
  const backend = fakeBackend();
  const folder = backend.folder("Round 1");
  backend.existing("Mug ad", [["user", "Make me a mug ad"]], folder);
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query === "(hover: none)" || query.includes("max-width"),
  }));
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  await renderApp();
  await user.click(screen.getByRole("button", { name: "Show chats" }));
  await user.click(await screen.findByRole("button", { name: "Round 1, 1 chat" }));
  const row = screen.getByRole("button", { name: "Mug ad" }).closest("li")!;
  await user.click(within(row).getByRole("button", { name: "Chat options" }));
  await user.click(await screen.findByRole("menuitem", { name: "Duplicate" }));

  await findSaid("Make me a mug ad");
  expect(document.querySelector(".chat-title")?.textContent).toBe("Copy of Mug ad");
  expect(screen.getByRole("status").textContent).toContain("This is a copy of “Mug ad”");
  expect(document.querySelector(".app")?.classList.contains("sidebar-closed")).toBe(true);
  await user.click(screen.getByRole("button", { name: "Show chats" }));
  const members = within(screen.getByRole("list", { name: "Round 1" }));
  expect(
    members.getAllByRole("listitem").map((item) => item.querySelector("button")?.textContent),
  ).toEqual(["Mug ad", "Copy of Mug ad"]);
  expect(screen.getByRole("button", { name: "Round 1, 2 chats" })).toBeDefined();
});

test("a single clip the owner can still choose or refilm shows the strip", async () => {
  await openScene2([version(1, { free: false, refilm: "Refilm it." })]);

  await waitFor(() => strip());
  expect(thumb(/^v1/)).toBeDefined();
});

test("a single free clip not in the ad shows the strip", async () => {
  await openScene2([version(1)]);

  await waitFor(() => strip());
  expect(thumb(/^v1/)).toBeDefined();
});

test("a single clip already in the ad shows no strip", async () => {
  await openScene2([version(1, { in_ad: true, free: false, verdict: "pass", problem: "" })]);

  await waitFor(() => expect(sceneCard(2)).toBeDefined());
  expect(within(sceneCard(2)).queryByRole("list", { name: "Scene 2's clips" })).toBeNull();
});
