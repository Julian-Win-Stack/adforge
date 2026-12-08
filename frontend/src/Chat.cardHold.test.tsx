import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { Chat } from "./Chat";
import type { CardPlan, Message, PlanCard } from "./api";

// An Ideas card is on hold while the agent works on something the owner sent after it: the card
// folds, the working row shows, and "Waiting for your answer" does not (spec #1408, ticket #1409).

const NOW = "2026-12-08T10:00:00Z";
const FOLDED = "The agent is working on your message. Your ideas come back when it's done.";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function said(role: Message["role"], text: string, more: Partial<Message> = {}): Message {
  return {
    seq: 0,
    role,
    text,
    level: "",
    created_at: NOW,
    attachments: [],
    step: null,
    suggested_note: null,
    ...more,
  };
}

function idea(title: string): CardPlan {
  return {
    kind: "Daily routine",
    seconds: 15,
    title,
    built_on: `What ${title} is built on.`,
    opens: `Opens on ${title}.`,
    why: `Why ${title} works.`,
    shots: [{ shows: `${title}, shot one.` }, { shows: `${title}, shot two.` }],
  };
}

function card(id: number): PlanCard {
  return {
    id,
    opening: "Here are three ideas.",
    buy: "A warm gift.",
    questions: [
      {
        key: "plan",
        asks: "Which idea?",
        choices: [idea("Warm morning"), idea("First frost"), idea("Third")],
        pick: 0,
      },
    ],
    state: "open",
    answer: null,
  };
}

/** A chat server the test steers: what it holds, what it read, whether the agent runs. */
function server(start: Message[]) {
  const state = {
    messages: start.map((message, index) => ({ ...message, seq: index + 1 })),
    readUpTo: start.length,
    working: false,
    waiting: false,
    posted: [] as string[],
    /** Polls answered so far. */
    gets: 0,
    /** While set, polls wait for it: the gap before the next poll lands. */
    gate: null as Promise<void> | null,
    add(message: Message) {
      const added = { ...message, seq: state.messages.length + 1 };
      state.messages = [...state.messages, added];
      return added;
    },
  };
  vi.stubGlobal("fetch", async (raw: string, init?: RequestInit) => {
    const url = new URL(raw, "http://x");
    // The card's answers, kept before a chat message: nothing comes back.
    if (init?.method === "PUT") return new Response(null, { status: 204 });
    if (init?.method === "POST") {
      state.posted.push(url.pathname);
      const text = url.pathname.endsWith("/changes/")
        ? "Change these ideas:"
        : (JSON.parse(String(init.body)) as { text: string }).text;
      const asked = state.add(said("user", text));
      return Response.json(
        { session: { id: "session-1", name: "Scarf" }, message: asked },
        { status: 201 },
      );
    }
    if (state.gate) await state.gate;
    state.gets += 1;
    const after = Number(url.searchParams.get("after") ?? 0);
    return Response.json(
      state.messages.filter((message) => message.seq > after),
      {
        headers: {
          "X-Producer-Working": String(state.working),
          "X-Producer-Read-Up-To": String(state.readUpTo),
          "X-Waiting-On-Owner": String(state.waiting),
        },
      },
    );
  });
  return state;
}

async function open(onWaitingChanged?: (id: string, waiting: boolean) => void) {
  render(
    <Chat
      sessionId="session-1"
      title="Scarf"
      sidebarOpen
      onShowSidebar={() => {}}
      onSent={() => {}}
      onWaitingChanged={onWaitingChanged}
    />,
  );
  await screen.findByText("Make an ad for my scarf.");
}

const turn = () => screen.queryByRole("group", { name: "The agent's turn" });
const ideasForm = () => screen.queryByRole("form", { name: "Ideas card" });

/** Waits until `count` more polls have landed. */
async function polls(chat: { gets: number }, count: number) {
  const from = chat.gets;
  await waitFor(() => expect(chat.gets).toBeGreaterThanOrEqual(from + count), { timeout: 5000 });
}

async function sendInChat(text: string) {
  await userEvent.type(screen.getByRole("textbox", { name: "Message" }), text);
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
}

test("an owner message after an open card folds it and shows the agent working", async () => {
  const chat = server([
    said("user", "Make an ad for my scarf."),
    said("agent", "", { plan_card: card(5) }),
  ]);
  chat.waiting = true;
  const told: boolean[] = [];
  await open((_, waiting) => told.push(waiting));
  expect(screen.getByText("Waiting for your answer")).toBeTruthy();
  expect(turn()).toBeNull();
  expect(screen.queryByRole("button", { name: "See the ideas" })).toBeNull();

  chat.waiting = false;
  let release = () => {};
  chat.gate = new Promise((resolve) => (release = resolve));
  const polled = chat.gets;
  await sendInChat("Is it warm enough for winter?");

  // As soon as the message is sent, while no poll has landed since.
  expect(await screen.findByText(FOLDED)).toBeTruthy();
  expect(chat.gets).toBe(polled);
  expect(ideasForm()).toBeNull();
  expect(screen.queryByText("Waiting for your answer")).toBeNull();
  expect(within(turn()!).getByText("The agent is working")).toBeTruthy();
  expect(screen.getByText("Here are three ideas.")).toBeTruthy();
  expect(told.at(-1)).toBe(false);

  // The poll says the agent took it and runs.
  chat.working = true;
  chat.readUpTo = 3;
  chat.gate = null;
  release();
  await polls(chat, 2);
  expect(screen.getByText(FOLDED)).toBeTruthy();
  expect(turn()).toBeTruthy();
  expect(screen.queryByText("Waiting for your answer")).toBeNull();
  expect(told.at(-1)).toBe(false);
});

