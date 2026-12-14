import {
  act,
  cleanup,
  fireEvent,
  render,
  renderHook,
  screen,
  within,
} from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import { isAnAdvertWord, readsLikeAnAdvert } from "./advertNames";
import { checkClip } from "./api";
import type { CardVersion, Message, PlanCard, ScenePlanRevision } from "./api";
import { useSceneWork } from "./sceneWork";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function message(seq: number, parts: Partial<Message>): Message {
  return {
    seq,
    role: "agent",
    level: "",
    text: "",
    created_at: "2026-11-30T10:00:00Z",
    attachments: [],
    step: null,
    suggested_note: null,
    ...parts,
  };
}

/** The answered Ideas card's three ideas. */
function ideasCard(): PlanCard {
  const idea = (title: string) => ({
    kind: "story",
    why: "",
    seconds: 15,
    title,
    built_on: "",
    opens: "",
  });
  return {
    id: 5,
    opening: "",
    buy: "",
    questions: [
      {
        key: "plan",
        asks: "Which ideas?",
        choices: [idea("The Empty Tomb"), idea("Solid Silver"), idea("A Gift")],
        pick: 0,
      },
    ],
    state: "answered",
    answer: null,
  };
}

function clip(ad: number, number: number): CardVersion {
  return {
    number,
    clip: ad * 10 + number,
    label: `v${number}`,
    url: `/media/ad${ad}-clip${number}.mp4`,
    picture: null,
    verdict: "pass",
    problem: "",
    line: `Ad ${ad}'s version ${number}.`,
    in_ad: number === 1,
    free: true,
  };
}

/** The ads panel on the right. */
function panel() {
  return within(screen.getByRole("region", { name: "Your ads" }));
}

/** Chooses ad `ad`'s tab and opens its scene `scene`, unless it is open, and gives it. */
function openScene(ad: number, scene: number) {
  const tab = panel().getByRole("tab", { name: new RegExp(`^Ad ${ad}\\b`) });
  if (tab.getAttribute("aria-selected") !== "true") fireEvent.click(tab);
  const bar = panel().getByRole("group", { name: `Ad ${ad}'s scenes` });
  const button = within(bar).getByRole("button", { name: new RegExp(`^Scene ${scene}\\b`) });
  if (button.getAttribute("aria-pressed") !== "true") fireEvent.click(button);
  return within(panel().getByRole("article", { name: `Scene ${scene}` }).parentElement!);
}

function finished(seq: number, ad: number) {
  return message(seq, {
    ad,
    attachments: [{ ad, kind: "video", position: 1, scene: null, url: `/media/ad${ad}.mp4` }],
  });
}

async function renderMarkableAd({ earlier = false, fails = false } = {}) {
  const times = [
    { scene: 1, start: 0, end: 4 },
    { scene: 2, start: 4, end: 8 },
    { scene: 3, start: 8, end: 16 },
  ];
  const marked = (seq: number, position: number, url: string) =>
    message(seq, {
      ad: 1,
      attachments: [{ kind: "video", position, scene: null, url, scene_times: times }],
    });
  const conversation = [
    ...(earlier ? [marked(19, 3, "/media/earlier.mp4")] : []),
    marked(41, 5, "/media/finished.mp4"),
  ];
  const sent: unknown[] = [];
  const paused = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  vi.stubGlobal("fetch", async (url: string, request?: RequestInit) => {
    const path = new URL(url, "http://test");
    if (path.pathname.endsWith("/scenes/")) return Response.json([]);
    if (request?.method === "POST") {
      sent.push(JSON.parse(String(request.body)));
      if (fails) return Response.json({ detail: "Could not save." }, { status: 500 });
      const added = message(42, { role: "user", text: "Marked fixes received." });
      conversation.push(added);
      return Response.json({ message: added, session: { id: "session-1", name: "Mug" } });
    }
    const after = Number(path.searchParams.get("after") ?? 0);
    return Response.json(conversation.filter((one) => one.seq > after));
  });
  await renderChat();
  return { sent, paused };
}

function openMarkFix() {
  const trigger = panel().getByRole("button", { name: "Mark a fix" });
  fireEvent.click(trigger);
  const dialog = screen.getByRole("dialog", { name: "Your ad" });
  const inPanel = within(dialog);
  const player = inPanel.getByLabelText("Video to mark") as HTMLVideoElement;
  Object.defineProperty(player, "duration", { value: 16 });
  fireEvent.loadedMetadata(player);
  return { trigger, dialog, inPanel, player };
}

function markTime(player: HTMLVideoElement, at: number) {
  player.currentTime = at;
  fireEvent.timeUpdate(player);
}

function addMark(
  inPanel: ReturnType<typeof within>,
  player: HTMLVideoElement,
  at: number,
  words: string,
) {
  markTime(player, at);
  fireEvent.change(inPanel.getByRole("textbox", { name: "What should change here?" }), {
    target: { value: words },
  });
  fireEvent.click(inPanel.getByRole("button", { name: "Add fix" }));
}

test("marking a finished ad opens that video and one tenth controls update the scene chip", async () => {
  const { paused } = await renderMarkableAd();
  const { trigger, inPanel, player } = openMarkFix();
  // The actions read Download, Share, Mark a fix.
  const share = panel().getByRole("link", { name: "Download" }).nextElementSibling;
  expect(share?.textContent).toBe("Share");
  expect(share?.nextElementSibling).toBe(trigger);
  expect(player.getAttribute("src")).toBe("/media/finished.mp4");
  expect(player.controls).toBe(false);
  expect(player.muted).toBe(false);
  expect(document.activeElement).toBe(inPanel.getByRole("button", { name: "Close Mark a fix" }));
  markTime(player, 5);
  expect(inPanel.getByText("0:05 · Scene 2")).toBeTruthy();
  fireEvent.click(inPanel.getByRole("button", { name: "Forward a tenth of a second" }));
  expect(player.currentTime).toBe(5.1);
  fireEvent.click(inPanel.getByRole("button", { name: "Back a tenth of a second" }));
  expect(player.currentTime).toBe(5);
  const add = inPanel.getByRole("button", { name: "Add fix" }) as HTMLButtonElement;
  const field = inPanel.getByRole("textbox", {
    name: "What should change here?",
  }) as HTMLTextAreaElement;
  expect(add.disabled).toBe(true);
  fireEvent.change(field, { target: { value: "Show the handle." } });
  expect(paused).toHaveBeenCalled();
  expect(add.disabled).toBe(false);
  fireEvent.click(add);
  expect(inPanel.getByRole("heading", { name: "Fixes · 1" })).toBeTruthy();
  expect(inPanel.getByText("Scene 2 · 0:05")).toBeTruthy();
  expect(inPanel.getByText("Show the handle.")).toBeTruthy();
  expect(field.value).toBe("");
});

