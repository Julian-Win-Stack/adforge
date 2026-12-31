import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import { DEV_NOTE_DELETED } from "./api";
import type { AdOnScreen, CardVersion, DevNote, Message } from "./api";
import { adInQuery } from "./DevNotes";

// Staff's one dev note on a chat's ads (spec #1974).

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

function finished(seq: number, version: number, staff: boolean, ad = 1): Message {
  return message(seq, {
    ad,
    attachments: [
      {
        ad,
        kind: "video",
        position: 1,
        scene: null,
        url: `/media/ad${ad}-v${version}.mp4`,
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

function note(text: string, onScreen: AdOnScreen): DevNote {
  return {
    id: "session-1",
    machine: "prototype",
    chat: { id: "session-1", name: "Mug", owner_email: "owner@shop.test" },
    ...onScreen,
    text,
    created_at: "2026-12-19T22:10:00Z",
    updated_at: "2026-12-19T22:10:00Z",
    stamp: null,
    links: {
      page: "https://app.adforge.test/dev-notes/session-1",
      chat: "",
      video: "",
      clip: "",
      picture: "",
    },
  };
}

type Saved = AdOnScreen & { text: string };

/** A chat with ad 1 in two versions and ad 2 in one, and a dev note unless `words` is null. */
async function renderAds({
  staff = true,
  words = "Clasp drawn wrong." as string | null,
  openAt = null as AdOnScreen | null,
  /** Answers the note's load in place of the server. */
  load = null as (() => Promise<Response>) | null,
} = {}) {
  const conversation = [finished(5, 1, staff, 2), finished(10, 1, staff), finished(20, 2, staff)];
  const scenes = [1, 2].map((scene) => ({ ad: 1, scene, versions: [clip(scene)] }));
  const saved: Saved[] = [];
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
    const path = new URL(url, "http://test");
    asked.push(path.pathname);
    if (path.pathname.endsWith("/dev-note/")) {
      if (init?.method === "PUT") {
        const body = JSON.parse(String(init.body)) as Saved;
        saved.push(body);
        return Response.json({ note: note(body.text, body) });
      }
      if (load) return load();
      return Response.json({ note: words === null ? null : note(words, { ad: 1, version: 1 }) });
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
        openAt={openAt}
      />,
    );
  });
  return { saved, asked, conversation };
}

function panel() {
  return within(screen.getByRole("region", { name: "Your ads" }));
}

function sceneButton(scene: number) {
  const bar = panel().getByRole("group", { name: /scenes$/ });
  return within(bar).getByRole("button", { name: new RegExp(`^Scene ${scene}\\b`) });
}

const NAME = "Dev note on this chat";

function box() {
  return panel().getByRole("textbox", { name: NAME }) as HTMLTextAreaElement;
}

test("a new version arriving while typing changes nothing in the box", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const { saved, conversation } = await renderAds();
  const typedIn = box();
  typedIn.focus();
  fireEvent.change(typedIn, { target: { value: "Clasp drawn wrong. The agent" } });
  typedIn.setSelectionRange(5, 5);

  // Version 3 comes with the next poll, before the words are saved.
  conversation.push(finished(30, 3, true));
  await act(async () => {
    document.dispatchEvent(new Event("visibilitychange"));
    window.dispatchEvent(new Event("focus"));
    await vi.advanceTimersByTimeAsync(5000);
  });

  expect(panel().getByText(/· Version 3$/)).toBeTruthy();
  expect(box().value).toBe("Clasp drawn wrong. The agent");
  expect(document.activeElement).toBe(box());
  expect(box().selectionStart).toBe(5);
  // The words were about the version on screen when they were typed.
  expect(saved).toEqual([{ ad: 1, version: 2, text: "Clasp drawn wrong. The agent" }]);
});

test("every ad and version shows the same words, saved with the one on screen", async () => {
  const { saved } = await renderAds();
  expect(panel().getByText(/^Made on prototype · try-real-photo · 0123456 · /)).toBeTruthy();
  expect(box().value).toBe("Clasp drawn wrong.");

  fireEvent.click(panel().getByRole("button", { name: "Earlier versions" }));
  fireEvent.click(panel().getByRole("button", { name: "Play version 1" }));
  expect(box().value).toBe("Clasp drawn wrong.");
  fireEvent.change(box(), { target: { value: "v1 was fine." } });
  box().focus();
  box().setSelectionRange(3, 3);
  // Not saved yet, and the other ad's tab shows it already.
  fireEvent.click(
    panel()
      .getAllByRole("tab")
      .find((tab) => tab.ariaSelected !== "true")!,
  );
  expect(panel().getByText(/· Version 1$/)).toBeTruthy();
  expect(box().value).toBe("v1 was fine.");
  // That ad's view is a new one: its box takes the caret over.
  expect(document.activeElement).toBe(box());
  expect(box().selectionStart).toBe(3);
  await act(async () => fireEvent.blur(box()));
  fireEvent.change(box(), { target: { value: "v1 was fine. Ad 2 too." } });
  await act(async () => fireEvent.blur(box()));

  expect(saved).toEqual([
    { ad: 1, version: 1, text: "v1 was fine." },
    { ad: 2, version: 1, text: "v1 was fine. Ad 2 too." },
  ]);
});

test("the note opens from the icon, has a Copy link, and stays open when emptied", async () => {
  const { saved } = await renderAds({ words: null });
  expect(panel().queryByRole("textbox", { name: NAME })).toBeNull();

  fireEvent.click(panel().getByRole("button", { name: NAME }));
  expect(panel().queryByRole("button", { name: "Copy link" })).toBeNull();
  fireEvent.change(box(), { target: { value: "Testing." } });
  await act(async () => fireEvent.blur(box()));
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
  await act(async () => fireEvent.click(panel().getByRole("button", { name: "Copy link" })));
  expect(writeText).toHaveBeenCalledWith("https://app.adforge.test/dev-notes/session-1");
  expect(panel().getByText("Only admins see this.")).toBeTruthy();

  fireEvent.change(box(), { target: { value: "" } });
  await act(async () => fireEvent.blur(box()));
  expect(box().value).toBe("");
  expect(saved.map((one) => one.text)).toEqual(["Testing.", ""]);
});

test("a note that couldn't load can't be typed over", async () => {
  await renderAds({ load: async () => Response.json({ detail: "boom" }, { status: 500 }) });

  fireEvent.click(panel().getByRole("button", { name: NAME }));

  expect(box().readOnly).toBe(true);
  expect(panel().getByText("Couldn't load the note. Refresh the page.")).toBeTruthy();
});

test("leaving the chat sends the words, and coming back early starts from them", async () => {
  const { saved } = await renderAds();
  fireEvent.change(box(), { target: { value: "Typed on the way out" } });
  cleanup();
  expect(saved.map((one) => one.text)).toEqual(["Typed on the way out"]);

  await renderAds({ words: "Clasp drawn wrong." });
  expect(box().value).toBe("Typed on the way out");
});

test("a note deleted from the list leaves the open chat", async () => {
  await renderAds();

  act(() => {
    window.dispatchEvent(new CustomEvent(DEV_NOTE_DELETED, { detail: "session-1" }));
  });

  expect(panel().queryByRole("textbox", { name: NAME })).toBeNull();
});

test("an opened scene has no dev note, and the owner's own boxes stay", async () => {
  await renderAds();
  fireEvent.click(sceneButton(2));

  expect(panel().getAllByRole("textbox", { name: /Dev note/ })).toHaveLength(1);
  expect(panel().queryByLabelText(", has dev notes")).toBeNull();
  expect(panel().getByRole("group", { name: "Whole ad" })).toBeTruthy();
});

test("a shop owner sees no dev note, no stamp, and never asks for it", async () => {
  const { asked } = await renderAds({ staff: false });

  expect(panel().queryByText(/Made on/)).toBeNull();
  expect(panel().queryByRole("textbox", { name: /Dev note/ })).toBeNull();
  expect(panel().queryByRole("button", { name: NAME })).toBeNull();
  expect(asked.some((path) => path.includes("dev-note"))).toBe(false);
});

test("a dev note's chat link opens that ad on that version", async () => {
  await renderAds({ openAt: { ad: 1, version: 1 } });

  expect(panel().getByText("Playing an earlier version.")).toBeTruthy();
  const player = panel().getByLabelText(/earlier version$/) as HTMLVideoElement;
  expect(player.getAttribute("src")).toContain("/media/ad1-v1.mp4");
});

test("a chat link's query words are read as an ad and version, an old link's scene left out", () => {
  expect(adInQuery("?ad=2&version=3&scene=4")).toEqual({ ad: 2, version: 3 });
  expect(adInQuery("?ad=2")).toEqual({ ad: 2, version: null });
  expect(adInQuery("?ad=x&version=4")).toBeNull();
  expect(adInQuery("?card=paid")).toBeNull();
});
