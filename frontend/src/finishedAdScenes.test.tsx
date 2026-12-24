import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { Attachment, CardVersion, Message, SceneStep } from "./api";

// Spec #1006: the chat is for talking, the right side is for this chat's ads. A finished ad
// plays in the ads panel with a bar of its scenes; a press on a scene plays the ad from it and
// opens it, to write a note; Add moves each note to the message box, and its one send sends
// them all.

const NOW = "2026-11-19T10:00:00Z";

type Sent = { text: string; photos: string[]; photoScenes: number[] };

let played: { from: number; paused: boolean }[] = [];

beforeEach(() => {
  played = [];
  // jsdom plays nothing: a play is noted with where the player stood.
  vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(function (
    this: HTMLMediaElement,
  ) {
    played.push({ from: this.currentTime, paused: false });
    return Promise.resolve();
  });
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function said(
  role: Message["role"],
  text: string,
  more: Partial<Omit<Message, "seq" | "role" | "text">> = {},
): Omit<Message, "seq"> {
  return {
    role,
    text,
    level: role === "notice" ? "info" : "",
    created_at: NOW,
    attachments: [],
    step: null,
    suggested_note: null,
    ...more,
  };
}

function file(kind: Attachment["kind"], url: string, scene: number | null): Attachment {
  return { position: 1, kind, url, scene, version: "" };
}

function step(scene: number, state: SceneStep["state"]): SceneStep {
  return { scene, kind: "clip", state };
}

const TIMES = [
  { scene: 1, start: 0, end: 4.5 },
  { scene: 2, start: 4.5, end: 8 },
  { scene: 3, start: 8, end: 15.25 },
];

/** Three scenes, each with its picture and clip, then the ad made from them. */
function madeAd(times: Attachment["scene_times"] = TIMES, url = "/media/ad.mp4") {
  return [
    said("user", "https://shop.example/mug"),
    ...[1, 2, 3].flatMap((n) => [
      said("agent", "", { attachments: [file("picture", `/media/p${n}.png`, n)] }),
      said("agent", "", {
        attachments: [file("video", `/media/c${n}.mp4`, n)],
        step: step(n, "made"),
      }),
    ]),
    said("agent", "Here's your ad.", {
      attachments: [{ ...file("video", url, null), scene_times: times }],
    }),
  ];
}

function version(scene: number, number: number, more: Partial<CardVersion> = {}): CardVersion {
  return {
    number,
    label: `v${number}`,
    url: `/media/c${scene}-v${number}.mp4`,
    picture: `/media/p${scene}-v${number}.png`,
    verdict: "pass",
    problem: "",
    in_ad: number === 1,
    free: true,
    ...more,
  };
}

const WORDS: Record<number, Partial<CardVersion>> = {
  1: { line: "Meet the mug that keeps it hot." },
  2: { shows: "Coffee poured into the mug on a kitchen counter" },
  3: { line: "Get yours today.", shows: "The mug on a shelf" },
};

/** Opens a session whose server holds `messages` and each scene's `versions`, and waits for
 * the conversation. Gives what the owner sends and swaps. */
async function session(
  messages: Omit<Message, "seq">[],
  versions: Record<number, CardVersion[]> = Object.fromEntries(
    [1, 2, 3].map((n) => [n, [version(n, 1, WORDS[n])]]),
  ),
) {
  const numbered = messages.map((message, index) => ({ ...message, seq: index + 1 }));
  const sent: Sent[] = [];
  const used: { scene: number; version: number }[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const path = new URL(url, "http://x");
    const use = path.pathname.match(/\/scenes\/(\d+)\/use\/$/);
    if (use) {
      const scene = Number(use[1]);
      const { version: number } = JSON.parse(String(init?.body));
      used.push({ scene, version: number });
      versions[scene] = versions[scene].map((one) => ({ ...one, in_ad: one.number === number }));
      // As the server does: the swap wakes the agent, which shows the ad made again.
      numbered.push({
        ...said("agent", `Here's the ad with v${number} of scene ${scene}.`, {
          attachments: [
            { ...file("video", `/media/ad-${numbered.length}.mp4`, null), scene_times: TIMES },
          ],
        }),
        seq: numbered.length + 1,
      });
      return Response.json({ scene, versions: versions[scene] });
    }
    if (path.pathname.endsWith("/scenes/")) {
      return Response.json(
        Object.entries(versions).map(([scene, list]) => ({ scene: Number(scene), versions: list })),
      );
    }
    if (init?.method === "POST") {
      const form = init.body instanceof FormData ? init.body : null;
      const text = form ? String(form.get("text")) : JSON.parse(String(init.body)).text;
      sent.push({
        text,
        photos: form ? form.getAll("photos").map((one) => (one as File).name) : [],
        photoScenes: form ? form.getAll("photo_scenes").map(Number) : [],
      });
      const message = { ...said("user", text), seq: numbered.length + sent.length };
      return Response.json({ session: { id: "session-1", name: "Mug" }, message }, { status: 201 });
    }
    const after = Number(path.searchParams.get("after") ?? 0);
    return Response.json(numbered.filter((message) => message.seq > after));
  });
  render(
    <Chat
      sessionId="session-1"
      title="Mug"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );
  await screen.findByRole("link", { name: "shop.example › …mug" });
  /** The server posts another message, for the next poll. */
  const add = (message: Omit<Message, "seq">) =>
    numbered.push({ ...message, seq: numbered.length + sent.length + 1 });
  return { sent, used, add, user: userEvent.setup() };
}

const POLL = { timeout: 4000 };

/** The ads panel on the right. */
function panel() {
  return screen.getByRole("region", { name: "Your ads" });
}

function bar() {
  return within(panel()).getByRole("group", { name: "Your ad's scenes" });
}

/** Scene `scene`'s button on the bar under the ad. */
function sceneButton(scene: number) {
  return within(bar()).getByRole("button", { name: new RegExp(`^Scene ${scene}\\b`) });
}

/** The scene opened under the bar. */
function opened() {
  return panel().querySelector(".panel-scene") as HTMLElement;
}

function player() {
  return within(panel()).getByLabelText("Your ad's video") as HTMLVideoElement;
}

/** The opened scene's note box. */
function noteBox(scene: number) {
  return within(opened()).getByRole("textbox", { name: `Note for scene ${scene}` });
}

function addButton() {
  return within(opened()).getByRole("button", { name: "Add" });
}

/** The message box's chip for the scene notes, when there are any. */
function notesChip() {
  return screen.queryByRole("button", { name: /^\d+ scene notes?$/ });
}

/** The rows of the message box's list of scene notes. */
function noteRows() {
  const list = screen.queryByRole("list", { name: /scene notes?$/ });
  return list ? within(list).getAllByRole("listitem") : [];
}

function sendButton() {
  return screen.getByRole("button", { name: /^Send/ });
}

function pill() {
  return screen.getByRole("button", { name: /^Your ads · \d+$/ });
}

test("opening a chat with a finished ad shows the panel: the video, Download and the scene bar", async () => {
  await session(madeAd());

  expect(player().getAttribute("src")).toBe("/media/ad.mp4");
  expect(within(panel()).getByRole("link", { name: "Download" }).getAttribute("href")).toBe(
    "/media/ad.mp4",
  );
  // One video: nothing earlier to show.
  expect(within(panel()).queryByRole("button", { name: "Earlier versions" })).toBeNull();
  // One button per scene in play order, named with where each plays.
  const parts = within(bar()).getAllByRole("button");
  expect(parts.map((part) => part.getAttribute("aria-label"))).toEqual([
    "Scene 1, 0:00 to 0:04",
    "Scene 2, 0:04 to 0:08",
    "Scene 3, 0:08 to 0:15",
  ]);
  expect(parts.map((part) => part.textContent)).toEqual(["1", "2", "3"]);
  // Each as wide as its scene is long.
  expect(parts.map((part) => part.style.flexGrow)).toEqual(["4.5", "3.5", "7.25"]);
  expect(within(panel()).getByText("Tap a scene to change only that scene.")).toBeTruthy();
  // The Whole ad box shows; a scene's note box waits until a scene is opened.
  expect(
    within(panel())
      .getAllByRole("textbox")
      .map((box) => box.getAttribute("placeholder")),
  ).toEqual(["What should change in the whole ad?"]);
  // One ad: no tabs. The top bar's pill counts the finished ads.
  expect(within(panel()).queryByRole("tab")).toBeNull();
  expect(pill().textContent).toBe("Your ads · 1");
  expect(pill().getAttribute("aria-expanded")).toBe("true");
});

test("a press on a scene plays the ad from its start and opens it; a second press closes it", async () => {
  const { user } = await session(madeAd());

  await user.click(sceneButton(2));

  expect(player().currentTime).toBeCloseTo(4.5, 1);
  expect(played).toHaveLength(1);
  expect(sceneButton(2).getAttribute("aria-pressed")).toBe("true");
  expect(sceneButton(1).getAttribute("aria-pressed")).toBe("false");
  // The opened scene: its picture, name, times and what it shows, then its note box.
  await waitFor(() =>
    expect(opened().textContent).toContain("Coffee poured into the mug on a kitchen counter"),
  );
  expect(opened().textContent).toContain("Scene 2");
  expect(opened().textContent).toContain("0:04–0:08");
  expect(opened().querySelector("img")?.getAttribute("src")).toBe("/media/p2-v1.png");
  const box = within(opened()).getByRole("textbox", { name: "Note for scene 2" });
  expect(box.getAttribute("placeholder")).toBe("What should change in this scene?");
  expect(within(panel()).queryByText(/^Tap a scene/)).toBeNull();

  // Played to the scene's end, the ad plays on into the next scene.
  const pause = vi.mocked(HTMLMediaElement.prototype.pause);
  player().currentTime = 7.99;
  fireEvent.timeUpdate(player());
  player().currentTime = 8.2;
  fireEvent.timeUpdate(player());
  expect(pause).not.toHaveBeenCalled();

  await user.click(sceneButton(2));
  expect(sceneButton(2).getAttribute("aria-pressed")).toBe("false");
  expect(opened()).toBeNull();
  expect(played).toHaveLength(1);

  await user.click(sceneButton(3));
  expect(player().currentTime).toBeCloseTo(8, 1);
  expect(within(opened()).getByRole("textbox", { name: "Note for scene 3" })).toBeTruthy();
  // A line the scene says shows in quotes.
  await waitFor(() => expect(opened().textContent).toContain("“Get yours today.”"));
  expect(opened().textContent).not.toContain("The mug on a shelf");
});

test("the scene playing is lightly marked on the bar while the ad plays", async () => {
  await session(madeAd());

  player().currentTime = 5;
  fireEvent.play(player());
  fireEvent.timeUpdate(player());

  await waitFor(() => expect(sceneButton(2).classList.contains("playing")).toBe(true));
  expect(sceneButton(1).classList.contains("playing")).toBe(false);

  fireEvent.pause(player());
  await waitFor(() => expect(sceneButton(2).classList.contains("playing")).toBe(false));
});

test("Add moves a scene's note to the message box, and one send sends every note in order", async () => {
  const { sent, user } = await session(madeAd());

  await user.click(sceneButton(3));
  expect(addButton().hasAttribute("disabled")).toBe(true);
  await user.type(noteBox(3), "Bigger logo");
  await user.click(addButton());

  // The note box is empty again and the scene stays open for the next note.
  expect((noteBox(3) as HTMLTextAreaElement).value).toBe("");
  expect(sceneButton(3).getAttribute("aria-pressed")).toBe("true");
  expect(notesChip()?.textContent).toBe("1 scene note");
  expect(notesChip()?.getAttribute("aria-expanded")).toBe("true");
  expect(noteRows().map((row) => row.textContent)).toEqual(["Scene 3Bigger logo"]);

  // A second note on the same scene, with a photo; then one on scene 1, added with Enter.
  const shelf = new File(["x"], "shelf.png", { type: "image/png" });
  await user.upload(within(opened()).getByLabelText("Photos or videos for scene 3"), shelf);
  expect(addButton().hasAttribute("disabled")).toBe(true);
  await user.type(noteBox(3), "Like this shelf");
  await user.click(addButton());
  expect(within(opened()).queryByRole("img", { name: /^Photo for scene 3/ })).toBeNull();
  await user.click(sceneButton(1));
  await user.type(noteBox(1), "Warmer light{Enter}");
  expect((noteBox(1) as HTMLTextAreaElement).value).toBe("");

  expect(notesChip()?.textContent).toBe("3 scene notes");
  expect(noteRows().map((row) => row.textContent)).toEqual([
    "Scene 1Warmer light",
    "Scene 3Bigger logo",
    "Scene 3Like this shelf1 photo",
  ]);
  expect(sceneButton(1).classList.contains("noted")).toBe(true);
  expect(sceneButton(2).classList.contains("noted")).toBe(false);
  expect(sceneButton(3).classList.contains("noted")).toBe(true);
  expect(within(panel()).queryByRole("button", { name: /^Fix/ })).toBeNull();

  // The chip closes and opens the list.
  await user.click(notesChip()!);
  expect(noteRows()).toEqual([]);
  await user.click(notesChip()!);
  expect(noteRows()).toHaveLength(3);

  // Nothing typed: the notes alone are something to send.
  expect(sendButton().hasAttribute("disabled")).toBe(false);
  await user.click(sendButton());

  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0]).toEqual({
    text: "Scene 1: Warmer light\nScene 3: Bigger logo\nScene 3: Like this shelf",
    photos: ["shelf.png"],
    photoScenes: [3],
  });
  await waitFor(() => expect(notesChip()).toBeNull());
  expect(sceneButton(1).classList.contains("noted")).toBe(false);
  expect(sceneButton(3).classList.contains("noted")).toBe(false);
});

