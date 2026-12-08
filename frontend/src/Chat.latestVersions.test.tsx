import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import { isAnAdvertWord, readsLikeAnAdvert } from "./advertNames";
import type { Message, PlanCard } from "./api";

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
    created_at: "2026-12-07T10:00:00Z",
    attachments: [],
    step: null,
    suggested_note: null,
    ...parts,
  };
}

const owner = (seq: number, text: string) => message(seq, { role: "user", text });

/** A finished video of ad `ad`, posted by code as its own empty agent message. */
function video(seq: number, ad: number, take = 1) {
  return message(seq, {
    ad,
    attachments: [
      {
        ad,
        kind: "video",
        position: 1,
        scene: null,
        url: `/media/ad${ad}-take${take}.mp4`,
        scene_times: [{ scene: 1, start: 0, end: 14 }],
        // The whole video: the end card plays after the last scene ends.
        seconds: 17.5,
        finished_ad: true,
      },
    ],
  });
}

/** A scene clip of ad `ad` while it is being made. */
function sceneClip(seq: number, ad: number, scene: number) {
  return message(seq, {
    ad,
    attachments: [
      { ad, kind: "video", position: 1, scene, url: `/media/ad${ad}-scene${scene}-${seq}.mp4` },
    ],
  });
}

function ideas(titles: string[], ads: number[] | null): Message[] {
  const card: PlanCard = {
    id: 5,
    opening: "",
    buy: "",
    questions: [
      {
        key: "plan",
        asks: "Which ideas?",
        choices: titles.map((title) => ({
          kind: "story",
          why: "",
          seconds: 15,
          title,
          built_on: "",
          opens: "",
        })),
        pick: 0,
      },
    ],
    state: "answered",
    answer: null,
  };
  const picked = titles.map((_, index) => index);
  return [
    message(2, { plan_card: card }),
    message(3, {
      role: "user",
      answers_plan_card: 5,
      plan_card_answer: (ads
        ? { plan: picked, ads }
        : { plan: picked[0] }) as unknown as PlanCard["answer"],
    }),
  ];
}

const THREE = ["The Floating Pearl", "Coffee to Cocktails", "A Gift"];

/** The first delivery: three finished ads with a notice between two of them, then the agent's
 * summary. */
function firstDelivery(): Message[] {
  return [
    owner(1, "Make three ads for my necklace."),
    ...ideas(THREE, [1, 2, 3]),
    video(10, 1),
    { ...video(11, 2), text: "Ad 2 is ready too." },
    message(12, { role: "notice", text: "Ad 3's music was swapped." }),
    video(13, 3),
    message(14, { text: "Here are your three ads." }),
  ];
}

async function renderChat(conversation: Message[], dropped: { value: string | null }) {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"], shouldAdvanceTime: true });
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  vi.stubGlobal("fetch", async (url: string) => {
    const path = new URL(url, "http://test");
    if (path.pathname.endsWith("/scenes/")) return Response.json([]);
    const after = Number(path.searchParams.get("after") ?? 0);
    return Response.json(
      conversation.filter((one) => one.seq > after),
      { headers: dropped.value === null ? {} : { "X-Dropped-Ads": dropped.value } },
    );
  });
  await act(async () => {
    render(
      <Chat
        sessionId="session-1"
        title="Necklace"
        sidebarOpen
        onShowSidebar={() => {}}
        onSent={() => {}}
      />,
    );
  });
  const poll = async (...arrived: Message[]) => {
    conversation.push(...arrived);
    await act(() => vi.advanceTimersByTimeAsync(2500));
  };
  return { poll };
}

function conversationRows() {
  const list = screen.getByRole("list", { name: "Conversation" });
  return [...list.children] as HTMLElement[];
}

function box() {
  return screen.getByRole("region", { name: /^Latest versions?$/ });
}

/** Each row of the box as the owner reads it: name, and whether it is marked New. */
function rows() {
  return within(box())
    .getAllByRole("button")
    .map(
      (row) =>
        `${row.querySelector("strong")?.textContent}${row.textContent?.endsWith("New") ? " · New" : ""}`,
    );
}

