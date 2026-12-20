import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { CardVersion, DevNote, DevNoteSpot, Message } from "./api";
import { spotInQuery } from "./DevNotes";

// Staff's dev notes on an ad's scenes and on the whole ad (spec #1974).

afterEach(() => {
  cleanup();
  // The tests that copy put a fake clipboard on the page.
  Reflect.deleteProperty(navigator, "clipboard");
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const TIMES = [
  { scene: 1, start: 0, end: 4, current_scene: 1 },
  { scene: 2, start: 4, end: 9, current_scene: 2 },
];

const MADE_ON = {
  machine: "prototype",
  branch: "try-real-photo",
  commit: "0123456789abcdef",
  at: "2026-12-19T22:04:00Z",
};

function message(seq: number, parts: Partial<Message>): Message {
  return {
    seq,
    role: "agent",
    level: "",
    text: "",
    created_at: "2026-12-19T22:00:00Z",
    attachments: [],
    step: null,
    suggested_note: null,
    ...parts,
  };
}

function finished(seq: number, version: number, staff: boolean): Message {
  return message(seq, {
    ad: 1,
    attachments: [
      {
        ad: 1,
        kind: "video",
        position: 1,
        scene: null,
        url: `/media/ad-v${version}.mp4`,
        scene_times: TIMES,
        finished_ad: true,
        ad_version: version,
        ...(staff && version === 2 ? { made_on: MADE_ON } : {}),
      },
    ],
  });
}

function clip(scene: number): CardVersion {
  return {
    number: 1,
    clip: scene,
    label: "v1",
    url: `/media/clip${scene}.mp4`,
    picture: null,
    verdict: "pass",
    problem: "",
    line: `Scene ${scene}.`,
    in_ad: true,
    free: true,
  };
}

function note(id: number, spot: DevNoteSpot, text: string): DevNote {
  return {
    id,
    machine: "prototype",
    chat: { id: "session-1", name: "Mug", owner_email: "owner@shop.test" },
    ...spot,
    start: null,
    end: null,
    text,
    created_at: "2026-12-19T22:10:00Z",
    updated_at: "2026-12-19T22:10:00Z",
    stamp: null,
    links: {
      page: `https://app.adforge.test/dev-notes/${id}`,
      chat: "",
      video: "",
      clip: "",
      picture: "",
    },
  };
}

/** A chat with one ad in two versions; version 2 has a dev note on its scene 2. */
async function renderAd({ staff = true, spot = null as DevNoteSpot | null } = {}) {
  const conversation = [finished(10, 1, staff), finished(20, 2, staff)];
  const scenes = [1, 2].map((scene) => ({ ad: 1, scene, versions: [clip(scene)] }));
  const saved: unknown[] = [];
  const asked: string[] = [];
  let id = 40;
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const path = new URL(url, "http://test");
    asked.push(path.pathname);
    if (path.pathname.endsWith("/dev-notes/")) {
      if (init?.method === "PUT") {
        const body = JSON.parse(String(init.body)) as DevNoteSpot & { text: string };
        saved.push(body);
        return Response.json(note(++id, body, body.text));
      }
      return Response.json([
        note(7, { ad: 1, version: 2, scene: 2 }, "Clasp drawn wrong."),
        note(6, { ad: 1, version: null, scene: 1 }, "Waiting on the first video."),
      ]);
    }
    if (path.pathname.endsWith("/scenes/")) return Response.json(scenes);
    if (path.pathname.endsWith("/notes/")) return Response.json({ text: "", status: null });
    const after = Number(path.searchParams.get("after") ?? 0);
    return Response.json(conversation.filter((one) => one.seq > after));
  });
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  await act(async () => {
    render(
      <Chat
        sessionId="session-1"
        title="Mug"
        sidebarOpen
        onShowSidebar={() => {}}
        onSent={() => {}}
        staff={staff}
        spot={spot}
      />,
    );
  });
  return { saved, asked };
}

function panel() {
  return within(screen.getByRole("region", { name: "Your ads" }));
}

function sceneButton(scene: number) {
  const bar = panel().getByRole("group", { name: "Your ad's scenes" });
  return within(bar).getByRole("button", { name: new RegExp(`^Scene ${scene}\\b`) });
}

test("staff see the video's stamp, a mark on a noted scene, and its note with a Copy link", async () => {
  await renderAd();

  expect(panel().getByText(/^Made on prototype · try-real-photo · 0123456 · /)).toBeTruthy();
  expect(sceneButton(2).className).toContain("dev-noted");
  expect(sceneButton(1).className).not.toContain("dev-noted");

  fireEvent.click(sceneButton(2));
  const box = panel().getByRole("textbox", { name: "Dev note on scene 2" }) as HTMLTextAreaElement;
  expect(box.value).toBe("Clasp drawn wrong.");
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
  await act(async () => {
    fireEvent.click(panel().getByRole("button", { name: "Copy link" }));
  });
  expect(writeText).toHaveBeenCalledWith("https://app.adforge.test/dev-notes/7");
  expect(panel().getByText("Only admins see this.")).toBeTruthy();
});