test("a press on a note's words changes them: Enter saves, empty removes, Escape leaves it", async () => {
  const { user } = await session(madeAd());
  await user.click(sceneButton(2));
  await user.type(noteBox(2), "Slower{Enter}");
  await user.type(noteBox(2), "Brighter{Enter}");

  await user.click(screen.getByRole("button", { name: "Slower" }));
  const field = screen.getByRole("textbox", { name: "Change this note" });
  expect((field as HTMLInputElement).value).toBe("Slower");
  expect(document.activeElement).toBe(field);
  await user.clear(field);
  await user.type(field, "Much slower{Enter}");
  expect(noteRows().map((row) => row.textContent)).toEqual([
    "Scene 2Much slower",
    "Scene 2Brighter",
  ]);

  await user.click(screen.getByRole("button", { name: "Brighter" }));
  await user.type(screen.getByRole("textbox", { name: "Change this note" }), " still{Escape}");
  expect(noteRows().map((row) => row.textContent)).toEqual([
    "Scene 2Much slower",
    "Scene 2Brighter",
  ]);

  // Leaving the field saves too.
  await user.click(screen.getByRole("button", { name: "Brighter" }));
  await user.type(screen.getByRole("textbox", { name: "Change this note" }), " again");
  await user.click(noteBox(2));
  expect(noteRows().map((row) => row.textContent)).toEqual([
    "Scene 2Much slower",
    "Scene 2Brighter again",
  ]);

  await user.click(screen.getByRole("button", { name: "Much slower" }));
  await user.clear(screen.getByRole("textbox", { name: "Change this note" }));
  await user.keyboard("{Enter}");
  expect(noteRows().map((row) => row.textContent)).toEqual(["Scene 2Brighter again"]);
  expect(sceneButton(2).classList.contains("noted")).toBe(true);

  await user.click(screen.getByRole("button", { name: "Remove the note on scene 2" }));
  expect(notesChip()).toBeNull();
  expect(sceneButton(2).classList.contains("noted")).toBe(false);
});