test.each([false, true])(
  "sending two out-of-order fixes keeps their time order (fails: %s)",
  async (fails) => {
    const { sent } = await renderMarkableAd({ fails });
    const { inPanel, player } = openMarkFix();
    addMark(inPanel, player, 9, "Show the back.");
    addMark(inPanel, player, 5, "Show the handle.");
    addMark(inPanel, player, 2, "Remove this.");
    fireEvent.click(inPanel.getByRole("button", { name: "Remove fix: Remove this." }));
    expect(inPanel.getAllByRole("listitem").map((row) => row.textContent)).toEqual([
      "Scene 2 · 0:05Show the handle.",
      "Scene 3 · 0:09Show the back.",
    ]);
    fireEvent.click(inPanel.getByRole("button", { name: /Scene 2 · 0:05/ }));
    expect(player.currentTime).toBe(5);
    await act(async () => fireEvent.click(inPanel.getByRole("button", { name: "Send 2 fixes" })));
    expect(sent).toEqual([
      {
        text: "",
        fixes: {
          video: { message: 41, position: 5 },
          fixes: [
            { at: 5, words: "Show the handle.", boxes: [] },
            { at: 9, words: "Show the back.", boxes: [] },
          ],
        },
      },
    ]);
    if (fails) {
      expect(inPanel.getByRole("alert").textContent).toMatch(/couldn’t send/i);
      expect(inPanel.getAllByRole("listitem")).toHaveLength(2);
    } else {
      expect(screen.queryByRole("dialog", { name: "Your ad" })).toBeNull();
      expect(screen.getByText("Marked fixes received.")).toBeTruthy();
    }
  },
);

test("leaving asks about either added fixes or unadded words and restores focus", async () => {
  await renderMarkableAd();
  const { trigger, inPanel, player } = openMarkFix();
  addMark(inPanel, player, 5, "Show the handle.");
  const leavingPage = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(leavingPage);
  expect(leavingPage.defaultPrevented).toBe(true);
  fireEvent.click(inPanel.getByRole("button", { name: "Close Mark a fix" }));
  const confirming = within(screen.getByRole("alertdialog", { name: "Leave without sending?" }));
  expect(document.activeElement).toBe(confirming.getByRole("button", { name: "Keep marking" }));
  fireEvent.click(confirming.getByRole("button", { name: "Keep marking" }));
  expect(inPanel.getByText("Show the handle.")).toBeTruthy();
  fireEvent.keyDown(inPanel.getByRole("button", { name: "Close Mark a fix" }), { key: "Escape" });
  fireEvent.click(screen.getByRole("button", { name: "Leave" }));
  expect(screen.queryByRole("dialog", { name: "Your ad" })).toBeNull();
  expect(document.activeElement).toBe(trigger);

  const reopened = openMarkFix().inPanel;
  expect(reopened.getByRole("heading", { name: "Fixes" })).toBeTruthy();
  fireEvent.change(reopened.getByRole("textbox", { name: "What should change here?" }), {
    target: { value: "Not yet added." },
  });
  fireEvent.click(reopened.getByRole("button", { name: "Close Mark a fix" }));
  expect(screen.getByRole("alertdialog", { name: "Leave without sending?" })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Leave" }));
  const empty = openMarkFix().inPanel;
  fireEvent.click(empty.getByRole("button", { name: "Close Mark a fix" }));
  expect(screen.queryByRole("alertdialog")).toBeNull();
  expect(screen.queryByRole("dialog", { name: "Your ad" })).toBeNull();
});

test("marks the earlier video's own message and position", async () => {
  const { sent } = await renderMarkableAd({ earlier: true });
  fireEvent.click(panel().getByRole("button", { name: "Earlier versions" }));
  fireEvent.click(panel().getByRole("button", { name: "Play version 1" }));
  const { inPanel, player } = openMarkFix();
  expect(player.getAttribute("src")).toBe("/media/earlier.mp4");
  const words = "  Watch the handle.\n";
  addMark(inPanel, player, 5, words);
  await act(async () => fireEvent.click(inPanel.getByRole("button", { name: "Send 1 fix" })));
  expect(sent).toEqual([
    {
      text: "",
      fixes: {
        video: { message: 19, position: 3 },
        fixes: [{ at: 5, words, boxes: [] }],
      },
    },
  ]);
});

test("a fix send holds at most ten marks", async () => {
  await renderMarkableAd();
  const { inPanel, player } = openMarkFix();
  for (let number = 1; number <= 10; number++) {
    addMark(inPanel, player, number, `Change ${number}.`);
  }
  const add = inPanel.getByRole("button", { name: "Add fix" }) as HTMLButtonElement;
  expect(add.disabled).toBe(true);
  // Nothing can be typed that couldn't be added, so Send is never held back at the limit.
  expect(noteBox(inPanel).disabled).toBe(true);
  expect(inPanel.queryByText("Add your note first, then send.")).toBeNull();
  const send = inPanel.getByRole("button", { name: "Send 10 fixes" }) as HTMLButtonElement;
  expect(send.disabled).toBe(false);
  expect(inPanel.getByRole("heading", { name: "Fixes · 10" })).toBeTruthy();
  expect(inPanel.getByText("10 fixes is the most for one send.")).toBeTruthy();
  expect(inPanel.getAllByRole("listitem")).toHaveLength(10);
  fireEvent.click(inPanel.getByRole("button", { name: "Remove fix: Change 10." }));
  expect(noteBox(inPanel).disabled).toBe(false);
});

function sentWords(sent: unknown[]) {
  return (sent as { fixes: { fixes: { words: string }[] } }[]).map((body) =>
    body.fixes.fixes.map((fix) => fix.words),
  );
}

function noteBox(inPanel: ReturnType<typeof within>) {
  return inPanel.getByRole("textbox", { name: "What should change here?" }) as HTMLTextAreaElement;
}

test("Enter adds the typed fix and keeps the note box focused; Shift+Enter and composing don't", async () => {
  const { sent } = await renderMarkableAd();
  const { inPanel, player } = openMarkFix();
  markTime(player, 5);
  const field = noteBox(inPanel);
  field.focus();
  expect(fireEvent.keyDown(field, { key: "Enter" })).toBe(false);
  expect(inPanel.queryByRole("list", { name: "Marked fixes" })).toBeNull();
  expect(field.value).toBe("");

  fireEvent.change(field, { target: { value: "Show the handle." } });
  const newLine = fireEvent.keyDown(field, { key: "Enter", shiftKey: true });
  expect(newLine).toBe(true);
  const composing = fireEvent.keyDown(field, { key: "Enter", isComposing: true });
  expect(composing).toBe(true);
  const safariComposing = fireEvent.keyDown(field, { key: "Enter", keyCode: 229 });
  expect(safariComposing).toBe(true);
  expect(inPanel.queryByRole("list", { name: "Marked fixes" })).toBeNull();

  const adding = fireEvent.keyDown(field, { key: "Enter" });
  expect(adding).toBe(false);
  expect(inPanel.getByRole("heading", { name: "Fixes · 1" })).toBeTruthy();
  expect(inPanel.getByText("Show the handle.")).toBeTruthy();
  expect(field.value).toBe("");
  expect(document.activeElement).toBe(field);
  expect(sent).toEqual([]);
});

test("clicking Add fix leaves focus in the note box", async () => {
  await renderMarkableAd();
  const { inPanel, player } = openMarkFix();
  addMark(inPanel, player, 5, "Show the handle.");
  expect(document.activeElement).toBe(noteBox(inPanel));
});

test("Send waits for typed words to be added, then sends every fix", async () => {
  const { sent } = await renderMarkableAd();
  const { inPanel, player } = openMarkFix();
  addMark(inPanel, player, 2, "Show the handle.");
  addMark(inPanel, player, 5, "Show the back.");
  fireEvent.change(noteBox(inPanel), { target: { value: "Brighter here." } });
  const send = inPanel.getByRole("button", { name: "Send 2 fixes" }) as HTMLButtonElement;
  expect(send.disabled).toBe(true);
  expect(inPanel.getByText("Add your note first, then send.")).toBeTruthy();
  fireEvent.click(inPanel.getByRole("button", { name: "Add fix" }));
  expect(inPanel.queryByText("Add your note first, then send.")).toBeNull();
  await act(async () => fireEvent.click(inPanel.getByRole("button", { name: "Send 3 fixes" })));
  expect(sentWords(sent)).toEqual([["Show the handle.", "Show the back.", "Brighter here."]]);
});

test("clearing typed words makes Send ready again and sends only the added fixes", async () => {
  const { sent } = await renderMarkableAd();
  const { inPanel, player } = openMarkFix();
  addMark(inPanel, player, 2, "Show the handle.");
  addMark(inPanel, player, 5, "Show the back.");
  fireEvent.change(noteBox(inPanel), { target: { value: "Maybe this." } });
  expect(inPanel.getByText("Add your note first, then send.")).toBeTruthy();
  fireEvent.change(noteBox(inPanel), { target: { value: "  " } });
  expect(inPanel.queryByText("Add your note first, then send.")).toBeNull();
  const send = inPanel.getByRole("button", { name: "Send 2 fixes" }) as HTMLButtonElement;
  expect(send.disabled).toBe(false);
  await act(async () => fireEvent.click(send));
  expect(sentWords(sent)).toEqual([["Show the handle.", "Show the back."]]);
});

/** A chat whose three ads are finished, each with two versions of its scene 1. */
async function renderThreeAds() {
  const conversation = [
    message(1, { role: "user", text: "Make three ads for my mug." }),
    ...[1, 2, 3].flatMap((ad) => [
      message(2 * ad, {
        ad,
        attachments: [{ ad, kind: "video", position: 1, scene: 1, url: clip(ad, 1).url }],
      }),
      finished(2 * ad + 1, ad),
    ]),
    message(8, { plan_card: ideasCard() }),
    message(9, {
      role: "user",
      answers_plan_card: 5,
      plan_card_answer: { plan: [0, 1, 2], ads: [1, 2, 3] } as PlanCard["answer"],
    }),
  ];
  const scenes = [1, 2, 3].map((ad) => ({ ad, scene: 1, versions: [clip(ad, 1), clip(ad, 2)] }));
  const swaps: unknown[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const path = new URL(url, "http://test");
    if (path.pathname.endsWith("/scenes/1/use/")) {
      const ad = Number(path.searchParams.get("ad"));
      const { version } = JSON.parse(String(init?.body));
      swaps.push({ ad, version });
      const scene = scenes.find((one) => one.ad === ad)!;
      scene.versions = scene.versions.map((one) => ({ ...one, in_ad: one.number === version }));
      return Response.json(scene);
    }
    if (path.pathname.endsWith("/scenes/")) return Response.json(scenes);
    const after = Number(path.searchParams.get("after") ?? 0);
    return Response.json(conversation.filter((one) => one.seq > after));
  });
  await renderChat();
  return { swaps };
}