test("a message just sent holds the card while the poll says the agent has not started", async () => {
  const chat = server([
    said("user", "Make an ad for my scarf."),
    said("agent", "", { plan_card: card(5) }),
  ]);
  await open();
  await sendInChat("Is it warm enough for winter?");
  await polls(chat, 2);

  expect(chat.readUpTo).toBe(2);
  expect(screen.getByText(FOLDED)).toBeTruthy();
  expect(turn()).toBeTruthy();
  expect(screen.queryByText("Waiting for your answer")).toBeNull();
});

test("an older unread message with nothing running leaves the card usable", async () => {
  const chat = server([
    said("user", "Make an ad for my scarf."),
    said("agent", "", { plan_card: card(5) }),
    said("user", "Is it warm enough for winter?"),
  ]);
  chat.readUpTo = 2;
  await open();

  expect(screen.queryByText(FOLDED)).toBeNull();
  expect(ideasForm()).toBeTruthy();

  chat.working = true;
  expect(await screen.findByText(FOLDED, {}, { timeout: 3500 })).toBeTruthy();
  expect(turn()).toBeTruthy();
});

test("Update the ideas folds the card and shows the agent working at once", async () => {
  const chat = server([
    said("user", "Make an ad for my scarf."),
    said("agent", "", { plan_card: card(5) }),
  ]);
  await open();
  const third = screen.getByRole("button", { name: "Third", pressed: false });
  await userEvent.click(within(third).getByRole("button", { name: "Change this idea" }));
  await userEvent.type(within(third).getByRole("textbox"), "Make it at night.");
  await userEvent.click(screen.getByRole("button", { name: "Update the ideas" }));

  await waitFor(() =>
    expect(chat.posted).toEqual(["/api/sessions/session-1/plan-cards/5/changes/"]),
  );
  const folded = await screen.findByText(FOLDED);
  expect(document.activeElement).toBe(folded);
  expect(ideasForm()).toBeNull();
  expect(turn()).toBeTruthy();
  expect(screen.queryByText("Waiting for your answer")).toBeNull();
});

test("when the agent answers in words the card comes back as the owner left it", async () => {
  const chat = server([
    said("user", "Make an ad for my scarf."),
    said("agent", "", { plan_card: card(5) }),
  ]);
  await open();
  await userEvent.click(screen.getByRole("button", { name: "Third", pressed: false }));
  const frost = screen.getByRole("button", { name: "First frost" });
  await userEvent.click(within(frost).getByRole("button", { name: "Change this idea" }));
  await userEvent.type(within(frost).getByRole("textbox"), "Snow outside");

  await sendInChat("Is it warm enough for winter?");
  expect(await screen.findByText(FOLDED)).toBeTruthy();

  chat.add(said("agent", "Yes, it is wool."));
  chat.readUpTo = 3;
  chat.waiting = true;
  expect(await screen.findByText("Yes, it is wool.", {}, { timeout: 3500 })).toBeTruthy();

  await waitFor(() => expect(ideasForm()).toBeTruthy());
  expect(screen.queryByText(FOLDED)).toBeNull();
  expect(screen.getByRole("button", { name: "Third" }).getAttribute("aria-pressed")).toBe("true");
  expect(
    within(screen.getByRole("button", { name: "First frost" })).getByRole("textbox"),
  ).toHaveProperty("value", "Snow outside");
  expect(screen.getByText("Waiting for your answer")).toBeTruthy();
  expect(turn()).toBeNull();

  const scrolled = vi.fn();
  Element.prototype.scrollIntoView = scrolled;
  await userEvent.click(screen.getByRole("button", { name: "See the ideas" }));
  expect(scrolled).toHaveBeenCalled();
  expect(scrolled.mock.contexts[0]).toBe(ideasForm()!.closest(".plan-card"));
});

test("a new card replaces the folded one and is open", async () => {
  const chat = server([
    said("user", "Make an ad for my scarf."),
    said("agent", "", { plan_card: card(5) }),
    said("user", "Change the second idea."),
  ]);
  chat.readUpTo = 2;
  chat.working = true;
  await open();
  expect(screen.getByText(FOLDED)).toBeTruthy();

  chat.add(said("agent", "", { plan_card: card(6) }));
  chat.readUpTo = 3;
  chat.working = false;
  chat.waiting = true;
  expect(await screen.findByText("Replaced by a newer card", {}, { timeout: 3500 })).toBeTruthy();
  expect(screen.queryByText(FOLDED)).toBeNull();
  expect(ideasForm()).toBeTruthy();
  expect(screen.getByText("Waiting for your answer")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "See the ideas" })).toBeNull();
  expect(turn()).toBeNull();
});

test("a paused chat does not hold the card", async () => {
  const chat = server([
    said("user", "Make an ad for my scarf."),
    said("agent", "", { plan_card: card(5) }),
    said("user", "Is it warm enough for winter?"),
  ]);
  chat.readUpTo = 2;
  vi.stubGlobal(
    "fetch",
    ((inner: typeof fetch) => async (raw: string, init?: RequestInit) => {
      const response = await inner(raw, init);
      const headers = new Headers(response.headers);
      headers.set("X-Session-Paused", "true");
      return new Response(await response.text(), { status: response.status, headers });
    })(fetch),
  );
  await open();

  expect(screen.queryByText(FOLDED)).toBeNull();
  expect(ideasForm()).toBeTruthy();
  expect(turn()).toBeNull();
});
