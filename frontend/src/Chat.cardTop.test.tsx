import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import { PLACE_GAP } from "./follow";
import type { CardPlan, IdeasWait, Message, PlanCard } from "./api";

// An open Ideas card taller than the visible thread opens at its top, and each question at its
// "Question N of M" row (spec #1677, ticket #1678).

const VIEW = 500;
const CONTENT = 3000;

/** jsdom lays nothing out: the thread, the card and its question row get these sizes, in the
 * thread's scrolled coordinates. Tests move `rowTop` to say where the next question's row
 * lands, and call `grow()` for pictures that finish loading. */
const layout = { cardTop: 1400, cardHeight: 1200, rowTop: 1460, grow: () => {} };

beforeEach(() => {
  Object.assign(layout, { cardTop: 1400, cardHeight: 1200, rowTop: 1460 });
  const threadEl = () => document.querySelector<HTMLElement>(".thread");
  vi.spyOn(Element.prototype, "clientHeight", "get").mockImplementation(function (this: Element) {
    return this.classList.contains("thread") ? VIEW : 0;
  });
  vi.spyOn(Element.prototype, "scrollHeight", "get").mockImplementation(function (this: Element) {
    return this.classList.contains("thread") ? CONTENT : 0;
  });
  vi.spyOn(Element.prototype, "getBoundingClientRect").mockImplementation(function (this: Element) {
    const scrolled = threadEl()?.scrollTop ?? 0;
    if (this.classList.contains("plan-card")) {
      return new DOMRect(0, layout.cardTop - scrolled, 300, layout.cardHeight);
    }
    if (this.classList.contains("plan-card-head")) {
      return new DOMRect(0, layout.rowTop - scrolled, 300, 30);
    }
    return new DOMRect(0, 0, 0, 0);
  });
  const watched: ResizeObserverCallback[] = [];
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(callback: ResizeObserverCallback) {
        watched.push(callback);
      }
      observe() {}
      disconnect() {}
    },
  );
  layout.grow = () => act(() => watched.forEach((callback) => callback([], {} as ResizeObserver)));
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function idea(title: string): CardPlan {
  return {
    kind: "Story",
    why: "",
    seconds: 15,
    title,
    built_on: "",
    opens: `The whole ${title} ad.`,
    shots: [{ shows: `${title} shot` }],
  };
}

const CARD: PlanCard = {
  id: 41,
  opening: "Three ways to sell the studs.",
  buy: "A gift for mom.",
  questions: [
    {
      key: "plan",
      asks: "Which ideas?",
      choices: [idea("Gift she keeps"), idea("Morning light"), idea("Everyday shine")],
      pick: 0,
    },
    { key: "question_1", asks: "Use voice-over?", choices: ["Yes", "No"], pick: 1 },
    { key: "question_2", asks: "Show a price?", choices: ["Yes", "No"], pick: 1 },
  ],
  state: "open",
  answer: null,
};

function said(seq: number, role: Message["role"], more: Partial<Message> = {}): Message {
  return {
    seq,
    role,
    text: "",
    level: "",
    created_at: new Date().toISOString(),
    attachments: [],
    step: null,
    suggested_note: null,
    ...more,
  };
}

const LINK = said(1, "user", { text: "Make an ad for my studs." });
const CARD_MESSAGE = said(2, "agent", { plan_card: CARD });

const WRITING: IdeasWait = {
  page: { state: "done", site: "shop.example", name: "Parker studs" },
  text: { state: "done", facts: [] },
  photos: { state: "done", on_page: 9, picked: 4, shown: [] },
  ideas: { state: "active" },
  card: { opening: CARD.opening, ideas: [{ title: "Gift she keeps" }], ideas_done: false },
};