test("three finished ads make three tabs, each with its own video and versions of scene 1", async () => {
  const { swaps } = await renderThreeAds();

  expect(screen.getByRole("button", { name: "Your ads · 3" })).toBeTruthy();
  const tabs = panel().getAllByRole("tab");
  expect(tabs.map((tab) => tab.textContent)).toEqual(["Ad 1", "Ad 2", "Ad 3"]);
  // It opens on the ad finished last.
  expect(tabs[2].getAttribute("aria-selected")).toBe("true");
  expect(panel().getByLabelText("Ad 3's video").getAttribute("src")).toBe("/media/ad3.mp4");
  fireEvent.click(tabs[0]);
  expect(panel().getByLabelText("Ad 1's video").getAttribute("src")).toBe("/media/ad1.mp4");
  expect(panel().queryByLabelText("Ad 3's video")).toBeNull();
  // The arrow keys move between the tabs.
  fireEvent.keyDown(tabs[0], { key: "ArrowRight" });
  expect(panel().getByRole("tab", { name: "Ad 2" }).getAttribute("aria-selected")).toBe("true");
  expect(document.activeElement).toBe(panel().getByRole("tab", { name: "Ad 2" }));
  fireEvent.keyDown(document.activeElement!, { key: "ArrowLeft" });
  expect(panel().getByRole("tab", { name: "Ad 1" }).getAttribute("aria-selected")).toBe("true");

  // In the chat each ad is a small card named with its idea's title; a press opens its tab.
  const thread = within(screen.getByRole("list", { name: "Conversation" }));
  const cards = thread.getAllByRole("button", { name: /^Ad \d/ });
  expect(cards.map((card) => card.querySelector("strong")?.textContent)).toEqual([
    "Ad 1 · The Empty Tomb",
    "Ad 2 · Solid Silver",
    "Ad 3 · A Gift",
  ]);
  fireEvent.click(cards[2]);
  expect(panel().getByRole("tab", { name: "Ad 3" }).getAttribute("aria-selected")).toBe("true");
  fireEvent.click(tabs[0]);

  const second = openScene(2, 1);
  expect(panel().getByLabelText("Ad 2's video").getAttribute("src")).toBe("/media/ad2.mp4");
  await screen.findByText("“Ad 2's version 1.”");
  fireEvent.click(second.getByRole("button", { name: /v2/ }));
  await act(async () => {
    fireEvent.click(second.getByRole("button", { name: "Use this in the ad" }));
  });

  expect(openScene(2, 1).getByText("“Ad 2's version 2.”")).toBeTruthy();
  expect(swaps).toEqual([{ ad: 2, version: 2 }]);
  expect(openScene(1, 1).getByText("“Ad 1's version 1.”")).toBeTruthy();
});

test("the finished ad in the panel opens full screen from its own button", async () => {
  await renderThreeAds();
  const video = panel().getByLabelText<HTMLVideoElement>("Ad 3's video");
  const request = vi.fn().mockResolvedValue(undefined);
  video.requestFullscreen = request;

  fireEvent.click(panel().getByRole("button", { name: "Watch Ad 3's video full screen" }));

  expect(request).toHaveBeenCalledOnce();
});

test("nothing in a chat with finished ads is named the way ad blockers hide", async () => {
  await renderThreeAds();
  expect(panel().getAllByRole("tab")).toHaveLength(3);
  expect(openScene(2, 1).getByRole("button", { name: /v2/ })).toBeTruthy();
  expect(
    within(screen.getByRole("list", { name: "Conversation" })).getAllByRole("button", {
      name: /^Ad \d.*Watch/,
    }),
  ).toHaveLength(3);
  const everything = [...document.body.querySelectorAll("*")];
  const names = everything.flatMap((one) => [...one.classList, ...(one.id ? [one.id] : [])]);
  expect([...new Set(names)].filter(readsLikeAnAdvert)).toEqual([]);
  const labels = everything.map((one) => one.getAttribute("aria-label") ?? "");
  expect(labels.filter(isAnAdvertWord)).toEqual([]);
});

