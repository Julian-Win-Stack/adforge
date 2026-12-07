import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { Attachment, CardVersion, Message, SceneVersions } from "./api";

const CLIP = "/first.mp4";
const WORDS = "Make the buckle easier to see.";

beforeEach(() => {
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function message(seq: number, text: string, changes: Partial<Message> = {}): Message {
  return {
    seq,
    role: "agent",
    level: "",
    text,
    created_at: "2026-12-02T11:00:00Z",
    attachments: [],
    step: null,
    suggested_note: null,
    ...changes,
  };
}

function clip(changes: Partial<Attachment> = {}): Attachment {
  return { position: 6, kind: "video", url: CLIP, scene: 3, ...changes };
}

function version(number: number, changes: Partial<CardVersion> = {}): CardVersion {
  return {
    clip: number + 40,
    number,
    label: `v${number}`,
    url: number === 1 ? CLIP : "/second.mp4",
    picture: "/start.png",
    verdict: "pass",
    problem: "",
    free: true,
    in_ad: number === 1,
    ...changes,
  };
}

function showChat(messages: Message[], scenes: SceneVersions[] = [], producerWorking?: boolean) {
  const sent: { text?: string; fixes?: object }[] = [];
  vi.stubGlobal("fetch", async (url: string, request?: RequestInit) => {
    const path = new URL(url, "http://chat.test");
    if (path.pathname.endsWith("/scenes/")) return Response.json(scenes);
    if (path.pathname.endsWith("/messages/") && request?.method === "POST") {
      const body = JSON.parse(String(request.body));
      sent.push(body);
      const next = message(messages.length + 30, body.text ?? "", { role: "user" });
      return Response.json({ session: { id: "bags", name: "Bag ad" }, message: next });
    }
    const after = Number(path.searchParams.get("after") ?? 0);
    return Response.json(
      messages.filter((row) => row.seq > after),
      {
        headers:
          producerWorking === undefined ? {} : { "X-Producer-Working": String(producerWorking) },
      },
    );
  });
  render(
    <Chat sessionId="bags" title="Bag ad" sidebarOpen onShowSidebar={() => {}} onSent={() => {}} />,
  );
  return { sent, user: userEvent.setup() };
}

async function mark(
  user: ReturnType<typeof userEvent.setup>,
  button: HTMLElement,
  title: string,
  url: string,
  at = 0,
  scene: number | null = 3,
) {
  await user.click(button);
  const panel = await screen.findByRole("dialog", { name: title });
  const dialog = within(panel);
  const video = dialog.getByLabelText<HTMLVideoElement>("Video to mark");
  expect(video.getAttribute("src")).toBe(url);
  Object.defineProperty(video, "duration", { configurable: true, value: 8 });
  fireEvent.loadedMetadata(video);
  expect(video.currentTime).toBe(at);
  const timestamp = `0:0${at}`;
  const moment = scene === null ? timestamp : `Scene ${scene} · ${timestamp}`;
  expect(dialog.getByText(moment)).toBeTruthy();
  expect(dialog.getByRole("slider", { name: "Scenes and time" }).children).toHaveLength(2);
  fireEvent.change(dialog.getByRole("textbox", { name: "What should change here?" }), {
    target: { value: WORDS },
  });
  await user.click(dialog.getByRole("button", { name: "Add fix" }));
  const saved = within(dialog.getByRole("list", { name: "Marked fixes" }));
  expect(saved.getByText(WORDS)).toBeTruthy();
  expect(saved.getByText(moment)).toBeTruthy();
  await user.click(dialog.getByRole("button", { name: "Send 1 fix" }));
  await waitFor(() => expect(screen.queryByRole("dialog", { name: title })).toBeNull());
}

test("marks a chat clip at its current time and sends the message attachment position", async () => {
  const { sent, user } = showChat([message(14, "Scene 3 is ready.", { attachments: [clip()] })]);
  const video = await screen.findByLabelText<HTMLVideoElement>("Video the agent made");
  video.currentTime = 2;
  await mark(
    user,
    screen.getByRole("button", { name: "Mark a fix on Scene 3 clip" }),
    "Scene 3 clip",
    CLIP,
    2,
  );

  expect(sent[0].fixes).toEqual({
    video: { message: 14, position: 6 },
    fixes: [{ at: 2, words: WORDS, boxes: [] }],
  });
});

test("names the right ad and version on the clip in a multiple-ad chat", async () => {
  const still = clip({ kind: "picture", url: "/still.png", scene: 1 });
  const secondAdClip = clip({ ad: 2, url: "/ad-two.mp4", version: "v3 Clearer buckle" });
  const { sent, user } = showChat([
    message(1, "An earlier starting picture", { ad: 1, attachments: [still] }),
    message(2, "The other ad's clip", { attachments: [secondAdClip] }),
    message(3, "A new version for the other ad", {
      attachments: [clip({ ad: 2, url: "/ad-two-new.mp4", version: "v4" })],
    }),
  ]);
  expect(
    await screen.findByRole("button", { name: "Mark a fix on Ad 2 · Scene 3 clip · v4" }),
  ).toBeTruthy();
  await mark(
    user,
    screen.getByRole("button", { name: "Mark a fix on Ad 2 · Scene 3 clip · v3" }),
    "Ad 2 · Scene 3 clip · v3",
    "/ad-two.mp4",
  );
  expect(sent[0].fixes).toMatchObject({ video: { message: 2, position: 6 } });
});

test("can mark a saved clip from an archived scene without assigning a scene to its time", async () => {
  const archived = clip({
    scene: null,
    finished_ad: false,
    version: "v5",
    sent: { colour: "", pictures: [], pieces: [], left_out: [], recolours: [], prompt: "" },
  });
  const otherVideo = clip({ scene: null, finished_ad: false, position: 9, url: "/other.mp4" });
  const { sent, user } = showChat([
    message(1, "Here is the clip from the old scene.", { attachments: [archived] }),
    message(2, "Here is a reference video.", { attachments: [otherVideo] }),
  ]);

  expect(await screen.findAllByLabelText("Video the agent made")).toHaveLength(2);
  const buttons = screen.getAllByRole("button", { name: /^Mark a fix on/ });
  expect(buttons).toHaveLength(1);
  expect(buttons[0].getAttribute("aria-label")).toBe("Mark a fix on Clip · v5");
  await mark(user, buttons[0], "Clip · v5", CLIP, 0, null);
  expect(sent[0].fixes).toMatchObject({ video: { message: 1, position: 6 } });
});

test("the scene card marks its shown version and still takes an ordinary note", async () => {
  const { sent, user } = showChat(
    [
      message(1, "Scene 3 is filmed.", { attachments: [clip()] }),
      message(2, "Please watch scene 3's clip.", {
        role: "notice",
        level: "info",
        watch: { scene: 3, clip: 41 },
      }),
    ],
    [{ scene: 3, versions: [version(1), version(2)] }],
  );
  await user.click(await screen.findByRole("button", { name: /Please watch scene 3/ }));
  const card = within(await screen.findByRole("article", { name: "Scene 3" }));
  const markOnCard = (number: number) =>
    card.findByRole("button", { name: `Mark a fix on Scene 3 clip · v${number}` });
  await mark(user, await markOnCard(1), "Scene 3 clip · v1", CLIP);
  await user.click(card.getByRole("button", { name: /^v2,/ }));
  await mark(user, await markOnCard(2), "Scene 3 clip · v2", "/second.mp4");
  expect(sent.map((body) => body.fixes)).toEqual([
    { video: { clip: 41 }, fixes: [{ at: 0, words: WORDS, boxes: [] }] },
    { video: { clip: 42 }, fixes: [{ at: 0, words: WORDS, boxes: [] }] },
  ]);

  fireEvent.change(card.getByRole("textbox", { name: "Note for scene 3" }), {
    target: { value: "Show the whole bag." },
  });
  await user.click(card.getByRole("button", { name: "Add" }));
  await user.click(screen.getByRole("button", { name: /^Send\b/ }));
  expect(sent[2].text).toBe("Scene 3: Show the whole bag.");
});

test("a chat clip and each try open full screen from their own buttons", async () => {
  const { user } = showChat([
    message(14, "Scene 3 is ready.", { attachments: [clip()] }),
    message(15, "Neither take passed.", {
      role: "notice",
      level: "problem",
      tries: {
        scene: 3,
        in_ad: null,
        clips: [
          {
            clip: 87,
            name: "Try 1",
            version: "v1",
            url: "/try-1.mp4",
            problem: "The strap moved.",
          },
        ],
      },
    }),
  ]);
  const clipVideo = await screen.findByLabelText<HTMLVideoElement>("Video the agent made");
  const tryVideo = screen.getByLabelText<HTMLVideoElement>("Scene 3, Try 1");
  const clipRequest = vi.fn().mockResolvedValue(undefined);
  const tryRequest = vi.fn().mockResolvedValue(undefined);
  clipVideo.requestFullscreen = clipRequest;
  tryVideo.requestFullscreen = tryRequest;

  await user.click(screen.getByRole("button", { name: "Watch Scene 3 clip full screen" }));
  await user.click(screen.getByRole("button", { name: "Watch Scene 3, Try 1 full screen" }));

  expect(clipRequest).toHaveBeenCalledOnce();
  expect(tryRequest).toHaveBeenCalledOnce();
});

test("each try opens and sends its own clip", async () => {
  const { sent, user } = showChat([
    message(2, "Neither take passed.", {
      role: "notice",
      level: "problem",
      tries: {
        scene: 3,
        in_ad: null,
        clips: [
          {
            clip: 87,
            name: "Try 1",
            version: "v1",
            url: "/try-1.mp4",
            problem: "The strap moved.",
          },
          {
            clip: 96,
            name: "Try 2",
            version: "v1",
            url: "/try-2.mp4",
            problem: "The bag vanished.",
          },
        ],
      },
    }),
  ]);
  for (const tryNumber of [1, 2]) {
    await mark(
      user,
      await screen.findByRole("button", { name: `Mark a fix on Try ${tryNumber}` }),
      `Scene 3 clip · v1 · Try ${tryNumber}`,
      `/try-${tryNumber}.mp4`,
    );
  }
  expect(sent.map((body) => body.fixes)).toEqual([
    { video: { clip: 87 }, fixes: [{ at: 0, words: WORDS, boxes: [] }] },
    { video: { clip: 96 }, fixes: [{ at: 0, words: WORDS, boxes: [] }] },
  ]);
});

test("a starting picture and the live clip still being checked offer no mark button", async () => {
  const { user } = showChat(
    [
      message(1, "The starting picture.", {
        attachments: [clip({ kind: "picture", url: "/start.png" })],
      }),
      message(2, "Making the clip", {
        role: "notice",
        level: "info",
        step: { kind: "clip", scene: 3, state: "started" },
      }),
      message(3, "Please watch the scene 3 preview.", {
        role: "notice",
        level: "info",
        watch: { scene: 3, clip: 41 },
      }),
    ],
    [{ scene: 3, versions: [version(1, { status: "checking", in_ad: false })] }],
  );
  expect(await screen.findByRole("img", { name: "Picture the agent made (6)" })).toBeTruthy();
  await user.click(await screen.findByRole("button", { name: /Please watch the scene 3 preview/ }));
  const card = within(await screen.findByRole("article", { name: "Scene 3" }));
  expect(await card.findByLabelText("Scene 3's v1")).toBeTruthy();
  expect(screen.queryByRole("button", { name: /^Mark a fix on/ })).toBeNull();
});

test("marks the saved failed version while the scene is being filmed again", async () => {
  const { sent, user } = showChat(
    [
      message(1, "Making another clip", {
        role: "notice",
        level: "info",
        step: { kind: "clip", scene: 3, state: "started" },
      }),
      message(2, "Please watch the previous scene 3 clip.", {
        role: "notice",
        level: "info",
        watch: { scene: 3, clip: 42 },
      }),
    ],
    [
      {
        scene: 3,
        versions: [
          version(2, { status: "redoing", verdict: "fail", problem: "The strap moved." }),
          version(3, { status: "checking", url: "/third.mp4" }),
        ],
      },
    ],
  );
  await user.click(await screen.findByRole("button", { name: /Please watch the previous/ }));
  const card = within(await screen.findByRole("article", { name: "Scene 3" }));
  await mark(
    user,
    await card.findByRole("button", { name: "Mark a fix on Scene 3 clip · v2" }),
    "Scene 3 clip · v2",
    "/second.mp4",
  );
  expect(sent[0].fixes).toMatchObject({ video: { clip: 42 } });
});

test("marks an earlier take and restores its button on a live one-agent card before delivery", async () => {
  const { sent, user } = showChat(
    [
      message(1, "Making another clip", {
        role: "notice",
        level: "info",
        step: { kind: "clip", scene: 3, state: "started" },
      }),
    ],
    [
      {
        scene: 3,
        versions: [
          version(2, { status: "redoing", verdict: "fail", problem: "The strap moved." }),
          version(3, { status: "checking", url: "/third.mp4" }),
        ],
      },
    ],
    false,
  );
  await user.click(await screen.findByRole("button", { name: /^Your ads/ }));
  const ads = within(await screen.findByRole("region", { name: "Your ads" }));
  await user.click(ads.getByRole("button", { name: "Scene 3" }));
  const card = within(await screen.findByRole("article", { name: "Scene 3" }));
  const previous = await card.findByRole("button", { name: /^Clip 2,/ });
  expect(card.queryByRole("button", { name: /^Mark a fix on/ })).toBeNull();
  await user.click(previous);

  const trigger = await card.findByRole("button", { name: "Mark a fix on Scene 3 clip · v2" });
  await mark(user, trigger, "Scene 3 clip · v2", "/second.mp4");

  expect(sent[0].fixes).toMatchObject({ video: { clip: 42 } });
  expect(document.activeElement).toBe(trigger);
});
