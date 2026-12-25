import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { Message, PostQuestionAd } from "./api";

// The question under a shop's first three finished ads (ticket #1774).

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

const QUESTION = "Would you post this ad?";

function finished(seq: number, ad: number): Message {
  return {
    seq,
    role: "agent",
    level: "",
    text: `Ad ${ad} is ready.`,
    created_at: "2026-12-16T10:00:00Z",
    attachments: [{ ad, kind: "video", position: 1, scene: null, url: `/media/ad${ad}.mp4` }],
    step: null,
    suggested_note: null,
    ad,
  };
}

/** A chat with these ads finished, the server asking about `asked`. Returns what was posted
 * to the question's address and every address called. */
async function renderChat({
  ads = [1],
  asked = [{ ad: 1, watched: false }],
  staff = false,
}: {
  ads?: number[];
  asked?: Partial<PostQuestionAd>[];
  staff?: boolean;
} = {}) {
  const conversation = ads.map((ad, index) => finished(index + 1, ad));
  const posted: unknown[] = [];
  const called: string[] = [];
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
  vi.stubGlobal("fetch", async (url: string, request?: RequestInit) => {
    const path = new URL(url, "http://test");
    called.push(path.pathname);
    if (path.pathname.endsWith("/post-question/")) {
      if (request?.method === "POST") {
        posted.push(JSON.parse(String(request.body)));
        return new Response(null, { status: 204 });
      }
      return Response.json({ ads: asked });
    }
    if (path.pathname.endsWith("/scenes/")) return Response.json([]);
    const after = Number(path.searchParams.get("after") ?? 0);
    return Response.json(conversation.filter((one) => one.seq > after));
  });
  await act(async () => {
    render(
      <Chat
        sessionId="session-1"
        title="Mug"
        sidebarOpen
        onShowSidebar={() => {}}
        onSent={() => {}}
        staff={staff}
        someoneElses={staff}
      />,
    );
  });
  return { posted, called };
}

function panel() {
  return within(screen.getByRole("region", { name: "Your ads" }));
}

function box() {
  return within(panel().getByRole("group", { name: QUESTION }));
}

/** Plays the panel's video to `at` of its 20 seconds, or while `paused` moves it there. */
async function playTo(at: number, paused = false) {
  const video = panel().getByLabelText(/video$/) as HTMLVideoElement;
  Object.defineProperty(video, "duration", { configurable: true, value: 20 });
  Object.defineProperty(video, "currentTime", { configurable: true, value: at });
  Object.defineProperty(video, "paused", { configurable: true, value: paused });
  await act(async () => {
    fireEvent.timeUpdate(video);
  });
}

/** The quiet lines above and under the question, as shown. */
const around = () =>
  [...document.querySelectorAll(".question-line")].map((line) => line.textContent);
const FIRST = [
  "Julian here. I'm building AdForge alone.",
  "Be as harsh as you like. I truly want to understand you guys.",
];
const AGAIN = [
  "I read every answer myself. Yours would really help me.",
  "One tap is enough, even if it's a no.",
];

async function press(name: string | RegExp) {
  await act(async () => {
    fireEvent.click(box().getByRole("button", { name }));
  });
}

test("the box shows only after a play of the ad reaches half", async () => {
  await renderChat();
  expect(panel().queryByText(QUESTION)).toBeNull();

  await playTo(9.5);
  expect(panel().queryByText(QUESTION)).toBeNull();

  await playTo(10);
  expect(box().getByRole("heading", { name: QUESTION })).toBeTruthy();
  expect(box().getByRole("button", { name: "Yes" })).toBeTruthy();
  expect(box().getByRole("button", { name: "Not yet" })).toBeTruthy();
});

test("a play the server already recorded past half shows the box at once", async () => {
  await renderChat({ asked: [{ ad: 1, watched: true }] });
  expect(box().getByRole("heading", { name: QUESTION })).toBeTruthy();
  expect(panel().getByRole("group", { name: QUESTION }).dataset.area).toBe("Post question");
});

test("picking saves at once and opens the pick's own question; Send shows the thanks", async () => {
  const { posted } = await renderChat({ asked: [{ ad: 1, watched: true }] });

  await press("Not yet");
  expect(posted).toEqual([{ ad: 1, answer: "not_yet" }]);
  expect(box().getByRole("button", { name: "Not yet" }).getAttribute("aria-pressed")).toBe("true");
  expect(box().getByRole("textbox", { name: "What is stopping you?" })).toBeTruthy();

  await press("Yes");
  expect(posted.at(-1)).toEqual({ ad: 1, answer: "yes" });
  expect(box().getByRole("button", { name: "Yes" }).getAttribute("aria-pressed")).toBe("true");
  expect(box().getByRole("button", { name: "Not yet" }).getAttribute("aria-pressed")).toBe("false");
  const why = box().getByRole("textbox", { name: "What made it good enough?" });
  fireEvent.change(why, { target: { value: "It looks like our shop." } });

  await press("Send");
  expect(posted.at(-1)).toEqual({ ad: 1, answer: "yes", why: "It looks like our shop." });
  expect(box().getByText("Thanks, the founder reads every answer.").tagName).toBe("STRONG");
  expect(box().getByText("To change this ad, tell the agent in the chat.")).toBeTruthy();
  expect(box().queryAllByRole("button")).toEqual([]);
});