test("a notice's link to a clip of an ad still being made opens the panel there; notes on both ads and a reply go in one message", async () => {
  const conversation = [
    message(1, { role: "user", text: "Make two ads for my mug." }),
    message(2, {
      ad: 1,
      attachments: [{ ad: 1, kind: "video", position: 1, scene: 1, url: clip(1, 1).url }],
    }),
    finished(3, 1),
    message(4, {
      ad: 2,
      role: "notice",
      step: { scene: 1, ad: 2, kind: "clip", state: "started" },
    }),
    message(5, {
      ad: 2,
      role: "notice",
      level: "info",
      text: "Watch the close-up in ad 2.",
      watch: { scene: 1, clip: 22 },
    }),
    message(6, { text: "Ad 2 opens on the close-up of the mug." }),
  ];
  const scenes = [1, 2].map((ad) => ({ ad, scene: 1, versions: [clip(ad, 1), clip(ad, 2)] }));
  const sent: unknown[] = [];
  vi.stubGlobal("fetch", async (url: string, request?: RequestInit) => {
    const path = new URL(url, "http://test");
    if (path.pathname.endsWith("/scenes/")) return Response.json(scenes);
    if (request?.body instanceof FormData) {
      const form = request.body;
      sent.push({
        ad: form.get("ad"),
        text: form.get("text"),
        photoScenes: form.getAll("photo_scenes"),
        photoAds: form.getAll("photo_ads"),
        photos: form.getAll("photos").map((file) => (file as File).name),
        passages: JSON.parse(String(form.get("passages"))),
      });
      const added = message(conversation.length + 1, {
        role: "user",
        text: String(form.get("text")),
      });
      conversation.push(added);
      return Response.json({ message: added, session: { id: "session-1", name: "Mug" } });
    }
    const after = Number(path.searchParams.get("after") ?? 0);
    return Response.json(conversation.filter((one) => one.seq > after));
  });

  await renderChat();
  // The finished ad opens first, with the other ad's scene cards available too.
  expect(panel().getByRole("tab", { name: /^Ad 1/ }).getAttribute("aria-selected")).toBe("true");
  expect(panel().getByRole("tab", { name: /^Ad 2/ }).getAttribute("aria-selected")).toBe("false");
  const bar = panel().getByRole("group", { name: "Ad 1's scenes" });
  fireEvent.click(within(bar).getByRole("button", { name: "Scene 1" }));
  fireEvent.change(panel().getByRole("textbox", { name: "Note for scene 1" }), {
    target: { value: "Keep the wide angle." },
  });
  fireEvent.click(panel().getByRole("button", { name: "Add" }));
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Watch the close-up in ad 2." }));
  });

  const tab = panel().getByRole("tab", { name: /^Ad 2/ });
  expect(tab.getAttribute("aria-selected")).toBe("true");
  expect(panel().getByText("This ad is still being made.")).toBeTruthy();
  expect(panel().queryByLabelText(/video$/, { selector: "video" })).toBeNull();
  expect(panel().queryByRole("link", { name: "Download" })).toBeNull();
  const second = within(panel().getByRole("article", { name: "Scene 1" }));
  expect(panel().getByRole("button", { name: "Scene 1" }).getAttribute("aria-pressed")).toBe(
    "true",
  );
  expect(await second.findByRole("group", { name: "Previewing v2" })).toBeTruthy();
  expect(
    (second.getByRole("textbox", { name: "Note for scene 1" }) as HTMLTextAreaElement).value,
  ).toBe("");
  // Ad 1's tab carries the dot of its note; Ad 2's has none yet.
  expect(panel().getByRole("tab", { name: "Ad 1, has notes" })).toBeTruthy();
  expect(tab.querySelector(".results-panel-tab-noted")).toBeNull();
  fireEvent.change(second.getByRole("textbox", { name: "Note for scene 1" }), {
    target: { value: "Use this mug." },
  });
  fireEvent.change(second.getByLabelText("Photos or videos for scene 1"), {
    target: { files: [new File(["photo"], "mug.png", { type: "image/png" })] },
  });
  fireEvent.click(panel().getByRole("button", { name: "Add" }));
  expect(tab.querySelector(".results-panel-tab-noted")).toBeTruthy();
  const rows = within(screen.getByRole("list", { name: "2 scene notes" })).getAllByRole("listitem");
  expect(rows.map((row) => row.textContent)).toEqual([
    "Ad 1 · Scene 1Keep the wide angle.",
    "Ad 2 · Scene 1Use this mug.1 photo",
  ]);

  // A reply to the agent's words goes with them.
  vi.spyOn(HTMLDivElement.prototype, "getBoundingClientRect").mockReturnValue(
    new DOMRect(0, 0, 900, 700),
  );
  const words = screen.getByText("Ad 2 opens on the close-up of the mug.").firstChild!;
  const range = document.createRange();
  range.setStart(words, "Ad 2 opens on ".length);
  range.setEnd(words, "Ad 2 opens on the close-up".length);
  range.getBoundingClientRect = () => new DOMRect(100, 120, 140, 20);
  range.getClientRects = () => [new DOMRect(100, 120, 140, 20)] as unknown as DOMRectList;
  document.getSelection()!.removeAllRanges();
  document.getSelection()!.addRange(range);
  fireEvent(document, new Event("selectionchange"));
  fireEvent.click(await screen.findByRole("button", { name: "Reply" }));
  fireEvent.keyDown(screen.getByRole("textbox", { name: "Note" }), { key: "Enter" });

  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: /^Send/ }));
  });
  expect(sent).toEqual([
    {
      ad: null,
      text: "Ad 1, scene 1: Keep the wide angle.\nAd 2, scene 1: Use this mug.",
      photoScenes: ["1"],
      photoAds: ["2"],
      photos: ["mug.png"],
      passages: [{ message: 6, text: "the close-up", comment: "" }],
    },
  ]);
  expect(screen.queryByRole("button", { name: /scene notes?$/ })).toBeNull();
  expect(panel().queryByRole("tab", { name: /has notes/ })).toBeNull();
});

test("notes on one ad of several carry that ad's number", async () => {
  const conversation = [
    message(1, { role: "user", text: "Make two ads for my mug." }),
    finished(2, 1),
    finished(3, 2),
  ];
  const sent: unknown[] = [];
  vi.stubGlobal("fetch", async (url: string, request?: RequestInit) => {
    const path = new URL(url, "http://test");
    if (path.pathname.endsWith("/scenes/"))
      return Response.json([1, 2].map((ad) => ({ ad, scene: 1, versions: [clip(ad, 1)] })));
    if (request?.method === "POST") {
      sent.push(JSON.parse(String(request.body)));
      const added = message(conversation.length + 1, { role: "user", text: "sent" });
      return Response.json({ message: added, session: { id: "session-1", name: "Mug" } });
    }
    const after = Number(path.searchParams.get("after") ?? 0);
    return Response.json(conversation.filter((one) => one.seq > after));
  });
  await renderChat();

  const box = openScene(2, 1).getByRole("textbox", { name: "Note for scene 1" });
  fireEvent.change(box, { target: { value: "Slower." } });
  fireEvent.keyDown(box, { key: "Enter" });
  fireEvent.change(box, { target: { value: "Brighter." } });
  fireEvent.keyDown(box, { key: "Enter" });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: /^Send/ }));
  });

  expect(sent).toEqual([{ text: "Ad 2, scene 1: Slower.\nAd 2, scene 1: Brighter.", ad: 2 }]);
});