test("notes go with the typed words after a blank line; a refused send keeps them all", async () => {
  const { sent, user } = await session(madeAd());
  let refuse = true;
  const fetching = globalThis.fetch;
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    if (init?.method === "POST" && refuse) {
      refuse = false;
      return Response.json({ text: ["Something went wrong here."] }, { status: 400 });
    }
    return fetching(url, init);
  });
  await user.click(sceneButton(2));
  await user.type(noteBox(2), "Slower{Enter}");
  await user.type(screen.getByRole("textbox", { name: "Message" }), "And keep the music.");

  await user.click(sendButton());

  expect(await screen.findByText("Something went wrong here.")).toBeTruthy();
  expect(sent).toEqual([]);
  expect(notesChip()?.textContent).toBe("1 scene note");
  expect(sceneButton(2).classList.contains("noted")).toBe(true);
  expect((screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement).value).toBe(
    "And keep the music.",
  );

  await user.click(sendButton());
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0].text).toBe("Scene 2: Slower\n\nAnd keep the music.");
  await waitFor(() => expect(notesChip()).toBeNull());
});

test("while the agent works, a note in the list turns the button into the return arrow", async () => {
  const { user } = await session([
    ...madeAd(),
    said("user", "Make it brighter"),
    said("notice", "Remaking scene 1's clip.", { step: step(1, "started") }),
  ]);
  await screen.findByRole("button", { name: "Pause" });
  await user.click(sceneButton(2));
  await user.type(noteBox(2), "Slower{Enter}");
  expect(screen.queryByRole("button", { name: "Pause" })).toBeNull();
  expect(sendButton().getAttribute("aria-label")).toBe("Send, the agent reads it next");
});