test("Send with an empty box is allowed", async () => {
  const { posted } = await renderChat({ asked: [{ ad: 1, watched: true }] });
  await press("Not yet");
  await press("Send");
  expect(posted.at(-1)).toEqual({ ad: 1, answer: "not_yet", why: "" });
});

test("the X closes the box for good", async () => {
  const { posted } = await renderChat({
    ads: [1, 2],
    asked: [
      { ad: 1, watched: true },
      { ad: 2, watched: true },
    ],
  });
  expect(panel().getByRole("tab", { name: "Ad 2" }).getAttribute("aria-selected")).toBe("true");

  await press("Don't ask about this ad");
  expect(posted).toEqual([{ ad: 2, answer: "closed" }]);
  expect(panel().queryByText(QUESTION)).toBeNull();

  fireEvent.click(panel().getByRole("tab", { name: "Ad 1" }));
  fireEvent.click(panel().getByRole("tab", { name: "Ad 2" }));
  expect(panel().queryByText(QUESTION)).toBeNull();
});

test("a second ad in the same chat gets its own box", async () => {
  await renderChat({
    ads: [1, 2],
    asked: [
      { ad: 1, watched: true },
      { ad: 2, watched: true },
    ],
  });
  await press("Yes");
  await press("Send");

  fireEvent.click(panel().getByRole("tab", { name: "Ad 1" }));
  expect(box().getByRole("heading", { name: QUESTION })).toBeTruthy();
  expect(box().getByRole("button", { name: "Yes" }).getAttribute("aria-pressed")).toBe("false");

  // The answered ad's thanks were gone once the panel showed another ad.
  fireEvent.click(panel().getByRole("tab", { name: "Ad 2" }));
  expect(panel().queryByText(QUESTION)).toBeNull();
  expect(panel().queryByText("Thanks, the founder reads every answer.")).toBeNull();
});

test("a pick never sent is kept and the box does not come back", async () => {
  const { posted } = await renderChat({
    ads: [1, 2],
    asked: [
      { ad: 1, watched: true },
      { ad: 2, watched: true },
    ],
  });
  await press("Not yet");
  fireEvent.click(panel().getByRole("tab", { name: "Ad 1" }));
  fireEvent.click(panel().getByRole("tab", { name: "Ad 2" }));
  expect(panel().queryByText(QUESTION)).toBeNull();
  expect(posted).toEqual([{ ad: 2, answer: "not_yet" }]);
});

test("staff never see the box", async () => {
  const { called } = await renderChat({ asked: [{ ad: 1, watched: true }], staff: true });
  await playTo(20);
  expect(panel().queryByText(QUESTION)).toBeNull();
  expect(called.some((path) => path.endsWith("/post-question/"))).toBe(false);
});

test("the account's first ad asks in Julian's words, and in others once watched again", async () => {
  await renderChat({ asked: [{ ad: 1, watched: false, first: true, watched_again: false }] });
  await playTo(10);
  expect(box().getByRole("heading").textContent).toBe(QUESTION);
  expect(around()).toEqual(FIRST);

  // The same play going on to its end is no second watch.
  await playTo(20);
  expect(around()).toEqual(FIRST);

  // Nor is going back a little, or looking for a place while paused.
  await playTo(9.5);
  await playTo(10);
  await playTo(1, true);
  await playTo(10);
  expect(around()).toEqual(FIRST);

  await playTo(1);
  expect(around()).toEqual(FIRST);
  await playTo(10);
  expect(around()).toEqual(AGAIN);
  await playTo(1);
  expect(around()).toEqual(AGAIN);

  await press("Not yet");
  expect(box().getByRole("heading").textContent).toBe(QUESTION);
  expect(around()).toEqual([]);
});

test("a second watch counts across visits: half before, half now, or both before", async () => {
  await renderChat({ asked: [{ ad: 1, watched: true, first: true, watched_again: false }] });
  expect(around()).toEqual(FIRST);
  await playTo(1);
  await playTo(10);
  expect(around()).toEqual(AGAIN);
  cleanup();

  await renderChat({ asked: [{ ad: 1, watched: true, first: true, watched_again: true }] });
  expect(around()).toEqual(AGAIN);
});

test("an account's later ads keep the plain question, watched again or not", async () => {
  await renderChat({ asked: [{ ad: 1, watched: true, first: false, watched_again: true }] });
  await playTo(1);
  await playTo(10);
  expect(box().getByRole("heading").textContent).toBe(QUESTION);
  expect(around()).toEqual([]);
});