test.each(["before", "after"])(
  "a poll that answers %s Ad 2's swap keeps Ad 1's new clip and the swap",
  async (order) => {
    const refreshed = deferredResponse();
    const swapped = deferredResponse();
    const scene = (ad: number, inAd: number, newest: number) => ({
      ad,
      scene: 1,
      versions: Array.from({ length: newest }, (_, index) => ({
        ...clip(ad, index + 1),
        in_ad: index + 1 === inAd,
      })),
    });
    const fetch = vi
      .fn<(url: string) => Promise<Response>>()
      .mockResolvedValueOnce(Response.json([scene(1, 1, 1), scene(2, 1, 2)]))
      .mockReturnValueOnce(refreshed.response)
      .mockReturnValueOnce(swapped.response);
    vi.stubGlobal("fetch", fetch);

    const messages = [message(1, { ad: 1 }), message(2, { ad: 2 })];
    const { result, rerender } = renderHook(
      (history) => useSceneWork({ sessionId: "session-1", messages: history, watch: null }),
      { initialProps: messages },
    );
    await act(async () => {});
    rerender([...messages, message(3, { ad: 1 })]);
    const pendingSwap = result.current.byAd.get(2)!.putInAd(1, 2);
    async function finishSwap() {
      await act(async () => {
        swapped.resolve(Response.json(scene(2, 2, 2)));
        await pendingSwap;
      });
    }
    if (order === "after") await finishSwap();
    await act(async () => {
      refreshed.resolve(Response.json([scene(1, 1, 2), scene(2, 1, 2)]));
    });
    expect(
      result.current.byAd
        .get(1)
        ?.versions.get(1)
        ?.map(({ number }) => number),
    ).toEqual([1, 2]);
    if (order === "before") await finishSwap();
    expect(
      result.current.byAd
        .get(2)
        ?.versions.get(1)
        ?.find(({ in_ad }) => in_ad)?.number,
    ).toBe(2);
  },
);

test("replanning ad 2 keeps ad 1's open scene, focus and unsent note", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"], shouldAdvanceTime: true });
  const started = (seq: number, ad: number, scene: number) =>
    message(seq, { ad, role: "notice", step: { ad, scene, kind: "clip", state: "started" } });
  let replanned = false;
  let refreshedMessages = 0;
  vi.stubGlobal("fetch", async (url: string) => {
    const path = new URL(url, "http://test");
    const adTwo = replanned ? 1 : 2;
    const revisions: Record<number, number> = replanned ? { 2: 24 } : {};
    if (path.pathname.endsWith("/scenes/"))
      return planReply(
        [
          { ad: 1, scene: 1, versions: [] },
          { ad: 2, scene: adTwo, versions: [] },
        ],
        revisions,
      );
    const after = Number(path.searchParams.get("after") ?? 0);
    if (replanned && after === 0) refreshedMessages++;
    const history = [started(1, 1, 1), started(2, 2, adTwo), finished(3, 1), finished(4, 2)];
    return planReply(
      history.filter(({ seq }) => seq > after),
      revisions,
    );
  });
  await renderChat();
  const note = (ad: number, scene: number) =>
    openScene(ad, scene).getByRole("textbox", {
      name: `Note for scene ${scene}`,
    }) as HTMLTextAreaElement;
  // A note in the message box on each ad: the replanned ad's goes, the other's stays.
  for (const [ad, scene, words] of [
    [2, 2, "Retire this."],
    [1, 1, "Wider."],
  ] as const) {
    fireEvent.change(note(ad, scene), { target: { value: words } });
    fireEvent.keyDown(note(ad, scene), { key: "Enter" });
  }
  fireEvent.change(note(2, 2), { target: { value: "This scene will be retired." } });
  const first = note(1, 1);
  fireEvent.change(first, { target: { value: "Keep the wide shot." } });
  act(() => first.focus());

  replanned = true;
  await act(() => vi.advanceTimersByTimeAsync(2500));

  expect(refreshedMessages).toBe(1);
  expect(note(1, 1)).toBe(first);
  expect(document.activeElement).toBe(first);
  expect(first.value).toBe("Keep the wide shot.");
  expect(note(2, 1).value).toBe("");
  expect(panel().queryByRole("textbox", { name: "Note for scene 2" })).toBeNull();
  expect(panel().queryByRole("button", { name: "Scene 2" })).toBeNull();
  const rows = within(screen.getByRole("list", { name: "1 scene note" })).getAllByRole("listitem");
  expect(rows.map((row) => row.textContent)).toEqual(["Ad 1 · Scene 1Wider."]);
});

test("late scene polls and swaps cannot restore clips from ad 2's earlier plan", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"], shouldAdvanceTime: true });
  const oldPoll = deferredResponse();
  const oldSwap = deferredResponse();
  const old = [
    { ad: 1, scene: 1, versions: [clip(1, 1)] },
    { ad: 2, scene: 1, versions: [clip(2, 1)] },
  ];
  const fresh = [old[0], { ad: 2, scene: 1, versions: [clip(2, 3)] }];
  let reads = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn((url: string) => {
      if (url.includes("/use/")) return oldSwap.response;
      reads++;
      if (reads === 2) return oldPoll.response;
      if (reads === 3) return Promise.resolve(planReply([], { 2: 24 }, true));
      return Promise.resolve(reads === 1 ? planReply(old, {}) : planReply(fresh, { 2: 24 }));
    }),
  );
  const history = [message(1, { ad: 1 }), message(2, { ad: 2 })];
  const unchanged: ScenePlanRevision = { version: 0, byAd: {} };
  const revised: ScenePlanRevision = { version: 24, byAd: { 2: 24 } };
  const { result, rerender } = renderHook(
    ({ messages, scenePlan }) =>
      useSceneWork({ sessionId: "session-1", messages, scenePlan, watch: null }),
    { initialProps: { messages: history, scenePlan: unchanged } },
  );
  await act(async () => {});
  rerender({ messages: [...history, message(3, { ad: 2 })], scenePlan: unchanged });
  const staleSwap = result.current.byAd.get(2)!.putInAd(1, 2);
  await act(async () => rerender({ messages: history, scenePlan: revised }));
  await act(async () => {
    oldPoll.resolve(planReply(old, {}));
    oldSwap.resolve(Response.json({ ad: 2, scene: 1, versions: [clip(2, 2)] }));
    await staleSwap;
  });
  expect(result.current.byAd.get(1)?.versions.get(1)).toEqual([clip(1, 1)]);
  expect(result.current.byAd.get(2)?.versions.has(1)).toBe(false);
  await act(() => vi.advanceTimersByTimeAsync(2000));
  expect(result.current.byAd.get(2)?.versions.get(1)).toEqual([clip(2, 3)]);
});

function planReply(data: unknown, revisions: Record<number, number>, stale = false) {
  return Response.json(data, {
    headers: {
      "X-Scene-Plan-Version": String(Math.max(0, ...Object.values(revisions))),
      "X-Scene-Plan-Versions": JSON.stringify(revisions),
      "X-Scene-Plan-Stale": String(stale),
    },
  });
}

function deferredResponse() {
  let resolve!: (value: Response) => void;
  const response = new Promise<Response>((ready) => {
    resolve = ready;
  });
  return { response, resolve };
}