/** The small finished-ad cards drawn in the conversation outside the box. */
function cardsOutsideBox() {
  return conversationRows()
    .filter((row) => !row.contains(box()))
    .flatMap((row) => [...row.querySelectorAll<HTMLElement>(".finished-card")])
    .map((card) => card.textContent);
}

test("the first delivery shows one box last, every ad in order and New, and no card at the old spots", async () => {
  await renderChat(firstDelivery(), { value: null });

  expect(screen.getAllByRole("region", { name: /^Latest versions?$/ })).toHaveLength(1);
  expect(within(box()).getByRole("heading").textContent).toBe("Latest versions");
  expect(conversationRows().at(-1)!.contains(box())).toBe(true);
  expect(rows()).toEqual([
    "Ad 1 · The Floating Pearl · New",
    "Ad 2 · Coffee to Cocktails · New",
    "Ad 3 · A Gift · New",
  ]);
  expect(within(box()).getAllByRole("button")[0].textContent).toContain("0:17 · Watch");
  expect(cardsOutsideBox()).toEqual([]);
  // Ad 2's message keeps its words; the other two video messages leave no empty rows: the
  // owner's two messages, the Ideas card, Ad 2's words, the notice, the summary and the box.
  expect(screen.getByText("Ad 2 is ready too.")).toBeTruthy();
  expect(conversationRows()).toHaveLength(7);
});

test("two fixes back to back: the first lands with its ads New, the second moves the box down with all New", async () => {
  const { poll } = await renderChat(firstDelivery(), { value: null });

  await poll(
    owner(20, "Fixes on Ad 1: four fixes."),
    owner(21, "Fixes on Ad 2: end picture not in the middle."),
    video(22, 2, 2),
    video(23, 3, 2),
    message(24, { text: "Ads 2 and 3 are ready. Ad 1 is being remade." }),
    sceneClip(25, 1, 4),
    sceneClip(26, 1, 2),
  );

  expect(screen.getAllByRole("region", { name: /^Latest versions?$/ })).toHaveLength(1);
  expect(conversationRows().at(-1)!.contains(box())).toBe(true);
  expect(rows()).toEqual([
    "Ad 1 · The Floating Pearl",
    "Ad 2 · Coffee to Cocktails · New",
    "Ad 3 · A Gift · New",
  ]);
  // The first videos of Ads 2 and 3 stay where they were as earlier versions; Ad 1's first
  // video is only in the box.
  expect(cardsOutsideBox()).toEqual([
    "Ad 2 · Coffee to Cocktails0:17 · Earlier version",
    "Ad 3 · A Gift0:17 · Earlier version",
  ]);
  expect(within(box()).getAllByRole("button")[0].textContent).toContain("Watch");

  await poll(message(27, { text: "Ad 1 is ready again." }), video(28, 1, 2));

  expect(screen.getAllByRole("region", { name: /^Latest versions?$/ })).toHaveLength(1);
  expect(conversationRows().at(-1)!.contains(box())).toBe(true);
  expect(rows()).toEqual([
    "Ad 1 · The Floating Pearl · New",
    "Ad 2 · Coffee to Cocktails · New",
    "Ad 3 · A Gift · New",
  ]);
  expect(cardsOutsideBox()).toEqual([
    "Ad 1 · The Floating Pearl0:17 · Earlier version",
    "Ad 2 · Coffee to Cocktails0:17 · Earlier version",
    "Ad 3 · A Gift0:17 · Earlier version",
  ]);
});

test("the owner's message lands under the box; the next video moves the box under it with only that ad New", async () => {
  const { poll } = await renderChat(firstDelivery(), { value: null });

  await poll(owner(20, "Make Ad 3 warmer."));

  const after = conversationRows();
  const boxAt = after.findIndex((row) => row.contains(box()));
  expect(after[boxAt + 1].textContent).toContain("Make Ad 3 warmer.");
  expect(boxAt).toBe(after.length - 2);
  expect(rows()).toEqual([
    "Ad 1 · The Floating Pearl · New",
    "Ad 2 · Coffee to Cocktails · New",
    "Ad 3 · A Gift · New",
  ]);

  await poll(message(21, { text: "Ad 3 is warmer now." }), video(22, 3, 2));

  expect(conversationRows().at(-1)!.contains(box())).toBe(true);
  expect(rows()).toEqual([
    "Ad 1 · The Floating Pearl",
    "Ad 2 · Coffee to Cocktails",
    "Ad 3 · A Gift · New",
  ]);
});

