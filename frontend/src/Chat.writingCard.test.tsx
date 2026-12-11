import { act, cleanup, render, screen, within } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { CardPlan, IdeasWait, IdeasWaitCard, Message, PlanCard } from "./api";

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

const IDEAS_WAIT = JSON.stringify({ for: "ideas" });

const STEPS: IdeasWait = {
  page: { state: "done", site: "shop.example", name: "Parker studs" },
  text: { state: "done", facts: ["4.9 stars"] },
  photos: { state: "done", on_page: 9, picked: 4, shown: [] },
  ideas: { state: "active" },
  card: null,
};

const OPENING = "Three ways to sell the Parker studs.";

function writing(card: IdeasWaitCard): IdeasWait {
  return { ...STEPS, card };
}

function idea(title: string): CardPlan {
  return {
    kind: "Story",
    why: "",
    seconds: 15,
    title,
    built_on: "",
    opens: `The whole ${title} ad.`,
    facts: ["No talking", "1 shot"],
    sells: "A gift",
    shots: [{ shows: `${title} shot` }],
  };
}

/** The first Ideas card as the agent's message carries it. */
const CARD: PlanCard = {
  id: 41,
  opening: OPENING,
  buy: "A gift for mom.",
  pick_why: "The box moment sells it.",
  questions: [
    {
      key: "plan",
      asks: "Which ideas?",
      choices: [idea("Gift she keeps"), idea("Morning light"), idea("Everyday shine")],
      pick: 0,
    },
    { key: "question_1", asks: "Use voice-over?", choices: ["Yes", "No"], pick: 1 },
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
    created_at: new Date(Date.now() - 70_000).toISOString(),
    attachments: [],
    step: null,
    suggested_note: null,
    ...more,
  };
}

const LINK = said(1, "user", { text: "https://shop.example/parker-studs" });
const CARD_MESSAGE = said(2, "agent", { plan_card: CARD });

/** A faked server whose state the test moves on: the chat poll and the ideas-wait answer. */
function server() {
  const state: { messages: Message[]; wait: IdeasWait | 204; waitEnds: boolean } = {
    messages: [LINK],
    wait: STEPS,
    // Whether the poll ends the ideas wait once the card is in.
    waitEnds: true,
  };
  vi.stubGlobal("fetch", async (url: string) => {
    if (url.includes("/ideas-wait/")) {
      return state.wait === 204 ? new Response(null, { status: 204 }) : Response.json(state.wait);
    }
    const after = Number(new URL(url, "http://x").searchParams.get("after") ?? 0);
    const carded = state.waitEnds && state.messages.some((message) => message.plan_card);
    const headers: Record<string, string> = {
      "X-Producer-Working": String(!carded),
      "X-Session-Paused": "false",
      "X-Waiting-On-Owner": String(carded),
    };
    if (!carded) headers["X-Owner-Wait"] = IDEAS_WAIT;
    // A step line still showing keeps the chat working even beside an open card.
    if (!state.waitEnds) {
      headers["X-Step-Line"] = JSON.stringify({ place: "", action: "Writing the ideas" });
    }
    return Response.json(
      state.messages.filter((message) => message.seq > after),
      { headers },
    );
  });
  return state;
}

function openChat(sessionId = "session-1") {
  return render(
    <Chat
      sessionId={sessionId}
      title="Studs"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );
}

async function pass(ms: number) {
  await act(() => vi.advanceTimersByTimeAsync(ms));
}

/** Markup with React's generated ids taken out, which differ from one render to the next. */
function withoutIds(html: string) {
  return html.replace(/"_r_\w+_"/g, '"id"');
}

/** Every Ideas card on screen, written or finished. */
function cards() {
  return document.querySelectorAll(".plan-card");
}

test("the live steps give way to the card being written, then to the finished card, one card at a time", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const server_ = server();
  openChat();

  await screen.findByText("Parker studs");
  expect(cards()).toHaveLength(0);

  server_.wait = writing({
    opening: OPENING,
    ideas: [{ title: "Gift she keeps", opens: "A daughter hands her mom" }],
    ideas_done: false,
  });
  await pass(1100);
  const written = await screen.findByRole("group", { name: "Ideas card being written" });
  expect(cards()).toHaveLength(1);
  expect(screen.queryByText("Parker studs")).toBeNull();
  await pass(1100);
  expect(written.textContent).toContain("Writing idea 1 of 3");
  expect(written.textContent).toContain("A daughter hands her mom");

  // The card call ended without a card: the steps come back.
  server_.wait = STEPS;
  await pass(1100);
  expect(await screen.findByText("Parker studs")).toBeTruthy();
  expect(cards()).toHaveLength(0);

  server_.wait = writing({
    opening: OPENING,
    ideas: [{ title: "Gift she keeps" }, { title: "Morning light" }, { title: "Everyday shine" }],
    ideas_done: true,
  });
  await pass(1100);
  await screen.findByRole("group", { name: "Ideas card being written" });
  await pass(1100);
  expect(cards()).toHaveLength(1);

  // The finished card arrives while the held answer still carries the card's words.
  server_.messages = [LINK, CARD_MESSAGE];
  await pass(2100);
  const form = await screen.findByRole("form", { name: "Ideas card" });
  expect(cards()).toHaveLength(1);
  expect(screen.queryByRole("group", { name: "Ideas card being written" })).toBeNull();
  expect(within(form).getByRole("button", { name: "Next" })).toBeTruthy();
  expect(form.closest(".message")?.classList.contains("message-handed-over")).toBe(true);
  const handedOver = withoutIds(document.querySelector(".plan-card")!.outerHTML);

  // The finished card is the card the chat draws without the writing view.
  cleanup();
  vi.unstubAllGlobals();
  const plain = server();
  plain.messages = [LINK, CARD_MESSAGE];
  openChat();
  const plainForm = await screen.findByRole("form", { name: "Ideas card" });
  expect(plainForm.closest(".message")?.classList.contains("message-handed-over")).toBe(false);
  expect(withoutIds(document.querySelector(".plan-card")!.outerHTML)).toBe(handedOver);
});

test("once the first card is in, a wait still held never draws a second card", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const fake = server();
  fake.waitEnds = false;
  fake.wait = writing({ opening: OPENING, ideas: [{ title: "Gift she keeps" }], ideas_done: true });
  openChat();
  await screen.findByRole("group", { name: "Ideas card being written" });

  fake.messages = [LINK, CARD_MESSAGE];
  await pass(2100);
  await screen.findByRole("form", { name: "Ideas card" });
  await pass(2100);

  expect(cards()).toHaveLength(1);
  expect(screen.queryByRole("group", { name: "Ideas card being written" })).toBeNull();
  expect(screen.queryByText("Parker studs")).toBeNull();
});

test("another chat's first card comes in with its usual look", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const fake = server();
  fake.wait = writing({
    opening: OPENING,
    ideas: [{ title: "Gift she keeps" }],
    ideas_done: false,
  });
  const { rerender } = openChat();
  await screen.findByRole("group", { name: "Ideas card being written" });

  fake.messages = [LINK, { ...CARD_MESSAGE, plan_card: { ...CARD, id: 42 } }];
  fake.wait = 204;
  rerender(
    <Chat
      sessionId="session-2"
      title="Studs"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
    />,
  );
  const form = await screen.findByRole("form", { name: "Ideas card" });
  expect(form.closest(".message")?.classList.contains("message-handed-over")).toBe(false);
});