test("checking a scene sends the ad number alongside the exact clip", async () => {
  const check = vi.fn(async () => Response.json({ ad: 2, scene: 1, versions: [], sent: null }));
  vi.stubGlobal("fetch", check);

  await checkClip("session-1", 1, 22, "right", "", 2);

  expect(check).toHaveBeenCalledWith(
    "/api/sessions/session-1/scenes/1/check/?ad=2",
    expect.objectContaining({
      method: "POST",
      body: JSON.stringify({ clip: 22, choice: "right", note: "" }),
    }),
  );
});

async function renderChat() {
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  await act(async () => {
    render(
      <Chat
        sessionId="session-1"
        title="Mug"
        sidebarOpen
        onShowSidebar={() => {}}
        onSent={() => {}}
      />,
    );
  });
}

test("reopening a chat where the app waits on a scene of an unfinished ad opens the panel there", async () => {
  const conversation = [
    message(1, { role: "user", text: "Make two ads for my mug." }),
    message(2, { ad: 1, text: "Ad 1 is on its way." }),
    message(3, {
      ad: 2,
      role: "notice",
      step: { scene: 1, ad: 2, kind: "clip", state: "started" },
    }),
    message(4, {
      ad: 2,
      text: "The check found the logo missing. Try this note?",
      suggested_note: { scene: 1, text: "Show the logo bigger" },
    }),
  ];
  const scenes = [1, 2].map((ad) => ({ ad, scene: 1, versions: [clip(ad, 1)] }));
  vi.stubGlobal("fetch", async (url: string) => {
    const path = new URL(url, "http://test");
    if (path.pathname.endsWith("/scenes/")) return Response.json(scenes);
    const after = Number(path.searchParams.get("after") ?? 0);
    return Response.json(conversation.filter((one) => one.seq > after));
  });
  await renderChat();

  // The panel opens on the unfinished ad the app asks about.
  const scene = () =>
    within(panel().getByRole("group", { name: "Ad 2's scenes" })).getByRole("button", {
      name: "Scene 1",
    });
  expect(scene().getAttribute("aria-pressed")).toBe("true");
  expect(panel().getByText("This ad is still being made.")).toBeTruthy();
  // Closed, the panel comes back from the top bar's button.
  const pill = screen.getByRole("button", { name: /^Your ads/ });
  fireEvent.click(pill);
  expect(screen.queryByRole("region", { name: "Your ads" })).toBeNull();
  fireEvent.click(pill);
  expect(scene()).toBeTruthy();
});

test("reopening a chat where the owner answered the app's suggested note opens the newest finished ad", async () => {
  const conversation = [
    message(1, { role: "user", text: "Make two ads for my mug." }),
    message(2, {
      ad: 2,
      text: "Try this note?",
      suggested_note: { scene: 1, text: "Show the logo bigger" },
    }),
    message(3, { role: "user", text: "Scene 1: fine as it is." }),
    finished(4, 1),
  ];
  const scenes = [1, 2].map((ad) => ({ ad, scene: 1, versions: [clip(ad, 1)] }));
  vi.stubGlobal("fetch", async (url: string) => {
    const path = new URL(url, "http://test");
    if (path.pathname.endsWith("/scenes/")) return Response.json(scenes);
    const after = Number(path.searchParams.get("after") ?? 0);
    return Response.json(conversation.filter((one) => one.seq > after));
  });
  await renderChat();

  expect(panel().getByRole("tab", { name: /^Ad 2/ }).getAttribute("aria-selected")).toBe("false");
  expect(panel().getByLabelText("Ad 1's video")).toBeTruthy();
});

test("a scene note added while a send is on its way stays for the next message", async () => {
  const conversation = [
    message(1, { role: "user", text: "Make an ad for my mug." }),
    message(2, {
      ad: 1,
      attachments: [{ ad: 1, kind: "video", position: 1, scene: 1, url: clip(1, 1).url }],
    }),
    finished(3, 1),
  ];
  const scenes = [{ ad: 1, scene: 1, versions: [clip(1, 1)] }];
  let land: () => void = () => {};
  const sent: unknown[] = [];
  vi.stubGlobal("fetch", async (url: string, request?: RequestInit) => {
    const path = new URL(url, "http://test");
    if (path.pathname.endsWith("/scenes/")) return Response.json(scenes);
    if (request?.method === "POST") {
      const { text } = JSON.parse(String(request.body));
      sent.push(text);
      await new Promise<void>((resolve) => (land = resolve));
      const added = message(conversation.length + 1, { role: "user", text });
      conversation.push(added);
      return Response.json({ message: added, session: { id: "session-1", name: "Mug" } });
    }
    const after = Number(path.searchParams.get("after") ?? 0);
    return Response.json(conversation.filter((one) => one.seq > after));
  });
  await renderChat();

  const bar = panel().getByRole("group", { name: "Your ad's scenes" });
  fireEvent.click(within(bar).getByRole("button", { name: "Scene 1" }));
  const addNote = (words: string) => {
    fireEvent.change(panel().getByRole("textbox", { name: "Note for scene 1" }), {
      target: { value: words },
    });
    fireEvent.click(panel().getByRole("button", { name: "Add" }));
  };
  addNote("Keep the wide angle.");
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: /^Send/ }));
  });
  addNote("Warmer light.");
  await act(async () => land());

  expect(sent).toEqual(["Scene 1: Keep the wide angle."]);
  const rows = within(screen.getByRole("list", { name: "1 scene note" })).getAllByRole("listitem");
  expect(rows.map((row) => row.textContent)).toEqual(["Scene 1Warmer light."]);
});

test("in a chat with several ads, an Ideas card answered without ad numbers names no ad's card", async () => {
  const conversation = [
    message(1, { role: "user", text: "Make two ads for my mug." }),
    message(2, { plan_card: ideasCard() }),
    message(3, {
      role: "user",
      answers_plan_card: 5,
      plan_card_answer: { plan: 1 } as PlanCard["answer"],
    }),
    finished(4, 1),
    finished(5, 2),
  ];
  vi.stubGlobal("fetch", async (url: string) => {
    const path = new URL(url, "http://test");
    if (path.pathname.endsWith("/scenes/")) return Response.json([]);
    const after = Number(path.searchParams.get("after") ?? 0);
    return Response.json(conversation.filter((one) => one.seq > after));
  });
  await renderChat();

  const thread = within(screen.getByRole("list", { name: "Conversation" }));
  const cards = thread.getAllByRole("button", { name: /^Ad \d/ });
  expect(cards.map((card) => card.querySelector("strong")?.textContent)).toEqual(["Ad 1", "Ad 2"]);
});

/** A chat with ads 1 and 2, each with scene 1's clip made, where the poll names the dropped
 * ads in X-Dropped-Ads (`dropped`, or no header at all when null) as chat/api.py does. */