test("the ads button is available during the first ad and the panel opens when it finishes", async () => {
  const making = madeAd();
  const finished = making.pop()!;
  const { add, user } = await session(making);
  // Pictures and clips land in the chat. The owner can open their scene cards.
  expect(screen.getAllByLabelText("Video the agent made").length).toBeGreaterThan(0);
  expect(screen.queryByRole("region", { name: "Your ads" })).toBeNull();
  expect(pill().getAttribute("aria-expanded")).toBe("false");
  expect(screen.queryByRole("group", { name: /scenes$/ })).toBeNull();

  add(finished);
  await screen.findByRole("region", { name: "Your ads" }, POLL);
  expect(player().getAttribute("src")).toBe("/media/ad.mp4");
  expect(within(bar()).getAllByRole("button")).toHaveLength(3);

  await user.click(within(panel()).getByRole("button", { name: "Close your ads" }));
  expect(screen.queryByRole("region", { name: "Your ads" })).toBeNull();
  expect(pill().getAttribute("aria-expanded")).toBe("false");

  // The ad changed and finished again: the panel stays closed.
  add(
    said("agent", "Here's the ad again.", {
      attachments: [{ ...file("video", "/media/ad-2.mp4", null), scene_times: TIMES }],
    }),
  );
  await screen.findByText("Here's the ad again.", {}, POLL);
  expect(screen.queryByRole("region", { name: "Your ads" })).toBeNull();

  await user.click(pill());
  expect(player().getAttribute("src")).toBe("/media/ad-2.mp4");
});