/** A chat server the test moves on: the agent works on the ideas until the card is in. */
function server(messages: Message[]) {
  const state = { messages, wait: WRITING as IdeasWait };
  vi.stubGlobal("fetch", async (raw: string, init?: RequestInit) => {
    const url = new URL(raw, "http://x");
    if (url.pathname.includes("/ideas-wait/")) return Response.json(state.wait);
    if (init?.method === "PUT") return new Response(null, { status: 204 });
    if (init?.method === "POST") {
      const answer = said(state.messages.length + 1, "user", {
        text: "Make Gift she keeps.",
        answers_plan_card: CARD.id,
      });
      state.messages = [...state.messages, answer];
      return Response.json(
        { session: { id: "session-1", name: "Studs" }, message: answer },
        { status: 201 },
      );
    }
    const after = Number(url.searchParams.get("after") ?? 0);
    const carded = state.messages.some((message) => message.plan_card);
    const answered = state.messages.some((message) => message.answers_plan_card);
    const headers: Record<string, string> = {
      "X-Producer-Working": String(!carded || answered),
      "X-Waiting-On-Owner": String(carded && !answered),
    };
    if (!carded) headers["X-Owner-Wait"] = JSON.stringify({ for: "ideas" });
    return Response.json(
      state.messages.filter((message) => message.seq > after),
      { headers },
    );
  });
  return state;
}

function openChat() {
  render(
    <Chat
      sessionId="session-1"
      title="Studs"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );
}

const thread = () => document.querySelector(".thread") as HTMLElement;
const ideasForm = () => screen.findByRole("form", { name: "Ideas card" });

async function nextPoll() {
  await act(() => vi.advanceTimersByTimeAsync(2100));
}

/** The reader scrolls the thread to `top`. */
function scrollTo(top: number) {
  act(() => {
    thread().scrollTop = top;
    thread().dispatchEvent(new Event("scroll"));
  });
}

test("a card taller than the thread, arriving while the owner watches, opens at its top", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const chat = server([LINK]);
  chat.wait = { ...WRITING, card: null };
  openChat();
  await screen.findByText("Make an ad for my studs.");
  expect(thread().scrollTop).toBe(CONTENT);

  chat.messages = [LINK, CARD_MESSAGE];
  await nextPoll();
  await ideasForm();

  expect(thread().scrollTop).toBe(layout.cardTop - PLACE_GAP);
});

test("the finished card replacing the card being written opens at its top", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const chat = server([LINK]);
  openChat();
  await screen.findByRole("group", { name: "Ideas card being written" });
  expect(thread().scrollTop).toBe(CONTENT);

  chat.messages = [LINK, CARD_MESSAGE];
  await nextPoll();
  await ideasForm();
  expect(screen.queryByRole("group", { name: "Ideas card being written" })).toBeNull();

  expect(thread().scrollTop).toBe(layout.cardTop - PLACE_GAP);
});

test("a chat opened with its card waiting opens at the card's top, and stays there as it grows", async () => {
  server([LINK, CARD_MESSAGE]);
  openChat();
  await ideasForm();
  expect(thread().scrollTop).toBe(layout.cardTop - PLACE_GAP);
  // The thread's own scroll to the card brings no "newest message" arrow.
  act(() => {
    thread().dispatchEvent(new Event("scroll"));
  });
  expect(screen.queryByRole("button", { name: "Scroll to the newest message" })).toBeNull();

  // Pictures finish loading and the waiting row shows: the thread isn't pulled to the bottom.
  await layout.grow();
  expect(screen.getByText("Waiting for your answer")).toBeTruthy();
  expect(thread().scrollTop).toBe(layout.cardTop - PLACE_GAP);

  // The owner scrolls to the bottom by hand: the thread follows the newest message again.
  scrollTo(CONTENT - VIEW);
  await layout.grow();
  expect(thread().scrollTop).toBe(CONTENT);
});

test("a card that fits the thread is followed to the bottom, as before", async () => {
  layout.cardHeight = 300;
  server([LINK, CARD_MESSAGE]);
  openChat();
  await ideasForm();
  await layout.grow();

  expect(thread().scrollTop).toBe(CONTENT);
});