async function renderTwoAdsWithDrops() {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"], shouldAdvanceTime: true });
  const conversation = [
    message(1, { role: "user", text: "Make two ads for my mug." }),
    ...[1, 2].map((ad) =>
      message(ad + 1, {
        ad,
        attachments: [{ ad, kind: "video", position: 1, scene: 1, url: clip(ad, 1).url }],
      }),
    ),
  ];
  const scenes = [1, 2].map((ad) => ({ ad, scene: 1, versions: [clip(ad, 1)] }));
  const backend: { dropped: string | null } = { dropped: null };
  vi.stubGlobal("fetch", async (url: string) => {
    const path = new URL(url, "http://test");
    if (path.pathname.endsWith("/scenes/")) return Response.json(scenes);
    const after = Number(path.searchParams.get("after") ?? 0);
    return Response.json(
      conversation.filter((one) => one.seq > after),
      {
        headers: backend.dropped === null ? {} : { "X-Dropped-Ads": backend.dropped },
      },
    );
  });
  await renderChat();
  // The ads are still being made, so the owner opens the panel from the top bar.
  fireEvent.click(screen.getByRole("button", { name: /^Your ads/ }));
  const poll = async (dropped: string | null) => {
    backend.dropped = dropped;
    await act(() => vi.advanceTimersByTimeAsync(2500));
  };
  return { poll };
}

function tabNames() {
  return panel()
    .getAllByRole("tab")
    .map((tab) => tab.textContent);
}

test("a dropped ad leaves the Your ads panel and its count, and comes back when brought back", async () => {
  const { poll } = await renderTwoAdsWithDrops();
  expect(screen.getByRole("button", { name: "Your ads · 2" })).toBeTruthy();
  expect(tabNames()).toEqual(["Ad 1", "Ad 2"]);

  await poll("2");
  expect(screen.getByRole("button", { name: "Your ads · 1" })).toBeTruthy();
  expect(panel().getByRole("group", { name: /scenes$/ })).toBeTruthy();
  expect(panel().queryByRole("tab", { name: /^Ad 2/ })).toBeNull();

  await poll("");
  expect(screen.getByRole("button", { name: "Your ads · 2" })).toBeTruthy();
  expect(tabNames()).toEqual(["Ad 1", "Ad 2"]);
});

test("when the ad on show is dropped the panel moves to an ad that is left", async () => {
  const { poll } = await renderTwoAdsWithDrops();
  fireEvent.click(panel().getByRole("tab", { name: /^Ad 2/ }));
  expect(panel().getByRole("group", { name: "Ad 2's scenes" })).toBeTruthy();

  await poll("2");

  expect(panel().queryByRole("group", { name: "Ad 2's scenes" })).toBeNull();
  expect(panel().getByRole("group", { name: /scenes$/ })).toBeTruthy();
});

test("with every ad dropped the Your ads button and panel hide", async () => {
  const { poll } = await renderTwoAdsWithDrops();

  await poll("1,2");

  expect(screen.queryByRole("button", { name: /^Your ads/ })).toBeNull();
  expect(screen.queryByRole("region", { name: "Your ads" })).toBeNull();
});

test("a poll with no dropped-ads header changes nothing", async () => {
  const { poll } = await renderTwoAdsWithDrops();

  await poll(null);

  expect(screen.getByRole("button", { name: "Your ads · 2" })).toBeTruthy();
  expect(tabNames()).toEqual(["Ad 1", "Ad 2"]);
});

test("a dropped ad's listed scene notes leave the note list", async () => {
  const { poll } = await renderTwoAdsWithDrops();
  for (const ad of [1, 2]) {
    openScene(ad, 1);
    fireEvent.change(panel().getByRole("textbox", { name: "Note for scene 1" }), {
      target: { value: `Brighter on ad ${ad}.` },
    });
    fireEvent.click(panel().getByRole("button", { name: "Add" }));
  }
  expect(screen.getByRole("list", { name: "2 scene notes" })).toBeTruthy();

  await poll("2");

  const rows = within(screen.getByRole("list", { name: "1 scene note" })).getAllByRole("listitem");
  expect(rows.map((row) => row.textContent)).toEqual(["Ad 1 · Scene 1Brighter on ad 1."]);
});

/** Ad `ad`'s Whole ad box in the ads panel, choosing its tab first when there are tabs. */
function wholeAdBox(ad?: number) {
  if (ad !== undefined) {
    const tab = panel().getByRole("tab", { name: new RegExp(`^Ad ${ad}\\b`) });
    if (tab.getAttribute("aria-selected") !== "true") fireEvent.click(tab);
  }
  const group = within(panel().getByRole("group", { name: "Whole ad" }));
  return {
    box: group.getByRole("textbox", { name: "Whole ad" }) as HTMLTextAreaElement,
    add: group.getByRole("button", { name: "Add a note on the whole ad" }),
    status: () => group.getByRole("status").textContent || null,
  };
}

/** A chat whose ads 1 to `ads` are finished, each with scenes 1 to 3; it records what is sent. */
async function renderFinishedAds(ads: number) {
  const numbers = Array.from({ length: ads }, (_, index) => index + 1);
  const conversation = [
    message(1, { role: "user", text: "Make ads for my mug." }),
    ...numbers.map((ad) => finished(ad + 1, ad)),
  ];
  const sent: { text: string; ad?: number }[] = [];
  vi.stubGlobal("fetch", async (url: string, request?: RequestInit) => {
    const path = new URL(url, "http://test");
    if (path.pathname.endsWith("/scenes/"))
      return Response.json(
        numbers.flatMap((ad) => [1, 2, 3].map((scene) => ({ ad, scene, versions: [clip(ad, 1)] }))),
      );
    if (request?.method === "POST") {
      sent.push(JSON.parse(String(request.body)));
      const added = message(conversation.length + 1, { role: "user", text: "sent" });
      return Response.json({ message: added, session: { id: "session-1", name: "Mug" } });
    }
    const after = Number(path.searchParams.get("after") ?? 0);
    return Response.json(conversation.filter((one) => one.seq > after));
  });
  await renderChat();
  return sent;
}

function noteListRows() {
  const list = screen.queryByRole("list", { name: /notes?$/ });
  return list ? within(list).getAllByRole("listitem") : [];
}