test("a scene being fixed says so on the opened scene, and the panel stays", async () => {
  const { user } = await session([
    ...madeAd(),
    said("user", "Scene 2: Warmer light"),
    said("notice", "Remaking scene 2's clip.", { step: step(2, "started") }),
  ]);
  await user.click(sceneButton(2));
  expect(opened().textContent).toContain("Being fixed");
});

test("an ad made before scene times were kept still has a button per scene that opens it", async () => {
  const { user } = await session(madeAd(null));

  expect(
    within(bar())
      .getAllByRole("button")
      .map((one) => one.getAttribute("aria-label")),
  ).toEqual(["Scene 1", "Scene 2", "Scene 3"]);

  await user.click(sceneButton(1));

  expect(within(opened()).getByRole("textbox", { name: "Note for scene 1" })).toBeTruthy();
  expect(opened().textContent).not.toMatch(/\d:\d\d–/);
  expect(played).toHaveLength(0);
});

test("a finished ad is a small card in the chat's Latest version box; an older video's card says Earlier version", async () => {
  const { user } = await session([
    ...madeAd(),
    said("agent", "Here's the new one.", {
      // Its scenes end at 0:15; the end card plays on to 0:18.
      attachments: [
        { ...file("video", "/media/ad-2.mp4", null), scene_times: TIMES, seconds: 18.5 },
      ],
    }),
  ]);
  const thread = screen.getByRole("list", { name: "Conversation" });
  // No player for the ad in the chat: a card with its name, the whole video's length (end card
  // included) and Watch. The first video's length wasn't kept, so its card shows none.
  expect(within(thread).queryByLabelText("Your ad's video")).toBeNull();
  const cards = within(thread).getAllByRole("button", { name: /^Your ad/ });
  expect(cards.map((card) => card.textContent)).toEqual([
    "Your adEarlier version",
    "Your ad0:18 · WatchNew",
  ]);
  // Its picture: the first scene as it is in the ad.
  await waitFor(() =>
    expect(cards[1].querySelector("img")?.getAttribute("src")).toBe("/media/p1-v1.png"),
  );

  await user.click(within(panel()).getByRole("button", { name: "Close your ads" }));
  await user.click(cards[1]);
  expect(player().getAttribute("src")).toBe("/media/ad-2.mp4");
  expect(within(panel()).queryByRole("list", { name: "Earlier versions" })).toBeNull();

  await user.click(within(panel()).getByRole("button", { name: "Close your ads" }));
  await user.click(cards[0]);
  expect(within(panel()).getByRole("list", { name: "Earlier versions" })).toBeTruthy();
});