test("typing in a scene's dev note saves it on that video's version and scene", async () => {
  const { saved } = await renderAd();
  fireEvent.click(sceneButton(1));
  const box = panel().getByRole("textbox", { name: "Dev note on scene 1" });

  vi.useFakeTimers({ shouldAdvanceTime: true });
  fireEvent.change(box, { target: { value: "Hand looks fake." } });
  await act(() => vi.advanceTimersByTimeAsync(700));

  expect(saved).toEqual([{ ad: 1, version: 2, scene: 1, text: "Hand looks fake." }]);
  expect(sceneButton(1).className).toContain("dev-noted");
  // Its own link, and the link of the note written before the first video.
  expect(panel().getAllByRole("button", { name: "Copy link" })).toHaveLength(2);
});

test("an earlier version has its own notes, saved on its own version", async () => {
  const { saved } = await renderAd();
  fireEvent.click(panel().getByRole("button", { name: "Earlier versions" }));
  fireEvent.click(panel().getByRole("button", { name: "Play version 1" }));
  fireEvent.click(sceneButton(2));

  const box = panel().getByRole("textbox", { name: "Dev note on scene 2" }) as HTMLTextAreaElement;
  expect(box.value).toBe("");
  fireEvent.change(box, { target: { value: "v1 was fine here." } });
  await act(async () => fireEvent.blur(box));

  expect(saved).toEqual([{ ad: 1, version: 1, scene: 2, text: "v1 was fine here." }]);
});

test("the whole-ad note opens from the icon beside the ad's name and saves with no scene", async () => {
  const { saved } = await renderAd();
  expect(panel().queryByRole("textbox", { name: "Dev note on the whole ad" })).toBeNull();

  fireEvent.click(panel().getByRole("button", { name: "Dev note on the whole ad" }));
  const box = panel().getByRole("textbox", { name: "Dev note on the whole ad" });
  fireEvent.change(box, { target: { value: "Testing the real-photo branch." } });
  await act(async () => fireEvent.blur(box));

  expect(saved).toEqual([
    { ad: 1, version: 2, scene: null, text: "Testing the real-photo branch." },
  ]);
});

test("a shop owner sees no dev notes, no stamp, and never asks for them", async () => {
  const { asked } = await renderAd({ staff: false });
  fireEvent.click(sceneButton(2));

  expect(panel().queryByText(/Made on/)).toBeNull();
  expect(panel().queryByRole("textbox", { name: /Dev note/ })).toBeNull();
  expect(panel().queryByRole("button", { name: "Dev note on the whole ad" })).toBeNull();
  expect(sceneButton(2).className).not.toContain("dev-noted");
  expect(asked.some((path) => path.includes("dev-notes"))).toBe(false);
});

test("a dev note's chat link opens that version from that scene with its note open", async () => {
  await renderAd({ spot: { ad: 1, version: 1, scene: 2 } });

  expect(panel().getByText("Playing an earlier version.")).toBeTruthy();
  const player = panel().getByLabelText("Your ad's earlier version") as HTMLVideoElement;
  expect(player.getAttribute("src")).toContain("/media/ad-v1.mp4");
  fireEvent.loadedMetadata(player);
  expect(player.currentTime).toBe(4);
  expect(sceneButton(2).getAttribute("aria-pressed")).toBe("true");
  expect(panel().getByRole("textbox", { name: "Dev note on scene 2" })).toBeTruthy();
});

test("a chat link's query words are read as a spot", () => {
  expect(spotInQuery("?ad=2&version=3&scene=4")).toEqual({ ad: 2, version: 3, scene: 4 });
  expect(spotInQuery("?ad=2")).toEqual({ ad: 2, version: null, scene: null });
  expect(spotInQuery("?ad=x&scene=4")).toBeNull();
  expect(spotInQuery("?card=paid")).toBeNull();
});

test("a note written before the ad had a video still shows under that scene's box", async () => {
  await renderAd();
  fireEvent.click(sceneButton(1));

  const box = panel().getByRole("group", { name: "Dev note on scene 1" });
  expect(within(box).getByText("Written before the first video:")).toBeTruthy();
  expect(within(box).getByText("Waiting on the first video.")).toBeTruthy();
  expect((within(box).getByRole("textbox") as HTMLTextAreaElement).value).toBe("");
});