test("an owner who scrolled up before the card arrived is not moved", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const chat = server([LINK]);
  openChat();
  await screen.findByText("Make an ad for my studs.");
  scrollTo(200);

  chat.messages = [LINK, CARD_MESSAGE];
  await nextPoll();
  await ideasForm();
  await layout.grow();

  expect(thread().scrollTop).toBe(200);
});

test("after Next, the thread moves to the new question's row only when it's out of view", async () => {
  server([LINK, CARD_MESSAGE]);
  openChat();
  const form = await ideasForm();
  const placed = layout.cardTop - PLACE_GAP;
  expect(thread().scrollTop).toBe(placed);

  // The new question's row lands 400 px above the visible thread.
  layout.rowTop = placed - 400;
  await userEvent.click(within(form).getByRole("button", { name: "Next" }));
  expect(screen.getByText("Question 2 of 3")).toBeTruthy();
  expect(thread().scrollTop).toBe(layout.rowTop - PLACE_GAP);

  // The next row is already in view: nothing moves.
  const before = thread().scrollTop;
  layout.rowTop = before + 100;
  await userEvent.click(within(form).getByRole("button", { name: "Next" }));
  expect(screen.getByText("Question 3 of 3")).toBeTruthy();
  expect(thread().scrollTop).toBe(before);

  // The Previous arrow is another way to a question: out of view, it moves too.
  layout.rowTop = before + 900;
  await userEvent.click(within(form).getByRole("button", { name: "Previous question" }));
  expect(screen.getByText("Question 2 of 3")).toBeTruthy();
  expect(thread().scrollTop).toBe(layout.rowTop - PLACE_GAP);
});

test("once the card is answered, new messages are followed again", async () => {
  server([LINK, CARD_MESSAGE]);
  openChat();
  const form = await ideasForm();
  expect(thread().scrollTop).toBe(layout.cardTop - PLACE_GAP);

  await userEvent.click(within(form).getByRole("button", { name: "Next" }));
  await userEvent.click(within(form).getByRole("button", { name: "Next" }));
  await userEvent.click(within(form).getByRole("button", { name: /^Make/ }));
  await screen.findByText("Make Gift she keeps.");

  // The answer lands and the thread grows: the newest message is followed.
  await waitFor(async () => {
    await layout.grow();
    expect(thread().scrollTop).toBe(CONTENT);
  });
});

test("a card that arrived while the owner was scrolled up isn't jumped to once they come back down", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const chat = server([LINK]);
  chat.wait = { ...WRITING, card: null };
  openChat();
  await screen.findByText("Make an ad for my studs.");
  scrollTo(200);

  chat.messages = [LINK, CARD_MESSAGE];
  await nextPoll();
  await ideasForm();
  scrollTo(CONTENT - VIEW);
  await layout.grow();

  expect(thread().scrollTop).toBe(CONTENT);
});

test("held at the card, scrolling up above it brings the down arrow back", async () => {
  server([LINK, CARD_MESSAGE]);
  openChat();
  await ideasForm();
  const arrow = () => screen.queryByRole("button", { name: "Scroll to the newest message" });
  scrollTo(layout.cardTop - PLACE_GAP);
  expect(arrow()).toBeNull();

  scrollTo(600);
  expect(arrow()).toBeTruthy();
});

test("looking back through an answered card's questions doesn't move the thread", async () => {
  const answered = said(2, "agent", {
    plan_card: { ...CARD, state: "answered", answer: { plan: [0] } },
  });
  server([LINK, answered, said(3, "agent", { text: "Making it now." })]);
  openChat();
  await screen.findByText("Making it now.");
  await userEvent.click(screen.getByRole("button", { name: /You chose/ }));
  scrollTo(1000);
  layout.rowTop = 100;

  await userEvent.click(screen.getByRole("button", { name: "Next question" }));
  expect(screen.getByText("Question 2 of 3")).toBeTruthy();

  expect(thread().scrollTop).toBe(1000);
  expect(screen.getByRole("button", { name: "Scroll to the newest message" })).toBeTruthy();
});