test("earlier versions list the older videos newest first, each to play and download, with a way back", async () => {
  const again = (n: number) =>
    said("agent", `Take ${n}.`, {
      attachments: [{ ...file("video", `/media/ad-${n}.mp4`, null), scene_times: TIMES }],
    });
  const { user } = await session([...madeAd(), again(2), again(3)]);
  expect(player().getAttribute("src")).toBe("/media/ad-3.mp4");
  expect(within(panel()).getByRole("link", { name: "Download" }).getAttribute("href")).toBe(
    "/media/ad-3.mp4",
  );

  await user.click(within(panel()).getByRole("button", { name: "Earlier versions" }));
  const list = within(panel()).getByRole("list", { name: "Earlier versions" });
  const items = within(list).getAllByRole("listitem");
  expect(items.map((item) => item.querySelector("span")?.textContent)).toEqual([
    "Version 2",
    "Version 1",
  ]);
  expect(within(list).getByRole("link", { name: "Download version 1" }).getAttribute("href")).toBe(
    "/media/ad.mp4",
  );

  await user.click(within(list).getByRole("button", { name: "Play version 1" }));
  const earlier = within(panel()).getByLabelText("Your ad's earlier version");
  expect(earlier.getAttribute("src")).toBe("/media/ad.mp4");

  await user.click(within(panel()).getByRole("button", { name: "Back to the newest" }));
  expect(player().getAttribute("src")).toBe("/media/ad-3.mp4");
});

test("an opened scene with several versions swaps one in for free, and Undo swaps back", async () => {
  const { used, user } = await session(madeAd(), {
    1: [version(1, 1)],
    2: [version(2, 1, { verdict: "fail" }), version(2, 2, { in_ad: false, verdict: "fail" })],
    3: [version(3, 1)],
  });
  await user.click(sceneButton(2));
  const strip = await within(opened()).findByRole("list", { name: "Scene 2's clips" });
  expect(
    within(opened()).getByText("No version passed the check. Pick the best one."),
  ).toBeTruthy();

  await user.click(within(strip).getByRole("button", { name: /^v2/ }));
  // The version previews in the opened scene itself.
  expect(within(opened()).getByLabelText("Scene 2's v2")).toBeTruthy();
  await user.click(within(opened()).getByRole("button", { name: "Use this in the ad" }));

  await within(opened()).findByText("v2 is in the ad now");
  expect(used).toEqual([{ scene: 2, version: 2 }]);
  // The ad made again lands as the newest video: the scene stays open with its Undo.
  await screen.findByText("Here's the ad with v2 of scene 2.", {}, POLL);
  await waitFor(() => expect(player().getAttribute("src")).toMatch(/ad-\d+\.mp4$/));
  expect(within(opened()).getByText("v2 is in the ad now")).toBeTruthy();

  await user.click(within(opened()).getByRole("button", { name: "Undo" }));
  await waitFor(() => expect(used).toHaveLength(2));
  expect(used[1]).toEqual({ scene: 2, version: 1 });
});

