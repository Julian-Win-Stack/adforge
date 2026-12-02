import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";
import type { Attachment, CardVersion, Folder, Message, SceneStep, Session } from "./api";

const NOW = "2026-09-20T10:00:00Z";

type StoredSession = Session & { messages: Message[] };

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

  const summary = ({ id, name, created_at, folder }: StoredSession): Session => ({
    id,
    name,
    created_at,
    folder,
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
    const session = { id: `session-${sessions.length + 1}`, name, created_at: NOW, messages: [] };
    sessions.unshift(session);
    return session;
  }

  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    requests.push(`${method} ${url}`);

    if (url === "/api/folders/" && method === "GET") return Response.json(folders);

    if (url === "/api/sessions/") {
      if (method === "POST") return Response.json(summary(start()), { status: 201 });
      if (listingFails) throw new TypeError("Failed to fetch");
      return Response.json(sessions.map(summary));
    }

    const messages = url.match(/^\/api\/sessions\/([\w-]+)\/messages\/(?:\?after=(\d+))?$/);
    if (messages) {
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
      const after = Number(messages[2] ?? 0);
      return Response.json(
        session.messages.filter((message) => message.seq > after),
        // As chat/api.py says whether the pause holds, with every poll.
        { headers: { "X-Session-Paused": session.paused ? "true" : "false" } },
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
      add(sessions[0], "agent", text, attachments, undefined, step);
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

beforeEach(() => {
  // The clock still moves on its own (Testing Library waits on it); tests jump it ahead.
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"], shouldAdvanceTime: true });
});

afterEach(() => {
  cleanup();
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
  render(<App />);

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
    "GET /api/sessions/session-1/messages/?after=0",
    "GET /api/sessions/session-1/messages/?after=1",
  ]);

  // Nothing new since: another poll shows nothing twice.
  await act(() => vi.advanceTimersByTimeAsync(2000));
  expect(conversation()).toHaveLength(3);
  expect(backend.requests.at(-1)).toBe("GET /api/sessions/session-1/messages/?after=3");
});

test("shows a picture, plays a sound and plays a video the agent made", async () => {
  const backend = fakeBackend();
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  render(<App />);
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
  const video = screen.getByLabelText("Video the agent made");
  expect(video.tagName).toBe("VIDEO");
  expect(video.hasAttribute("controls")).toBe(true);
  expect(video.getAttribute("src")).toBe("/media/jobs/1/ad.mp4");
});

test("shows a scene's clip as it is made, after the notice that it started", async () => {
  const backend = fakeBackend();
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  render(<App />);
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
  backend.existing("Mug ad", [["user", "Is scene 1 done yet?"]]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  render(<App />);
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
  render(<App />);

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
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  render(<App />);

  await user.type(screen.getByLabelText("Message"), "Here is how the lid goes on");
  await user.upload(screen.getByLabelText("Photos"), [
    new File(["lid"], "lid.mp4", { type: "video/mp4" }),
    new File(["front"], "front.png", { type: "image/png" }),
  ]);
  await user.click(screen.getByRole("button", { name: "Send" }));

  await waitFor(() =>
    expect(backend.sent).toEqual([
      { text: "Here is how the lid goes on", photos: ["front.png"], videos: ["lid.mp4"] },
    ]),
  );
});

test("renames a chat from its menu", async () => {
  const backend = fakeBackend();
  backend.existing("Make me an ad for my mug", [["user", "Make me an ad for my mug"]]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  render(<App />);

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
  render(<App />);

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

test("takes a message while the agent is still working", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [
    ["user", "Make me an ad for my mug"],
    ["agent", "Planning the ad"],
  ]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  render(<App />);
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
  render(<App />);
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
  render(<App />);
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
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  render(<App />);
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
    render(<App />);

    await user.type(screen.getByLabelText("Message"), "This is my mug");
    if (photo) await user.upload(screen.getByLabelText("Photos"), photo);
    await user.click(screen.getByRole("button", { name: "Send" }));

    expect(await screen.findByText(reason)).toBeDefined();
    expect(backend.sent).toEqual([]);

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
  render(<App />);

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
  render(<App />);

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
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  render(<App />);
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
  render(<App />);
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

test("a poll still on its way when another session is opened doesn't land in it", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  backend.existing("Kettle ad", [["user", "Make me an ad for my kettle"]]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  render(<App />);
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
  render(<App />);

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
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  render(<App />);

  await user.type(screen.getByLabelText("Message"), "This is my mug");
  await user.upload(screen.getByLabelText("Photos"), [
    new File(["front"], "front.png", { type: "image/png" }),
    new File(["side"], "side.png", { type: "image/png" }),
  ]);
  await user.click(screen.getByRole("button", { name: "Remove side.png" }));
  expect(screen.queryByText("side.png")).toBeNull();
  expect(screen.getByText("front.png")).toBeDefined();
  await user.click(screen.getByRole("button", { name: "Send" }));

  await screen.findByAltText("Photo you attached (1)");
  expect(backend.sent).toEqual([{ text: "This is my mug", photos: ["front.png"] }]);
  expect(screen.queryByAltText("Photo you attached (2)")).toBeNull();
});

test("a suggestion fills the box, and a second one goes after it", async () => {
  fakeBackend();
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  render(<App />);

  await user.click(
    screen.getByRole("button", { name: "Make a 15-second TikTok ad for a product page" }),
  );
  expect((screen.getByLabelText("Message") as HTMLTextAreaElement).value).toBe(
    "Make a 15-second TikTok ad for a product page",
  );
  await user.click(screen.getByRole("button", { name: "End with “Shop now”" }));
  expect((screen.getByLabelText("Message") as HTMLTextAreaElement).value).toBe(
    "Make a 15-second TikTok ad for a product page End with “Shop now”",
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
  render(<App />);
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
  ["Campaign · v2.0", "Campaign · v2.0", null],
])(
  "shows the session named %s with the original title parts in the chat",
  async (name, heading, site) => {
    const backend = fakeBackend();
    backend.existing(name, [["user", "Make me an ad"]]);
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    render(<App />);
    await user.click(await screen.findByRole("button", { name: heading }));
    expect(chatTitle()).toBe(heading);
    expect(document.querySelector(".chat-title-site")?.textContent ?? null).toBe(site);
  },
);

test("says so when the sessions can't be listed", async () => {
  const backend = fakeBackend();
  backend.cantListSessions();
  render(<App />);

  const told = await screen.findByRole("alert");
  expect(told.textContent).toBe("Couldn't load your chats.");
  expect(told.className).toBe("notice info app-error");
  expect(
    within(screen.getByRole("navigation", { name: "Chats" })).queryAllByRole("listitem"),
  ).toEqual([]);
});

/** The scene cards, as the owner sees them: each card's name and the clip or picture it
 * shows, or "nothing" while neither has been made. */
function sceneCardsShown() {
  const panel = screen.queryByRole("region", { name: "Scenes" });
  if (panel === null) return null;
  return within(panel)
    .queryAllByRole("article")
    .map((card) => {
      const media = card.querySelector("video, img");
      // The clip itself, without the moment a clip with no first frame is shown from.
      const src = media?.getAttribute("src")?.replace(/#t=[\d.]+$/, "");
      return [card.getAttribute("aria-label"), src ?? "nothing"];
    });
}

/** Where the owner works on the scenes: the panel beside the chat while something is being
 * made, else the scene list under the newest finished ad (spec #729). */
function scenesArea() {
  const panel = screen.queryByRole("region", { name: "Scenes" });
  if (panel) return panel;
  const ads = screen.getAllByRole("group", { name: "Your ad" });
  return ads[ads.length - 1];
}

/** A scene's card in the panel, or its row under the finished ad, tapped open when it isn't. */
function sceneCard(scene: number) {
  const area = scenesArea();
  if (area.getAttribute("role") === "group") {
    const row = within(area).getByRole("button", { name: new RegExp(`^Scene ${scene}\\b`) });
    if (row.getAttribute("aria-expanded") !== "true") fireEvent.click(row);
  }
  return within(area).getByRole("article", { name: `Scene ${scene}` });
}

function scene(n: number, kind: Attachment["kind"], url: string): Attachment[] {
  return [{ position: 1, kind, url, scene: n }];
}

/** Opens the session called `name`, as the owner would from the sidebar. */
async function openSession(name: string) {
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  render(<App />);
  await user.click(await screen.findByRole("button", { name }));
  return user;
}

async function nextPoll() {
  await act(() => vi.advanceTimersByTimeAsync(2000));
}

test("clips for scenes 1 to 3 make three cards in scene order with those clips", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  await openSession("Mug ad");
  await findSaid("Make me an ad for my mug");

  backend.agentSays("", scene(3, "video", "/media/c3.mp4"), {
    scene: 3,
    kind: "clip",
    state: "made",
  });
  backend.agentSays("", scene(1, "video", "/media/c1.mp4"), {
    scene: 1,
    kind: "clip",
    state: "made",
  });
  backend.agentSays("", scene(2, "video", "/media/c2.mp4"), {
    scene: 2,
    kind: "clip",
    state: "made",
  });
  await nextPoll();

  await waitFor(() =>
    expect(sceneCardsShown()).toEqual([
      ["Scene 1", "/media/c1.mp4"],
      ["Scene 2", "/media/c2.mp4"],
      ["Scene 3", "/media/c3.mp4"],
    ]),
  );
  const played = within(sceneCard(2)).getByLabelText("Scene 2's clip");
  expect(played.tagName).toBe("VIDEO");
  expect(played.hasAttribute("controls")).toBe(true);
});

test("a later clip for a scene replaces the card's clip, the old one staying while it is made", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  await openSession("Mug ad");
  backend.agentSays("", scene(2, "video", "/media/c2-a.mp4"), {
    scene: 2,
    kind: "clip",
    state: "made",
  });
  await nextPoll();
  await waitFor(() => expect(sceneCardsShown()).toEqual([["Scene 2", "/media/c2-a.mp4"]]));

  // While it is remade, the old clip stays on the card, marked.
  backend.notice("Remaking scene 2's clip.", "info", { scene: 2, kind: "clip", state: "started" });
  await nextPoll();
  await within(sceneCard(2)).findByText("Being remade");
  expect(sceneCardsShown()).toEqual([["Scene 2", "/media/c2-a.mp4"]]);

  backend.agentSays("", scene(2, "video", "/media/c2-b.mp4"), {
    scene: 2,
    kind: "clip",
    state: "made",
  });
  await nextPoll();
  await waitFor(() => expect(sceneCardsShown()).toEqual([["Scene 2", "/media/c2-b.mp4"]]));
  expect(within(sceneCard(2)).queryByText("Being remade")).toBeNull();
});

test("a scene's card names the version it shows, the one gone back to too", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  await openSession("Mug ad");
  const versioned = (url: string, version: string): Attachment[] => [
    { position: 1, kind: "video", url, scene: 2, version },
  ];
  backend.agentSays("", versioned("/media/c2-a.mp4", "v1 first version"), {
    scene: 2,
    kind: "clip",
    state: "made",
  });
  backend.agentSays("", versioned("/media/c2-b.mp4", "v2 black toilet"), {
    scene: 2,
    kind: "clip",
    state: "made",
  });
  await nextPoll();
  await within(sceneCard(2)).findByText("v2 black toilet");

  // Going back shows the earlier clip again, as a version of its own.
  backend.agentSays("", versioned("/media/c2-a.mp4", "v3 back to v1"), null);
  await nextPoll();
  await within(sceneCard(2)).findByText("v3 back to v1");
  expect(sceneCardsShown()).toEqual([["Scene 2", "/media/c2-a.mp4"]]);

  // Going back after the line changed brings back only the picture: it is the newest
  // version, shown beside the clip it replaces until its own clip is made.
  backend.agentSays(
    "",
    [{ position: 1, kind: "picture", url: "/media/p2-b.png", scene: 2, version: "v4 back to v2" }],
    null,
  );
  await nextPoll();
  await within(sceneCard(2)).findByText("v4 back to v2");
  expect(sceneCardsShown()).toEqual([["Scene 2", "/media/c2-a.mp4"]]);
  expect(within(sceneCard(2)).getByAltText("Scene 2's new starting picture")).toBeDefined();
});

test("a scene's card with only a picture names no version until the scene has a second one", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  await openSession("Mug ad");
  backend.agentSays(
    "",
    [{ position: 1, kind: "picture", url: "/media/p1.png", scene: 1, version: "v1 first version" }],
    { scene: 1, kind: "starting_picture", state: "made" },
  );
  await nextPoll();
  await within(sceneCard(1)).findByAltText("Scene 1's starting picture");
  expect(within(sceneCard(1)).queryByText("v1 first version")).toBeNull();
});

test("a scene with a picture and no clip yet shows the picture, and its clip once made", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  await openSession("Mug ad");
  backend.agentSays("", scene(1, "picture", "/media/p1.png"), {
    scene: 1,
    kind: "starting_picture",
    state: "made",
  });
  await nextPoll();
  await waitFor(() => expect(sceneCardsShown()).toEqual([["Scene 1", "/media/p1.png"]]));
  expect(within(sceneCard(1)).getByAltText("Scene 1's starting picture")).toBeDefined();

  backend.agentSays("", scene(1, "video", "/media/c1.mp4"), {
    scene: 1,
    kind: "clip",
    state: "made",
  });
  await nextPoll();
  await waitFor(() => expect(sceneCardsShown()).toEqual([["Scene 1", "/media/c1.mp4"]]));
  // Until the clip loads, its first frame is the picture it was made from.
  expect(within(sceneCard(1)).getByLabelText("Scene 1's clip").getAttribute("poster")).toBe(
    "/media/p1.png",
  );
  // A newer picture doesn't take the clip's place, nor become its first frame.
  backend.agentSays("", scene(1, "picture", "/media/p1-b.png"), {
    scene: 1,
    kind: "starting_picture",
    state: "made",
  });
  await nextPoll();
  await waitFor(() =>
    expect(
      screen.getAllByAltText("Picture the agent made (1)").map((img) => img.getAttribute("src")),
    ).toContain("/media/p1-b.png"),
  );
  expect(sceneCardsShown()).toEqual([["Scene 1", "/media/c1.mp4"]]);
  expect(within(sceneCard(1)).getByLabelText("Scene 1's clip").getAttribute("poster")).toBe(
    "/media/p1.png",
  ); // The clip is now out of date: the card says so and shows the new picture beside it.
  expect(within(sceneCard(1)).getByText("Waiting to finish")).toBeDefined();
  expect(
    within(sceneCard(1)).getByAltText("Scene 1's new starting picture").getAttribute("src"),
  ).toBe("/media/p1-b.png");

  backend.agentSays("", scene(1, "video", "/media/c1-b.mp4"), {
    scene: 1,
    kind: "clip",
    state: "made",
  });
  await nextPoll();
  await waitFor(() => expect(sceneCardsShown()).toEqual([["Scene 1", "/media/c1-b.mp4"]]));
  expect(within(sceneCard(1)).queryByText("Waiting to finish")).toBeNull();
  expect(within(sceneCard(1)).queryByAltText("Scene 1's new starting picture")).toBeNull();
});

test("a step not made tells only its card: the wordless notice isn't shown in the chat", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  await openSession("Mug ad");
  backend.notice("Making scene 2's clip.", "info", { scene: 2, kind: "clip", state: "started" });
  await nextPoll();
  await within(await findCard(2)).findByText("Making the clip");
  const before = conversation().length;

  backend.notice("", "info", { scene: 2, kind: "clip", state: "not_made" });
  await nextPoll();

  await waitFor(() => expect(within(sceneCard(2)).queryByText("Making the clip")).toBeNull());
  expect(conversation()).toHaveLength(before);
});

test("a card says while its picture or clip is being made, until it is made or fails", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  await openSession("Mug ad");

  backend.notice("Making scene 1's starting picture.", "info", {
    scene: 1,
    kind: "starting_picture",
    state: "started",
  });
  backend.notice("Making scene 2's clip.", "info", { scene: 2, kind: "clip", state: "started" });
  await nextPoll();
  await within(await findCard(1)).findByText("Making the picture");
  expect(within(sceneCard(2)).getByText("Making the clip")).toBeDefined();
  expect(sceneCardsShown()).toEqual([
    ["Scene 1", "nothing"],
    ["Scene 2", "nothing"],
  ]);
  expect(screen.getByRole("button", { name: /scene by scene/ }).textContent).toContain(
    "2 being made",
  );

  backend.agentSays("", scene(1, "picture", "/media/p1.png"), {
    scene: 1,
    kind: "starting_picture",
    state: "made",
  });
  backend.notice("Scene 2's clip couldn't be made.", "problem", {
    scene: 2,
    kind: "clip",
    state: "not_made",
  });
  await nextPoll();
  await waitFor(() => expect(within(sceneCard(2)).queryByText("Making the clip")).toBeNull());
  expect(within(sceneCard(2)).queryByText("Couldn't make the clip")).toBeNull();
  expect(within(sceneCard(1)).queryByText("Making the picture")).toBeNull();
  expect(within(sceneCard(2)).queryByText("Making the clip")).toBeNull();
  expect(screen.getByRole("button", { name: /scene by scene/ }).textContent).not.toContain(
    "being made",
  );
});

function findCard(scene: number) {
  return waitFor(() => sceneCard(scene));
}

test("the finished ad, the portrait and the voice make no card, and no scenes means no panel", async () => {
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
  expect(sceneCardsShown()).toBeNull();
});

test("reopening a session rebuilds its cards from the whole history", async () => {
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
  backend.existing("Kettle ad", [["user", "Make me an ad for my kettle"]]);

  const user = await openSession("Mug ad");
  await waitFor(() =>
    expect(sceneCardsShown()).toEqual([
      ["Scene 1", "/media/c1-b.mp4"],
      ["Scene 2", "/media/p2.png"],
    ]),
  );

  await user.click(screen.getByRole("button", { name: "Kettle ad" }));
  await findSaid("Make me an ad for my kettle");
  expect(sceneCardsShown()).toBeNull();

  await user.click(screen.getByRole("button", { name: "Mug ad" }));
  await waitFor(() =>
    expect(sceneCardsShown()).toEqual([
      ["Scene 1", "/media/c1-b.mp4"],
      ["Scene 2", "/media/p2.png"],
    ]),
  );
});

test("the scene cards fold away and open again", async () => {
  const backend = fakeBackend();
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  const user = await openSession("Mug ad");
  backend.agentSays("", scene(1, "video", "/media/c1.mp4"), {
    scene: 1,
    kind: "clip",
    state: "made",
  });
  await nextPoll();
  const toggle = await screen.findByRole("button", { name: /scene by scene/ });
  expect(toggle.getAttribute("aria-expanded")).toBe("true");

  await user.click(toggle);
  expect(sceneCardsShown()).toEqual([]);
  expect(toggle.getAttribute("aria-expanded")).toBe("false");
  await user.click(toggle);
  expect(sceneCardsShown()).toEqual([["Scene 1", "/media/c1.mp4"]]);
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

function sendNotesButton() {
  return within(scenesArea()).getByRole("button", {
    name: /^Fix( \d+)? scenes?$/,
  });
}

test("notes on two scenes go as one message, one line per scene in scene order", async () => {
  const { backend, user } = await openFinishedAd();

  await user.type(noteBox(4), "Show the handle");
  await user.type(noteBox(2), "The hand just hovers, it should scrub the tile");
  await user.click(sendNotesButton());

  // The thread shows it like any message the owner typed.
  await findSaid(
    "Scene 2: The hand just hovers, it should scrub the tile Scene 4: Show the handle",
  );
  expect(backend.sent.map((one) => one.text)).toEqual([
    "Scene 2: The hand just hovers, it should scrub the tile\nScene 4: Show the handle",
  ]);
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
  await user.type(noteBox(4), "Show the handle");
  pastePhotos(noteBox(4), photoFile("handle.png"), photoFile("grip.png"));
  expect(notePhotos(4)).toEqual(["Photo for scene 4: handle.png", "Photo for scene 4: grip.png"]);
  await user.click(sendNotesButton());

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
  // The cards are empty again, photos included.
  expect(notePhotos(2)).toEqual([]);
  expect(notePhotos(4)).toEqual([]);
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
    await user.type(noteBox(2), "Open it with this movement");
    pastePhotos(noteBox(4), photoFile("handle.png"));
    await user.type(noteBox(4), "Show this handle");
    await user.click(sendNotesButton());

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
    expect(within(sceneCard(2)).queryByRole("button", { name: "Remove opening.mp4" })).toBeNull();
  },
);

test.each([
  {
    name: "wrong.txt",
    type: "text/plain",
    field: "photos",
    reason: "wrong.txt isn't a JPEG, PNG, WebP or GIF image.",
  },
  { name: "large.mp4", type: "video/mp4", field: "videos", reason: "large.mp4 is over 100 MB." },
])(
  "a refused scene note attachment keeps the note and shows the chat's message: $name",
  async ({ name, type, field, reason }) => {
    const { backend, user } = await openFinishedAd();
    const file = new File(["file"], name, { type });
    fireEvent.drop(noteBox(2), { dataTransfer: { files: [file] } });
    await user.type(noteBox(2), "Use this movement");
    backend.refuseNextSend({ [field]: [reason] });
    await user.click(sendNotesButton());

    expect(within(scenesArea()).getByRole("alert").textContent).toBe(reason);
    expect((noteBox(2) as HTMLTextAreaElement).value).toBe("Use this movement");
    expect(within(sceneCard(2)).getByRole("button", { name: `Remove ${name}` })).toBeDefined();
  },
);

test("pasting a video into a note keeps pasting photos only", async () => {
  const { backend, user } = await openFinishedAd();
  pastePhotos(noteBox(2), new File(["video"], "movement.mp4", { type: "video/mp4" }));
  await user.type(noteBox(2), "Show the handle");
  await user.click(sendNotesButton());
  await findSaid("Scene 2: Show the handle");
  expect(backend.sent).toEqual([{ text: "Scene 2: Show the handle", photos: [] }]);
});

test("a scene's note takes up to 3 photos and still lets the owner add videos", async () => {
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
  const button = within(sceneCard(1)).getByRole("button", {
    name: "Add a photo or video to scene 1",
  });
  expect(button.hasAttribute("disabled")).toBe(false);
  expect(button.getAttribute("title")).toBe("Up to 3 photos per scene; you can still add videos");
  await user.upload(
    within(sceneCard(1)).getByLabelText("Photos or videos for scene 1"),
    new File(["video"], "movement.mp4", { type: "video/mp4" }),
  );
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

test("a photo with no words in its note can't be sent, and the form says what to write", async () => {
  const { backend, user } = await openFinishedAd();

  await user.type(noteBox(1), "Slower");
  pastePhotos(noteBox(3), photoFile("tile.png"));
  expect(sendNotesButton().hasAttribute("disabled")).toBe(true);
  expect(
    within(scenesArea()).getByText("Say in scene 3's note what to take from its photo."),
  ).toBeDefined();
  await user.click(sendNotesButton());
  expect(backend.sent).toEqual([]);

  await user.type(noteBox(3), "This tile, not the white one");
  expect(sendNotesButton().hasAttribute("disabled")).toBe(false);
  expect(sendNotesButton().textContent).toBe("Fix 2 scenes");
});

test("a photo taken off a scene's note isn't sent", async () => {
  const { backend, user } = await openFinishedAd();

  pastePhotos(noteBox(2), photoFile("old.png"), photoFile("new.png"));
  await user.click(within(sceneCard(2)).getByRole("button", { name: "Remove old.png" }));
  await user.type(noteBox(2), "Use this one");
  await user.click(sendNotesButton());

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

test("a photo pasted into the chat box is attached like one picked with the paperclip", async () => {
  const backend = fakeBackend();
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  render(<App />);

  await user.type(screen.getByLabelText("Message"), "This is my mug");
  pastePhotos(screen.getByLabelText("Message"), photoFile("front.png"));
  expect(screen.getByRole("button", { name: "Remove front.png" })).toBeDefined();
  await user.click(screen.getByRole("button", { name: "Send" }));

  await screen.findByAltText("Photo you attached (1)");
  expect(backend.sent).toEqual([{ text: "This is my mug", photos: ["front.png"] }]);
});

test("with no note anywhere, nothing can be sent and the form says what to do", async () => {
  const { backend, user } = await openFinishedAd();

  expect(sendNotesButton().hasAttribute("disabled")).toBe(true);
  expect(
    within(scenesArea()).getByText(/^Write notes on as many scenes as you like/),
  ).toBeDefined();

  // Spaces alone aren't a note.
  await user.type(noteBox(3), "   ");
  expect(sendNotesButton().hasAttribute("disabled")).toBe(true);
  await user.click(sendNotesButton());
  expect(backend.sent).toEqual([]);

  await user.type(noteBox(3), "Brighter");
  expect(sendNotesButton().hasAttribute("disabled")).toBe(false);
  expect(sendNotesButton().textContent).toBe("Fix 1 scene");
  await user.type(noteBox(1), "Slower");
  expect(sendNotesButton().textContent).toBe("Fix 2 scenes");
});

test("a note of several lines goes whole, its line breaks kept inside its scene's entry", async () => {
  const { backend, user } = await openFinishedAd();

  await user.type(
    noteBox(3),
    "The cloth should move.{Enter}{Enter}And the tile should shine after.  ",
  );
  await user.type(noteBox(1), "  Slower");
  await user.click(sendNotesButton());

  await waitFor(() =>
    expect(backend.sent.map((one) => one.text)).toEqual([
      "Scene 1: Slower\nScene 3: The cloth should move.\n\nAnd the tile should shine after.",
    ]),
  );
});

test("the producer's report on the notes offers no yes: the owner answers in the chat box", async () => {
  const { backend, user } = await openFinishedAd();
  await user.type(noteBox(2), "Scrub the tile");
  await user.click(sendNotesButton());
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
  await ad.user.type(noteBox(2), "Scrub the tile");
  await ad.user.type(noteBox(4), "Show the handle");
  await ad.user.click(sendNotesButton());
  ad.backend.agentSays("Scene 2 scrubs the tile, scene 4 shows the handle.");
  await nextPoll();
  await findSaid("Scene 2 scrubs the tile, scene 4 shows the handle.");
  return ad;
}

function statusOf(n: number) {
  return sceneCard(n).querySelector(".scene-status")?.textContent ?? null;
}

test("after the notes, a scene being redone keeps its old clip, marked, until the new clip lands", async () => {
  const { backend } = await noteScenes();

  // Scene 2's clip is redone; scene 4's picture first, then its clip.
  backend.notice("Remaking scene 2's clip.", "info", { scene: 2, kind: "clip", state: "started" });
  backend.notice("Making scene 4's starting picture.", "info", {
    scene: 4,
    kind: "starting_picture",
    state: "started",
  });
  await nextPoll();
  await waitFor(() => expect(statusOf(2)).toBe("Being remade"));
  expect(statusOf(4)).toBe("Being remade");
  expect([statusOf(1), statusOf(3)]).toEqual([null, null]);
  expect(sceneCardsShown()).toEqual([
    ["Scene 1", "/media/c1.mp4"],
    ["Scene 2", "/media/c2.mp4"],
    ["Scene 3", "/media/c3.mp4"],
    ["Scene 4", "/media/c4.mp4"],
  ]);

  // Scene 4's new picture lands: its clip is still to be remade.
  backend.agentSays("", scene(4, "picture", "/media/p4-b.png"), {
    scene: 4,
    kind: "starting_picture",
    state: "made",
  });
  await nextPoll();
  await waitFor(() =>
    expect(within(sceneCard(4)).queryByAltText("Scene 4's new starting picture")).not.toBeNull(),
  );
  expect(statusOf(4)).toBe("Being remade");
  expect(screen.getByRole("button", { name: /scene by scene/ }).textContent).toContain(
    "2 being made",
  );
  backend.notice("Remaking scene 4's clip.", "info", { scene: 4, kind: "clip", state: "started" });
  backend.agentSays("", scene(2, "video", "/media/c2-b.mp4"), {
    scene: 2,
    kind: "clip",
    state: "made",
  });
  await nextPoll();
  await waitFor(() => expect(statusOf(2)).toBeNull());
  expect(statusOf(4)).toBe("Being remade");
  expect(sceneCardsShown()).toEqual([
    ["Scene 1", "/media/c1.mp4"],
    ["Scene 2", "/media/c2-b.mp4"],
    ["Scene 3", "/media/c3.mp4"],
    ["Scene 4", "/media/c4.mp4"],
  ]);

  backend.agentSays("", scene(4, "video", "/media/c4-b.mp4"), {
    scene: 4,
    kind: "clip",
    state: "made",
  });
  await nextPoll();
  // Nothing is being made any more: the panel goes, and the scenes are fixed under the ad.
  await waitFor(() => expect(sceneCardsShown()).toBeNull());
  expect(statusOf(4)).toBeNull();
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
  await waitFor(() => expect(statusOf(2)).toBe("Being remade"));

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
  // Nothing is being made: the panel goes, and no scene under the ad is being fixed.
  await waitFor(() => expect(sceneCardsShown()).toBeNull());
  expect(within(scenesArea()).queryByText("Being fixed")).toBeNull();
  expect(statusOf(2)).toBeNull();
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

  await waitFor(() => expect(statusOf(2)).toBe("Being remade"));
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
  // Nothing is being made, so the panel goes; the scene under the ad isn't being fixed, and
  // its opened row says it waits, beside the new picture.
  await waitFor(() => expect(sceneCardsShown()).toBeNull());
  expect(within(scenesArea()).queryByText("Being fixed")).toBeNull();
  expect(statusOf(2)).toBe("Waiting to finish");
  expect(sceneCard(2).classList.contains("busy")).toBe(false);
  expect(within(sceneCard(2)).getByAltText("Scene 2's new starting picture")).toBeDefined();

  backend.notice("Remaking scene 2's clip.", "info", { scene: 2, kind: "clip", state: "started" });
  await nextPoll();
  await waitFor(() => expect(statusOf(2)).toBe("Being remade"));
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
  expect(sendNotesButton().textContent).toBe("Fix 1 scene");

  await user.type(noteBox(2), " Turn it round.");
  await user.click(sendNotesButton());
  await waitFor(() =>
    expect(backend.sent.map((one) => one.text)).toEqual([`Scene 2: ${reason} Turn it round.`]),
  );
  // Answered, the suggestion fills the box no more.
  await findSaid(`Scene 2: ${reason} Turn it round.`);
  await nextPoll();
  expect((noteBox(2) as HTMLTextAreaElement).value).toBe("");
});

test("the owner can clear a suggested note and send nothing for that scene", async () => {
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
  expect(sendNotesButton().hasAttribute("disabled")).toBe(true);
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

function scenesRegion() {
  return within(scenesArea());
}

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
  "notes the server refused $why stay in their boxes, with the reason, to send again",
  async ({ reason, refuse }) => {
    const { backend, user } = await openFinishedAd();
    refuse(backend);

    await user.type(noteBox(2), "Scrub the tile");
    await user.click(sendNotesButton());

    const told = await scenesRegion().findByText(reason);
    expect(told.getAttribute("role")).toBe("alert");
    expect(backend.sent).toEqual([]);
    expect((noteBox(2) as HTMLTextAreaElement).value).toBe("Scrub the tile");
    expect(sendNotesButton().hasAttribute("disabled")).toBe(false);

    await user.click(sendNotesButton());
    await findSaid("Scene 2: Scrub the tile");
    expect(backend.sent.map((one) => one.text)).toEqual(["Scene 2: Scrub the tile"]);
    expect(scenesRegion().queryByText(reason)).toBeNull();
    expect((noteBox(2) as HTMLTextAreaElement).value).toBe("");
  },
);

function postsTo(backend: Backend, session: string) {
  return backend.requests.filter(
    (request) => request === `POST /api/sessions/${session}/messages/`,
  );
}

test("the send-notes button is off while the notes are on their way, so a second tap sends nothing", async () => {
  const { backend, user } = await openFinishedAd();
  await user.type(noteBox(2), "Scrub the tile");

  const release = backend.holdSends();
  await user.click(sendNotesButton());
  expect(sendNotesButton().hasAttribute("disabled")).toBe(true);
  await user.click(sendNotesButton());
  expect(postsTo(backend, "session-1")).toHaveLength(1);

  release();
  await findSaid("Scene 2: Scrub the tile");
  await waitFor(() => expect((noteBox(2) as HTMLTextAreaElement).value).toBe(""));
  expect(backend.sent.map((one) => one.text)).toEqual(["Scene 2: Scrub the tile"]);
  // Sent, the form takes the next notes.
  await user.type(noteBox(4), "Show the handle");
  expect(sendNotesButton().hasAttribute("disabled")).toBe(false);
});

test("opening another scene under the ad keeps the note being written", async () => {
  const { user } = await openFinishedAd();
  await user.type(noteBox(2), "Scrub the tile");

  await user.click(within(scenesArea()).getByRole("button", { name: /^Scene 3\b/ }));
  expect(within(scenesArea()).queryByRole("textbox", { name: "Note for scene 2" })).toBeNull();

  expect((noteBox(2) as HTMLTextAreaElement).value).toBe("Scrub the tile");
  expect(sendNotesButton().textContent).toBe("Fix 1 scene");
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
  expect(statusOf(4)).toBe("Being remade");
  expect(sceneCard(4).classList.contains("busy")).toBe(true);
  expect(screen.getByRole("button", { name: /scene by scene/ }).textContent).toContain(
    "1 being made",
  );
  expect((noteBox(2) as HTMLTextAreaElement).value).toBe("still hovers");
});

test("a scene with only a picture says its picture is being remade when it starts again", async () => {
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
  await waitFor(() => expect(statusOf(5)).toBe("Remaking the picture"));
  expect(sceneCard(5).classList.contains("busy")).toBe(true);
  expect(sceneCardsShown()).toContainEqual(["Scene 5", "/media/p5.png"]);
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
  // One place to pick: the scene's card.
  expect(within(triesShown()).queryAllByRole("button")).toEqual([]);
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
  expect(thumb(/^v3/).classList.contains("in-ad")).toBe(true);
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
  expect((within(sceneCard(2)).getByRole("textbox") as HTMLTextAreaElement).value).toContain(
    "refilm v1",
  );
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
  await within(sceneCard(2)).findByText("Being remade");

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
  backend.existing("Mug ad", [["user", "Make me an ad for my mug"]]);
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  render(<App />);
  await user.click(await screen.findByRole("button", { name: "Mug ad" }));
  await findSaid("Make me an ad for my mug");

  await user.click(await screen.findByRole("button", { name: "Pause" }));

  expect(backend.requests).toContain("POST /api/sessions/session-1/pause/");
  await act(() => vi.advanceTimersByTimeAsync(2000));
  await findSaid("Paused. Nothing new is started until you write.");
  // Paused: nothing to press again, and the producer only says its one line.
  expect(screen.queryByRole("button", { name: "Pause" })).toBeNull();
  backend.agentSays("Paused. Scene 1's picture is finishing. What should change?");
  await act(() => vi.advanceTimersByTimeAsync(2000));
  await findSaid("Paused. Scene 1's picture is finishing. What should change?");
  expect(screen.queryByRole("button", { name: "Pause" })).toBeNull();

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
  render(<App />);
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
  render(<App />);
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
  render(<App />);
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
  render(<App />);
  await openRowMenu(user, "Named but empty");
  await waitFor(() =>
    expect(backend.requests).toContain("GET /api/sessions/session-1/messages/?after=0"),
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
  render(<App />);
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
  render(<App />);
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
  render(<App />);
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
  vi.stubGlobal("innerWidth", 390);
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query === "(hover: none)" }));
  const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
  render(<App />);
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
