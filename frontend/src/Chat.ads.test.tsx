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
import { checkClip } from "./api";
import type { CardVersion, Message, ScenePlanRevision } from "./api";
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

test("each ad keeps its own finished player and versions of scene 1", async () => {
  const conversation = [
    message(1, { role: "user", text: "Make two ads for my mug." }),
    ...[1, 2].flatMap((ad) => [
      message(2 * ad, {
        ad,
        attachments: [{ ad, kind: "video", position: 1, scene: 1, url: clip(ad, 1).url }],
      }),
      message(2 * ad + 1, {
        ad,
        attachments: [{ ad, kind: "video", position: 1, scene: null, url: `/media/ad${ad}.mp4` }],
      }),
    ]),
  ];
  const scenes = [1, 2].map((ad) => ({ ad, scene: 1, versions: [clip(ad, 1), clip(ad, 2)] }));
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
  const first = within(screen.getByLabelText("Ad 1"));
  const second = within(screen.getByLabelText("Ad 2"));
  expect(first.getByLabelText("Video the agent made").getAttribute("src")).toBe("/media/ad1.mp4");
  expect(second.getByLabelText("Video the agent made").getAttribute("src")).toBe("/media/ad2.mp4");

  fireEvent.click(second.getByRole("button", { name: /^Scene 1.*Ad 2's version 1/ }));
  fireEvent.click(second.getByRole("button", { name: /v2/ }));
  await act(async () => {
    fireEvent.click(second.getByRole("button", { name: "Use this in the ad" }));
  });

  expect(second.getByRole("button", { name: /^Scene 1.*Ad 2's version 2/ })).toBeTruthy();
  expect(swaps).toEqual([{ ad: 2, version: 2 }]);
  expect(first.getByRole("button", { name: /^Scene 1.*Ad 1's version 1/ })).toBeTruthy();
});

test("the notice, scene versions and attached note reach the same ad", async () => {
  const conversation = [
    message(1, { role: "user", text: "Make two ads for my mug." }),
    message(2, {
      ad: 1,
      role: "notice",
      step: { scene: 1, ad: 1, kind: "clip", state: "started" },
    }),
    message(3, {
      ad: 2,
      role: "notice",
      step: { scene: 1, ad: 2, kind: "clip", state: "started" },
    }),
    message(4, {
      ad: 2,
      role: "notice",
      level: "info",
      text: "Watch the close-up in ad 2.",
      watch: { scene: 1, clip: 22 },
    }),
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
        photos: form.getAll("photos").map((file) => (file as File).name),
      });
      const added = message(conversation.length + 1, {
        ad: 2,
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
  const panel = within(screen.getByRole("region", { name: "Scenes" }));
  const first = within(panel.getByRole("list", { name: "Ad 1 scenes" }));
  fireEvent.change(first.getByRole("textbox", { name: "Note for scene 1" }), {
    target: { value: "Keep the wide angle." },
  });
  await act(async () => {
    fireEvent.click(screen.getByRole("button", { name: "Watch the close-up in ad 2." }));
  });
  const second = within(panel.getByRole("list", { name: "Ad 2 scenes" }));
  expect(second.getByRole("group", { name: "Previewing v2" })).toBeTruthy();
  expect(
    (second.getByRole("textbox", { name: "Note for scene 1" }) as HTMLTextAreaElement).value,
  ).toBe("");
  fireEvent.change(second.getByRole("textbox", { name: "Note for scene 1" }), {
    target: { value: "Use this mug." },
  });
  fireEvent.change(second.getByLabelText("Photos or videos for scene 1"), {
    target: { files: [new File(["photo"], "mug.png", { type: "image/png" })] },
  });
  await act(async () => {
    fireEvent.click(panel.getByRole("button", { name: "Fix 1 scene" }));
  });
  expect(sent).toEqual([
    { ad: "2", text: "Scene 1: Use this mug.", photoScenes: ["1"], photos: ["mug.png"] },
  ]);

  fireEvent.click(panel.getByRole("button", { name: "Ad 1" }));
  const retained = within(panel.getByRole("list", { name: "Ad 1 scenes" })).getByRole("textbox", {
    name: "Note for scene 1",
  }) as HTMLTextAreaElement;
  expect(retained.value).toBe("Keep the wide angle.");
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
      (history) =>
        useSceneWork({ sessionId: "session-1", messages: history, watch: null, onSend: vi.fn() }),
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

test("replanning ad 2 keeps ad 1's selected card, focus and unsent note", async () => {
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
    const history = [started(1, 1, 1), started(2, 2, adTwo)];
    return planReply(
      history.filter(({ seq }) => seq > after),
      revisions,
    );
  });
  await renderChat();
  const panel = within(screen.getByRole("region", { name: "Scenes" }));
  const note = (ad: number, scene: number) =>
    within(panel.getByRole("list", { name: `Ad ${ad} scenes` })).getByRole("textbox", {
      name: `Note for scene ${scene}`,
    }) as HTMLTextAreaElement;
  fireEvent.click(panel.getByRole("button", { name: "Ad 2" }));
  fireEvent.change(note(2, 2), { target: { value: "This scene will be retired." } });
  fireEvent.click(panel.getByRole("button", { name: "Ad 1" }));
  const first = note(1, 1);
  fireEvent.change(first, { target: { value: "Keep the wide shot." } });
  act(() => first.focus());

  replanned = true;
  await act(() => vi.advanceTimersByTimeAsync(2500));

  expect(refreshedMessages).toBe(1);
  expect(note(1, 1)).toBe(first);
  expect(document.activeElement).toBe(first);
  expect(first.value).toBe("Keep the wide shot.");
  fireEvent.click(panel.getByRole("button", { name: "Ad 2" }));
  expect(note(2, 1).value).toBe("");
  expect(panel.queryByRole("textbox", { name: "Note for scene 2" })).toBeNull();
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
      useSceneWork({ sessionId: "session-1", messages, scenePlan, watch: null, onSend: vi.fn() }),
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