test("a version that needs refilming can be asked for from the opened scene", async () => {
  const { user } = await session(madeAd(), {
    1: [version(1, 1)],
    2: [version(2, 1), version(2, 2, { in_ad: false, free: false, refilm: "The voice changed." })],
    3: [version(3, 1)],
  });
  await user.click(sceneButton(2));
  const strip = await within(opened()).findByRole("list", { name: "Scene 2's clips" });
  await user.click(within(strip).getByRole("button", { name: /^v2/ }));

  expect(within(opened()).getByText("The voice changed.")).toBeTruthy();
  await user.click(within(opened()).getByRole("button", { name: "Ask to refilm this version" }));

  // Straight to the message box's list; the note box stays empty.
  expect((noteBox(2) as HTMLTextAreaElement).value).toBe("");
  expect(noteRows().map((row) => row.textContent)).toEqual(["Scene 2Please refilm v2 of scene 2."]);
  expect(sceneButton(2).classList.contains("noted")).toBe(true);
});

test("a note the app suggests opens the panel on its scene, filled in", async () => {
  const { add, user } = await session(madeAd());
  await user.click(within(panel()).getByRole("button", { name: "Close your ads" }));

  add(
    said("notice", "The check didn't see the change.", {
      suggested_note: { scene: 3, text: "Show the logo bigger" },
    }),
  );

  await screen.findByRole("region", { name: "Your ads" }, POLL);
  expect(sceneButton(3).getAttribute("aria-pressed")).toBe("true");
  const box = within(opened()).getByRole("textbox", { name: "Note for scene 3" });
  expect((box as HTMLTextAreaElement).value).toBe("Show the logo bigger");
  expect(within(opened()).getByText("Suggested")).toBeTruthy();
  expect(noteRows()).toEqual([]);

  // Add moves it to the list like any note, and the box is the owner's again.
  await user.click(addButton());
  expect(noteRows().map((row) => row.textContent)).toEqual(["Scene 3Show the logo bigger"]);
  expect((noteBox(3) as HTMLTextAreaElement).value).toBe("");
  expect(within(opened()).queryByText("Suggested")).toBeNull();
});

test("on a phone the panel waits for the pill, covers the chat, and closes with ✕ or a swipe right", async () => {
  vi.stubGlobal("matchMedia", (query: string) => ({
    matches: query.includes("max-width") || query === "(pointer: coarse)",
  }));
  const making = madeAd();
  const finished = making.pop()!;
  const { user } = await session(madeAd());

  // Opening a chat doesn't open it here.
  expect(screen.queryByRole("region", { name: "Your ads" })).toBeNull();
  await user.click(pill());
  expect(panel()).toBeTruthy();

  await user.click(within(panel()).getByRole("button", { name: "Close your ads" }));
  expect(screen.queryByRole("region", { name: "Your ads" })).toBeNull();

  await user.click(pill());
  fireEvent.pointerDown(panel(), { pointerId: 1, isPrimary: true, clientX: 40, clientY: 300 });
  fireEvent.pointerMove(panel(), { pointerId: 1, isPrimary: true, clientX: 90, clientY: 305 });
  fireEvent.pointerUp(panel(), { pointerId: 1, isPrimary: true, clientX: 160, clientY: 305 });
  expect(screen.queryByRole("region", { name: "Your ads" })).toBeNull();
  cleanup();

  // An ad finished while the owner watches opens it.
  const watching = await session(making);
  watching.add(finished);
  expect(await screen.findByRole("region", { name: "Your ads" }, POLL)).toBeTruthy();
});