test("a press on a row opens the ads panel on that ad", async () => {
  await renderChat(firstDelivery(), { value: null });
  const panel = screen.queryByRole("region", { name: "Your ads" });
  if (panel) fireEvent.click(within(panel).getByRole("button", { name: "Close your ads" }));

  fireEvent.click(within(box()).getAllByRole("button")[1]);

  const opened = screen.getByRole("region", { name: "Your ads" });
  expect(within(opened).getByRole("tab", { name: "Ad 2" }).getAttribute("aria-selected")).toBe(
    "true",
  );
  expect(within(opened).getByLabelText("Ad 2's video").getAttribute("src")).toBe(
    "/media/ad2-take1.mp4",
  );
});

test("a chat with one ad shows the box with one row named Your ad", async () => {
  await renderChat(
    [
      owner(1, "Make an ad for my necklace."),
      ...ideas(["The Floating Pearl"], null),
      video(10, 1),
      message(11, { text: "Here's your ad." }),
    ],
    { value: null },
  );

  expect(within(box()).getByRole("heading").textContent).toBe("Latest version");
  expect(rows()).toEqual(["Your ad · The Floating Pearl · New"]);
  expect(conversationRows().at(-1)!.contains(box())).toBe(true);
});

test("a dropped ad has no row", async () => {
  const dropped = { value: null as string | null };
  const { poll } = await renderChat(firstDelivery(), dropped);
  dropped.value = "2";

  await poll();

  expect(rows()).toEqual(["Ad 1 · The Floating Pearl · New", "Ad 3 · A Gift · New"]);
});

test("nothing in the box is named the way ad blockers hide", async () => {
  await renderChat(firstDelivery(), { value: null });
  const everything = [box(), ...box().querySelectorAll("*")];
  const names = everything.flatMap((one) => [...one.classList, ...(one.id ? [one.id] : [])]);
  expect(names.filter(readsLikeAnAdvert)).toEqual([]);
  const labels = everything.map((one) => one.getAttribute("aria-label") ?? "");
  expect(labels.filter(isAnAdvertWord)).toEqual([]);
});

test("dropping the ad that changed last leaves the box where it was", async () => {
  const dropped = { value: null as string | null };
  const { poll } = await renderChat(firstDelivery(), dropped);
  await poll(owner(20, "Fix Ad 3."), video(21, 3, 2), owner(22, "Drop Ad 3."));
  const boxBefore = box();
  const above = conversationRows().findIndex((row) => row.contains(boxBefore));
  expect(conversationRows()[above + 1].textContent).toContain("Drop Ad 3.");

  dropped.value = "3";
  await poll();

  // The box keeps its place and identity; Ad 3's newest video shows where it landed again.
  expect(box()).toBe(boxBefore);
  const now = conversationRows();
  expect(now[now.findIndex((row) => row.contains(box())) + 1].textContent).toContain("Drop Ad 3.");
  expect(rows()).toEqual(["Ad 1 · The Floating Pearl", "Ad 2 · Coffee to Cocktails"]);
});

test("routine notices on either side of a video in the box stay as they were", async () => {
  const started = (seq: number, scene: number) =>
    message(seq, {
      role: "notice",
      text: `Filming scene ${scene}.`,
      step: { scene, ad: 1, kind: "clip", state: "started" },
    });
  await renderChat(
    [
      owner(1, "Make an ad."),
      started(2, 1),
      video(3, 1),
      started(4, 2),
      message(5, { text: "Done." }),
    ],
    { value: null },
  );
  expect(screen.getAllByRole("list", { name: "Routine notices" })).toHaveLength(2);
});