test("whole-ad notes on one ad of three: added one after another, listed with a scene note, sent in one message", async () => {
  const sent = await renderFinishedAds(3);

  const whole = wholeAdBox(2);
  expect(whole.box.getAttribute("placeholder")).toBe("What should change in the whole ad?");
  expect(panel().getByText("Tap a scene to change only that scene.")).toBeTruthy();
  // An empty box can't be added.
  expect(whole.add.hasAttribute("disabled")).toBe(true);
  fireEvent.change(whole.box, { target: { value: "   " } });
  expect(whole.add.hasAttribute("disabled")).toBe(true);
  fireEvent.keyDown(whole.box, { key: "Enter" });
  expect(noteListRows()).toEqual([]);
  expect(whole.status()).toBeNull();

  fireEvent.change(whole.box, {
    target: { value: "The music is too sad. Make it feel happier." },
  });
  fireEvent.click(whole.add);
  expect(wholeAdBox().box.value).toBe("");
  expect(wholeAdBox().status()).toBe("1 note added to your message");
  expect(panel().getByRole("tab", { name: "Ad 2, has notes" })).toBeTruthy();

  fireEvent.change(wholeAdBox().box, { target: { value: "Show the price at the end." } });
  fireEvent.keyDown(wholeAdBox().box, { key: "Enter" });
  expect(wholeAdBox().box.value).toBe("");
  expect(wholeAdBox().status()).toBe("2 notes added to your message");

  const sceneBox = openScene(2, 3).getByRole("textbox", { name: "Note for scene 3" });
  fireEvent.change(sceneBox, { target: { value: "The bracelet looks blurry." } });
  fireEvent.keyDown(sceneBox, { key: "Enter" });

  // A draft on one ad's box stays with that ad.
  fireEvent.change(wholeAdBox(1).box, { target: { value: "Not sent yet" } });
  expect(wholeAdBox(2).box.value).toBe("");
  expect(wholeAdBox(1).box.value).toBe("Not sent yet");
  expect(wholeAdBox().status()).toBeNull();
  fireEvent.change(wholeAdBox().box, { target: { value: "" } });

  expect(screen.getByRole("button", { name: "3 notes" })).toBeTruthy();
  expect(noteListRows().map((row) => row.textContent)).toEqual([
    "Ad 2 · Whole adThe music is too sad. Make it feel happier.",
    "Ad 2 · Whole adShow the price at the end.",
    "Ad 2 · Scene 3The bracelet looks blurry.",
  ]);

  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: /^Send/ }));
  });
  expect(sent).toEqual([
    {
      text:
        "Ad 2, whole ad: The music is too sad. Make it feel happier.\n" +
        "Ad 2, whole ad: Show the price at the end.\n" +
        "Ad 2, scene 3: The bracelet looks blurry.",
      ad: 2,
    },
  ]);
  // After the send, the list and every box are empty.
  expect(noteListRows()).toEqual([]);
  expect(screen.queryByRole("button", { name: /notes?$/ })).toBeNull();
  expect(wholeAdBox(2).box.value).toBe("");
  expect(wholeAdBox().status()).toBeNull();
  expect(panel().queryByRole("tab", { name: /has notes/ })).toBeNull();
});

test("a whole-ad row can be changed or removed before the send", async () => {
  const sent = await renderFinishedAds(3);

  for (const words of ["Faster.", "Happier music.", "Price at the end."]) {
    fireEvent.change(wholeAdBox(3).box, { target: { value: words } });
    fireEvent.keyDown(wholeAdBox().box, { key: "Enter" });
  }
  const [first, second] = noteListRows();
  fireEvent.click(within(first).getByRole("button", { name: "Faster." }));
  const field = screen.getByRole("textbox", { name: "Change this note" });
  fireEvent.change(field, { target: { value: "Much faster." } });
  fireEvent.keyDown(field, { key: "Enter" });
  fireEvent.click(within(second).getByRole("button", { name: /^Remove/ }));
  expect(wholeAdBox().status()).toBe("2 notes added to your message");

  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: /^Send/ }));
  });
  expect(sent).toEqual([
    { text: "Ad 3, whole ad: Much faster.\nAd 3, whole ad: Price at the end.", ad: 3 },
  ]);
});

test("in a chat with one ad, a whole-ad note reads Whole ad", async () => {
  const sent = await renderFinishedAds(1);

  fireEvent.change(wholeAdBox().box, { target: { value: "Show the price at the end." } });
  fireEvent.click(wholeAdBox().add);
  expect(screen.getByRole("button", { name: "1 note" })).toBeTruthy();
  expect(noteListRows().map((row) => row.textContent)).toEqual([
    "Whole adShow the price at the end.",
  ]);
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: /^Send/ }));
  });
  expect(sent).toEqual([{ text: "Whole ad: Show the price at the end." }]);
});

test("replanning an ad drops its scene notes but keeps its whole-ad notes and draft", async () => {
  vi.stubGlobal("fetch", async () => Response.json([]));
  const messages = [message(1, { ad: 1 }), message(2, { ad: 2 })];
  const { result, rerender } = renderHook(
    (plan: ScenePlanRevision) =>
      useSceneWork({ sessionId: "session-1", messages, watch: null, scenePlan: plan }),
    { initialProps: { version: 1, byAd: { 1: 1, 2: 1 } } },
  );
  await act(async () => {});
  act(() => result.current.byAd.get(2)!.wholeAd.setDraft("Happier music."));
  act(() => result.current.byAd.get(2)!.wholeAd.add());
  act(() => result.current.byAd.get(2)!.addNote(3, "Blurry bracelet."));
  act(() => result.current.byAd.get(2)!.wholeAd.setDraft("Price at the end."));

  rerender({ version: 2, byAd: { 1: 1, 2: 2 } });

  expect(result.current.noteList.notes.map(({ ad, scene, text }) => [ad, scene, text])).toEqual([
    [2, null, "Happier music."],
  ]);
  expect(result.current.byAd.get(2)!.wholeAd.draft).toBe("Price at the end.");
  expect(result.current.byAd.get(2)!.wholeAd.added).toBe(1);
});

/** A phone or tablet: the browser's main pointer is a finger. */
function onATouchScreen() {
  vi.stubGlobal("matchMedia", (query: string) => ({ matches: query === "(pointer: coarse)" }));
}

test("on a touch screen Return in the Mark a fix note starts a line, and Add fix adds it", async () => {
  onATouchScreen();
  const { sent } = await renderMarkableAd();
  const { inPanel, player } = openMarkFix();
  markTime(player, 5);
  const field = noteBox(inPanel);
  fireEvent.change(field, { target: { value: "Show the handle." } });

  expect(fireEvent.keyDown(field, { key: "Enter" })).toBe(true);
  expect(inPanel.queryByRole("list", { name: "Marked fixes" })).toBeNull();
  expect(field.value).toBe("Show the handle.");

  fireEvent.click(inPanel.getByRole("button", { name: "Add fix" }));
  expect(inPanel.getByRole("heading", { name: "Fixes · 1" })).toBeTruthy();
  expect(sent).toEqual([]);
});

test("the Enter hint on Add fix shows with a keyboard and not on a touch screen", async () => {
  await renderMarkableAd();
  let { inPanel } = openMarkFix();
  expect(inPanel.getByRole("button", { name: "Add fix" }).querySelector("kbd")?.textContent).toBe(
    "Enter",
  );
  cleanup();

  onATouchScreen();
  await renderMarkableAd();
  ({ inPanel } = openMarkFix());
  expect(inPanel.getByRole("button", { name: "Add fix" }).querySelector("kbd")).toBeNull();
});

test("on a touch screen Return in the scene and whole-ad notes starts a line, and Add adds each", async () => {
  onATouchScreen();
  const sent = await renderFinishedAds(2);

  const whole = wholeAdBox(1);
  fireEvent.change(whole.box, { target: { value: "Make it happier." } });
  expect(fireEvent.keyDown(whole.box, { key: "Enter" })).toBe(true);
  expect(wholeAdBox().box.value).toBe("Make it happier.");
  expect(wholeAdBox().status()).toBeNull();
  fireEvent.click(whole.add);
  expect(wholeAdBox().status()).toBe("1 note added to your message");

  const scene = openScene(1, 2);
  const sceneBox = scene.getByRole("textbox", { name: "Note for scene 2" }) as HTMLTextAreaElement;
  fireEvent.change(sceneBox, { target: { value: "Warmer light." } });
  expect(fireEvent.keyDown(sceneBox, { key: "Enter" })).toBe(true);
  expect(sceneBox.value).toBe("Warmer light.");
  expect(noteListRows()).toHaveLength(1);
  fireEvent.click(scene.getByRole("button", { name: "Add" }));
  expect(noteListRows()).toHaveLength(2);
  expect(sent).toEqual([]);
});
